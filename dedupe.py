"""Защита от повторов: сверяет новый пост с тем, что уже вышло в твоём канале.

Сравнение идёт по смыслу, а не по буквам: после рерайта текст выглядит иначе,
чем оригинал, поэтому посимвольное сравнение такие повторы не ловит. Для каждого
поста считается эмбеддинг, повтором считается косинусная близость выше порога.

Учитываются два источника:
  * посты твоего канала за последние DEDUP_HOURS часов — включая те, что ты
    опубликовал руками или из другого инструмента;
  * исходники постов, которые агент уже взял в работу за это же время, — чтобы два
    похожих поста из разных каналов-источников не прошли один за другим.
"""
import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from openai import AsyncOpenAI

import state
from config import (
    DEDUP_EMBED_MODEL,
    DEDUP_HOURS,
    DEDUP_MAX_SCAN,
    DEDUP_REFRESH,
    DEDUP_THRESHOLD,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    TARGET_CHANNEL,
)

log = logging.getLogger("dedupe")
_client = AsyncOpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)

EMBED_INPUT_LIMIT = 6000  # символов, дальше смысла добавляется мало


@dataclass
class DuplicateCheck:
    is_duplicate: bool
    score: float
    match_preview: str
    vector: list[float] | None  # эмбеддинг проверяемого текста, чтобы не считать дважды


def normalize(text: str) -> str:
    """Убирает то, что не несёт смысла: ссылки, хэштеги, разметку, эмодзи."""
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`~\[\]()]", " ", text)
    text = re.sub(r"#\w+", " ", text)
    text = re.sub(r"[^\w\s.,!?%-]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip().lower()


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def jaccard(a: str, b: str, n: int = 3) -> float:
    """Запасной вариант, если эмбеддинги недоступны: пересечение словесных n-грамм."""
    def shingles(s: str) -> set:
        words = s.split()
        if len(words) < n:
            return set(words)
        return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}

    sa, sb = shingles(a), shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


class DuplicateGuard:
    def __init__(self) -> None:
        self._last_scan = 0.0
        self._embeddings_ok = True
        self._embed_extra: dict = {}

    async def embed(self, text: str) -> list[float] | None:
        if not self._embeddings_ok:
            return None
        chunk = text[:EMBED_INPUT_LIMIT]
        try:
            return await self._embed_call(chunk)
        except Exception as e:
            # Эмбеддинги NVIDIA требуют input_type, которого нет у OpenAI. Без него
            # ответ бывает и понятной ошибкой, и глухим 500 — поэтому пробуем всегда.
            if not self._embed_extra:
                log.info("Повторяю запрос эмбеддинга с input_type")
                self._embed_extra = {"input_type": "query", "truncate": "END"}
                try:
                    return await self._embed_call(chunk)
                except Exception as e2:
                    e = e2
            log.warning("Эмбеддинг не посчитался (%s) — сравниваю по словам", e)
            self._embeddings_ok = False
            return None

    async def _embed_call(self, text: str) -> list[float]:
        kwargs = {"model": DEDUP_EMBED_MODEL, "input": text}
        if self._embed_extra:
            kwargs["extra_body"] = self._embed_extra
        resp = await _client.embeddings.create(**kwargs)
        return list(resp.data[0].embedding)

    def due_for_scan(self) -> bool:
        """Пора ли перечитывать свой канал (не чаще раза в DEDUP_REFRESH секунд)."""
        if time.time() - self._last_scan < DEDUP_REFRESH:
            return False
        self._last_scan = time.time()
        return True

    async def scan_posts(self, posts) -> None:
        """Считает отпечатки постам своего канала. posts: (id, текст, время)."""
        scanned = new = 0
        for post_id, text, ts in posts:
            scanned += 1
            text = normalize(text or "")
            if len(text) < 30:
                continue
            key = f"t{post_id}"
            if state.get_vector(key) is not None:
                continue
            vec = await self.embed(text)
            # Даже без вектора запись нужна: по её тексту работает запасное сравнение
            # по словам. Иначе при сбое эмбеддингов защита остаётся вообще без данных.
            state.save_vector(key, vec or [], text, ts=ts)
            new += 1

        log.info(
            "Просмотрел свой канал за %d ч: %d постов, %d новых отпечатков",
            DEDUP_HOURS, scanned, new,
        )
        state.purge_vectors(time.time() - DEDUP_HOURS * 3600 * 2)

    async def scan_target(self, client) -> None:
        """Вариант для личного аккаунта: читает свой канал через Telethon."""
        if not self.due_for_scan():
            return
        cutoff = datetime.now(timezone.utc) - timedelta(hours=DEDUP_HOURS)
        posts = []
        try:
            async for msg in client.iter_messages(TARGET_CHANNEL, limit=DEDUP_MAX_SCAN):
                if msg.date < cutoff:
                    break
                posts.append((msg.id, msg.text or "", msg.date.timestamp()))
        except Exception as e:
            log.warning("Не удалось прочитать свой канал (%s) — сверяю только по своей базе", e)
            return
        await self.scan_posts(posts)

    async def check(self, text: str) -> DuplicateCheck:
        """Похож ли текст на что-то опубликованное за последние DEDUP_HOURS часов."""
        norm = normalize(text)
        since = time.time() - DEDUP_HOURS * 3600
        known = state.recent_vectors(since)

        vec = await self.embed(norm)
        best, preview = 0.0, ""

        if vec is not None:
            for _key, prev, other in known:
                # у записей, сделанных при сбое эмбеддингов, вектора нет — сверяем словами
                score = cosine(vec, other) if other else jaccard(norm, prev)
                if score > best:
                    best, preview = score, prev
        else:
            # запасной путь: сравнение по словам, порог выше — ловит близкие копии
            for _key, prev, _other in known:
                score = jaccard(norm, prev)
                if score > best:
                    best, preview = score, prev
            return DuplicateCheck(best >= 0.6, best, preview, None)

        return DuplicateCheck(best >= DEDUP_THRESHOLD, best, preview, vec)

    def remember(self, key: str, vec: list[float] | None, text: str) -> None:
        """Запоминает пост, взятый в работу, — до того как он появится в канале.

        Сохраняем и когда вектора нет: тогда повтор поймает сравнение по словам.
        """
        state.save_vector(key, vec or [], normalize(text))


guard = DuplicateGuard()
