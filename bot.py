import os
import sqlite3
from datetime import datetime, timedelta
from dotenv import load_dotenv
import telebot
from telebot import types
import random
import string
import time
import threading
from flask import Flask

# --- НАСТРОЙКИ ---
load_dotenv()
TOKEN = os.getenv('BOT_TOKEN')
BOT_LINK = os.getenv('BOT_LINK')
CHANNEL_ID = os.getenv('CHANNEL_ID')  # например: @имя_канала или -100...
REWARD_REFERRAL = 10
ADMIN_ID = int(os.getenv('ADMIN_ID', '0'))

if not TOKEN:
    raise RuntimeError('Не задан BOT_TOKEN в переменных окружения Render')
if not BOT_LINK:
    # Ссылка на бота нужна для реферальных ссылок; укажи её в Render Environment.
    raise RuntimeError('Не задан BOT_LINK в переменных окружения Render')
if ADMIN_ID <= 0:
    raise RuntimeError('Не задан корректный ADMIN_ID в переменных окружения Render')

# Однопоточная обработка обновлений упрощает безопасную работу с SQLite.
bot = telebot.TeleBot(TOKEN, threaded=False)

# --- ВЕБ-СЕРВЕР ДЛЯ RENDER ---
app = Flask(__name__)
@app.route('/')
def home(): return "Bot is alive!"
def run_web():
    port = int(os.environ.get('PORT', 10000))
    app.run(host='0.0.0.0', port=port, use_reloader=False)


# --- БАЗА ДАННЫХ ---
conn = sqlite3.connect(os.getenv('DATABASE_PATH', 'referrals.db'), check_same_thread=False)
conn.execute('PRAGMA journal_mode=WAL')
conn.execute('PRAGMA busy_timeout=5000')
cursor = conn.cursor()

cursor.execute('''CREATE TABLE IF NOT EXISTS users 
                  (user_id INTEGER PRIMARY KEY, referrer_id INTEGER, username TEXT,
                   subscribed INTEGER DEFAULT 0, balance INTEGER DEFAULT 0,
                   reputation INTEGER DEFAULT 0, last_bonus TEXT, last_roulette TEXT,
                   withdraw_requested INTEGER DEFAULT 0, is_banned INTEGER DEFAULT 0,
                   anon_id TEXT, ai_mode TEXT DEFAULT 'обычный', daily_quest TEXT)''')

cursor.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS contests (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, prize TEXT, end_date TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS partners (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, link TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS anon_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, to_user_id INTEGER, from_user_id INTEGER, message TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS message_log (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, chat_id INTEGER, message_id INTEGER, text TEXT, timestamp TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS anon_sessions (sender_id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL)''')

def init_setting(key, default_value):
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, default_value))
    conn.commit()

init_setting("ref_reward", "10")
init_setting("min_withdraw", "50")
init_setting("spam_limit", "5")
init_setting("spam_time", "10")
conn.commit()

def get_setting(key):
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    res = cursor.fetchone()
    return res[0] if res else None

def set_setting(key, value):
    cursor.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
    conn.commit()

def get_user_info(user_id):
    cursor.execute("SELECT username, referrer_id, subscribed, balance, reputation, last_bonus, last_roulette, withdraw_requested, is_banned, anon_id, ai_mode, daily_quest FROM users WHERE user_id = ?", (user_id,))
    return cursor.fetchone()

def is_subscribed(user_id):
    if not CHANNEL_ID:
        return True  # если канал не задан, проверка подписки отключена
    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status in ['member', 'administrator', 'creator']
    except Exception as exc:
        print(f'Не удалось проверить подписку: {exc}')
        return False

def animate_typing(chat_id, duration=0.5):
    bot.send_chat_action(chat_id, 'typing')
    time.sleep(duration)

def get_rank(ref_count):
    if ref_count >= 100: return "👑 Легенда"
    if ref_count >= 50: return "🥇 Профи"
    if ref_count >= 20: return "🥈 Мастер"
    if ref_count >= 10: return "🥉 Опытный"
    if ref_count >= 5: return "🌟 Активист"
    return "🌱 Новичок"

def generate_anon_id():
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=8))

# --- БАЗА СЛОВ ДЛЯ ОБЩЕНИЯ ---
CHAT_BASE = {
    "привет": ["Привет! 👋", "Здравствуй!", "Хай! Как дела?", "Приветствую! 🙌"],
    "как дела": ["Отлично! А у тебя?", "Всё супер! 🚀", "Пучком! 😎", "Нормально, работаю."],
    "что ты умеешь": ["Могу многое! Напиши /menu и посмотри.", "Я умею считать рефералов, выдавать баллы и общаться!", "Всё, что нужно для работы бота. Жми /menu."],
    "спасибо": ["Пожалуйста! 😊", "Обращайся!", "Всегда рад помочь!", "Не за что!"],
    "пока": ["До встречи! 👋", "Пока!", "Удачи!", "Буду скучать!"],
    "ты кто": ["Я бот-помощник этого канала. 🤖", "Я твой цифровой друг!", "Бот, который любит баллы."],
    "рефералы": ["Твоих рефералов можно посмотреть в /menu -> Профиль.", "Приглашай друзей и получай баллы!"],
    "баллы": ["Баллы можно получить за рефералов, рулетку и бонусы.", "Твой баланс в /menu -> Профиль."]
}

# --- МОДЕРАЦИЯ (МАТ) ---
BAD_WORDS = ["хуй", "пизда", "бля", "ебал", "сука", "долбоеб", "мудак", "залупа", "гандон", "шлюха"]

def check_bad_words(text):
    text_lower = (text or '').lower()
    for word in BAD_WORDS:
        if word in text_lower:
            return True
    return False

# --- АНТИСПАМ ---
def is_spamming(user_id):
    limit = int(get_setting("spam_limit"))
    time_limit = int(get_setting("spam_time"))
    now = datetime.now()
    time_ago = (now - timedelta(seconds=time_limit)).strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute("SELECT COUNT(*) FROM message_log WHERE user_id = ? AND timestamp > ?", (user_id, time_ago))
    count = cursor.fetchone()[0]
    return count >= limit

# --- /start ---
@bot.message_handler(commands=['start'])
def start(message):
    user_id = message.from_user.id
    username = message.from_user.username or f"id{user_id}"
    first_name = message.from_user.first_name or "Друг"
    args = message.text.split(maxsplit=1)

    # Анонимная ссылка вида /start anon_xxxxxxxx
    if len(args) > 1 and args[1].startswith('anon_'):
        anon_id = args[1][5:]
        cursor.execute("SELECT user_id FROM users WHERE anon_id = ?", (anon_id,))
        target = cursor.fetchone()
        if not target:
            return bot.reply_to(message, "❌ Такая анонимная ссылка не найдена.")
        if target[0] == user_id:
            return bot.reply_to(message, "Нельзя отправить анонимное сообщение самому себе.")
        cursor.execute("INSERT OR REPLACE INTO anon_sessions (sender_id, target_id) VALUES (?, ?)", (user_id, target[0]))
        conn.commit()
        return bot.reply_to(message, "🕵️ Напиши следующим сообщением свой анонимный вопрос. Для отмены отправь /cancel.")

    referrer_id = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
    if referrer_id == user_id:
        referrer_id = None

    user = get_user_info(user_id)
    if user is None:
        anon_id = generate_anon_id()
        daily_quest = random.choice(["Пригласи 1 друга", "Напиши 5 сообщений", "Получи бонус", "Крути рулетку"])
        cursor.execute("INSERT INTO users (user_id, referrer_id, username, subscribed, balance, anon_id, daily_quest) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (user_id, referrer_id, username, 1 if is_subscribed(user_id) else 0, 0, anon_id, daily_quest))
        conn.commit()
        # Если пользователь уже подписан при первом запуске, сразу начисляем награду пригласившему.
        if referrer_id and is_subscribed(user_id):
            cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (int(get_setting('ref_reward') or REWARD_REFERRAL), referrer_id))
            conn.commit()
        try:
            bot.send_message(ADMIN_ID, f"🆕 Новый пользователь: @{username} ({user_id})")
        except Exception:
            pass
        user = get_user_info(user_id)
    else:
        # Обновляем username и засчитываем подписку/реферала только один раз.
        cursor.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        conn.commit()
        update_subscription(user_id)
        user = get_user_info(user_id)

    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(types.KeyboardButton("👤 Профиль"), types.KeyboardButton("🏆 Топ"))
    markup.add(types.KeyboardButton("🎁 Бонус"), types.KeyboardButton("🎲 Рулетка"))
    markup.add(types.KeyboardButton("🔥 Конкурсы"), types.KeyboardButton("🤝 Партнеры"))
    markup.add(types.KeyboardButton("💸 Вывести"), types.KeyboardButton("🤖 Стиль"))
    markup.add(types.KeyboardButton("❓ Помощь"), types.KeyboardButton("✅ Проверить подписку"))

    cursor.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ? AND subscribed = 1", (user_id,))
    my_refs = cursor.fetchone()[0]
    rank = get_rank(my_refs)
    anon_link = f"{BOT_LINK}?start=anon_{user[9]}"
    welcome_text = (
        f"👋 **Привет, {first_name}!**\n━━━━━━━━━━━━━━━━━━\n"
        f"👑 **Звание:** {rank}\n💰 **Баланс:** {user[3]} баллов\n"
        f"⭐ **Репутация:** {user[4]}\n👥 **Рефералов:** {my_refs}\n"
        f"📜 **Квест на день:** {user[11]}\n"
        f"🔗 **Реф. ссылка:**\n`{BOT_LINK}?start={user_id}`\n"
        f"🕵️ **Ссылка для вопросов:**\n`{anon_link}`\n━━━━━━━━━━━━━━━━━━\n"
        "👇 Используй кнопки внизу для навигации."
    )
    bot.reply_to(message, welcome_text, parse_mode='Markdown', reply_markup=markup)


def update_subscription(user_id):
    """Подтверждает подписку и начисляет реферальную награду ровно один раз."""
    cursor.execute("SELECT subscribed, referrer_id FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    if not row or row[0] == 1 or not is_subscribed(user_id):
        return False
    cursor.execute("UPDATE users SET subscribed = 1 WHERE user_id = ?", (user_id,))
    referrer_id = row[1]
    if referrer_id:
        cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (int(get_setting('ref_reward') or REWARD_REFERRAL), referrer_id))
    conn.commit()
    return True


@bot.message_handler(commands=['check'])
def check_subscription(message):
    if update_subscription(message.from_user.id):
        bot.reply_to(message, f"✅ Подписка подтверждена! Реферальная награда начислена, если ты пришёл по ссылке.")
    elif is_subscribed(message.from_user.id):
        bot.reply_to(message, "✅ Подписка уже подтверждена.")
    else:
        bot.reply_to(message, "❌ Не вижу подписки. Подпишись на канал и отправь /check ещё раз.")


@bot.message_handler(commands=['cancel'])
def cancel_anon(message):
    cursor.execute("DELETE FROM anon_sessions WHERE sender_id = ?", (message.from_user.id,))
    conn.commit()
    bot.reply_to(message, "Отправка анонимного сообщения отменена.")

@bot.message_handler(commands=['menu'])
def menu_command(message):
    start(message)

# --- ОБРАБОТКА КНОПОК СНИЗУ ---
@bot.message_handler(func=lambda message: message.text in ["👤 Профиль", "🏆 Топ", "🎁 Бонус", "🎲 Рулетка", "🔥 Конкурсы", "🤝 Партнеры", "💸 Вывести", "🤖 Стиль", "❓ Помощь", "✅ Проверить подписку"])
def handle_keyboard(message):
    user_id = message.from_user.id
    user = get_user_info(user_id)
    if not user: return bot.reply_to(message, "Нажми /start")
    
    if message.text == "✅ Проверить подписку":
        if update_subscription(user_id):
            bot.reply_to(message, "✅ Подписка подтверждена!")
        elif is_subscribed(user_id):
            bot.reply_to(message, "✅ Подписка уже подтверждена.")
        else:
            bot.reply_to(message, "❌ Сначала подпишись на канал, затем нажми эту кнопку.")
    elif message.text == "👤 Профиль":
        cursor.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ? AND subscribed = 1", (user_id,))
        refs = cursor.fetchone()[0]
        anon_link = f"{BOT_LINK}?start=anon_{user[9]}"
        bot.reply_to(message, f"👤 **Профиль**\n💰 Баланс: {user[3]}\n⭐ Репутация: {user[4]}\n👥 Рефералов: {refs}\n🔗 Реф: `{BOT_LINK}?start={user_id}`\n🕵️ Анон: `{anon_link}`", parse_mode='Markdown')
    elif message.text == "🏆 Топ":
        cursor.execute("SELECT u.username, COUNT(r.user_id) AS c FROM users u JOIN users r ON r.referrer_id = u.user_id AND r.subscribed = 1 GROUP BY u.user_id, u.username ORDER BY c DESC LIMIT 10")
        rows = cursor.fetchall()
        text = "🏆 **Топ-10 по рефералам:**\n" + "\n".join([f"{i+1}. @{u} — {c}" for i, (u, c) in enumerate(rows)]) if rows else "Пусто."
        bot.reply_to(message, text, parse_mode='Markdown')
    elif message.text == "🎁 Бонус":
        now = datetime.now()
        if user[5] and (now - datetime.strptime(user[5], '%Y-%m-%d %H:%M:%S')).days < 1: return bot.reply_to(message, "❌ Уже получен!")
        cursor.execute("UPDATE users SET balance = balance + 5, last_bonus = ? WHERE user_id = ?", (now.strftime('%Y-%m-%d %H:%M:%S'), user_id))
        conn.commit()
        bot.reply_to(message, "🎁 +5 баллов!")
    elif message.text == "🎲 Рулетка":
        now = datetime.now()
        if user[6] and (now - datetime.strptime(user[6], '%Y-%m-%d %H:%M:%S')).days < 1: return bot.reply_to(message, "❌ Раз в день!")
        win = random.randint(1, 50)
        cursor.execute("UPDATE users SET balance = balance + ?, last_roulette = ? WHERE user_id = ?", (win, now.strftime('%Y-%m-%d %H:%M:%S'), user_id))
        conn.commit()
        bot.reply_to(message, f"🎲 Выигрыш: {win} баллов!")
    elif message.text == "🔥 Конкурсы":
        cursor.execute("SELECT title, prize, end_date FROM contests WHERE end_date >= ?", (datetime.now().strftime('%Y-%m-%d'),))
        rows = cursor.fetchall()
        text = "🔥 **Конкурсы:**\n" + "\n".join([f"🏆 {t} | {p} | {d}" for t, p, d in rows]) if rows else "Нет конкурсов."
        bot.reply_to(message, text, parse_mode='Markdown')
    elif message.text == "🤝 Партнеры":
        cursor.execute("SELECT title, link FROM partners")
        rows = cursor.fetchall()
        text = "🤝 **Партнеры:**\n" + "\n".join([f"• [{t}]({l})" for t, l in rows]) if rows else "Нет партнеров."
        bot.reply_to(message, text, parse_mode='Markdown', disable_web_page_preview=True)
    elif message.text == "💸 Вывести":
        if user[3] < int(get_setting("min_withdraw")): return bot.reply_to(message, f"❌ Мин. {get_setting('min_withdraw')}!")
        if user[7]:
            return bot.reply_to(message, "⏳ Твоя заявка уже отправлена и ожидает решения администратора.")
        cursor.execute("UPDATE users SET withdraw_requested = balance WHERE user_id = ?", (user_id,))
        conn.commit()
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{user_id}"))
        markup.add(types.InlineKeyboardButton("❌ Отклонить", callback_data=f"decline_{user_id}"))
        bot.send_message(ADMIN_ID, f"💸 Заявка: @{user[0]} на {user[3]}", reply_markup=markup)
        bot.reply_to(message, "✅ Заявка создана!")
    elif message.text == "🤖 Стиль":
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("😊 Обычный", callback_data="mode_обычный"))
        markup.add(types.InlineKeyboardButton("😂 Смешной", callback_data="mode_смешной"))
        markup.add(types.InlineKeyboardButton("😡 Грубый", callback_data="mode_грубый"))
        markup.add(types.InlineKeyboardButton("🤪 Мемный", callback_data="mode_мемный"))
        bot.reply_to(message, "🤖 **Выбери стиль:**", reply_markup=markup, parse_mode='Markdown')
    elif message.text == "❓ Помощь":
        bot.reply_to(message, "📖 **Как приглашать:**\n1. Копируй реф. ссылку.\n2. Кидай другу.\n3. Друг подписывается.\n4. Ты получаешь баллы!")

# --- МОДЕРАЦИЯ ЧАТА И ОБЩЕНИЕ ---
@bot.message_handler(func=lambda message: message.chat.type in ['group', 'supergroup'])
def handle_group(message):
    message_text = message.text or message.caption or ''
    if not message_text:
        return
    if check_bad_words(message_text):
        try: bot.delete_message(message.chat.id, message.message_id)
        except: pass
        bot.reply_to(message, "⚠️ Мат запрещен!")
        return
    if is_spamming(message.from_user.id):
        try: bot.delete_message(message.chat.id, message.message_id)
        except: pass
        return
    cursor.execute("INSERT INTO message_log (user_id, chat_id, message_id, text, timestamp) VALUES (?, ?, ?, ?, ?)",
                   (message.from_user.id, message.chat.id, message.message_id, message_text, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    conn.commit()

# --- ЛИЧНЫЕ СООБЩЕНИЯ (УМНЫЙ ПОМОЩНИК) ---
@bot.message_handler(func=lambda message: message.chat.type == 'private' and bool(message.text) and not message.text.startswith('/'))
def handle_private(message):
    cursor.execute("SELECT target_id FROM anon_sessions WHERE sender_id = ?", (message.from_user.id,))
    anon_session = cursor.fetchone()
    if anon_session:
        target_id = anon_session[0]
        if message.text == "/cancel":
            cursor.execute("DELETE FROM anon_sessions WHERE sender_id = ?", (message.from_user.id,))
            conn.commit()
            return bot.reply_to(message, "Отправка отменена.")
        if not message.text:
            return bot.reply_to(message, "Пока можно отправлять только текстовые анонимные сообщения.")
        cursor.execute("INSERT INTO anon_messages (to_user_id, from_user_id, message) VALUES (?, ?, ?)", (target_id, message.from_user.id, message.text))
        cursor.execute("DELETE FROM anon_sessions WHERE sender_id = ?", (message.from_user.id,))
        conn.commit()
        try:
            bot.send_message(target_id, f"🕵️ Новое анонимное сообщение:\n\n{message.text}")
        except Exception:
            return bot.reply_to(message, "Не удалось доставить сообщение. Возможно, пользователь заблокировал бота.")
        return bot.reply_to(message, "✅ Анонимное сообщение отправлено!")

    user = get_user_info(message.from_user.id)
    if not user: return bot.reply_to(message, "Нажми /start")
    if user[8] == 1: return bot.reply_to(message, "⛔ Вы забанены.")
    
    if check_bad_words(message.text):
        return bot.reply_to(message, "⚠️ Пожалуйста, без мата.")
    
    text = message.text.lower()
    for key in CHAT_BASE:
        if key in text:
            return bot.reply_to(message, random.choice(CHAT_BASE[key]))
    
    mode = user[10]
    replies = {
        "обычный": "Извини, я не понял. Напиши /menu.",
        "смешной": "Ха-ха, смешно! 😂 Но я не понял. Жми /menu.",
        "грубый": "Че? Я не понял. Напиши /menu и не тупи.",
        "мемный": "Чё? Не понял, братан. Жми /menu. 🚀"
    }
    bot.reply_to(message, replies.get(mode, replies["обычный"]))

# --- ОБРАБОТКА INLINE-КНОПОК ---
@bot.callback_query_handler(func=lambda call: call.data.startswith('mode_'))
def change_mode(call):
    user_id = call.from_user.id
    mode = call.data[len('mode_'):]
    if mode not in ('обычный', 'смешной', 'грубый', 'мемный'):
        return bot.answer_callback_query(call.id, 'Неизвестный стиль', show_alert=True)
    cursor.execute('UPDATE users SET ai_mode = ? WHERE user_id = ?', (mode, user_id))
    conn.commit()
    bot.answer_callback_query(call.id, f'Стиль изменён: {mode}')

@bot.callback_query_handler(func=lambda call: call.data.startswith(('approve_', 'decline_')))
def handle_withdrawal(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, 'Нет доступа', show_alert=True)
    action, raw_user_id = call.data.split('_', 1)
    try:
        target_id = int(raw_user_id)
    except ValueError:
        return bot.answer_callback_query(call.id, 'Некорректная заявка', show_alert=True)
    cursor.execute('SELECT balance, withdraw_requested FROM users WHERE user_id = ?', (target_id,))
    row = cursor.fetchone()
    if not row:
        return bot.answer_callback_query(call.id, 'Пользователь не найден', show_alert=True)
    balance, requested = row
    if not requested:
        return bot.answer_callback_query(call.id, 'Заявка уже обработана или отменена', show_alert=True)
    if action == 'approve':
        amount = min(balance, requested)
        cursor.execute('UPDATE users SET balance = balance - ?, withdraw_requested = 0 WHERE user_id = ?', (amount, target_id))
        answer = f'Заявка одобрена: списано {amount} баллов'
        try:
            bot.send_message(target_id, f'✅ Заявка на вывод одобрена. Списано {amount} баллов.')
        except Exception:
            pass
    else:
        cursor.execute('UPDATE users SET withdraw_requested = 0 WHERE user_id = ?', (target_id,))
        answer = 'Заявка отклонена, баллы сохранены'
        try:
            bot.send_message(target_id, '❌ Заявка на вывод отклонена. Баллы сохранены.')
        except Exception:
            pass
    conn.commit()
    bot.answer_callback_query(call.id, answer, show_alert=True)
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    except Exception:
        pass

# --- АДМИНКА ---
@bot.message_handler(commands=['admin'])
def admin_panel(message):
    if message.from_user.id != ADMIN_ID: return
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("📊 Статистика", callback_data="admin_stats"))
    markup.add(types.InlineKeyboardButton("💎 Накрутка", callback_data="admin_cheat"))
    bot.reply_to(message, "👑 **Админ-панель**", reply_markup=markup, parse_mode='Markdown')

# --- ОЧИСТКА ТГК ---
@bot.callback_query_handler(func=lambda call: call.data == "admin_clean_channel")
def clean_channel(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)
    bot.answer_callback_query(
        call.id,
        "Telegram Bot API не позволяет боту просматривать историю канала. Очистка отключена.",
        show_alert=True
    )

# --- ОСТАЛЬНЫЕ КНОПКИ АДМИНКИ ---
@bot.callback_query_handler(func=lambda call: call.data.startswith('admin_'))
def admin_actions(call):
    if call.from_user.id != ADMIN_ID: return
    if call.data == "admin_stats":
        cursor.execute("SELECT COUNT(*) FROM users"); u = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM users WHERE subscribed = 1"); s = cursor.fetchone()[0]
        bot.answer_callback_query(call.id, f"👥 {u}\n✅ {s}", show_alert=True)
    elif call.data == "admin_cheat":
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("+100", callback_data=f"cheat_{ADMIN_ID}_100"))
        markup.add(types.InlineKeyboardButton("+500", callback_data=f"cheat_{ADMIN_ID}_500"))
        markup.add(types.InlineKeyboardButton("+1000", callback_data=f"cheat_{ADMIN_ID}_1000"))
        bot.edit_message_text("💎 Накрутка:", chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data.startswith('cheat_'))
def cheat(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, 'Нет доступа', show_alert=True)
    _, uid, amount = call.data.split('_')
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (int(amount), int(uid)))
    conn.commit()
    bot.answer_callback_query(call.id, f"✅ +{amount}")

def main():
    # Render должен запускать только один экземпляр этого сервиса.
    # Удаляем webhook перед polling, иначе Telegram не даст получать getUpdates.
    threading.Thread(target=run_web, daemon=True, name='flask-health-server').start()

    try:
        bot.remove_webhook()
        print(f"Веб-сервер запущен на порту {port}")
        print("Telegram-бот запускается...")
        bot.infinity_polling(
            timeout=20,
            long_polling_timeout=20,
            skip_pending=True,
            allowed_updates=["message", "callback_query"]
        )
    except Exception as exc:
        error_text = str(exc)
        if '409' in error_text or 'Conflict' in error_text or 'getUpdates' in error_text:
            print("ОШИБКА 409: этот BOT_TOKEN уже используется другим запущенным экземпляром бота.")
            print("Остановите второй экземпляр и оставьте на Render только 1 Instance.")
        raise


if __name__ == '__main__':
    main()
