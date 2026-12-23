from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import local_gateway
from app.models import ExtractedTransaction


def _insert_statement(db: sqlite3.Connection, owner_id: str, company_id: str, filename: str, amount: int) -> str:
    statement_id = str(uuid.uuid4())
    transaction = ExtractedTransaction(
        page_number=1,
        row_index=1,
        txn_date="2026-01-05",
        description_raw="ACME TEST PAYMENT",
        description_masked="ACME TEST PAYMENT",
        debit_paise=amount,
        balance_paise=100_000 - amount,
    )
    payload = {
        "id": statement_id,
        "filename": filename,
        "extraction": {
            "transactions": [transaction.model_dump()],
            "bank_metadata": {"bank_name": "Test Bank", "account_number_masked": "****1234"},
        },
    }
    db.execute(
        "INSERT INTO local_statements (id,owner_id,filename,created_at,payload,company_id) VALUES (?,?,?,?,?,?)",
        (statement_id, owner_id, filename, datetime.now(timezone.utc).isoformat(), json.dumps(payload), company_id),
    )
    return statement_id


def _client_for(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_ACCOUNTS", "true")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "rbac.sqlite")
    local_gateway.initialize_local_gateway()
    with local_gateway._connect() as db:
        db.execute("INSERT INTO local_companies VALUES (?,?,?,?)", ("company-b", "Second Company", "active", datetime.now(timezone.utc).isoformat()))
        db.execute("INSERT INTO local_users (id,email,name,role,password_hash,company_id,status) VALUES (?,?,?,?,?,?,?)", ("user-b", "b@example.test", "User B", "user", "unused", "company-b", "active"))
        expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        for license_id, user_id, company_id in [("license-b", "user-b", "company-b")]:
            db.execute("INSERT INTO local_licenses (id,company_id,user_id,key_hash,key_last4,status,expires_at) VALUES (?,?,?,?,?,?,?)", (license_id, company_id, user_id, license_id, "1234", "active", expires))
        first = _insert_statement(db, "user-local", "company-demo", "january.pdf", 1_000)
        second = _insert_statement(db, "user-local", "company-demo", "february.pdf", 2_000)
        foreign = _insert_statement(db, "user-b", "company-b", "other-company.pdf", 3_000)

    app = FastAPI()
    app.include_router(local_gateway.router)
    client = TestClient(app)
    customer = local_gateway._make_token({"id": "user-local", "role": "user"})
    admin = local_gateway._make_token({"id": "admin-local", "role": "admin"})
    return client, customer, admin, (first, second, foreign)


def test_combined_analysis_accepts_multiple_same_company_files(tmp_path, monkeypatch) -> None:
    client, customer, _, statement_ids = _client_for(tmp_path, monkeypatch)
    response = client.post("/local/analyses", headers={"Authorization": f"Bearer {customer}"}, json={"statement_ids": statement_ids[:2]})

    assert response.status_code == 200
    result = response.json()
    assert result["document_count"] == 2
    assert result["analysis"]["transaction_count"] == 2
    assert result["analysis"]["total_debits_paise"] == 3_000
    assert result["analysis"]["balance_reconciliation_available"] is False
    assert len(client.get("/local/analyses", headers={"Authorization": f"Bearer {customer}"}).json()) == 1
    pdf = client.get(f"/local/analyses/{result['id']}/report?format=pdf", headers={"Authorization": f"Bearer {customer}"})
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"


def test_combined_analysis_rejects_cross_company_files_even_for_admin(tmp_path, monkeypatch) -> None:
    client, customer, admin, statement_ids = _client_for(tmp_path, monkeypatch)
    response = client.post("/local/analyses", headers={"Authorization": f"Bearer {admin}"}, json={"statement_ids": [statement_ids[0], statement_ids[2]]})

    assert response.status_code == 403
    customer_response = client.post("/local/analyses", headers={"Authorization": f"Bearer {customer}"}, json={"statement_ids": [statement_ids[0], statement_ids[2]]})
    assert customer_response.status_code == 403


def test_combined_analysis_requires_at_least_two_documents(tmp_path, monkeypatch) -> None:
    client, customer, _, statement_ids = _client_for(tmp_path, monkeypatch)
    response = client.post("/local/analyses", headers={"Authorization": f"Bearer {customer}"}, json={"statement_ids": [statement_ids[0]]})

    assert response.status_code == 422
