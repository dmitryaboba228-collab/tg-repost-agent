"""ИИ-агент: слушает чужие каналы, переписывает посты и публикует в свой канал."""
import asyncio
import logging
import tempfile
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.tl.types import Message, MessageMediaDocument, MessageMediaPhoto

import state
from config import (
    ALBUM_WAIT,
    API_HASH,
    API_ID,
    BASE_DIR,
    DEDUP,
    DRY_RUN,
    MIN_INTERVAL,
    PUBLISH_DELAY,
    QUIET_LOG,
    SESSION,
    SOURCE_CHANNELS,
    TARGET_CHANNEL,
)
import pipeline
from dedupe import guard

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        # 5 файлов по 2 МБ — на круглосуточной работе лог иначе растёт без предела
        RotatingFileHandler(
            BASE_DIR / "agent.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        ),
    ],
)
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("agent")

if not API_ID or not API_HASH:
    raise SystemExit(
        "main.py работает через личный аккаунт, для него нужны TG_API_ID и TG_API_HASH.\n"
        "Если их нет — используй run_web.py: чтение через веб-версию канала и бота."
    )

client = TelegramClient(SESSION, API_ID, API_HASH)
queue: asyncio.Queue = asyncio.Queue()

# grouped_id -> накопитель частей альбома
_albums: dict[int, "Album"] = {}


@dataclass
class Album:
    messages: list[Message] = field(default_factory=list)
    timer: asyncio.Task | None = None


@dataclass
class Job:
    chat_id: int
    messages: list[Message]
    text: str
    link: str | None


def hide(value) -> str:
    """При публичных логах прячет то, по чему можно опознать каналы и посты."""
    return "<скрыто>" if QUIET_LOG else str(value)


def tag(chat_id, ids) -> str:
    """Метка поста для логов."""
    return "[скрыто]" if QUIET_LOG else f"[{chat_id}/{ids[0]}]"


def source_link(chat, message_id: int) -> str | None:
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    return None


def collect_media(messages: list[Message]) -> list:
    """Только то, что можно переслать как файл: фото и документы (видео, гиф, аудио)."""
    return [
        m.media
        for m in messages
        if isinstance(m.media, (MessageMediaPhoto, MessageMediaDocument))
    ]


async def handle_post(messages: list[Message]) -> None:
    """Готовит пост: фильтры -> рерайт -> в очередь на публикацию."""
    messages = sorted(messages, key=lambda m: m.id)
    first = messages[0]
    chat = await first.get_chat()
    chat_id = first.chat_id
    ids = [m.id for m in messages]

    if any(state.seen(chat_id, i) for i in ids):
        log.info("%s уже обработан, пропускаю", tag(chat_id, ids))
        return

    source_text = "\n\n".join(m.text.strip() for m in messages if m.text and m.text.strip())
    media = collect_media(messages)
    link = source_link(chat, first.id)

    # свой канал читаем не чаще, чем раз в DEDUP_REFRESH, — внутри проверка
    if DEDUP:
        await guard.scan_target(client)

    prepared, reason = await pipeline.prepare(
        tag(chat_id, ids), source_text, bool(media), link
    )
    if prepared is None:
        state.mark(chat_id, ids, reason)
        return
    text, dup_vector = prepared.text, prepared.vector

    log.info(
        "%s готов к публикации: %d символов, %d медиа",
        tag(chat_id, ids), len(text), len(media),
    )
    # помечаем сразу, иначе повторный апдейт от Telegram успеет создать дубль,
    # пока пост ждёт своей очереди
    state.mark(chat_id, ids, "queued")
    # и запоминаем смысл поста, чтобы похожий из другого источника не проскочил следом
    if DEDUP and source_text:
        guard.remember(f"s{chat_id}:{ids[0]}", dup_vector, source_text)
    await queue.put(Job(chat_id=chat_id, messages=messages, text=text, link=link))


async def send_post(job: Job) -> int | None:
    """Отправляет пост в целевой канал. Возвращает id опубликованного сообщения."""
    media = collect_media(job.messages)

    async def _send(parse_mode):
        if media:
            sent = await client.send_file(
                TARGET_CHANNEL,
                media if len(media) > 1 else media[0],
                caption=job.text or None,
                parse_mode=parse_mode,
            )
        else:
            sent = await client.send_message(
                TARGET_CHANNEL, job.text, parse_mode=parse_mode, link_preview=False
            )
        return sent[0] if isinstance(sent, list) else sent

    try:
        sent = await _send("md")
    except (ValueError, TypeError) as e:
        # кривая markdown-разметка от модели — отправляем как обычный текст
        log.warning("Markdown не разобрался (%s), отправляю без разметки", e)
        sent = await _send(None)
    except Exception as e:
        if not media:
            raise
        # file reference протух или медиа нельзя переслать ссылкой — качаем и грузим заново
        log.warning("Прямая пересылка медиа не удалась (%s), скачиваю файлы", e)
        sent = await _send_via_download(job)

    return getattr(sent, "id", None)


async def _send_via_download(job: Job) -> Message:
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for m in job.messages:
            if isinstance(m.media, (MessageMediaPhoto, MessageMediaDocument)):
                path = await client.download_media(m, file=Path(tmp))
                if path:
                    paths.append(path)
        sent = await client.send_file(
            TARGET_CHANNEL,
            paths if len(paths) > 1 else paths[0],
            caption=job.text or None,
            parse_mode="md",
        )
        return sent[0] if isinstance(sent, list) else sent


async def publisher() -> None:
    """Публикует посты по одному, выдерживая паузу между ними."""
    while True:
        job: Job = await queue.get()
        ids = [m.id for m in job.messages]
        try:
            if PUBLISH_DELAY:
                await asyncio.sleep(PUBLISH_DELAY)

            if DRY_RUN:
                log.info("DRY_RUN, публикация пропущена:\n%s\n%s", "-" * 40, hide(job.text))
                state.mark(job.chat_id, ids, "dry_run")
            else:
                try:
                    target_id = await send_post(job)
                except FloodWaitError as e:
                    log.warning("FloodWait %ds, жду и повторяю", e.seconds)
                    await asyncio.sleep(e.seconds + 5)
                    target_id = await send_post(job)
                log.info("Опубликовано: %s -> %s", tag(job.chat_id, ids), hide(target_id))
                state.mark(job.chat_id, ids, "published", target_id)

            await asyncio.sleep(MIN_INTERVAL)
        except Exception as e:
            log.exception("Публикация не удалась %s: %s", tag(job.chat_id, ids), e)
            state.mark(job.chat_id, ids, "error")
        finally:
            queue.task_done()


async def flush_album(grouped_id: int) -> None:
    await asyncio.sleep(ALBUM_WAIT)
    album = _albums.pop(grouped_id, None)
    if album and album.messages:
        await handle_post(album.messages)


@client.on(events.NewMessage(chats=SOURCE_CHANNELS))
async def on_new_message(event) -> None:
    msg: Message = event.message
    try:
        if msg.grouped_id:
            album = _albums.get(msg.grouped_id)
            if album is None:
                album = _albums[msg.grouped_id] = Album()
                album.timer = asyncio.create_task(flush_album(msg.grouped_id))
            album.messages.append(msg)
        else:
            await handle_post([msg])
    except Exception:
        log.exception("Ошибка при обработке сообщения %s", msg.id)


async def main() -> None:
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("Нет авторизованной сессии. Сначала запусти: python login.py")
    me = await client.get_me()
    log.info("Вошли как %s", hide(me.username or me.first_name))

    for src in SOURCE_CHANNELS:
        entity = await client.get_entity(src)
        log.info("Источник: %s", hide(getattr(entity, "title", src)))

    target = await client.get_entity(TARGET_CHANNEL)
    log.info("Целевой канал: %s", hide(getattr(target, "title", TARGET_CHANNEL)))
    if DRY_RUN:
        log.warning("DRY_RUN=1 — в канал ничего отправляться не будет")

    if DEDUP:
        # прогреваем базу отпечатков сразу, чтобы первый же пост проверялся по свежим данным
        await guard.scan_target(client)

    asyncio.create_task(publisher())
    log.info("Агент запущен, жду новые посты")
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Остановлено пользователем")
