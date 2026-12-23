from __future__ import annotations

import os
from fastapi.testclient import TestClient

from app import local_gateway
from app.main import app


def _setup_test_app(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("SEED_DEMO_ACCOUNTS", "true")
    monkeypatch.setattr(local_gateway, "DB_PATH", tmp_path / "prod_admin.sqlite")
    local_gateway._RATE_BUCKETS.clear()
    local_gateway._FAILED_LOGINS.clear()
    local_gateway.initialize_local_gateway()
    # Ensure local router is mounted on test app
    if not any(getattr(r, "path", "").startswith("/local") for r in app.routes):
        app.include_router(local_gateway.router)
    return TestClient(app)


def _login(client: TestClient, email: str, password: str, mfa_code: str | None = None, client_type: str = "web") -> dict:
    resp = client.post(
        "/local/login",
        json={"email": email, "password": password, "mfa_code": mfa_code, "client_type": client_type},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_admin_rbac_mfa_and_single_session(tmp_path, monkeypatch) -> None:
    client = _setup_test_app(tmp_path, monkeypatch)
    admin_login = _login(client, "admin@bankintel.local", "AdminDemo123!", client_type="web")
    admin_headers = {"Authorization": f"Bearer {admin_login['token']}"}

    # Verify security headers are present on responses
    health = client.get("/local/admin/health", headers=admin_headers)
    assert health.status_code == 200
    assert health.headers.get("x-content-type-options") == "nosniff"
    assert health.headers.get("x-frame-options") == "DENY"
    assert health.headers.get("cache-control") == "no-store"

    # Setup & verify TOTP MFA on admin account
    mfa_setup = client.post("/local/admin/mfa/setup", headers=admin_headers).json()
    code = local_gateway._totp_code(mfa_setup["secret"])
    verify = client.post("/local/admin/mfa/verify", headers=admin_headers, json={"code": code})
    assert verify.status_code == 200
    assert verify.json()["mfa_enabled"] is True

    # Login without MFA code must be rejected with MFA_REQUIRED
    no_mfa = client.post("/local/login", json={"email": "admin@bankintel.local", "password": "AdminDemo123!"})
    assert no_mfa.status_code == 401
    assert "MFA_REQUIRED" in no_mfa.text

    # Login on desktop with valid MFA code succeeds and evicts web session (single-session rule)
    desktop_login = _login(client, "admin@bankintel.local", "AdminDemo123!", mfa_code=code, client_type="desktop")
    assert desktop_login["replaced_previous_session"] is True
    old_session_check = client.get("/local/me", headers=admin_headers)
    assert old_session_check.status_code == 401


def test_company_pricing_override_ledger_and_gst_invoice(tmp_path, monkeypatch) -> None:
    client = _setup_test_app(tmp_path, monkeypatch)
    admin_tok = _login(client, "admin@bankintel.local", "AdminDemo123!")["token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    # Create company
    comp_resp = client.post(
        "/local/admin/companies",
        headers=h,
        json={"name": "Nova FinServe Pvt Ltd", "gstin": "29AAACN1234F1Z2", "billing_mode": "prepaid", "operation_price_paise": 20000},
    )
    assert comp_resp.status_code == 200
    cid = comp_resp.json()["id"]

    # Price override without reason must be rejected
    no_reason = client.patch(
        f"/local/admin/companies/{cid}",
        headers=h,
        json={"name": "Nova FinServe Pvt Ltd", "status": "active", "billing_mode": "prepaid", "operation_price_paise": 15000},
    )
    assert no_reason.status_code == 400

    # Price override with reason succeeds & records before/after audit
    with_reason = client.patch(
        f"/local/admin/companies/{cid}",
        headers=h,
        json={
            "name": "Nova FinServe Pvt Ltd",
            "status": "active",
            "gstin": "29AAACN1234F1Z2",
            "billing_mode": "prepaid",
            "operation_price_paise": 15000,
            "reason": "Annual volume discount approved",
        },
    )
    assert with_reason.status_code == 200
    assert with_reason.json()["operation_price_paise"] == 15000

    # Credit top-up creates ledger entry & GST invoice PDF
    topup = client.post(
        f"/local/admin/companies/{cid}/credits",
        headers=h,
        json={
            "entry_type": "topup",
            "amount_paise": 100000,
            "description": "Razorpay prepaid top-up",
            "reason": "Verified payment",
            "issue_gst_invoice": True,
            "razorpay_payment_id": "pay_test_12345",
        },
    )
    assert topup.status_code == 200
    inv_id = topup.json()["invoice"]["id"]
    assert topup.json()["invoice"]["total_paise"] == 118000  # 1000 + 18% GST

    inv_pdf = client.get(f"/local/admin/invoices/{inv_id}/pdf", headers=h)
    assert inv_pdf.status_code == 200
    assert inv_pdf.content[:4] == b"%PDF"


def test_license_lifecycle_transfer_and_two_person_archive(tmp_path, monkeypatch) -> None:
    client = _setup_test_app(tmp_path, monkeypatch)
    admin1 = _login(client, "admin@bankintel.local", "AdminDemo123!")["token"]
    admin2 = _login(client, "auditor@bankintel.local", "AuditorDemo123!")["token"]
    cust = _login(client, "user@bankintel.local", "UserDemo123!")["token"]
    h1 = {"Authorization": f"Bearer {admin1}"}
    h2 = {"Authorization": f"Bearer {admin2}"}
    hc = {"Authorization": f"Bearer {cust}"}

    # Customer uploads CSV statement & soft-deletes it to archive vault
    csv_bytes = (
        b"Date,Description,Debit,Credit,Balance\n"
        b"2026-01-05,AWS CLOUD SERVICES,15000.00,0.00,85000.00\n"
    )
    up = client.post(
        "/local/statements",
        headers=hc,
        files={"file": ("jan_stmt.csv", csv_bytes, "text/csv")},
        data={"folder_name": "FY26"},
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    # Admin1 inspects file with mandatory reason & edits bank profile
    insp = client.post(f"/local/admin/files/{sid}/inspect", headers=h1, json={"reason": "Verify bank profile metadata"})
    assert insp.status_code == 200

    edit_bp = client.patch(
        f"/local/admin/files/{sid}/bank-profile",
        headers=h1,
        json={"bank_name": "HDFC Bank", "ifsc_code": "HDFC0000123", "reason": "Corrected IFSC from statement header"},
    )
    assert edit_bp.status_code == 200
    assert edit_bp.json()["bank_metadata"]["ifsc_code"] == "HDFC0000123"

    bp_pdf = client.get(f"/local/admin/files/{sid}/bank-profile-pdf?reason=Audit+export", headers=h1)
    assert bp_pdf.status_code == 200
    assert bp_pdf.content[:4] == b"%PDF"

    # Customer deletes statement -> moves to 1-year archive
    del_resp = client.delete(f"/local/statements/{sid}", headers=hc)
    assert del_resp.status_code == 200
    assert del_resp.json()["archived"] is True
    assert client.get(f"/local/statements/{sid}", headers=hc).status_code == 404

    # Admin1 requests retrieval
    req_resp = client.post(
        f"/local/admin/archive/{sid}/request",
        headers=h1,
        json={"reason": "Tax audit retrieval request"},
    )
    assert req_resp.status_code == 200
    req_id = req_resp.json()["id"]

    # Admin1 CANNOT approve their own request (two-person rule)
    self_approve = client.post(
        f"/local/admin/archive/requests/{req_id}/decide",
        headers=h1,
        json={"decision": "approved"},
    )
    assert self_approve.status_code == 403

    # Admin2 (Compliance Approver) approves -> issues short-lived download token
    approve = client.post(
        f"/local/admin/archive/requests/{req_id}/decide",
        headers=h2,
        json={"decision": "approved"},
    )
    assert approve.status_code == 200
    dl_token = approve.json()["download_token"]
    assert dl_token

    dl = client.get(f"/local/admin/archive/download/{dl_token}", headers=h1)
    assert dl.status_code == 200
    assert dl.json()["statement_id"] == sid

    # Restore back to customer workspace
    restore = client.post(
        f"/local/admin/archive/{sid}/restore",
        headers=h1,
        json={"reason": "Approved restoration"},
    )
    assert restore.status_code == 200
    assert client.get(f"/local/statements/{sid}", headers=hc).status_code == 200

    # Audit CSV export works for security_audit admin
    audit_csv = client.get("/local/admin/audit/export", headers=h1)
    assert audit_csv.status_code == 200
    assert "bank_profile.updated" in audit_csv.text


def test_folder_create_subfolder_rename_and_delete(tmp_path, monkeypatch) -> None:
    client = _setup_test_app(tmp_path, monkeypatch)
    cust = _login(client, "user@bankintel.local", "UserDemo123!")["token"]
    hc = {"Authorization": f"Bearer {cust}"}

    # Create top-level folder and nested subfolder
    f1 = client.post("/local/folders", headers=hc, json={"name": "FY26"}).json()
    assert f1["full_path"] == "FY26"
    f2 = client.post("/local/folders", headers=hc, json={"name": "Q1", "parent_id": f1["id"]}).json()
    assert f2["full_path"] == "FY26 / Q1"

    # Upload statement directly into subfolder
    csv_bytes = b"Date,Description,Debit,Credit,Balance\n2026-01-05,RENT,1000.00,0.00,9000.00\n"
    up = client.post(
        "/local/statements",
        headers=hc,
        files={"file": ("q1.csv", csv_bytes, "text/csv")},
        data={"folder_name": "FY26 / Q1"},
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    # Rename parent folder -> cascades to subfolder and statement
    ren = client.patch(f"/local/folders/{f1['id']}", headers=hc, json={"name": "FY2026"})
    assert ren.status_code == 200
    assert ren.json()["full_path"] == "FY2026"
    stmt = client.get(f"/local/statements/{sid}", headers=hc).json()
    assert stmt["folder_name"] == "FY2026 / Q1"

    # Delete parent folder -> safely moves statement back to Root
    dele = client.delete(f"/local/folders/{f1['id']}", headers=hc)
    assert dele.status_code == 200
    stmt_after = client.get(f"/local/statements/{sid}", headers=hc).json()
    assert stmt_after["folder_name"] == "Root"
    assert client.get("/local/folders", headers=hc).json() == []


def test_enquiry_endpoint_and_five_account_limit(tmp_path, monkeypatch) -> None:
    client = _setup_test_app(tmp_path, monkeypatch)
    enq = client.post(
        "/local/enquiry",
        json={
            "customer_type": "individual",
            "name": "Karthik Subramanian",
            "email": "karthik@privatefin.in",
            "phone": "9876543210",
            "notes": "Need trial for MSME lending",
        },
    )
    assert enq.status_code == 200
    assert enq.json()["status"] == "received"

    admin_tok = _login(client, "admin@bankintel.local", "AdminDemo123!")["token"]
    enquiries = client.get("/local/admin/enquiries", headers={"Authorization": f"Bearer {admin_tok}"}).json()
    assert any(e["email"] == "karthik@privatefin.in" for e in enquiries)

    # Verify multi-account consolidation rejects >5 distinct bank accounts
    cust = _login(client, "user@bankintel.local", "UserDemo123!")["token"]
    hc = {"Authorization": f"Bearer {cust}"}
    sids = []
    for idx in range(6):
        csv_bytes = (
            f"Date,Description,Debit,Credit,Balance\n"
            f"2026-01-05,Vendor {idx},1000.00,0.00,{9000 - idx}.00\n"
        ).encode()
        up = client.post("/local/statements", headers=hc, files={"file": (f"acct_{idx}.csv", csv_bytes, "text/csv")})
        assert up.status_code == 200
        sids.append(up.json()["id"])

    too_many = client.post("/local/analyses", headers=hc, json={"statement_ids": sids})
    assert too_many.status_code == 400
    assert "up to 5 bank accounts" in too_many.text

    ok_five = client.post("/local/analyses", headers=hc, json={"statement_ids": sids[:5]})
    assert ok_five.status_code == 200
    assert len(ok_five.json()["account_summaries"]) == 5
