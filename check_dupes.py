"""Подбор порога DEDUP_THRESHOLD на живых данных. Ничего не публикует.

Берёт последние посты источника и показывает, насколько каждый похож на то,
что уже вышло в твоём канале за DEDUP_HOURS часов.

    python check_dupes.py        # 10 последних постов первого источника
    python check_dupes.py 20 @other_channel
"""
import asyncio
import sys

import run_web
import web_source
from config import DEDUP_HOURS, DEDUP_THRESHOLD, SOURCE_CHANNELS
from dedupe import guard


async def main() -> None:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    source = sys.argv[2] if len(sys.argv) > 2 else SOURCE_CHANNELS[0]

    print(f"Смотрю свой канал за последние {DEDUP_HOURS} ч…")
    await run_web.refresh_own_channel()
    print(f"Текущий порог: {DEDUP_THRESHOLD}\n")

    posts = await web_source.fetch(source)
    for post in posts[-limit:]:
        if not post.text:
            continue
        res = await guard.check(post.text)
        verdict = "ПОВТОР  " if res.is_duplicate else "ок      "
        print(f"{verdict} {res.score:.3f}  id={post.id}  {post.text[:70]!r}")
        if res.score > 0.6:
            print(f"{'':>17}похоже на: {res.match_preview[:70]!r}")

    print(
        "\nЕсли повторами помечено лишнее — подними DEDUP_THRESHOLD в .env,"
        "\nесли повторы проходят мимо — опусти."
    )


if __name__ == "__main__":
    asyncio.run(main())
