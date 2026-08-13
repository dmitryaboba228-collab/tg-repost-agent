"""Список моделей, которые реально доступны у провайдера.

    python list_models.py           # модели для рерайта
    python list_models.py embed     # модели эмбеддингов (для DEDUP_EMBED_MODEL)
    python list_models.py all       # вообще все

Имена берутся из самого API, поэтому это надёжнее, чем каталог на сайте: то, что
показано здесь, точно примет OPENAI_MODEL.
"""
import sys

import httpx

from config import OPENAI_API_KEY, OPENAI_BASE_URL

# в этих моделях нет смысла для нашей задачи
NOT_FOR_TEXT = (
    "embed", "bge", "rerank", "coder", "-code", "codestral", "codegemma", "codellama",
    "vlm", "vila", "clip", "ocr", "asr", "speech", "riva", "parakeet", "vision", "-vl",
    "guard", "reward", "safety", "sana", "flux", "stable", "diffusion", "protein",
    "molmim", "esm", "genmol", "diffdock", "fourcastnet", "audio", "parse", "detector",
)


def main() -> None:
    mode = (sys.argv[1] if len(sys.argv) > 1 else "chat").lower()
    base = (OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")

    resp = httpx.get(
        f"{base}/models",
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
        timeout=30,
    )
    resp.raise_for_status()
    ids = sorted(m["id"] for m in resp.json()["data"])

    if mode == "embed":
        ids = [i for i in ids if "embed" in i.lower() or "bge" in i.lower()]
        title = "Модели эмбеддингов (для DEDUP_EMBED_MODEL)"
    elif mode == "all":
        title = "Все модели"
    else:
        ids = [i for i in ids if not any(s in i.lower() for s in NOT_FOR_TEXT)]
        title = "Модели, годные для рерайта (для OPENAI_MODEL)"

    print(f"{title} — {len(ids)} шт., провайдер {base}\n")
    for model_id in ids:
        print("  ", model_id)


if __name__ == "__main__":
    main()
