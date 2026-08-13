"""Конфигурация агента: читается из .env один раз при импорте."""
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from telethon.sessions import StringSession

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _req(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise SystemExit(f"В .env не задан обязательный параметр {name}")
    return val


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default) or default)


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, default) or default)


def _bool(name: str, default: bool = False) -> bool:
    return (os.getenv(name) or str(int(default))).strip().lower() in ("1", "true", "yes", "on")


def _channel(raw: str):
    """Приводит @name / t.me/name / -100123 к виду, который понимает Telethon."""
    raw = raw.strip()
    raw = re.sub(r"^(https?://)?(www\.)?(t\.me|telegram\.me)/", "", raw, flags=re.I)
    raw = raw.removeprefix("s/").removeprefix("@")
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


# Токен бота от @BotFather — основной способ публикации (run_web.py).
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# api_id/api_hash нужны только второму способу — работе через личный аккаунт (main.py).
# Для веб-версии плюс бота они не требуются, поэтому необязательны.
API_ID = int(os.getenv("TG_API_ID") or 0)
API_HASH = os.getenv("TG_API_HASH", "").strip()
# Сессия. В CI файл .session не сохранить между запусками, поэтому там она передаётся
# строкой через секрет TG_SESSION_STRING. Локально — обычный файл agent.session.
# Пустой TG_SESSION без строки = сессия в памяти (используется тестами).
_session_string = os.getenv("TG_SESSION_STRING", "").strip()
if _session_string:
    try:
        SESSION = StringSession(_session_string)
    except Exception as e:
        raise SystemExit(
            f"TG_SESSION_STRING не читается ({e}). Строка скопирована не целиком "
            "или испорчена — сгенерируй заново: python make_session.py"
        )
else:
    SESSION = os.getenv("TG_SESSION", "agent").strip() or None

SOURCE_CHANNELS = [_channel(c) for c in _req("SOURCE_CHANNELS").split(",") if c.strip()]
TARGET_CHANNEL = _channel(_req("TARGET_CHANNEL"))

OPENAI_API_KEY = _req("OPENAI_API_KEY")
# Адрес API. Пусто = сам OpenAI. Сюда же подставляется любой OpenAI-совместимый
# провайдер: реселлер, GigaChat, YandexGPT, локальная модель через Ollama.
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "").strip() or None
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip()
# Дополнительные параметры запроса в виде JSON — то, чего нет в стандартном OpenAI API.
# Например, отключить режим рассуждений у Qwen3:
#   MODEL_EXTRA_BODY={"chat_template_kwargs": {"thinking": false}}
try:
    MODEL_EXTRA_BODY = json.loads(os.getenv("MODEL_EXTRA_BODY") or "{}")
except json.JSONDecodeError as e:
    raise SystemExit(f"MODEL_EXTRA_BODY — не JSON ({e}). Пример: {{\"key\": \"value\"}}")
OPENAI_TEMPERATURE = _float("OPENAI_TEMPERATURE", 0.7)

# Публичные логи (GitHub Actions в открытом репозитории): не писать в лог названия
# каналов и тексты постов, чтобы связка «источник -> мой канал» не была видна всем.
QUIET_LOG = _bool("QUIET_LOG", False)

DEDUP = _bool("DEDUP", True)
DEDUP_HOURS = _int("DEDUP_HOURS", 5)
DEDUP_THRESHOLD = _float("DEDUP_THRESHOLD", 0.86)
DEDUP_EMBED_MODEL = os.getenv("DEDUP_EMBED_MODEL", "text-embedding-3-small").strip()
DEDUP_MAX_SCAN = _int("DEDUP_MAX_SCAN", 100)
DEDUP_REFRESH = _int("DEDUP_REFRESH", 300)

# Разовый прогон (GitHub Actions): за какой период забирать посты и сколько максимум
# публиковать за один запуск. Окно берётся с запасом к интервалу расписания —
# повторы отсекаются базой и проверкой на дубли.
POLL_LOOKBACK = _int("POLL_LOOKBACK", 90)  # минут
POLL_MAX_POSTS = _int("POLL_MAX_POSTS", 10)

PUBLISH_DELAY = _int("PUBLISH_DELAY", 0)
MIN_INTERVAL = _int("MIN_INTERVAL", 5)
ALBUM_WAIT = _int("ALBUM_WAIT", 3)
MIN_TEXT_LEN = _int("MIN_TEXT_LEN", 0)
# Что делать, когда пост с картинкой длиннее 1024 символов — лимита подписи в Telegram.
#   0 — держать пост в пределах 1024, всё одним сообщением с картинкой (по умолчанию);
#   1 — картинка отдельным сообщением, следом полный текст до 4096 символов.
SPLIT_LONG_POSTS = _bool("SPLIT_LONG_POSTS", False)

# Свой хэштег в конце каждого поста, например #ClaudeDaily. Пусто — не добавлять.
# Ставится кодом, а не моделью: так он не потеряется и не задвоится.
OWN_HASHTAG = os.getenv("OWN_HASHTAG", "").strip()

# Оставлять ли в посте ссылки и упоминания источника (1/0).
KEEP_LINKS = _bool("KEEP_LINKS", True)

ATTRIBUTION = _bool("ATTRIBUTION", True)
ATTRIBUTION_TEMPLATE = (os.getenv("ATTRIBUTION_TEMPLATE") or "\n\nИсточник: {link}").replace("\\n", "\n")
DRY_RUN = _bool("DRY_RUN", True)

_patterns = (os.getenv("SKIP_PATTERNS") or "").strip()
# регистр не важен, поэтому (?i) в самих паттернах писать не нужно
SKIP_RE = re.compile(_patterns, re.IGNORECASE) if _patterns else None

PROMPT_PATH = BASE_DIR / "prompt.md"
DB_PATH = BASE_DIR / "state.db"

# Лимиты Telegram
CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096
