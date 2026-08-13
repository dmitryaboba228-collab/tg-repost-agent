"""Печатает строку сессии для GitHub Secrets. Запускать локально, один раз.

    python make_session.py

Если рядом лежит уже готовый agent.session, строка берётся из него — заново
входить не придётся. Иначе скрипт спросит телефон и код.

ВНИМАНИЕ: полученная строка — это полный доступ к твоему аккаунту Telegram.
Её место только в GitHub Secrets приватного репозитория. Не коммить, не пересылай
в мессенджерах, не вставляй в issue или в чат с кем угодно.
"""
import asyncio
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession

from config import API_HASH, API_ID


async def main() -> None:
    existing = Path(__file__).resolve().parent / "agent.session"
    session = str(existing.with_suffix("")) if existing.exists() else StringSession()
    if existing.exists():
        print("Беру авторизацию из agent.session\n")

    async with TelegramClient(session, API_ID, API_HASH) as client:
        me = await client.get_me()
        string = StringSession.save(client.session)  # работает и с файловой сессией

        print(f"Аккаунт: {me.first_name} (@{me.username})\n")
        print("Скопируй всё, что между линиями, в секрет TG_SESSION_STRING:")
        print("-" * 70)
        print(string)
        print("-" * 70)
        print("\nЭто доступ к аккаунту целиком — только в GitHub Secrets, больше никуда.")


if __name__ == "__main__":
    asyncio.run(main())
