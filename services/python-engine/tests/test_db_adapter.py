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
