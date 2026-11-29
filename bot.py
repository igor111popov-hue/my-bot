import os
import sqlite3
import random
import string
import threading
from datetime import datetime, timedelta

from flask import Flask
from dotenv import load_dotenv
import telebot
from telebot import types


# ==========================================
# НАСТРОЙКИ
# ==========================================

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
BOT_LINK = os.getenv("BOT_LINK")
CHANNEL_ID = os.getenv("CHANNEL_ID")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")
if not BOT_LINK:
    raise RuntimeError("Не задан BOT_LINK")
if ADMIN_ID <= 0:
    raise RuntimeError("Не задан ADMIN_ID")

bot = telebot.TeleBot(TOKEN, threaded=False)


# ==========================================
# FLASK ДЛЯ RENDER
# ==========================================

app = Flask(__name__)


@app.route("/")
def home():
    return "Bot is alive!"


def run_web():
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port, use_reloader=False)


# ==========================================
# БАЗА ДАННЫХ
# ==========================================

conn = sqlite3.connect(
    os.getenv("DATABASE_PATH", "referrals.db"),
    check_same_thread=False
)

conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA busy_timeout=5000")
conn.execute("PRAGMA foreign_keys=ON")

cursor = conn.cursor()

db_lock = threading.RLock()


def db(query, params=(), commit=True, fetch=None):
    """
    Универсальный хелпер для работы с БД.
    fetch: None | 'one' | 'all'
    """
    with db_lock:
        try:
            cursor.execute(query, params)
            if commit:
                conn.commit()
            if fetch == "one":
                return cursor.fetchone()
            if fetch == "all":
                return cursor.fetchall()
            return None
        except sqlite3.Error as e:
            print(f"[DB ERROR] {e}\nSQL: {query}\nParams: {params}")
            if commit:
                conn.rollback()
            raise


def db_rowcount(query, params=()):
    with db_lock:
        cursor.execute(query, params)
        conn.commit()
        return cursor.rowcount


cursor.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    referrer_id INTEGER,
    username TEXT,
    subscribed INTEGER DEFAULT 0,
    balance INTEGER DEFAULT 0,
    reputation INTEGER DEFAULT 0,
    last_bonus TEXT,
    last_roulette TEXT,
    withdraw_requested INTEGER DEFAULT 0,
    is_banned INTEGER DEFAULT 0,
    anon_id TEXT,
    ai_mode TEXT DEFAULT 'обычный',
    daily_quest TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS contests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    prize TEXT,
    end_date TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS partners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    link TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS anon_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_user_id INTEGER,
    from_user_id INTEGER,
    message TEXT,
    timestamp TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS anon_sessions (
    sender_id INTEGER PRIMARY KEY,
    target_id INTEGER NOT NULL
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS message_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    chat_id INTEGER,
    message_id INTEGER,
    text TEXT,
    timestamp TEXT
)
""")

conn.commit()


def ensure_column(table, column, ddl):
    """Добавляет колонку, если её нет (SQLite не умеет IF NOT EXISTS для ALTER)."""
    with db_lock:
        cursor.execute(f"PRAGMA table_info({table})")
        cols = [row[1] for row in cursor.fetchall()]
        if column not in cols:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            conn.commit()


ensure_column("anon_messages", "timestamp", "timestamp TEXT")


def init_setting(key, value):
    db("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))


init_setting("ref_reward", "10")
init_setting("min_withdraw", "50")
init_setting("spam_limit", "5")
init_setting("spam_time", "10")


def get_setting(key, default=None):
    row = db("SELECT value FROM settings WHERE key = ?", (key,), fetch="one")
    return row[0] if row else default


def get_setting_int(key, default):
    try:
        return int(get_setting(key, default))
    except (TypeError, ValueError):
        return default


def get_user(user_id):
    return db("""
        SELECT username, referrer_id, subscribed, balance,
               reputation, last_bonus, last_roulette,
               withdraw_requested, is_banned, anon_id,
               ai_mode, daily_quest
        FROM users WHERE user_id = ?
    """, (user_id,), fetch="one")


# ==========================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ==========================================

def generate_anon_id():
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=8))


def get_rank(count):
    if count >= 100:
        return "👑 Легенда"
    if count >= 50:
        return "🥇 Профи"
    if count >= 20:
        return "🥈 Мастер"
    if count >= 10:
        return "🥉 Опытный"
    if count >= 5:
        return "🌟 Активист"
    return "🌱 Новичок"


def is_subscribed(user_id):
    """
    True  — подписан
    False — не подписан
    None  — не удалось проверить (ошибка API / CHANNEL_ID не задан)
    """
    if not CHANNEL_ID:
        return None
    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status in ["member", "administrator", "creator"]
    except Exception as error:
        print("Ошибка проверки подписки:", error)
        return None


def update_subscription(user_id):
    """
    'updated' | 'already' | 'not_subbed' | 'error' | 'no_user'
    """
    row = db(
        "SELECT subscribed, referrer_id FROM users WHERE user_id = ?",
        (user_id,), fetch="one"
    )
    if not row:
        return "no_user"

    if row[0] == 1:
        return "already"

    sub_status = is_subscribed(user_id)
    if sub_status is None:
        return "error"
    if sub_status is False:
        return "not_subbed"

    with db_lock:
        cursor.execute("""
            UPDATE users SET subscribed = 1
            WHERE user_id = ? AND subscribed = 0
        """, (user_id,))
        conn.commit()
        changed = cursor.rowcount > 0

    if not changed:
        return "already"

    referrer_id = row[1]
    if referrer_id:
        reward = get_setting_int("ref_reward", 10)
        db("UPDATE users SET balance = balance + ? WHERE user_id = ?",
           (reward, referrer_id))

    return "updated"


# ==========================================
# ОБЩЕНИЕ
# ==========================================

CHAT_BASE = {
    "привет": ["Привет! 👋", "Здравствуй!", "Хай! Как дела?"],
    "как дела": ["Отлично! А у тебя?", "Всё супер! 🚀", "Нормально, работаю."],
    "спасибо": ["Пожалуйста! 😊", "Обращайся!", "Всегда рад помочь!"],
    "пока": ["До встречи! 👋", "Пока!", "Удачи!"],
    "ты кто": ["Я бот-помощник этого канала. 🤖", "Я твой цифровой друг!"],
    "баллы": ["Баллы можно получить за рефералов, рулетку и бонусы."]
}

BAD_WORDS = [
    "хуй", "пизда", "бля", "ебал", "сука",
    "долбоеб", "мудак", "залупа", "гандон", "шлюха"
]


def check_bad_words(text):
    text = (text or "").lower()
    return any(word in text for word in BAD_WORDS)


# ==========================================
# АНТИСПАМ
# ==========================================

def is_spamming(user_id, chat_id):
    limit = get_setting_int("spam_limit", 5)
    seconds = get_setting_int("spam_time", 10)

    time_ago = (datetime.now() - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")

    row = db("""
        SELECT COUNT(*) FROM message_log
        WHERE user_id = ? AND chat_id = ? AND timestamp > ?
    """, (user_id, chat_id, time_ago), fetch="one")

    return (row[0] if row else 0) >= limit


# ==========================================
# КОМАНДА START
# ==========================================

@bot.message_handler(commands=["start"])
def start(message):
    user_id = message.from_user.id
    username = message.from_user.username or f"id{user_id}"
    first_name = message.from_user.first_name or "Друг"

    args = message.text.split(maxsplit=1)

    # АНОНИМНЫЕ СООБЩЕНИЯ
    if len(args) > 1 and args[1].startswith("anon_"):
        anon_id = args[1][5:]

        target = db("SELECT user_id FROM users WHERE anon_id = ?",
                    (anon_id,), fetch="one")

        if not target:
            return bot.reply_to(message, "❌ Ссылка не найдена.")

        if target[0] == user_id:
            return bot.reply_to(message, "Нельзя отправить сообщение самому себе.")

        db("INSERT OR REPLACE INTO anon_sessions (sender_id, target_id) VALUES (?, ?)",
           (user_id, target[0]))

        return bot.reply_to(message, "🕵️ Напиши анонимное сообщение. Для отмены /cancel")

    referrer_id = None
    if len(args) > 1 and args[1].isdigit():
        referrer_id = int(args[1])
    if referrer_id == user_id:
        referrer_id = None

    user = get_user(user_id)

    if user is None:
        anon_id = generate_anon_id()

        quests = [
            "Пригласи 1 друга",
            "Напиши 5 сообщений",
            "Получи бонус",
            "Крути рулетку"
        ]
        quest = random.choice(quests)

        sub_status = is_subscribed(user_id)
        subscribed = 1 if sub_status is True else 0

        db("""
            INSERT INTO users
            (user_id, referrer_id, username, subscribed,
             balance, anon_id, daily_quest)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (user_id, referrer_id, username, subscribed, 0, anon_id, quest))

        if referrer_id and subscribed:
            reward = get_setting_int("ref_reward", 10)
            db("UPDATE users SET balance = balance + ? WHERE user_id = ?",
               (reward, referrer_id))

        try:
            bot.send_message(ADMIN_ID, f"🆕 Новый пользователь: @{username} ({user_id})")
        except Exception:
            pass
    else:
        db("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        update_subscription(user_id)

    user = get_user(user_id)

    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    buttons = [
        "👤 Профиль", "🏆 Топ",
        "🎁 Бонус", "🎲 Рулетка",
        "🔥 Конкурсы", "🤝 Партнеры",
        "💸 Вывести", "🤖 Стиль",
        "❓ Помощь", "✅ Проверить подписку"
    ]
    for i in range(0, len(buttons), 2):
        markup.add(types.KeyboardButton(buttons[i]),
                   types.KeyboardButton(buttons[i + 1]))

    refs_row = db("""
        SELECT COUNT(*) FROM users
        WHERE referrer_id = ? AND subscribed = 1
    """, (user_id,), fetch="one")
    refs = refs_row[0] if refs_row else 0

    rank = get_rank(refs)
    anon_link = f"{BOT_LINK}?start=anon_{user[9]}"

    welcome = (
        f"👋 **Привет, {first_name}!**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👑 Звание: {rank}\n"
        f"💰 Баланс: {user[3]} баллов\n"
        f"⭐ Репутация: {user[4]}\n"
        f"👥 Рефералов: {refs}\n"
        f"📜 Квест: {user[11]}\n\n"
        f"🔗 Реферальная ссылка:\n"
        f"`{BOT_LINK}?start={user_id}`\n\n"
        f"🕵️ Анонимная ссылка:\n"
        f"`{anon_link}`"
    )

    bot.reply_to(message, welcome, parse_mode="Markdown", reply_markup=markup)


# ==========================================
# КОМАНДЫ
# ==========================================

@bot.message_handler(commands=["menu"])
def menu(message):
    start(message)


def _reply_sub_status(message, result):
    if result == "updated":
        bot.reply_to(message, "✅ Подписка подтверждена!")
    elif result == "already":
        bot.reply_to(message, "✅ Подписка уже подтверждена.")
    elif result == "not_subbed":
        bot.reply_to(message, "❌ Сначала подпишись на канал.")
    elif result == "error":
        bot.reply_to(message, "⚠️ Не удалось проверить подписку. Попробуй позже.")
    else:
        bot.reply_to(message, "Нажми /start")


@bot.message_handler(commands=["check"])
def check(message):
    _reply_sub_status(message, update_subscription(message.from_user.id))


@bot.message_handler(commands=["cancel"])
def cancel(message):
    db("DELETE FROM anon_sessions WHERE sender_id = ?", (message.from_user.id,))
    bot.reply_to(message, "Отправка анонимного сообщения отменена.")


# ==========================================
# КНОПКИ
# ==========================================

@bot.message_handler(func=lambda m: m.text in [
    "👤 Профиль", "🏆 Топ", "🎁 Бонус", "🎲 Рулетка",
    "🔥 Конкурсы", "🤝 Партнеры", "💸 Вывести",
    "🤖 Стиль", "❓ Помощь", "✅ Проверить подписку"
])
def buttons(message):
    uid = message.from_user.id
    user = get_user(uid)
    if not user:
        return bot.reply_to(message, "Нажми /start")

    text = message.text

    if text == "👤 Профиль":
        row = db("""
            SELECT COUNT(*) FROM users
            WHERE referrer_id = ? AND subscribed = 1
        """, (uid,), fetch="one")
        refs = row[0] if row else 0
        bot.reply_to(
            message,
            f"👤 Профиль\n"
            f"💰 Баланс: {user[3]}\n"
            f"⭐ Репутация: {user[4]}\n"
            f"👥 Рефералов: {refs}"
        )

    elif text == "🏆 Топ":
        rows = db("""
            SELECT u.username, COUNT(r.user_id)
            FROM users u
            JOIN users r ON r.referrer_id = u.user_id
            WHERE r.subscribed = 1
            GROUP BY u.user_id
            ORDER BY COUNT(r.user_id) DESC
            LIMIT 10
        """, fetch="all")

        if not rows:
            return bot.reply_to(message, "Пока пусто.")

        result = "🏆 ТОП-10\n\n"
        for i, row in enumerate(rows, 1):
            result += f"{i}. @{row[0]} — {row[1]}\n"
        bot.reply_to(message, result)

    elif text == "🎁 Бонус":
        now = datetime.now()
        threshold = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")

        changed = db_rowcount("""
            UPDATE users SET balance = balance + 5, last_bonus = ?
            WHERE user_id = ?
              AND (last_bonus IS NULL OR last_bonus < ?)
        """, (now.strftime("%Y-%m-%d %H:%M:%S"), uid, threshold))

        if changed == 0:
            return bot.reply_to(message, "❌ Бонус уже получен!")
        bot.reply_to(message, "🎁 Ты получил +5 баллов!")

    elif text == "🎲 Рулетка":
        now = datetime.now()
        threshold = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        win = random.randint(1, 50)

        changed = db_rowcount("""
            UPDATE users
            SET balance = balance + ?, last_roulette = ?
            WHERE user_id = ?
              AND (last_roulette IS NULL OR last_roulette < ?)
        """, (win, now.strftime("%Y-%m-%d %H:%M:%S"), uid, threshold))

        if changed == 0:
            return bot.reply_to(message, "❌ Рулетка доступна раз в день!")
        bot.reply_to(message, f"🎲 Ты выиграл {win} баллов!")

    elif text == "🔥 Конкурсы":
        rows = db("""
            SELECT title, prize, end_date
            FROM contests
            WHERE end_date >= ?
        """, (datetime.now().strftime("%Y-%m-%d"),), fetch="all")

        if not rows:
            return bot.reply_to(message, "Сейчас конкурсов нет.")

        result = "🔥 КОНКУРСЫ\n\n"
        for title, prize, date in rows:
            result += f"🏆 {title}\n🎁 {prize}\n📅 {date}\n\n"
        bot.reply_to(message, result)

    elif text == "🤝 Партнеры":
        rows = db("SELECT title, link FROM partners", fetch="all")
        if not rows:
            return bot.reply_to(message, "Партнеров пока нет.")

        result = "🤝 ПАРТНЕРЫ\n\n"
        for title, link in rows:
            result += f"• [{title}]({link})\n"
        bot.reply_to(message, result, parse_mode="Markdown",
                     disable_web_page_preview=True)

    elif text == "💸 Вывести":
        minimum = get_setting_int("min_withdraw", 50)

        if user[3] < minimum:
            return bot.reply_to(message, f"❌ Минимум для вывода: {minimum} баллов.")
        if user[7]:
            return bot.reply_to(message, "⏳ Заявка уже ожидает рассмотрения.")

        db("UPDATE users SET withdraw_requested = balance WHERE user_id = ?", (uid,))

        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{uid}"),
            types.InlineKeyboardButton("❌ Отклонить", callback_data=f"decline_{uid}")
        )

        try:
            bot.send_message(
                ADMIN_ID,
                f"💸 Заявка от @{user[0]}\nСумма: {user[3]} баллов",
                reply_markup=markup
            )
        except Exception as error:
            print("Ошибка отправки заявки админу:", error)
            db("UPDATE users SET withdraw_requested = 0 WHERE user_id = ?", (uid,))
            return bot.reply_to(message, "⚠️ Не удалось отправить заявку. Попробуй позже.")

        bot.reply_to(message, "✅ Заявка отправлена!")

    elif text == "🤖 Стиль":
        markup = types.InlineKeyboardMarkup(row_width=2)
        for mode, title in [
            ("обычный", "😊 Обычный"),
            ("смешной", "😂 Смешной"),
            ("грубый", "😡 Грубый"),
            ("мемный", "🤪 Мемный")
        ]:
            markup.add(types.InlineKeyboardButton(title, callback_data=f"mode_{mode}"))
        bot.reply_to(message, "Выбери стиль общения:", reply_markup=markup)

    elif text == "❓ Помощь":
        bot.reply_to(
            message,
            "📖 Как приглашать друзей:\n"
            "1. Скопируй реферальную ссылку.\n"
            "2. Отправь другу.\n"
            "3. Друг подписывается.\n"
            "4. Ты получаешь баллы!"
        )

    elif text == "✅ Проверить подписку":
        _reply_sub_status(message, update_subscription(uid))


# ==========================================
# АНОНИМНЫЕ И ЛИЧНЫЕ СООБЩЕНИЯ
# ==========================================

@bot.message_handler(
    func=lambda m: m.chat.type == "private"
    and bool(m.text)
    and not m.text.startswith("/")
)
def private_message(message):
    uid = message.from_user.id

    session = db("SELECT target_id FROM anon_sessions WHERE sender_id = ?",
                 (uid,), fetch="one")

    if session:
        target_id = session[0]
        text = message.text

        try:
            bot.send_message(target_id, f"🕵️ Анонимное сообщение:\n\n{text}")
        except Exception:
            db("DELETE FROM anon_sessions WHERE sender_id = ?", (uid,))
            return bot.reply_to(message, "❌ Не удалось доставить сообщение.")

        db("""
            INSERT INTO anon_messages (to_user_id, from_user_id, message, timestamp)
            VALUES (?, ?, ?, ?)
        """, (target_id, uid, text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))

        db("DELETE FROM anon_sessions WHERE sender_id = ?", (uid,))
        return bot.reply_to(message, "✅ Анонимное сообщение отправлено!")

    user = get_user(uid)
    if not user:
        return bot.reply_to(message, "Нажми /start")
    if user[8]:
        return bot.reply_to(message, "⛔ Ты заблокирован.")
    if check_bad_words(message.text):
        return bot.reply_to(message, "⚠️ Пожалуйста, без мата.")

    text = message.text.lower()
    for key, replies in CHAT_BASE.items():
        if key in text:
            return bot.reply_to(message, random.choice(replies))

    modes = {
        "обычный": "Извини, я не понял. Напиши /menu.",
        "смешной": "Ха-ха! 😂 Я не понял. Жми /menu.",
        "грубый": "Чего? Напиши /menu.",
        "мемный": "Чё, братан? Жми /menu 🚀"
    }
    bot.reply_to(message, modes.get(user[10], modes["обычный"]))


# ==========================================
# ГРУППОВОЙ ЧАТ И МОДЕРАЦИЯ
# ==========================================

@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"])
def group_message(message):
    text = message.text or message.caption or ""
    if not text:
        return

    if check_bad_words(text):
        try:
            bot.delete_message(message.chat.id, message.message_id)
            bot.reply_to(message, "⚠️ Мат запрещен!")
        except Exception:
            pass
        return

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    db("""
        INSERT INTO message_log (user_id, chat_id, message_id, text, timestamp)
        VALUES (?, ?, ?, ?, ?)
    """, (message.from_user.id, message.chat.id, message.message_id, text, now_str))

    # Чистим логи старше суток
    old = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    db("DELETE FROM message_log WHERE timestamp < ?", (old,))

    if is_spamming(message.from_user.id, message.chat.id):
        try:
            bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass


# ==========================================
# INLINE-КНОПКИ
# ==========================================

@bot.callback_query_handler(func=lambda c: c.data.startswith("mode_"))
def change_mode(call):
    mode = call.data[5:]
    if mode not in ["обычный", "смешной", "грубый", "мемный"]:
        return bot.answer_callback_query(call.id, "Неизвестный стиль")

    db("UPDATE users SET ai_mode = ? WHERE user_id = ?", (mode, call.from_user.id))
    bot.answer_callback_query(call.id, f"Стиль изменён: {mode}")


@bot.callback_query_handler(
    func=lambda c: c.data.startswith(("approve_", "decline_"))
)
def withdrawal(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)

    try:
        action, raw_id = call.data.split("_", 1)
        target_id = int(raw_id)
    except ValueError:
        return bot.answer_callback_query(call.id, "Некорректная команда")

    row = db("""
        SELECT balance, withdraw_requested
        FROM users WHERE user_id = ?
    """, (target_id,), fetch="one")

    if not row or not row[1]:
        return bot.answer_callback_query(call.id, "Заявка уже обработана.")

    balance, requested = row

    if action == "approve":
        amount = min(balance, requested)

        with db_lock:
            cursor.execute("""
                UPDATE users
                SET balance = balance - ?, withdraw_requested = 0
                WHERE user_id = ? AND withdraw_requested > 0
            """, (amount, target_id))
            conn.commit()
            ok = cursor.rowcount > 0

        if not ok:
            return bot.answer_callback_query(call.id, "Заявка уже обработана.")

        answer = f"Одобрено: {amount} баллов"
        try:
            bot.send_message(target_id, f"✅ Вывод одобрен. Списано {amount} баллов.")
        except Exception:
            pass
    else:
        db("UPDATE users SET withdraw_requested = 0 WHERE user_id = ?", (target_id,))
        answer = "Заявка отклонена. Баллы сохранены."
        try:
            bot.send_message(target_id, "❌ Заявка отклонена. Баллы сохранены.")
        except Exception:
            pass

    bot.answer_callback_query(call.id, answer, show_alert=True)


# ==========================================
# АДМИН-ПАНЕЛЬ
# ==========================================

@bot.message_handler(commands=["admin"])
def admin_panel(message):
    if message.from_user.id != ADMIN_ID:
        return

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("📊 Статистика", callback_data="admin_stats"))
    markup.add(types.InlineKeyboardButton("💎 Накрутка", callback_data="admin_cheat"))

    bot.reply_to(message, "👑 Админ-панель", reply_markup=markup)


@bot.callback_query_handler(func=lambda c: c.data.startswith("admin_"))
def admin_actions(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, "Нет доступа")

    if call.data == "admin_stats":
        users = db("SELECT COUNT(*) FROM users", fetch="one")[0]
        subscribed = db("SELECT COUNT(*) FROM users WHERE subscribed = 1", fetch="one")[0]
        bot.answer_callback_query(
            call.id,
            f"👥 Пользователей: {users}\n✅ Подписаны: {subscribed}",
            show_alert=True
        )

    elif call.data == "admin_cheat":
        markup = types.InlineKeyboardMarkup()
        for amount in [100, 500, 1000]:
            markup.add(types.InlineKeyboardButton(
                f"+{amount}",
                callback_data=f"cheat_{ADMIN_ID}_{amount}"
            ))
        bot.edit_message_text(
            "💎 Выбери количество баллов:",
            call.message.chat.id,
            call.message.message_id,
            reply_markup=markup
        )


@bot.callback_query_handler(func=lambda c: c.data.startswith("cheat_"))
def cheat(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, "Нет доступа")

    try:
        _, uid, amount = call.data.split("_")
        uid = int(uid)
        amount = int(amount)
        if amount not in [100, 500, 1000]:
            raise ValueError()
    except ValueError:
        return bot.answer_callback_query(call.id, "Некорректная команда")

    db("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, uid))
    bot.answer_callback_query(call.id, f"✅ Начислено {amount} баллов")


# ==========================================
# ЗАПУСК
# ==========================================

def main():
    port = int(os.environ.get("PORT", "10000"))

    web_thread = threading.Thread(
        target=run_web, daemon=True, name="flask-server"
    )
    web_thread.start()
    print(f"Flask запущен на порту {port}")

    if not CHANNEL_ID:
        print("⚠️ CHANNEL_ID не задан — проверка подписки отключена.")

    try:
        bot.remove_webhook()
        print("Вебхук снят.")
    except Exception as e:
        print("Не удалось снять вебхук:", e)

    try:
        print("Telegram-бот запускается...")
        bot.infinity_polling(
            timeout=20,
            long_polling_timeout=20,
            skip_pending=True,
            allowed_updates=["message", "callback_query"]
        )
    except Exception as error:
        print("Ошибка запуска бота:", error)
        if "409" in str(error) or "Conflict" in str(error):
            print("ОШИБКА 409: другой экземпляр бота использует этот токен.")
        raise


if __name__ == "__main__":
    main()
