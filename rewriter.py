"""Рерайт исходного поста через OpenAI."""
import asyncio
import logging
import re

from openai import AsyncOpenAI

from config import (
    MODEL_EXTRA_BODY,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    OPENAI_MODEL,
    OPENAI_TEMPERATURE,
    PROMPT_PATH,
)

log = logging.getLogger("rewriter")
_client = AsyncOpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)

SKIP = "SKIP"

# Сколько ждать при упоре в лимит частоты запросов, по попыткам.
RATE_LIMIT_WAITS = (20, 45, 90, 150)
# Столько же при перегрузке сервера провайдера — она обычно проходит быстрее.
OVERLOAD_WAITS = (10, 25, 50, 90)

# Просим модель уложиться с запасом: она стабильно превышает названную длину
# на 10-20%, а обрезка режет посреди мысли.
LENGTH_MARGIN = 0.85

_supports_temperature = True


def _is_rate_limit(error: Exception) -> bool:
    text = str(error).lower()
    return "429" in text or "too many requests" in text or "rate limit" in text


def _is_overloaded(error: Exception) -> bool:
    """Сервер провайдера временно не тянет: перегрузка или слишком долгий ответ."""
    text = str(error).lower()
    return any(s in text for s in ("529", "503", "overload", "timeout", "timed out"))


def _set_supports_temperature(value: bool) -> None:
    global _supports_temperature
    _supports_temperature = value


def _system_prompt(max_chars: int) -> str:
    raw = PROMPT_PATH.read_text(encoding="utf-8")
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S).strip()
    return raw.replace("{max_chars}", str(max_chars))


def _clean(text: str) -> str:
    # рассуждающие модели возвращают ход мыслей перед ответом — он нам не нужен
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.sub(r"^\s*<think>.*", "", text, flags=re.S | re.I)
    text = text.strip()
    # модель иногда оборачивает ответ в ``` или кавычки
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    if len(text) > 1 and text[0] in "«\"'" and text[-1] in "»\"'":
        text = text[1:-1].strip()
    return text


async def rewrite(
    source_text: str, max_chars: int, retries: int = 4, model: str | None = None
) -> str | None:
    """Возвращает переписанный текст или None, если пост надо пропустить."""
    model = model or OPENAI_MODEL
    # в промпт идёт цель с запасом, а обрезаем всё равно по настоящему лимиту
    system = _system_prompt(int(max_chars * LENGTH_MARGIN))
    user = f"Исходный пост:\n\n---\n{source_text}\n---"

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            kwargs = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            # часть моделей (o-series и новее) не принимает temperature
            if _supports_temperature:
                kwargs["temperature"] = OPENAI_TEMPERATURE
            if MODEL_EXTRA_BODY:
                kwargs["extra_body"] = MODEL_EXTRA_BODY
            resp = await _client.chat.completions.create(**kwargs)
            text = _clean(resp.choices[0].message.content or "")
            if not text or text.upper().strip(".!") == SKIP:
                return None
            if len(text) > max_chars:
                log.warning("Ответ длиннее лимита (%d > %d), обрезаю", len(text), max_chars)
                text = _truncate(text, max_chars)
            return text
        except Exception as e:  # сеть, лимиты, 5xx
            last_err = e
            if _supports_temperature and "temperature" in str(e):
                log.info("Модель %s не принимает temperature, отключаю параметр", model)
                _set_supports_temperature(False)
                continue
            # У бесплатного доступа NVIDIA жёсткий лимит по частоте: пары секунд мало,
            # ждать нужно десятками секунд, иначе все попытки сгорают впустую.
            if _is_rate_limit(e):
                wait = RATE_LIMIT_WAITS[min(attempt - 1, len(RATE_LIMIT_WAITS) - 1)]
                log.warning(
                    "Лимит запросов (попытка %d/%d) — жду %d c", attempt, retries, wait
                )
            elif _is_overloaded(e):
                # у бесплатного доступа модели периодически отвечают 529 или подвисают
                wait = OVERLOAD_WAITS[min(attempt - 1, len(OVERLOAD_WAITS) - 1)]
                log.warning(
                    "Сервер модели перегружен (попытка %d/%d) — жду %d c",
                    attempt, retries, wait,
                )
            else:
                wait = 2 ** attempt
                log.warning(
                    "Ошибка модели (попытка %d/%d): %s — жду %d c", attempt, retries, e, wait
                )
            await asyncio.sleep(wait)

    log.error("Рерайт не удался: %s", last_err)
    raise last_err


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    # режем по границе абзаца или предложения, а не посреди слова
    for sep in ("\n\n", ". ", " "):
        idx = cut.rfind(sep)
        if idx > limit * 0.6:
            return cut[: idx + (1 if sep == ". " else 0)].rstrip() + "…"
    return cut.rstrip() + "…"
