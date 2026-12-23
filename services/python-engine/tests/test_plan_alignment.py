from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pymupdf as fitz
from fastapi.testclient import TestClient

from app import local_gateway
from app.ai.privacy_gateway import AnthropicClaudeProvider, ConstrainedLocalProvider, PrivacyGateway
from app.main import app


def _sample_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(
        [
            "HDFC BANK LIMITED - ACCOUNT STATEMENT",
            "Account Holder: Priya Traders",
            "Account Number: 50200012341111",
            "IFSC Code: HDFC0000123",
            "Statement Period: 2026-01-01 to 2026-01-31",
            "Opening Balance: INR 100,000.00",
            "Closing Balance: INR 90,000.00",
            "2026-01-10 | VENDOR PAYMENT | 10000.00 | 0.00 | 90000.00",
        ]
    ):
        page.insert_text((40, 50 + i * 16), line, fontsize=9)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_ai_provider_uses_anthropic_claude_exclusively(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "should-be-ignored")
    gw_no_key = PrivacyGateway()
    assert isinstance(gw_no_key.provider, ConstrainedLocalProvider)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-123")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")
    gw = PrivacyGateway()
    assert isinstance(gw.provider, AnthropicClaudeProvider)
    assert gw.provider.name == "anthropic_claude"
    assert gw.provider.model == "claude-sonnet-4-5-20250929"


def test_no_demo_accounts_seeded_by_default_and_bootstrap_admin(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_DEMO_ACCOUNTS", raising=False)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "owner@acme-fin.in")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "StrongAdminPass!2026")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "clean_prod.sqlite")
    local_gateway.initialize_local_gateway()

    with local_gateway._connect() as db:
        emails = [r["email"] for r in db.execute("SELECT email FROM local_users").fetchall()]
    assert "admin@bankintel.local" not in emails
    assert "user@bankintel.local" not in emails
    assert emails == ["owner@acme-fin.in"]


def test_trial_limit_is_three_and_annual_subscription_has_zero_per_op_charge(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_ACCOUNTS", "true")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "billing_sub.sqlite")
    local_gateway.initialize_local_gateway()
    if not any(getattr(r, "path", "").startswith("/local") for r in app.routes):
        app.include_router(local_gateway.router)
    client = TestClient(app)

    login = client.post("/local/login", json={"email": "user@bankintel.local", "password": "UserDemo123!"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['token']}"}

    bill = client.get("/local/billing", headers=headers).json()
    assert bill["mode"] == "annual_subscription"
    assert bill["operations_limit"] == 3
    assert bill["retention_days"] == 7

    upload = client.post(
        "/local/statements",
        headers=headers,
        files={"file": ("sub.pdf", _sample_pdf(), "application/pdf")},
    )
    assert upload.status_code == 200
    stmt_id = upload.json()["id"]
    analyze = client.post(f"/local/statements/{stmt_id}/analyze", headers=headers, json={"include_ai_insights": False})
    assert analyze.status_code == 200

    with local_gateway._connect() as db:
        row = db.execute("SELECT operation_cost_paise FROM local_statements WHERE id=?", (stmt_id,)).fetchone()
    assert row["operation_cost_paise"] == 0


def test_expired_license_allows_read_only_report_access(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_ACCOUNTS", "true")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "expired_ro.sqlite")
    local_gateway.initialize_local_gateway()
    if not any(getattr(r, "path", "").startswith("/local") for r in app.routes):
        app.include_router(local_gateway.router)
    client = TestClient(app)

    login = client.post("/local/login", json={"email": "user@bankintel.local", "password": "UserDemo123!"})
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    stmt_id = client.post(
        "/local/statements",
        headers=headers,
        files={"file": ("saved.pdf", _sample_pdf(), "application/pdf")},
    ).json()["id"]
    assert client.post(f"/local/statements/{stmt_id}/analyze", headers=headers, json={"include_ai_insights": False}).status_code == 200

    # Expire the trial license
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with local_gateway._connect() as db:
        db.execute("UPDATE local_licenses SET expires_at=? WHERE user_id='user-local'", (past,))

    relogin = client.post("/local/login", json={"email": "user@bankintel.local", "password": "UserDemo123!"})
    assert relogin.status_code == 200
    assert relogin.json()["user"]["read_only"] is True
    ro_headers = {"Authorization": f"Bearer {relogin.json()['token']}"}

    # Existing report remains readable & downloadable
    assert client.get("/local/statements", headers=ro_headers).status_code == 200
    assert client.get(f"/local/statements/{stmt_id}/report?format=pdf", headers=ro_headers).status_code == 200

    # New uploads and analyses are blocked cleanly with 403
    blocked_upload = client.post(
        "/local/statements",
        headers=ro_headers,
        files={"file": ("blocked.pdf", _sample_pdf(), "application/pdf")},
    )
    assert blocked_upload.status_code == 403
    assert "read-only" in blocked_upload.text.lower()


def test_topup_idempotency_prevents_double_crediting(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_ACCOUNTS", "true")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "topup_idem.sqlite")
    local_gateway.initialize_local_gateway()
    if not any(getattr(r, "path", "").startswith("/local") for r in app.routes):
        app.include_router(local_gateway.router)
    client = TestClient(app)

    tok = client.post("/local/login", json={"email": "user@bankintel.local", "password": "UserDemo123!"}).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    first = client.post(
        "/local/billing/topup",
        headers=headers,
        json={"amount_paise": 50000, "razorpay_payment_id": "pay_idem_001"},
    )
    assert first.status_code == 200
    bal1 = first.json()["credit_balance_paise"]

    second = client.post(
        "/local/billing/topup",
        headers=headers,
        json={"amount_paise": 50000, "razorpay_payment_id": "pay_idem_001"},
    )
    assert second.status_code == 200
    assert second.json()["duplicate_payment"] is True
    assert second.json()["credit_balance_paise"] == bal1
