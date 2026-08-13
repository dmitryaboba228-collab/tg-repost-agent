"""Проверка настроек: токен, права бота, доступ к каналам, модель, эмбеддинги.

    python check_setup.py

Ничего не публикует. Показывает, что уже работает, а что надо поправить.
"""
import asyncio
import sys

import httpx

import bot_api
import web_source
from config import (
    BOT_TOKEN,
    DEDUP,
    DEDUP_EMBED_MODEL,
    DRY_RUN,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    OPENAI_MODEL,
    SOURCE_CHANNELS,
    TARGET_CHANNEL,
)

OK, FAIL, WARN = "  ok  ", " ОШИБКА", " ВНИМАНИЕ"
problems: list[str] = []


def say(status: str, what: str, detail: str = "") -> None:
    print(f"[{status}] {what}" + (f" — {detail}" if detail else ""))
    if status is FAIL:
        problems.append(what)


async def check_env() -> None:
    placeholders = {
        "BOT_TOKEN": ("123456", "AAA..."),
        "OPENAI_API_KEY": ("nvapi-...", "sk-..."),
        "TARGET_CHANNEL": ("my_channel", "-1001234567890"),
    }
    values = {"BOT_TOKEN": BOT_TOKEN, "OPENAI_API_KEY": OPENAI_API_KEY,
              "TARGET_CHANNEL": str(TARGET_CHANNEL)}
    for name, value in values.items():
        if not value:
            say(FAIL, name, "не заполнен")
        elif any(p in value for p in placeholders[name]):
            say(FAIL, name, "остался пример из .env.example")
        else:
            say(OK, name, "заполнен")


async def check_bot() -> None:
    try:
        me = await bot_api.call("getMe")
    except Exception as e:
        say(FAIL, "Токен бота", str(e))
        return
    say(OK, "Токен бота", f"@{me.get('username')}")

    try:
        chat = await bot_api.call("getChat", chat_id=bot_api.chat_id())
    except Exception as e:
        say(FAIL, "Доступ к своему каналу", f"{e}. Бот добавлен админом? id верный?")
        return
    kind = chat.get("type")
    say(OK, "Свой канал", f"«{chat.get('title')}», тип {kind}")

    try:
        member = await bot_api.call(
            "getChatMember", chat_id=bot_api.chat_id(), user_id=me["id"]
        )
        status = member.get("status")
        can_post = member.get("can_post_messages")
        if status != "administrator":
            say(FAIL, "Права бота", f"он {status}, а нужен администратор")
        elif can_post is False:
            say(FAIL, "Права бота", "нет права публиковать сообщения")
        else:
            say(OK, "Права бота", "админ с правом публикации")
    except Exception as e:
        say(WARN, "Права бота", f"проверить не вышло: {e}")


async def check_sources() -> None:
    for channel in SOURCE_CHANNELS:
        try:
            posts = await web_source.fetch(channel)
        except Exception as e:
            say(FAIL, f"Источник {channel}", str(e))
            continue
        newest = posts[-1].date.strftime("%d.%m %H:%M") if posts else "—"
        say(OK, f"Источник {channel}", f"{len(posts)} постов, свежий от {newest} UTC")


async def check_model() -> None:
    base = (OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}

    async with httpx.AsyncClient(timeout=60) as http:
        try:
            resp = await http.get(f"{base}/models", headers=headers)
            resp.raise_for_status()
            available = {m["id"] for m in resp.json()["data"]}
        except Exception as e:
            say(FAIL, "Каталог моделей", str(e))
            return

        if OPENAI_MODEL in available:
            say(OK, "Модель в каталоге", OPENAI_MODEL)
        else:
            say(FAIL, "Модель в каталоге",
                f"{OPENAI_MODEL} нет у провайдера. Список: python list_models.py")

        if DEDUP:
            if DEDUP_EMBED_MODEL in available:
                say(OK, "Модель эмбеддингов", DEDUP_EMBED_MODEL)
            else:
                say(WARN, "Модель эмбеддингов",
                    f"{DEDUP_EMBED_MODEL} нет — повторы будут сверяться по словам")

        # Запросы делаем размером с настоящий пост и два подряд. Короткое «привет»
        # проходит даже у моделей, которые на реальных постах отдают сплошной 429.
        sample = "Перепиши своими словами, уложись в 900 символов:\n" + (
            "Redwood Research вместе с Anthropic выложила три бенчмарка "
            "концептуальных рассуждений, где важна аргументация. " * 12
        )
        # Нужны два удачных ответа. Повторы делаем так же, как боевой код: 429 и 529
        # у бесплатного доступа ловятся постоянно и обычно проходят после паузы.
        waits, ok_count, busy = (15, 30, 45, 60), 0, 0

        for attempt in range(len(waits) + 2):
            try:
                resp = await http.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": OPENAI_MODEL,
                        "messages": [{"role": "user", "content": sample}],
                        "max_tokens": 2000,
                    },
                )
            except Exception as e:
                say(FAIL, "Ответ модели", str(e))
                return

            if resp.status_code == 404:
                say(FAIL, "Ответ модели",
                    f"{OPENAI_MODEL} числится в каталоге, но не развёрнута (404). "
                    "Возьми другую: python list_models.py")
                return

            if resp.status_code in (429, 529, 503):
                busy += 1
                if busy > len(waits):
                    say(FAIL, "Ответ модели",
                        f"{resp.status_code} на всех попытках — на бесплатном доступе "
                        "эта модель не тянет посты такого размера, выбери другую")
                    return
                await asyncio.sleep(waits[busy - 1])
                continue

            if resp.status_code != 200:
                say(FAIL, "Ответ модели", f"{resp.status_code}: {resp.text[:200]}")
                return

            ok_count += 1
            if ok_count == 1:
                answer = resp.json()["choices"][0]["message"]
                say(OK, "Ответ модели",
                    repr((answer.get("content") or "").strip()[:50]) + " …")
                if answer.get("reasoning_content"):
                    say(WARN, "Режим рассуждений",
                        "модель думает вслух — лишние токены, см. MODEL_EXTRA_BODY в .env")
                await asyncio.sleep(3)
            else:
                note = "с первого раза" if busy == 0 else f"после {busy} повторов"
                say(OK, "Повторный запрос", f"модель отвечает {note}")
                return

        say(WARN, "Ответ модели", "отвечает через раз — работать будет, но медленно")


async def main() -> None:
    print("Проверяю настройки\n")
    await check_env()
    await check_bot()
    await check_sources()
    await check_model()

    print()
    if DRY_RUN:
        print("DRY_RUN=1 — публикации не будет, только лог. Это правильно для проверки.")
    if problems:
        print(f"\nНадо поправить: {len(problems)}")
        for p in problems:
            print("  •", p)
        sys.exit(1)
    print("\nВсё готово. Следующий шаг: python test_run.py 5")


if __name__ == "__main__":
    asyncio.run(main())
