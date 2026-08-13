"""Общая обработка поста: фильтры -> проверка на повтор -> рерайт -> лимиты.

Не знает, откуда взялся пост и куда поедет. Этим пользуются оба способа работы:
чтение через веб-версию канала (run_web.py) и через личный аккаунт (main.py).
"""
import logging
import re
from dataclasses import dataclass

from config import (
    ATTRIBUTION,
    ATTRIBUTION_TEMPLATE,
    CAPTION_LIMIT,
    DEDUP,
    DEDUP_HOURS,
    KEEP_LINKS,
    MIN_TEXT_LEN,
    OWN_HASHTAG,
    QUIET_LOG,
    SKIP_RE,
    TEXT_LIMIT,
)
import numbers_ru
from dedupe import guard
from rewriter import rewrite

log = logging.getLogger("pipeline")

# причины, по которым пост не пойдёт в канал
SKIPPED = "skipped"
DUPLICATE = "duplicate"
ERROR = "error"


@dataclass
class Prepared:
    text: str
    vector: list[float] | None  # смысловой отпечаток исходника, чтобы не считать дважды


def strip_source_tags(text: str, channel: str) -> str:
    """Убирает хэштег с именем канала-источника (#ClaudeNews у claudenews).

    Модель такие хэштеги регулярно оставляет, даже когда промпт просит их убрать,
    а публиковать чужую подпись в своём канале незачем.
    """
    name = re.sub(r"[^a-z0-9]", "", str(channel).lower())
    if not name:
        return text

    def drop(match: re.Match) -> str:
        tag = re.sub(r"[^a-z0-9]", "", match.group(1).lower())
        return "" if tag == name else match.group(0)

    text = re.sub(r"#(\w+)", drop, text)
    return re.sub(r"[ \t]+\n", "\n", text).strip()


def strip_links(text: str) -> str:
    """Убирает ссылки и строки со ссылкой на источник.

    Промпт просит их не ставить, но модель регулярно тащит их из исходника.
    """
    # [подпись](адрес) -> подпись, но строка вида «Источник: [сайт](адрес)» — целиком прочь
    text = re.sub(
        r"^\s*(?:источник|подробнее|подробности|читать|оригинал)\b.*$",
        "",
        text,
        flags=re.M | re.IGNORECASE,
    )
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)", r"\1", text)
    text = re.sub(r"<a[^>]*>(.*?)</a>", r"\1", text, flags=re.S | re.IGNORECASE)
    text = re.sub(r"(?:https?://|www\.)\S+", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def add_own_hashtag(text: str) -> str:
    """Дописывает хэштег канала в конец, если модель его ещё не поставила."""
    if not OWN_HASHTAG:
        return text
    if re.search(rf"{re.escape(OWN_HASHTAG)}\b", text, flags=re.IGNORECASE):
        return text
    return f"{text.rstrip()}\n\n{OWN_HASHTAG}"


def hide(value) -> str:
    """При публичных логах прячет то, по чему можно опознать каналы и посты."""
    return "<скрыто>" if QUIET_LOG else str(value)


async def prepare(
    tag: str, source_text: str, has_media: bool, link: str | None,
    max_len: int | None = None,
):
    """Готовит текст поста к публикации.

    Возвращает (Prepared, None) либо (None, причина): SKIPPED, DUPLICATE или ERROR.
    """
    source_text = (source_text or "").strip()

    if not source_text and not has_media:
        return None, SKIPPED
    if MIN_TEXT_LEN and len(source_text) < MIN_TEXT_LEN:
        log.info("%s короче %d символов, пропускаю", tag, MIN_TEXT_LEN)
        return None, SKIPPED
    if SKIP_RE and source_text and SKIP_RE.search(source_text):
        log.info("%s попал под SKIP_PATTERNS, пропускаю", tag)
        return None, SKIPPED

    # не публикуем то, что по смыслу уже выходило в канале за последние часы
    vector = None
    if DEDUP and source_text:
        dup = await guard.check(source_text)
        if dup.is_duplicate:
            log.info(
                "%s повтор (близость %.2f) того, что было за %d ч: «%s…» — пропускаю",
                tag, dup.score, DEDUP_HOURS, hide(dup.match_preview[:60]),
            )
            return None, DUPLICATE
        log.info("%s на повтор не похож (максимум %.2f)", tag, dup.score)
        vector = dup.vector

    suffix = ATTRIBUTION_TEMPLATE.format(link=link) if (ATTRIBUTION and link) else ""
    hashtag = f"\n\n{OWN_HASHTAG}" if OWN_HASHTAG else ""
    # место под подпись и хэштег резервируем заранее, иначе пост вылезет за лимит
    base = max_len or (CAPTION_LIMIT if has_media else TEXT_LIMIT)
    limit = base - len(suffix) - len(hashtag)

    if not source_text:
        # медиа без подписи — переносим как есть, переписывать нечего
        return Prepared((suffix + hashtag).strip(), None), None

    try:
        rewritten = await rewrite(source_text, limit)
    except Exception as e:
        log.error("%s рерайт упал: %s", tag, e)
        return None, ERROR
    if rewritten is None:
        log.info("%s модель вернула SKIP, пропускаю", tag)
        return None, SKIPPED

    if not KEEP_LINKS:
        rewritten = strip_links(rewritten)

    # модели любят писать «ста пятидесяти» там, где в оригинале было «150»
    restored = numbers_ru.to_digits(rewritten, numbers_ru.numbers_in(source_text))
    if restored != rewritten:
        log.info("%s числа прописью вернул в цифры", tag)
        rewritten = restored

    return Prepared(add_own_hashtag(rewritten + suffix), vector), None
