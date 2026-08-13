"""Прогон промпта на последних постах источника — без публикации и без записи в state.

    python test_run.py            # 5 последних постов первого источника
    python test_run.py 10         # 10 последних
    python test_run.py 10 @other  # из другого канала

Удобно, чтобы крутить prompt.md: файл перечитывается на каждом посте, перезапускать
ничего не нужно. Работает через веб-версию канала, api_id и вход в аккаунт не требуются.
"""
import asyncio
import sys
import time

import bot_api
import pipeline
import run_web
import web_source
from config import (
    ATTRIBUTION,
    ATTRIBUTION_TEMPLATE,
    CAPTION_LIMIT,
    OPENAI_MODEL,
    SOURCE_CHANNELS,
    TEXT_LIMIT,
)
from rewriter import rewrite

PAUSE = 20  # секунд между запросами: у бесплатного NVIDIA жёсткий лимит частоты


async def main() -> None:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    source = sys.argv[2] if len(sys.argv) > 2 else SOURCE_CHANNELS[0]

    posts = await web_source.fetch(source)
    print(f"Источник: {web_source.clean_channel(source)}, постов на странице: {len(posts)}\n")

    for n, post in enumerate(posts[-limit:]):
        if n:
            print(f"\nпауза {PAUSE} c, чтобы не упереться в лимит запросов…", flush=True)
            await asyncio.sleep(PAUSE)
        print("=" * 70)
        print(f"ОРИГИНАЛ (id={post.id}, фото={len(post.photos)}, видео={len(post.videos)}):")
        print(post.text or "<без текста>")
        print("-" * 70)

        if not post.text:
            print("РЕЗУЛЬТАТ: медиа без подписи — переносится как есть\n")
            continue

        suffix = ATTRIBUTION_TEMPLATE.format(link=post.link) if ATTRIBUTION else ""
        # одна картинка уезжает превью-ссылкой, и тогда лимит вчетверо больше
        base = TEXT_LIMIT if (not post.media or run_web.long_text_allowed(post)) else CAPTION_LIMIT
        max_chars = base - len(suffix)

        print(f"жду ответ модели ({OPENAI_MODEL})…", flush=True)
        started = time.monotonic()
        result = await rewrite(post.text, max_chars)
        took = time.monotonic() - started

        if result is None:
            print("РЕЗУЛЬТАТ: <SKIP — модель решила не публиковать>\n")
            continue

        # та же постобработка, что и при публикации: чужая подпись прочь, своя на месте
        result = pipeline.strip_source_tags(result, post.channel)
        result = pipeline.add_own_hashtag(result + suffix)
        result = bot_api.normalize_markdown(result)

        print(f"РЕЗУЛЬТАТ ({len(result)}/{max_chars} символов, {took:.0f} c):")
        print(result)
        print()


if __name__ == "__main__":
    asyncio.run(main())
