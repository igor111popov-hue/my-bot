import os
import sqlite3
from datetime import datetime
from dotenv import load_dotenv
import telebot
from telebot import types
import random
import string
import time
import threading
from flask import Flask

# --- ЗАГРУЗКА НАСТРОЕК ---
load_dotenv()
TOKEN = os.getenv('BOT_TOKEN')
BOT_LINK = os.getenv('BOT_LINK')
CHANNEL_ID = os.getenv('CHANNEL_ID')
ADMIN_ID = int(os.getenv('ADMIN_ID'))

bot = telebot.TeleBot(TOKEN)

# --- ВЕБ-СЕРВЕР ДЛЯ RENDER (чтобы не выключался) ---
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is alive!"

def run_web():
    port = int(os.environ.get('PORT', 10000))
    app.run(host='0.0.0.0', port=port)

threading.Thread(target=run_web).start()

# --- БАЗА ДАННЫХ ---
conn = sqlite3.connect('referrals.db', check_same_thread=False)
cursor = conn.cursor()

cursor.execute('''CREATE TABLE IF NOT EXISTS users 
                  (user_id INTEGER PRIMARY KEY, referrer_id INTEGER, username TEXT,
                   subscribed INTEGER DEFAULT 0, balance INTEGER DEFAULT 0,
                   last_bonus TEXT, last_roulette TEXT, withdraw_requested INTEGER DEFAULT 0,
                   is_banned INTEGER DEFAULT 0, anon_id TEXT, ai_mode TEXT DEFAULT 'обычный')''')

cursor.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS contests (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, prize TEXT, end_date TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS partners (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, link TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS anon_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, to_user_id INTEGER, from_user_id INTEGER, message TEXT)''')

def init_setting(key, default_value):
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, default_value))
    conn.commit()

init_setting("ref_reward", "10")
init_setting("min_withdraw", "50")
conn.commit()

def get_setting(key):
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    res = cursor.fetchone()
    return res[0] if res else None

def set_setting(key, value):
    cursor.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
    conn.commit()

def is_subscribed(user_id):
    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status in ['member', 'administrator', 'creator']
    except: return False

def get_user_info(user_id):
    cursor.execute("SELECT username, referrer_id, subscribed, balance, last_bonus, last_roulette, withdraw_requested, is_banned, anon_id, ai_mode FROM users WHERE user_id = ?", (user_id,))
    return cursor.fetchone()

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

# --- УМНЫЙ ПОМОЩНИК ---
def get_smart_reply(text, mode):
    text = text.lower()
    replies = {
        "обычный": {"привет": "Здравствуйте! Чем я могу вам помочь?", "как дела": "У меня всё отлично, спасибо!", "что ты умеешь": "Я могу показать статистику, конкурсы и многое другое. Нажмите /menu.", "спасибо": "Всегда пожалуйста!"},
        "смешной": {"привет": "Привет-привет! 😂 Готов шутить!", "как дела": "Дела супер! 😜", "что ты умеешь": "Всё, кроме борща! Жми /menu. 🍲", "спасибо": "Обращайся! 😉"},
        "грубый": {"привет": "Ну здарова. Чего надо?", "как дела": "Нормально. Тебе какая разница?", "что ты умеешь": "Много чего. Напиши /menu и не тупи.", "спасибо": "Да не за что. Вали."},
        "мемный": {"привет": "Йоу! 🕶️ Чё как?", "как дела": "Огонь 🔥, как в мемах.", "что ты умеешь": "Я как швейцарский нож. Жми /menu. 🚀", "спасибо": "Не за что, братан. ✌️"}
    }
    default_reply = "Извини, я не понял. Напиши /menu."
    mode_replies = replies.get(mode, replies["обычный"])
    for key in mode_replies:
        if key in text: return mode_replies[key]
    return default_reply

# --- КОМАНДА /start ---
@bot.message_handler(commands=['start'])
def start(message):
    user_id = message.from_user.id
    username = message.from_user.username or f"id{user_id}"
    first_name = message.from_user.first_name or "Друг"
    
    args = message.text.split()
    referrer_id = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
    if referrer_id == user_id: referrer_id = None

    user = get_user_info(user_id)

    if user is None:
        anon_id = generate_anon_id()
        cursor.execute("INSERT INTO users (user_id, referrer_id, username, subscribed, balance, anon_id) VALUES (?, ?, ?, ?, ?, ?)",
                       (user_id, referrer_id, username, 1 if is_subscribed(user_id) else 0, 0, anon_id))
        conn.commit()
        try: bot.send_message(ADMIN_ID, f"🆕 Новый пользователь: @{username} ({user_id})")
        except: pass
        user = get_user_info(user_id)

    animate_typing(message.chat.id, 1)
    cursor.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ? AND subscribed = 1", (user_id,))
    my_refs = cursor.fetchone()[0]
    rank = get_rank(my_refs)
    anon_link = f"{BOT_LINK}?start=anon_{user[8]}"
    
    markup = types.InlineKeyboardMarkup(row_width=1)
    channel_url = f"https://t.me/{CHANNEL_ID.lstrip('@')}"
    markup.add(types.InlineKeyboardButton("📢 Подписаться на канал", url=channel_url))
    markup.add(types.InlineKeyboardButton("✅ Проверить подписку", callback_data="check_sub"))
    markup.add(types.InlineKeyboardButton("📱 Открыть меню", callback_data="open_menu"))
    
    welcome_text = (
        f"👋 **Привет, {first_name}!**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👑 **Звание:** {rank}\n"
        f"💰 **Баланс:** {user[3]} баллов\n"
        f"👥 **Рефералов:** {my_refs}\n"
        f"🔗 **Реф. ссылка:**\n`{BOT_LINK}?start={user_id}`\n"
        f"🕵️ **Ссылка для вопросов:**\n`{anon_link}`\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🤖 Напиши вопрос (режим: {user[9]})"
    )
    bot.reply_to(message, welcome_text, parse_mode='Markdown', reply_markup=markup)

# --- ОБРАБОТКА ТЕКСТА ---
@bot.message_handler(func=lambda message: not message.text.startswith('/') and message.content_type == 'text')
def handle_text(message):
    user = get_user_info(message.from_user.id)
    if not user: return
    if user[7] == 1: return bot.reply_to(message, "⛔ Вы забанены.")
    bot.send_chat_action(message.chat.id, 'typing')
    time.sleep(0.5)
    reply = get_smart_reply(message.text, user[9])
    bot.reply_to(message, reply)

# --- МЕНЮ ---
@bot.callback_query_handler(func=lambda call: call.data == "open_menu")
@bot.message_handler(commands=['menu'])
def user_menu(message_or_call):
    chat_id = message_or_call.chat.id if hasattr(message_or_call, 'chat') else message_or_call.message.chat.id
    if isinstance(message_or_call, types.CallbackQuery): bot.answer_callback_query(message_or_call.id)
    
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("👤 Профиль", callback_data="my_profile"))
    markup.add(types.InlineKeyboardButton("🏆 Топ", callback_data="top_10"))
    markup.add(types.InlineKeyboardButton("🎁 Бонус", callback_data="daily_bonus"))
    markup.add(types.InlineKeyboardButton("🎲 Рулетка", callback_data="roulette"))
    markup.add(types.InlineKeyboardButton("🔥 Конкурсы", callback_data="contests_list"))
    markup.add(types.InlineKeyboardButton("🤝 Партнеры", callback_data="partners_list"))
    markup.add(types.InlineKeyboardButton("💸 Вывести", callback_data="withdraw"))
    markup.add(types.InlineKeyboardButton("🤖 Стиль", callback_data="ai_mode_menu"))
    markup.add(types.InlineKeyboardButton("❓ Помощь", callback_data="how_invite"))
    bot.send_message(chat_id, "📱 **Главное меню**", parse_mode='Markdown', reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data == "ai_mode_menu")
def ai_mode_menu(call):
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("😊 Обычный", callback_data="mode_обычный"))
    markup.add(types.InlineKeyboardButton("😂 Смешной", callback_data="mode_смешной"))
    markup.add(types.InlineKeyboardButton("😡 Грубый", callback_data="mode_грубый"))
    markup.add(types.InlineKeyboardButton("🤪 Мемный", callback_data="mode_мемный"))
    bot.edit_message_text("🤖 **Выбери стиль:**", chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup, parse_mode='Markdown')

@bot.callback_query_handler(func=lambda call: call.data.startswith('mode_'))
def set_mode(call):
    new_mode = call.data.replace('mode_', '')
    cursor.execute("UPDATE users SET ai_mode = ? WHERE user_id = ?", (new_mode, call.from_user.id))
    conn.commit()
    bot.answer_callback_query(call.id, f"✅ Режим: {new_mode}")

# --- ДЕЙСТВИЯ ---
@bot.callback_query_handler(func=lambda call: call.data in ['my_profile', 'top_10', 'roulette', 'daily_bonus', 'contests_list', 'partners_list', 'withdraw', 'how_invite', 'check_sub'])
def menu_actions(call):
    user_id = call.from_user.id
    user = get_user_info(user_id)
    if not user: return bot.answer_callback_query(call.id, "Нажми /start", show_alert=True)
    
    if call.data == 'check_sub':
        if is_subscribed(user_id):
            cursor.execute("UPDATE users SET subscribed = 1 WHERE user_id = ?", (user_id,))
            conn.commit()
            bot.answer_callback_query(call.id, "✅ Подписка подтверждена!")
            bot.reply_to(call.message, "✅ **Подписка подтверждена!**")
        else: bot.answer_callback_query(call.id, "❌ Не подписан!", show_alert=True)
    elif call.data == 'my_profile':
        cursor.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ? AND subscribed = 1", (user_id,))
        refs = cursor.fetchone()[0]
        anon_link = f"{BOT_LINK}?start=anon_{user[8]}"
        bot.reply_to(call.message, f"👤 **Профиль**\n💰 Баланс: {user[3]}\n👥 Рефералов: {refs}\n🔗 Реф: `{BOT_LINK}?start={user_id}`\n🕵️ Анон: `{anon_link}`", parse_mode='Markdown')
    elif call.data == 'top_10':
        cursor.execute("SELECT username, COUNT(*) as c FROM users WHERE referrer_id IS NOT NULL AND subscribed = 1 GROUP BY referrer_id ORDER BY c DESC LIMIT 10")
        rows = cursor.fetchall()
        text = "🏆 **Топ-10:**\n" + "\n".join([f"{i+1}. @{u} — {c}" for i, (u, c) in enumerate(rows)]) if rows else "Пусто."
        bot.reply_to(call.message, text, parse_mode='Markdown')
    elif call.data == 'roulette':
        now = datetime.now()
        if user[5] and (now - datetime.strptime(user[5], '%Y-%m-%d %H:%M:%S')).days < 1: return bot.answer_callback_query(call.id, "❌ Раз в день!", show_alert=True)
        win = random.randint(1, 50)
        cursor.execute("UPDATE users SET balance = balance + ?, last_roulette = ? WHERE user_id = ?", (win, now.strftime('%Y-%m-%d %H:%M:%S'), user_id))
        conn.commit()
        bot.send_message(call.message.chat.id, f"🎲 Выигрыш: {win} баллов!")
    elif call.data == 'daily_bonus':
        now = datetime.now()
        if user[4] and (now - datetime.strptime(user[4], '%Y-%m-%d %H:%M:%S')).days < 1: return bot.answer_callback_query(call.id, "❌ Уже получен!", show_alert=True)
        cursor.execute("UPDATE users SET balance = balance + 5, last_bonus = ? WHERE user_id = ?", (now.strftime('%Y-%m-%d %H:%M:%S'), user_id))
        conn.commit()
        bot.send_message(call.message.chat.id, "🎁 +5 баллов!")
    elif call.data == 'contests_list':
        cursor.execute("SELECT title, prize, end_date FROM contests WHERE end_date >= ?", (datetime.now().strftime('%Y-%m-%d'),))
        rows = cursor.fetchall()
        text = "🔥 **Конкурсы:**\n" + "\n".join([f"🏆 {t} | {p} | {d}" for t, p, d in rows]) if rows else "Нет конкурсов."
        bot.reply_to(call.message, text, parse_mode='Markdown')
    elif call.data == 'partners_list':
        cursor.execute("SELECT title, link FROM partners")
        rows = cursor.fetchall()
        text = "🤝 **Партнеры:**\n" + "\n".join([f"• [{t}]({l})" for t, l in rows]) if rows else "Нет партнеров."
        bot.reply_to(call.message, text, parse_mode='Markdown', disable_web_page_preview=True)
    elif call.data == 'withdraw':
        if user[3] < int(get_setting("min_withdraw")): return bot.answer_callback_query(call.id, f"❌ Мин. {get_setting('min_withdraw')}!", show_alert=True)
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("✅ Одобрить", callback_data=f"approve_{user_id}"))
        markup.add(types.InlineKeyboardButton("❌ Отклонить", callback_data=f"decline_{user_id}"))
        bot.send_message(ADMIN_ID, f"💸 Заявка: @{user[0]} на {user[3]}", reply_markup=markup)
        bot.answer_callback_query(call.id, "✅ Заявка создана!")
    elif call.data == 'how_invite':
        bot.reply_to(call.message, "📖 **Как приглашать:**\n1. Копируй реф. ссылку.\n2. Кидай другу.\n3. Друг подписывается.\n4. Ты получаешь баллы!")

# --- АДМИНКА ---
@bot.message_handler(commands=['admin'])
def admin_panel(message):
    if message.from_user.id != ADMIN_ID: return
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton("📊 Статистика", callback_data="admin_stats"))
    markup.add(types.InlineKeyboardButton("🔥 Конкурсы", callback_data="admin_contests"))
    markup.add(types.InlineKeyboardButton("🤝 Партнеры", callback_data="admin_partners"))
    markup.add(types.InlineKeyboardButton("👤 Пользователи", callback_data="admin_users"))
    markup.add(types.InlineKeyboardButton("💎 Накрутка", callback_data="admin_cheat"))
    markup.add(types.InlineKeyboardButton("📢 Рассылка", callback_data="admin_broadcast"))
    bot.reply_to(message, "👑 **Админ-панель**", reply_markup=markup, parse_mode='Markdown')

@bot.callback_query_handler(func=lambda call: call.data.startswith('admin_'))
def admin_actions(call):
    if call.from_user.id != ADMIN_ID: return
    if call.data == "admin_stats":
        cursor.execute("SELECT COUNT(*) FROM users"); u = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM users WHERE subscribed = 1"); s = cursor.fetchone()[0]
        bot.answer_callback_query(call.id, f"👥 {u}\n✅ {s}", show_alert=True)
    elif call.data == "admin_contests":
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(types.InlineKeyboardButton("➕ Добавить", callback_data="add_contest"))
        markup.add(types.InlineKeyboardButton("🗑 Удалить", callback_data="del_contest_list"))
        bot.edit_message_text("🔥 Конкурсы:", chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup)
    elif call.data == "admin_partners":
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(types.InlineKeyboardButton("➕ Добавить", callback_data="add_partner"))
        markup.add(types.InlineKeyboardButton("🗑 Удалить", callback_data="del_partner_list"))
        bot.edit_message_text("🤝 Партнеры:", chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup)
    elif call.data == "admin_cheat":
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("+100", callback_data=f"cheat_{ADMIN_ID}_100"))
        markup.add(types.InlineKeyboardButton("+500", callback_data=f"cheat_{ADMIN_ID}_500"))
        markup.add(types.InlineKeyboardButton("+1000", callback_data=f"cheat_{ADMIN_ID}_1000"))
        bot.edit_message_text("💎 Накрутка:", chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup)
    elif call.data == "admin_users":
        msg = bot.send_message(call.message.chat.id, "Введи ID или 'все':")
        bot.register_next_step_handler(msg, admin_user_manage)
    elif call.data == "admin_broadcast":
        msg = bot.send_message(call.message.chat.id, "Введи текст:")
        bot.register_next_step_handler(msg, admin_broadcast_send)

@bot.callback_query_handler(func=lambda call: call.data.startswith('cheat_'))
def cheat(call):
    _, uid, amount = call.data.split('_')
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (int(amount), int(uid)))
    conn.commit()
    bot.answer_callback_query(call.id, f"✅ +{amount}")

def admin_user_manage(message):
    if message.text.lower() == 'все':
        cursor.execute("SELECT user_id, username, balance, is_banned FROM users")
        text = "📋 **Все:**\n" + "\n".join([f"@{u[1]} (ID:{u[0]}) - {u[2]} {'(Бан)' if u[3] else ''}" for u in cursor.fetchall()])
        return bot.reply_to(message, text, parse_mode='Markdown')
    try:
        uid = int(message.text)
        cursor.execute("SELECT username, balance, is_banned FROM users WHERE user_id = ?", (uid,))
        u = cursor.fetchone()
        if not u: return bot.reply_to(message, "❌ Нет такого.")
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(types.InlineKeyboardButton("+10", callback_data=f"add_bal_{uid}_10"))
        markup.add(types.InlineKeyboardButton("-10", callback_data=f"add_bal_{uid}_-10"))
        markup.add(types.InlineKeyboardButton("🚫 Бан", callback_data=f"ban_{uid}"))
        markup.add(types.InlineKeyboardButton("✅ Разбан", callback_data=f"unban_{uid}"))
        bot.reply_to(message, f"👤 @{u[0]}\n💰 {u[1]}\n🚫 {'Да' if u[2] else 'Нет'}", reply_markup=markup)
    except: bot.reply_to(message, "❌ ID (число).")

@bot.callback_query_handler(func=lambda call: call.data.startswith('add_bal_'))
def add_bal(call):
    _, _, uid, amt = call.data.split('_')
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (int(amt), int(uid)))
    conn.commit()
    bot.answer_callback_query(call.id, f"✅ {amt}")

@bot.callback_query_handler(func=lambda call: call.data.startswith('ban_'))
def ban(call):
    uid = int(call.data.split('_')[1])
    cursor.execute("UPDATE users SET is_banned = 1 WHERE user_id = ?", (uid,))
    conn.commit()
    bot.answer_callback_query(call.id, "🚫 Забанен")

@bot.callback_query_handler(func=lambda call: call.data.startswith('unban_'))
def unban(call):
    uid = int(call.data.split('_')[1])
    cursor.execute("UPDATE users SET is_banned = 0 WHERE user_id = ?", (uid,))
    conn.commit()
    bot.answer_callback_query(call.id, "✅ Разбанен")

def admin_broadcast_send(message):
    cursor.execute("SELECT user_id FROM users"); users = cursor.fetchall()
    success = 0
    for (uid,) in users:
        try: bot.send_message(uid, f"📢 {message.text}"); success += 1
        except: pass
    bot.reply_to(message, f"✅ {success} чел.")

@bot.callback_query_handler(func=lambda call: call.data == "add_contest")
def add_contest(call):
    msg = bot.send_message(call.message.chat.id, "Название | Приз | ГГГГ-ММ-ДД")
    bot.register_next_step_handler(msg, save_contest)

def save_contest(message):
    try:
        p = message.text.split('|')
        cursor.execute("INSERT INTO contests (title, prize, end_date) VALUES (?, ?, ?)", (p[0].strip(), p[1].strip(), p[2].strip()))
        conn.commit()
        bot.reply_to(message, "✅ Добавлено!")
    except: bot.reply_to(message, "❌ Формат.")

@bot.callback_query_handler(func=lambda call: call.data == "del_contest_list")
def del_contest_list(call):
    cursor.execute("SELECT title FROM contests")
    rows = cursor.fetchall()
    if not rows: return bot.answer_callback_query(call.id, "Нет.", show_alert=True)
    markup = types.InlineKeyboardMarkup(row_width=1)
    for (t,) in rows: markup.add(types.InlineKeyboardButton(f"❌ {t}", callback_data=f"del_contest_{t}"))
    bot.send_message(call.message.chat.id, "Удалить:", reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data.startswith('del_contest_'))
def del_contest(call):
    t = call.data.replace('del_contest_', '')
    cursor.execute("DELETE FROM contests WHERE title = ?", (t,))
    conn.commit()
    bot.answer_callback_query(call.id, "✅ Удалено")
    bot.edit_message_text(f"✅ {t} удален.", chat_id=call.message.chat.id, message_id=call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "add_partner")
def add_partner(call):
    msg = bot.send_message(call.message.chat.id, "Название | ссылка")
    bot.register_next_step_handler(msg, save_partner)

def save_partner(message):
    try:
        p = message.text.split('|')
        cursor.execute("INSERT INTO partners (title, link) VALUES (?, ?)", (p[0].strip(), p[1].strip()))
        conn.commit()
        bot.reply_to(message, "✅ Добавлено!")
    except: bot.reply_to(message, "❌ Формат.")

@bot.callback_query_handler(func=lambda call: call.data == "del_partner_list")
def del_partner_list(call):
    cursor.execute("SELECT title FROM partners")
    rows = cursor.fetchall()
    if not rows: return bot.answer_callback_query(call.id, "Нет.", show_alert=True)
    markup = types.InlineKeyboardMarkup(row_width=1)
    for (t,) in rows: markup.add(types.InlineKeyboardButton(f"❌ {t}", callback_data=f"del_partner_{t}"))
    bot.send_message(call.message.chat.id, "Удалить:", reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data.startswith('del_partner_'))
def del_partner(call):
    t = call.data.replace('del_partner_', '')
    cursor.execute("DELETE FROM partners WHERE title = ?", (t,))
    conn.commit()
    bot.answer_callback_query(call.id, "✅ Удалено")
    bot.edit_message_text(f"✅ {t} удален.", chat_id=call.message.chat.id, message_id=call.message.message_id)

print("Бот с темами запущен!")
bot.infinity_polling()
