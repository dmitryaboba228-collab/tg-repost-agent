"""Публикация в свой канал через обычного бота (Bot API).

Бот должен быть админом канала с правом публикации. Токен берётся у @BotFather —
ни api_id, ни личного аккаунта не требуется.

Медиа отправляются ссылкой: Telegram сам скачивает файл по URL с собственного CDN.
"""
import asyncio
import json
import logging
import re

import httpx

from config import BOT_TOKEN, CAPTION_LIMIT, TARGET_CHANNEL, TEXT_LIMIT

log = logging.getLogger("bot")

API = "https://api.telegram.org/bot{token}/{method}"


def chat_id():
    """Bot API ждёт либо число (-100...), либо имя строго с собакой."""
    if isinstance(TARGET_CHANNEL, int):
        return TARGET_CHANNEL
    name = str(TARGET_CHANNEL).strip()
    return name if name.startswith("@") else f"@{name}"


class BotError(RuntimeError):
    pass


async def call(method: str, timeout: float = 60.0, **params):
    """Вызов метода Bot API с обработкой ограничений по частоте."""
    url = API.format(token=BOT_TOKEN, method=method)

    async with httpx.AsyncClient(timeout=timeout) as http:
        for attempt in range(3):
            resp = await http.post(url, json=params)
            data = resp.json()
            if data.get("ok"):
                return data["result"]

            description = data.get("description", "")
            retry_after = data.get("parameters", {}).get("retry_after")
            if retry_after:
                log.warning("Telegram просит подождать %s c, жду", retry_after)
                await asyncio.sleep(retry_after + 1)
                continue
            if resp.status_code >= 500:
                await asyncio.sleep(2 ** attempt)
                continue
            raise BotError(f"{method}: {description}")

    raise BotError(f"{method}: не удалось после трёх попыток")


async def check_access() -> str:
    """Проверяет токен и доступ к каналу. Возвращает название канала."""
    me = await call("getMe")
    chat = await call("getChat", chat_id=chat_id())
    log.info("Бот @%s подключён", me.get("username"))
    return chat.get("title") or str(TARGET_CHANNEL)


async def own_recent_posts(since_ts: float) -> list[tuple[int, str, float]]:
    """Свежие посты своего канала глазами бота: (id, текст, время).

    Нужно для закрытых каналов, у которых нет веб-версии. Бот-админ получает
    обновления обо всех постах канала — в том числе о тех, что опубликованы руками.
    Telegram хранит их около суток, так что окна в несколько часов хватает.
    """
    try:
        updates = await call(
            "getUpdates",
            limit=100,
            allowed_updates=["channel_post", "edited_channel_post"],
        )
    except BotError as e:
        if "webhook" in str(e).lower():
            log.warning(
                "У бота включён webhook, читать обновления нельзя — "
                "повторы буду сверять только по своей базе"
            )
        else:
            log.warning("Обновления бота не получены (%s)", e)
        return []

    target = chat_id()
    posts = []
    for upd in updates:
        post = upd.get("channel_post") or upd.get("edited_channel_post")
        if not post:
            continue
        chat = post.get("chat", {})
        same = chat.get("id") == target or f"@{chat.get('username', '')}" == target
        if not same or post.get("date", 0) < since_ts:
            continue
        text = post.get("text") or post.get("caption") or ""
        posts.append((post["message_id"], text, float(post["date"])))
    return posts


UPLOAD_LIMIT = 45 * 1024 * 1024  # Bot API не принимает файлы больше 50 МБ


async def download(url: str) -> bytes | None:
    """Качает медиа себе, чтобы отправить файлом.

    Ссылку на CDN Telegram (telesco.pe) он сам скачать не может: sendPhoto и sendVideo
    по такому URL отвечают «failed to get HTTP URL content». Файл доходит всегда.
    """
    try:
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as http:
            resp = await http.get(url)
            resp.raise_for_status()
            if len(resp.content) > UPLOAD_LIMIT:
                log.warning("Медиа больше 45 МБ (%.1f МБ) — отправлю ссылкой",
                            len(resp.content) / 1024 / 1024)
                return None
            return resp.content
    except Exception as e:
        log.warning("Медиа не удалось скачать (%s)", e)
        return None


async def call_with_files(method: str, files: dict, **params):
    """Как call, но с загрузкой файлов (multipart)."""
    url = API.format(token=BOT_TOKEN, method=method)
    # в multipart списки и словари передаются JSON-строкой, иначе Telegram их не поймёт
    data = {
        k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
        for k, v in params.items() if v is not None
    }

    async with httpx.AsyncClient(timeout=180) as http:
        for attempt in range(3):
            resp = await http.post(url, data=data, files=files)
            payload = resp.json()
            if payload.get("ok"):
                return payload["result"]

            retry_after = payload.get("parameters", {}).get("retry_after")
            if retry_after:
                log.warning("Telegram просит подождать %s c, жду", retry_after)
                await asyncio.sleep(retry_after + 1)
                continue
            if resp.status_code >= 500:
                await asyncio.sleep(2 ** attempt)
                continue
            raise BotError(f"{method}: {payload.get('description', '')}")

    raise BotError(f"{method}: не удалось после трёх попыток")


def normalize_markdown(text: str) -> str:
    """Приводит разметку к тому виду, который понимает Telegram.

    Модели по привычке пишут **жирный** и __курсив__ — в обычном Markdown Telegram
    это не разметка, а мусор из звёздочек, который к тому же ломает разбор.
    """
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"_\1_", text, flags=re.S)
    # Заголовки решёткой Telegram тоже не понимает — оставляем строку жирной.
    # Пробел после решёток обязателен, иначе под замену попадёт хэштег (#ClaudeDaily).
    text = re.sub(r"^#{1,6}[ \t]+(.+)$", r"*\1*", text, flags=re.M)
    return text


def _split(text: str, limit: int) -> list[str]:
    """Режет длинный текст по границе абзаца."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


async def publish(
    text: str,
    photos: list[str],
    videos: list[str],
    split_long: bool = False,
) -> int | None:
    """Отправляет пост в канал. Возвращает id опубликованного сообщения.

    split_long — если текст не влезает в подпись к картинке (1024 символа), отправить
    двумя сообщениями: сначала картинка, следом полный текст.
    """
    text = normalize_markdown(text)
    media = [{"type": "photo", "media": u} for u in photos]
    media += [{"type": "video", "media": u} for u in videos]

    if split_long and media and len(text) > CAPTION_LIMIT:
        # Telegram не умеет фото с подписью длиннее 1024, поэтому шлём двумя
        # сообщениями: сначала картинка, сразу за ней полный текст.
        await publish("", photos, videos, split_long=False)
        return await publish(text, [], [], split_long=False)

    async def send(parse_mode):
        if not media:
            first = None
            for chunk in _split(text, TEXT_LIMIT):
                res = await call(
                    "sendMessage",
                    chat_id=chat_id(),
                    text=chunk,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                first = first or res
            return first

        caption = text[:CAPTION_LIMIT] if text else None
        if len(media) == 1:
            is_photo = bool(photos)
            method = "sendPhoto" if is_photo else "sendVideo"
            field = "photo" if is_photo else "video"
            url = media[0]["media"]

            blob = await download(url)
            if blob:
                name, mime = ("photo.jpg", "image/jpeg") if is_photo else ("video.mp4", "video/mp4")
                return await call_with_files(
                    method,
                    files={field: (name, blob, mime)},
                    chat_id=chat_id(),
                    caption=caption,
                    parse_mode=parse_mode,
                )
            # видео и не скачавшиеся картинки отдаём ссылкой — Telegram заберёт сам
            return await call(
                method,
                chat_id=chat_id(),
                **{field: url},
                caption=caption,
                parse_mode=parse_mode,
            )

        # альбом: подпись ставится первому элементу
        group, files = [], {}
        for i, item in enumerate(media[:10]):
            entry = dict(item)
            blob = await download(entry["media"])
            if blob:
                name = f"file{i}"
                is_photo = entry["type"] == "photo"
                files[name] = (
                    f"{name}.jpg" if is_photo else f"{name}.mp4",
                    blob,
                    "image/jpeg" if is_photo else "video/mp4",
                )
                entry["media"] = f"attach://{name}"
            group.append(entry)
        if caption:
            group[0]["caption"] = caption
            if parse_mode:
                group[0]["parse_mode"] = parse_mode

        if files:
            res = await call_with_files(
                "sendMediaGroup", files=files, chat_id=chat_id(), media=group
            )
        else:
            res = await call("sendMediaGroup", chat_id=chat_id(), media=group)
        return res[0] if isinstance(res, list) else res

    try:
        sent = await send("Markdown")
    except BotError as e:
        if "parse" not in str(e).lower() and "entit" not in str(e).lower():
            raise
        # модель выдала разметку, которую Telegram не понял — шлём обычным текстом
        log.warning("Markdown не принят (%s), отправляю без разметки", e)
        sent = await send(None)

    return (sent or {}).get("message_id")
