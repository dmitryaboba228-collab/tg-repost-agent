"""Узнать числовой id канала, у которого нет публичного @имени.

Порядок действий:
  1. Добавь бота админом в свой канал (с правом публикации).
  2. Опубликуй в канале любое сообщение — хоть точку, потом удалишь.
  3. Запусти: python get_chat_id.py

Найденный id вида -100... впиши в TARGET_CHANNEL в .env.
"""
import asyncio

import bot_api
from config import BOT_TOKEN


async def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("Сначала пропиши BOT_TOKEN в .env")

    me = await bot_api.call("getMe")
    print(f"Бот: @{me.get('username')}\n")

    updates = await bot_api.call("getUpdates", timeout=10)
    chats = {}
    for upd in updates:
        for field in ("channel_post", "edited_channel_post", "my_chat_member", "message"):
            payload = upd.get(field)
            if payload and payload.get("chat"):
                chat = payload["chat"]
                chats[chat["id"]] = (chat.get("title") or chat.get("username") or "?",
                                     chat.get("type"))

    if not chats:
        print("Ничего не найдено. Причины бывают такие:")
        print("  • бот ещё не добавлен админом в канал;")
        print("  • после добавления в канале не публиковали сообщений;")
        print("  • сообщение было раньше, чем за сутки — опубликуй ещё одно и повтори.")
        return

    print("Найденные чаты:")
    for chat_id, (title, kind) in chats.items():
        mark = "  <- этот" if kind == "channel" else ""
        print(f"  {chat_id}   {kind:10} {title}{mark}")
    print("\nId канала (вида -100...) впиши в TARGET_CHANNEL в .env")


if __name__ == "__main__":
    asyncio.run(main())
