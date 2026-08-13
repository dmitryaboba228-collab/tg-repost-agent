"""Проверка моделей на пригодность: отвечает ли вообще и держит ли нагрузку.

    python probe_models.py                      # проверить кандидатов из списка ниже
    python probe_models.py model-a model-b      # проверить конкретные

Наличие модели в каталоге ничего не гарантирует: она может быть не развёрнута (404),
упираться в квоту на больших запросах (429) или лежать под нагрузкой (529). Поэтому
шлём два запроса размером с настоящий пост и смотрим, что выходит.

Пригодится, когда текущая модель перестанет поддерживаться и нужна замена.
"""
import asyncio
import sys
import time

import httpx

from config import OPENAI_API_KEY, OPENAI_BASE_URL

CANDIDATES = [
    "deepseek-ai/deepseek-v4-flash-0731",
    "nvidia/nemotron-3-super-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-nano-3-30b-a3b",
    "openai/gpt-oss-120b",
    "google/gemma-4-31b-it",
    "stepfun-ai/step-3.7-flash",
    "meta/llama-3.3-70b-instruct",
]

SAMPLE = "Перепиши своими словами на русском, уложись в 900 символов:\n" + (
    "Redwood Research вместе с Anthropic выложила три бенчмарка концептуальных "
    "рассуждений, где важна аргументация, а не проверяемый ответ. " * 10
)


async def probe(http: httpx.AsyncClient, model: str) -> None:
    codes, times, sample_text = [], [], ""

    for _ in range(2):
        started = time.monotonic()
        try:
            resp = await http.post(
                f"{(OPENAI_BASE_URL or 'https://api.openai.com/v1').rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": SAMPLE}],
                    "max_tokens": 2000,
                },
            )
        except Exception as e:
            codes.append(type(e).__name__)
            times.append(time.monotonic() - started)
            continue

        codes.append(resp.status_code)
        times.append(time.monotonic() - started)
        if resp.status_code == 200 and not sample_text:
            message = resp.json()["choices"][0]["message"]
            sample_text = (message.get("content") or "").strip().replace("\n", " ")
            if message.get("reasoning_content"):
                sample_text = "[думает вслух] " + sample_text
        await asyncio.sleep(4)

    good = sum(1 for c in codes if c == 200)
    verdict = {2: "годится", 1: "через раз", 0: "не годится"}[good]
    print(f"{verdict:11} {model}")
    print(f"{'':11} ответы: {codes}, время: {', '.join(f'{t:.0f}c' for t in times)}")
    if sample_text:
        print(f"{'':11} {sample_text[:110]}…")


async def main() -> None:
    models = sys.argv[1:] or CANDIDATES
    print(f"Проверяю {len(models)} моделей, по два запроса размером с реальный пост\n")
    async with httpx.AsyncClient(timeout=120) as http:
        for model in models:
            await probe(http, model)


if __name__ == "__main__":
    asyncio.run(main())
