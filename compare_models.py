"""Сравнение моделей на своих же постах. Ничего не публикует.

    python compare_models.py qwen/qwen2.5-72b-instruct meta/llama-3.3-70b-instruct

Берёт последние посты источника и прогоняет каждый через все указанные модели,
показывая результаты рядом. Смотри на три вещи: не переврала ли факты, уложилась ли
в лимит и звучит ли это как твой канал, а не как пересказ робота.

Без аргументов берёт модель из .env.
"""
import asyncio
import sys
import time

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

POSTS = 3   # сколько постов прогонять через каждую модель
PAUSE = 20  # секунд между запросами: у бесплатного NVIDIA жёсткий лимит частоты


async def main() -> None:
    models = sys.argv[1:] or [OPENAI_MODEL]
    posts = [p for p in (await web_source.fetch(SOURCE_CHANNELS[0])) if p.text][-POSTS:]
    print(f"Источник: {web_source.clean_channel(SOURCE_CHANNELS[0])}")
    print(f"Моделей: {len(models)}, постов: {len(posts)}\n")

    stats: dict[str, list[float]] = {m: [] for m in models}

    for post in posts:
        suffix = ATTRIBUTION_TEMPLATE.format(link=post.link) if ATTRIBUTION else ""
        max_chars = (CAPTION_LIMIT if post.media else TEXT_LIMIT) - len(suffix)

        print("=" * 72)
        print(f"ОРИГИНАЛ (id={post.id}, {len(post.text)} символов, лимит {max_chars}):")
        print(post.text)

        for n, model in enumerate(models):
            if n or stats[models[0]]:
                await asyncio.sleep(PAUSE)
            print("-" * 72)
            started = time.monotonic()
            try:
                result = await rewrite(post.text, max_chars, model=model)
            except Exception as e:
                print(f"{model}: ОШИБКА — {e}")
                continue
            took = time.monotonic() - started
            stats[model].append(took)

            if result is None:
                print(f"{model} ({took:.1f} c): <SKIP — модель решила не публиковать>")
                continue
            flag = "  ПРЕВЫШЕН ЛИМИТ" if len(result) > max_chars else ""
            print(f"{model} ({took:.1f} c, {len(result)} символов){flag}:")
            print(result)
        print()

    print("=" * 72)
    print("Среднее время ответа:")
    for model, times in stats.items():
        if times:
            print(f"  {model}: {sum(times) / len(times):.1f} c")


if __name__ == "__main__":
    asyncio.run(main())
