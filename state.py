"""Учёт уже обработанных постов, чтобы не публиковать одно и то же дважды."""
import sqlite3
import time
from array import array
from typing import Optional

from config import DB_PATH

_conn: Optional[sqlite3.Connection] = None


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(DB_PATH)
        _conn.execute(
            """CREATE TABLE IF NOT EXISTS posted (
                   source_chat INTEGER NOT NULL,
                   source_id   INTEGER NOT NULL,
                   target_id   INTEGER,
                   status      TEXT,
                   ts          REAL,
                   PRIMARY KEY (source_chat, source_id)
               )"""
        )
        # смысловые «отпечатки» постов для поиска повторов
        _conn.execute(
            """CREATE TABLE IF NOT EXISTS vectors (
                   key     TEXT PRIMARY KEY,
                   ts      REAL NOT NULL,
                   preview TEXT,
                   vec     BLOB NOT NULL
               )"""
        )
        _conn.execute("CREATE INDEX IF NOT EXISTS vectors_ts ON vectors (ts)")
        _conn.commit()
    return _conn


def seen(source_chat: int, source_id: int) -> bool:
    """Обработан ли уже этот пост.

    Записи со статусом error не в счёт: публикация сорвалась по временной причине
    (сеть, перегрузка Telegram), и следующий прогон должен попробовать снова —
    иначе пост потерян навсегда.
    """
    row = _db().execute(
        "SELECT status FROM posted WHERE source_chat = ? AND source_id = ?",
        (source_chat, source_id),
    ).fetchone()
    return row is not None and row[0] != "error"


def mark(source_chat: int, source_ids, status: str, target_id: Optional[int] = None) -> None:
    """status: queued | published | skipped | duplicate | error | dry_run"""
    now = time.time()
    _db().executemany(
        "INSERT OR REPLACE INTO posted (source_chat, source_id, target_id, status, ts)"
        " VALUES (?, ?, ?, ?, ?)",
        [(source_chat, sid, target_id, status, now) for sid in source_ids],
    )
    _db().commit()


# --- смысловые отпечатки постов (для дедупликации по содержанию) ---

def save_vector(key: str, vec: list[float], preview: str, ts: Optional[float] = None) -> None:
    _db().execute(
        "INSERT OR REPLACE INTO vectors (key, ts, preview, vec) VALUES (?, ?, ?, ?)",
        (key, ts if ts is not None else time.time(), preview[:200], array("f", vec).tobytes()),
    )
    _db().commit()


def get_vector(key: str) -> Optional[list[float]]:
    row = _db().execute("SELECT vec FROM vectors WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    return list(array("f", row[0]))


def recent_vectors(since_ts: float) -> list[tuple[str, str, list[float]]]:
    """Все отпечатки свежее since_ts: (key, preview, vector)."""
    rows = _db().execute(
        "SELECT key, preview, vec FROM vectors WHERE ts >= ? ORDER BY ts DESC", (since_ts,)
    ).fetchall()
    return [(key, preview or "", list(array("f", blob))) for key, preview, blob in rows]


def forget_vector(key: str) -> None:
    """Убирает отпечаток поста.

    Нужно, когда публикация сорвалась: отпечаток снимается заранее, до отправки,
    и без этого сбойный пост при повторе будет отброшен как собственный дубль.
    """
    _db().execute("DELETE FROM vectors WHERE key = ?", (key,))
    _db().commit()


def purge_vectors(before_ts: float) -> int:
    cur = _db().execute("DELETE FROM vectors WHERE ts < ?", (before_ts,))
    _db().commit()
    return cur.rowcount
