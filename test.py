import telebot
from dotenv import load_dotenv
import os

load_dotenv()
bot = telebot.TeleBot(os.getenv('BOT_TOKEN'))

@bot.message_handler(commands=['start'])
def start(message):
    bot.reply_to(message, "✅ Тест пройден! Бот работает.")

print("ТЕСТ ЗАПУЩЕН...")
bot.infinity_polling()

