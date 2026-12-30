from __future__ import annotations

from app.db_adapter import (
    _PgRow,
    _normalize_pg_url,
    is_postgres_configured,
    translate_sqlite_sql_to_postgres,
)


def test_normalize_neon_postgres_url():
    assert (
        _normalize_pg_url("postgres://user:pass@ep-cool-123.us-east-2.aws.neon.tech/neondb")
        == "postgresql://user:pass@ep-cool-123.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )
    assert (
        _normalize_pg_url("postgresql://user:pass@ep-cool.aws.neon.tech/neondb?sslmode=verify-full")
        == "postgresql://user:pass@ep-cool.aws.neon.tech/neondb?sslmode=verify-full"
    )


def test_is_postgres_configured_precedence(monkeypatch):
    monkeypatch.delenv("DB_DRIVER", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert is_postgres_configured() is False

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep.neon.tech/db")
    assert is_postgres_configured() is True

    monkeypatch.setenv("DB_DRIVER", "sqlite")
    assert is_postgres_configured() is False


def test_translate_sqlite_sql_to_postgres():
    assert translate_sqlite_sql_to_postgres("PRAGMA journal_mode=WAL") == ""
    assert translate_sqlite_sql_to_postgres("PRAGMA foreign_keys=ON") == ""
    assert "information_schema.columns" in translate_sqlite_sql_to_postgres("PRAGMA table_info(local_users)")

    ins = translate_sqlite_sql_to_postgres(
        "INSERT OR IGNORE INTO local_company_settings (company_id) VALUES (?)"
    )
    assert ins == "INSERT INTO local_company_settings (company_id) VALUES (%s) ON CONFLICT DO NOTHING"

    ddl = translate_sqlite_sql_to_postgres(
        "CREATE TABLE IF NOT EXISTS local_audit (id TEXT PRIMARY KEY, amount INTEGER, created_at TEXT)"
    )
    assert "BIGINT" in ddl and "seq_id BIGSERIAL" in ddl

    ordered = translate_sqlite_sql_to_postgres("SELECT entry_hash FROM local_audit ORDER BY rowid DESC LIMIT 1")
    assert "ORDER BY seq_id DESC" in ordered

    # Preserve literal '?' and escape literal '%' outside string literals
    q = translate_sqlite_sql_to_postgres("SELECT * FROM t WHERE a = '?' AND b LIKE '%foo%' AND c = ?")
    assert "a = '?'" in q
    assert "LIKE '%foo%'" in q
    assert q.endswith("AND c = %s")


def test_pg_row_supports_int_and_key_lookup():
    r = _PgRow(["id", "amount"], ("abc", 50000))
    assert r[0] == "abc"
    assert r["amount"] == 50000
    assert dict(r) == {"id": "abc", "amount": 50000}
    assert r.get("missing", 42) == 42


def test_simple_pg_pool_reuse_rollback_and_discard():
    from types import SimpleNamespace
    from app.db_adapter import _PgConnectionWrapper, _SimplePgPool

    created = []

    class FakeConn:
        def __init__(self):
            self.closed = False
            self.broken = False
            self.commits = 0
            self.rollbacks = 0
            self.info = SimpleNamespace(transaction_status=0)
            created.append(self)

        def commit(self):
            self.commits += 1
            self.info.transaction_status = 0

        def rollback(self):
            self.rollbacks += 1
            self.info.transaction_status = 0

        def close(self):
            self.closed = True

    pool = _SimplePgPool("postgresql://fake", max_size=2, max_idle_seconds=60.0)
    pool._new_conn = FakeConn  # type: ignore[method-assign]

    # Borrow & release via context manager -> reused on second acquire
    with _PgConnectionWrapper(pool.acquire(), pool=pool):
        pass
    assert len(created) == 1
    assert created[0].commits == 1
    assert created[0].closed is False

    c2 = pool.acquire()
    assert c2 is created[0]

    # Lingering open transaction gets rolled back before pooling
    c2.info.transaction_status = 1
    pool.release(c2)
    assert c2.rollbacks == 1

    # Broken connection is discarded & closed instead of reused
    c3 = pool.acquire()
    assert c3 is c2
    c3.broken = True
    pool.release(c3)
    assert c3.closed is True

    c4 = pool.acquire()
    assert c4 is not c3
    assert len(created) == 2
    pool.release(c4)
    pool.close_all()
    assert c4.closed is True
