"""Одноразовый вход в Telegram: создаёт файл сессии <TG_SESSION>.session.

Запусти в терминале и введи номер телефона, код из Telegram и, если включена,
двухфакторную пароль-фразу. Данные вводишь только ты — они никуда не отправляются,
кроме самого Telegram, и сохраняются в локальный файл сессии.
"""
import asyncio

from telethon import TelegramClient

from config import API_HASH, API_ID, SESSION


async def main() -> None:
    async with TelegramClient(SESSION, API_ID, API_HASH) as client:
        me = await client.get_me()
        print(f"Готово. Вошли как: {me.first_name} (@{me.username}), id={me.id}")
        print(f"Сессия сохранена в {SESSION}.session — держи этот файл в секрете.")


if __name__ == "__main__":
    asyncio.run(main())
