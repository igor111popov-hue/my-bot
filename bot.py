import os
def main():
    # Получаем порт Render
    port = int(os.environ.get('PORT', '10000'))

    # Запускаем веб-сервер
    threading.Thread(
        target=run_web,
        daemon=True,
        name='flask-health-server'
    ).start()

    try:
        # Удаляем старый webhook
        bot.remove_webhook()

        print(f"Веб-сервер запущен на порту {port}")
        print("Telegram-бот запускается...")

        # Запускаем Telegram-бота
        bot.infinity_polling(
            timeout=20,
            long_polling_timeout=20,
            skip_pending=True,
            allowed_updates=["message", "callback_query"]
        )

    except Exception as exc:
        error_text = str(exc)

        if '409' in error_text or 'Conflict' in error_text:
            print(
                "ОШИБКА 409: бот уже запущен в другом месте. "
                "Остановите второй экземпляр."
            )

        raise


if __name__ == '__main__':
    main()
