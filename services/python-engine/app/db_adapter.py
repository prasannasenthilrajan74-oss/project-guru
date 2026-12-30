"""Database adapter enabling seamless SQLite (local/tests) and Neon/PostgreSQL (production)."""
from __future__ import annotations

import atexit
import os
import queue
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Sequence

try:
    import psycopg
    from psycopg import IntegrityError as _PgIntegrityError
except ImportError:  # pragma: no cover - optional only if sqlite is used locally
    psycopg = None  # type: ignore[assignment]
    _PgIntegrityError = sqlite3.IntegrityError  # type: ignore[assignment,misc]

IntegrityError: tuple[type[BaseException], ...] = (
    (sqlite3.IntegrityError, _PgIntegrityError)
    if _PgIntegrityError is not sqlite3.IntegrityError
    else (sqlite3.IntegrityError,)
)

_RE_PRAGMA_TABLE = re.compile(r"^\s*PRAGMA\s+table_info\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*;?\s*$", re.IGNORECASE)
_RE_INSERT_OR_IGNORE = re.compile(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+", re.IGNORECASE)
_RE_ROWID = re.compile(r"\bORDER\s+BY\s+rowid\b", re.IGNORECASE)


def _normalize_pg_url(url: str) -> str:
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://") :]
    if "neon.tech" in cleaned and "sslmode=" not in cleaned:
        sep = "&" if "?" in cleaned else "?"
        cleaned = f"{cleaned}{sep}sslmode=require"
    return cleaned


def is_postgres_configured() -> bool:
    driver = os.getenv("DB_DRIVER", "").strip().lower()
    url = os.getenv("DATABASE_URL", "").strip().lower()
    if driver in {"postgres", "postgresql", "neon"}:
        return True
    if driver == "sqlite":
        return False
    return url.startswith("postgres://") or url.startswith("postgresql://")


def _qmark_to_pyformat(sql: str) -> str:
    """Replace SQLite `?` placeholders with psycopg `%s` outside single-quoted string literals."""
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "%" and not in_single:
            out.append("%%")
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def translate_sqlite_sql_to_postgres(sql: str) -> str:
    """Translate the small subset of SQLite-specific syntax used by BankIntel into PostgreSQL SQL."""
    stripped = sql.strip()
    upper = stripped.upper()
    if upper.startswith("PRAGMA JOURNAL_MODE") or upper.startswith("PRAGMA FOREIGN_KEYS"):
        return ""
    m_tbl = _RE_PRAGMA_TABLE.match(stripped)
    if m_tbl:
        tbl = m_tbl.group(1).lower()
        return (
            "SELECT ordinal_position - 1, column_name, data_type, "
            "CASE WHEN is_nullable = 'NO' THEN 1 ELSE 0 END, column_default, 0 "
            "FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name = '{tbl}' "
            "ORDER BY ordinal_position"
        )
    out = _RE_ROWID.sub("ORDER BY seq_id", sql)
    if _RE_INSERT_OR_IGNORE.match(out):
        out = _RE_INSERT_OR_IGNORE.sub("INSERT INTO ", out)
        if "ON CONFLICT" not in out.upper():
            out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    # On Postgres, promote SQLite 64-bit INTEGER columns to BIGINT (handles >₹2.14 Cr in paise)
    if upper.startswith("CREATE TABLE") or upper.startswith("ALTER TABLE"):
        out = re.sub(r"\bINTEGER\b", "BIGINT", out, flags=re.IGNORECASE)
    # On Postgres, add monotonic seq_id column to audit/users tables created via DDL
    if upper.startswith("CREATE TABLE IF NOT EXISTS LOCAL_AUDIT ") and "SEQ_ID" not in upper:
        out = out.rstrip().rstrip(")") + ", seq_id BIGSERIAL)"
    if upper.startswith("CREATE TABLE IF NOT EXISTS LOCAL_USERS ") and "SEQ_ID" not in upper:
        out = out.rstrip().rstrip(")") + ", seq_id BIGSERIAL)"
    return _qmark_to_pyformat(out)


class _PgRow:
    """sqlite3.Row-compatible wrapper supporting both integer indexing and column-name lookup."""

    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols: list[str], vals: tuple[Any, ...]) -> None:
        self._cols = cols
        self._vals = vals
        self._map = {c: v for c, v in zip(cols, vals)}

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return self._map[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(key, default)

    def keys(self) -> list[str]:
        return list(self._cols)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __contains__(self, key: object) -> bool:
        return key in self._map or key in self._vals

    def __repr__(self) -> str:
        return f"_PgRow({self._map!r})"


class _PgCursor:
    def __init__(self, cursor: Any, empty: bool = False) -> None:
        self._cur = cursor
        self._empty = empty
        self._cols: list[str] = (
            [desc.name for desc in cursor.description]
            if (not empty and cursor is not None and cursor.description)
            else []
        )

    @property
    def rowcount(self) -> int:
        return 0 if self._empty or self._cur is None else self._cur.rowcount

    def fetchone(self) -> _PgRow | None:
        if self._empty or self._cur is None:
            return None
        row = self._cur.fetchone()
        return _PgRow(self._cols, tuple(row)) if row is not None else None

    def fetchall(self) -> list[_PgRow]:
        if self._empty or self._cur is None:
            return []
        return [_PgRow(self._cols, tuple(r)) for r in self._cur.fetchall()]

    def __iter__(self) -> Iterator[_PgRow]:
        return iter(self.fetchall())


class _SimplePgPool:
    """Zero-dependency thread-safe LIFO connection pool for Neon/PostgreSQL (PgBouncer-safe)."""

    def __init__(self, db_url: str, max_size: int = 8, max_idle_seconds: float = 180.0) -> None:
        self._db_url = db_url
        self._max_size = max(1, max_size)
        self._max_idle_seconds = max_idle_seconds
        self._idle: queue.LifoQueue[tuple[Any, float]] = queue.LifoQueue(maxsize=self._max_size)

    def _new_conn(self) -> Any:
        # prepare_threshold=None disables server-side prepared statements (recommended for Neon -pooler / PgBouncer)
        return psycopg.connect(self._db_url, connect_timeout=15, prepare_threshold=None)

    def acquire(self) -> Any:
        now = time.monotonic()
        while True:
            try:
                conn, last_used = self._idle.get_nowait()
            except queue.Empty:
                return self._new_conn()
            if getattr(conn, "closed", False) or getattr(conn, "broken", False) or (now - last_used > self._max_idle_seconds):
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            return conn

    def release(self, conn: Any) -> None:
        if getattr(conn, "closed", False) or getattr(conn, "broken", False):
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            # Ensure no lingering open transaction before returning connection to pool
            info = getattr(conn, "info", None)
            if info is not None and getattr(info, "transaction_status", 0) != 0:
                conn.rollback()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            self._idle.put_nowait((conn, time.monotonic()))
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def close_all(self) -> None:
        while True:
            try:
                conn, _ = self._idle.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass


_POOLS_LOCK = threading.Lock()
_PG_POOLS: dict[str, _SimplePgPool] = {}


def _get_pg_pool(db_url: str) -> _SimplePgPool:
    with _POOLS_LOCK:
        pool = _PG_POOLS.get(db_url)
        if pool is None:
            max_size = max(1, int(os.getenv("DB_POOL_MAX_SIZE", "8")))
            pool = _SimplePgPool(db_url, max_size=max_size)
            _PG_POOLS[db_url] = pool
        return pool


def close_all_pg_pools() -> None:
    with _POOLS_LOCK:
        pools = list(_PG_POOLS.values())
        _PG_POOLS.clear()
    for pool in pools:
        pool.close_all()


atexit.register(close_all_pg_pools)


class _PgConnectionWrapper:
    """Context-manager wrapper matching sqlite3.Connection's commit/rollback/execute contract."""

    def __init__(self, conn: Any, pool: _SimplePgPool | None = None) -> None:
        self._conn = conn
        self._pool = pool
        self._released = False

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _PgCursor:
        translated = translate_sqlite_sql_to_postgres(sql)
        if not translated:
            return _PgCursor(None, empty=True)
        cur = self._conn.cursor()
        if params:
            cur.execute(translated, tuple(params))
        else:
            cur.execute(translated)
        return _PgCursor(cur)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        if self._pool is not None:
            self._pool.release(self._conn)
        else:
            self._conn.close()

    def __enter__(self) -> "_PgConnectionWrapper":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass
        finally:
            self.close()


def connect_db(sqlite_path: Path) -> Any:
    """Return a pooled Neon/PostgreSQL connection if DATABASE_URL is configured, else local SQLite."""
    if is_postgres_configured():
        if psycopg is None:
            raise RuntimeError("psycopg[binary] is required for Neon/PostgreSQL connections.")
        db_url = _normalize_pg_url(os.getenv("DATABASE_URL", ""))
        if not db_url:
            raise RuntimeError("DATABASE_URL must be set when DB_DRIVER=postgres.")
        pool = _get_pg_pool(db_url)
        conn = pool.acquire()
        return _PgConnectionWrapper(conn, pool=pool)

    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(sqlite_path, timeout=15.0)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    return db
