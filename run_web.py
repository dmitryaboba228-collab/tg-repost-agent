"""Основной способ работы: читаем публичные каналы через веб-версию, публикуем ботом.

Ни api_id, ни личного аккаунта Telegram не требуется — нужен только токен бота,
который выдаёт @BotFather за минуту.

    python run_web.py

Один прогон: смотрит источники за последние POLL_LOOKBACK минут, публикует новое
и завершается. Годится и для GitHub Actions, и для запуска по расписанию у себя.
"""
import asyncio
import logging
import zlib
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

import bot_api
import pipeline
import state
import web_source
from config import (
    BASE_DIR,
    BOT_TOKEN,
    DEDUP,
    DEDUP_HOURS,
    DEDUP_MAX_SCAN,
    DRY_RUN,
    CAPTION_LIMIT,
    MIN_INTERVAL,
    SPLIT_LONG_POSTS,
    POLL_LOOKBACK,
    POLL_MAX_POSTS,
    PUBLISH_DELAY,
    QUIET_LOG,
    SOURCE_CHANNELS,
    TARGET_CHANNEL,
    TEXT_LIMIT,
)
from dedupe import guard
from pipeline import hide

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(
            BASE_DIR / "agent.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        ),
    ],
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("agent")

# У веб-версии канала нет chat_id, поэтому источник опознаётся по имени. Именно crc32,
# а не встроенный hash(): тот рандомизируется при каждом запуске процесса, и записи
# в базе перестали бы находиться.
def source_key(channel: str) -> int:
    return zlib.crc32(web_source.clean_channel(channel).lower().encode())


def tag(post: web_source.WebPost) -> str:
    return "[скрыто]" if QUIET_LOG else f"[{post.key}]"


async def refresh_own_channel() -> None:
    """Смотрит свой канал, чтобы не повторять то, что уже вышло (в том числе руками).

    У публичного канала есть веб-версия — читаем её. У закрытого её нет, поэтому
    спрашиваем самого бота: он админ и видит новые посты канала.
    """
    if not DEDUP or not guard.due_for_scan():
        return

    cutoff = datetime.now(timezone.utc) - timedelta(hours=DEDUP_HOURS)
    private = isinstance(TARGET_CHANNEL, int)
    recent: list[tuple[int, str, float]] = []

    if not private:
        try:
            posts = await web_source.fetch(TARGET_CHANNEL)
            recent = [
                (p.id, p.text, p.date.timestamp())
                for p in posts if p.date >= cutoff
            ][-DEDUP_MAX_SCAN:]
        except Exception as e:
            log.warning("Свой канал через веб не прочитался (%s), спрошу бота", e)
            private = True

    if private:
        recent = (await bot_api.own_recent_posts(cutoff.timestamp()))[-DEDUP_MAX_SCAN:]
        if not recent:
            log.info(
                "Закрытый канал: своих постов за %d ч бот не видел — "
                "повторы сверяю по базе агента", DEDUP_HOURS,
            )

    await guard.scan_posts(recent)


def long_text_allowed(post: web_source.WebPost) -> bool:
    """Можно ли писать длиннее 1024: только если картинку разрешено слать отдельно."""
    return SPLIT_LONG_POSTS and bool(post.media)


async def publish(post: web_source.WebPost, text: str) -> None:
    chat_key = source_key(post.channel)

    if DRY_RUN:
        log.info(
            "DRY_RUN, публикация пропущена (%d символов, %d медиа):\n%s\n%s",
            len(text), len(post.media), "-" * 40, hide(text),
        )
        state.mark(chat_key, [post.id], "dry_run")
        return

    if PUBLISH_DELAY:
        await asyncio.sleep(PUBLISH_DELAY)

    message_id = await bot_api.publish(
        text, post.photos, post.videos, split_long=SPLIT_LONG_POSTS
    )
    log.info("Опубликовано: %s -> %s", tag(post), hide(message_id))
    state.mark(chat_key, [post.id], "published", message_id)


async def run() -> None:
    if not BOT_TOKEN:
        raise SystemExit(
            "Не задан BOT_TOKEN. Получи токен у @BotFather, добавь бота админом "
            "в свой канал и пропиши токен в .env"
        )

    title = await bot_api.check_access()
    log.info("Целевой канал: %s | окно %d минут", hide(title), POLL_LOOKBACK)
    if DRY_RUN:
        log.warning("DRY_RUN=1 — в канал ничего отправляться не будет")

    await refresh_own_channel()

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=POLL_LOOKBACK)
    published = 0

    for channel in SOURCE_CHANNELS:
        try:
            posts = await web_source.fetch(channel)
        except Exception as e:
            log.error("Источник %s не прочитался: %s", hide(channel), e)
            continue

        chat_key = source_key(channel)
        fresh = [
            p for p in posts
            if p.date >= cutoff and not state.seen(chat_key, p.id)
        ]
        log.info(
            "%s: постов на странице %d, свежих и необработанных %d",
            hide(channel), len(posts), len(fresh),
        )

        for post in fresh:
            if published >= POLL_MAX_POSTS:
                log.warning("Лимит %d постов за прогон, остальное в следующий раз", POLL_MAX_POSTS)
                break

            # длиннее 1024 можно только там, где картинка уедет отдельным сообщением
            max_len = TEXT_LIMIT if long_text_allowed(post) else None
            prepared, reason = await pipeline.prepare(
                tag(post), post.text, bool(post.media), post.link, max_len=max_len
            )
            if prepared is None:
                state.mark(chat_key, [post.id], reason)
                continue

            prepared.text = pipeline.strip_source_tags(prepared.text, post.channel)
            log.info(
                "%s готов к публикации: %d символов, %d медиа",
                tag(post), len(prepared.text), len(post.media),
            )
            state.mark(chat_key, [post.id], "queued")
            if DEDUP and post.text:
                guard.remember(f"s{chat_key}:{post.id}", prepared.vector, post.text)

            try:
                await publish(post, prepared.text)
            except Exception as e:
                log.error("%s опубликовать не удалось: %s", tag(post), e)
                state.mark(chat_key, [post.id], "error")
                # снимаем отпечаток, иначе при повторе пост сочтётся собственным дублем
                state.forget_vector(f"s{chat_key}:{post.id}")
                continue

            published += 1
            if published < POLL_MAX_POSTS:
                await asyncio.sleep(MIN_INTERVAL)

    log.info("Прогон завершён, постов обработано: %d", published)


if __name__ == "__main__":
    asyncio.run(run())
