"""Разовый прогон для GitHub Actions: забрать свежие посты, обработать, выйти.

В отличие от main.py не висит в памяти постоянно, а один раз просматривает источники
за последние POLL_LOOKBACK минут и публикует то, чего ещё не было. Логика обработки
(фильтры, рерайт, проверка на повторы, публикация) — та же самая, из main.py.

    python poll.py
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

import main
import state
from config import (
    DEDUP,
    POLL_LOOKBACK,
    POLL_MAX_POSTS,
    SOURCE_CHANNELS,
)
from dedupe import guard

log = logging.getLogger("poll")


async def collect(client, source) -> list[list]:
    """Посты источника за окно, свежие последними, альбомы собраны в группы."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=POLL_LOOKBACK)
    groups: dict = {}
    order: list = []

    async for msg in client.iter_messages(source, limit=200):
        if msg.date < cutoff:
            break
        key = msg.grouped_id or ("single", msg.id)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(msg)

    # iter_messages идёт от новых к старым, публиковать надо в обратном порядке
    return [sorted(groups[k], key=lambda m: m.id) for k in reversed(order)]


async def run() -> None:
    client = main.client
    # main.py вешает обработчик новых сообщений — в разовом прогоне он не нужен,
    # иначе прилетевший во время работы апдейт обработается вторым путём
    client.remove_event_handler(main.on_new_message)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit(
            "Сессия недействительна. Пересоздай строку через make_session.py "
            "и обнови секрет TG_SESSION_STRING."
        )

    me = await client.get_me()
    log.info("Вошли как %s, окно %d минут", me.username or me.first_name, POLL_LOOKBACK)

    if DEDUP:
        await guard.scan_target(client)

    publisher = asyncio.create_task(main.publisher())
    published = 0

    for source in SOURCE_CHANNELS:
        try:
            groups = await collect(client, source)
        except Exception as e:
            log.error("Источник %s не прочитался: %s", source, e)
            continue

        fresh = [g for g in groups if not state.seen(g[0].chat_id, g[0].id)]
        log.info("%s: %d постов в окне, из них новых %d", source, len(groups), len(fresh))

        for group in fresh:
            if published >= POLL_MAX_POSTS:
                log.warning(
                    "Достигнут лимит %d постов за прогон, остальные — в следующий раз",
                    POLL_MAX_POSTS,
                )
                break
            await main.handle_post(group)
            published += 1

    # дожидаемся, пока очередь публикации разгребётся, и только потом выходим
    await main.queue.join()
    publisher.cancel()
    await client.disconnect()
    log.info("Прогон завершён, обработано постов: %d", published)


if __name__ == "__main__":
    asyncio.run(run())
