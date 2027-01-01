"""Production-grade local/standalone workspace & Admin Portal API for BankIntel."""
from __future__ import annotations

import base64
import copy
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import sqlite3
import struct
import threading
import time
import uuid
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.ai.chatbot import answer_finance_question
from app.ai.privacy_gateway import PrivacyGateway
from app.db_adapter import IntegrityError as DB_INTEGRITY_ERROR, connect_db, is_postgres_configured
from app.engine.financial_engine import run_deterministic_analysis
from app.engine.reports import (
    generate_analysis_pdf,
    generate_analysis_xlsx,
    generate_bank_details_pdf,
    generate_gst_invoice_pdf,
)
from app.models import (
    BankProfileMetadata,
    ChatbotRequest,
    ExtractedTransaction,
    FinancialAnalysisResponse,
    ValidationIssue,
)
from app.ocr.bank_profiles import BANK_PROFILES, IFSC_PREFIX_TO_PROFILE
from app.ocr.extractor import extract_statement
from app.security.waf_middleware import get_recent_waf_events, inspect_pdf_upload, resolve_client_ip
from app.security.crypto import (
    GENESIS_HASH,
    compute_audit_chain_hash,
    decrypt_json_blob,
    decrypt_text_secret,
    encrypt_json_blob,
    encrypt_text_secret,
    is_encrypted_blob,
    verify_audit_chain,
)

router = APIRouter(prefix="/local", tags=["Workspace & Admin"])
ROOT = Path(__file__).resolve().parents[3]
DB_PATH = Path(os.getenv("SQLITE_PATH", str(ROOT / "data" / "bankintel.db")))
SESSION_SECRET = os.getenv("LOCAL_SESSION_SECRET", "local-only-session-secret-change-before-deploy")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "rzp_webhook_secret_demo")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "rzp_test_secret_demo")
ALL_ADMIN_PERMS = ["platform_manage", "file_access", "archive_retrieve", "security_audit"]
ARCHIVE_RETENTION_DAYS = int(os.getenv("ARCHIVE_RETENTION_DAYS", "7"))
RAW_RETENTION_DAYS = int(os.getenv("RAW_RETENTION_DAYS", "7"))
DEFAULT_TRIAL_LIMIT = int(os.getenv("DEFAULT_TRIAL_LIMIT", "3"))
DEFAULT_BILLING_MODE = os.getenv("DEFAULT_BILLING_MODE", "annual_subscription")
DEFAULT_ANNUAL_PRICE_PAISE = int(os.getenv("DEFAULT_ANNUAL_PRICE_PAISE", "15000000"))
DEFAULT_OPERATION_PRICE_PAISE = int(os.getenv("DEFAULT_OPERATION_PRICE_PAISE", "0"))

# In-memory sliding-window rate limiting, failed login tracker & bounded PDF cache
_STATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, list[float]] = defaultdict(list)
_FAILED_LOGINS: dict[str, list[float]] = defaultdict(list)
_PDF_CACHE: OrderedDict[tuple[str, str, str, str], bytes] = OrderedDict()
_PDF_CACHE_MAX = 24


def _pdf_cache_get(key: tuple[str, str, str, str]) -> bytes | None:
    with _STATE_LOCK:
        val = _PDF_CACHE.get(key)
        if val is not None:
            _PDF_CACHE.move_to_end(key)
        return val


def _pdf_cache_put(key: tuple[str, str, str, str], data: bytes) -> None:
    with _STATE_LOCK:
        _PDF_CACHE[key] = data
        _PDF_CACHE.move_to_end(key)
        while len(_PDF_CACHE) > _PDF_CACHE_MAX:
            _PDF_CACHE.popitem(last=False)


def _pdf_cache_invalidate(resource_id: str) -> None:
    with _STATE_LOCK:
        stale = [k for k in _PDF_CACHE if k[1] == resource_id]
        for k in stale:
            del _PDF_CACHE[k]


def _extract_summary_cols(payload: dict) -> dict[str, Any]:
    ext = payload.get("extraction") or {}
    meta = ext.get("bank_metadata") or {}
    txns = payload.get("transactions") if payload.get("transactions") is not None else (ext.get("transactions") or [])
    return {
        "ocr_engine": str(ext.get("ocr_engine") or "unknown")[:64],
        "needs_review_count": int(ext.get("needs_review_count") or 0),
        "is_analyzed": 1 if payload.get("analysis") else 0,
        "bank_name": (meta.get("bank_name") or None),
        "bank_profile_id": (ext.get("bank_profile_id") or None),
        "account_number_masked": (meta.get("account_number_masked") or None),
        "statement_period": (meta.get("statement_period") or None),
        "txn_count": len(txns),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _connect():
    return connect_db(DB_PATH)


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240_000)
    return base64.urlsafe_b64encode(salt + digest).decode()


def _check_password(password: str, encoded: str) -> bool:
    try:
        raw = base64.urlsafe_b64decode(encoded.encode())
    except Exception:
        return False
    return hmac.compare_digest(_password_hash(password, raw[:16]), encoded)


def _totp_code(secret_b32: str, offset_steps: int = 0, counter: int | None = None) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    step_counter = counter if counter is not None else (int(time.time() // 30) + offset_steps)
    msg = struct.pack(">Q", step_counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def _verify_totp_with_step(secret_b32: str, code: str) -> int | None:
    clean = (code or "").strip()
    if len(clean) != 6 or not clean.isdigit():
        return None
    base_step = int(time.time() // 30)
    for offset in (-1, 0, 1):
        step = base_step + offset
        if hmac.compare_digest(_totp_code(secret_b32, counter=step), clean):
            return step
    return None


def _verify_totp(secret_b32: str, code: str) -> bool:
    return _verify_totp_with_step(secret_b32, code) is not None


def _rate_limit(bucket: str, limit: int, window_seconds: int = 60) -> None:
    now = time.time()
    with _STATE_LOCK:
        recent = [t for t in _RATE_BUCKETS[bucket] if now - t < window_seconds]
        if len(recent) >= limit:
            raise HTTPException(429, "Too many requests; please wait briefly before retrying")
        recent.append(now)
        _RATE_BUCKETS[bucket] = recent
        if len(_RATE_BUCKETS) > 5000:
            stale = [k for k, v in _RATE_BUCKETS.items() if not v or now - v[-1] > 600]
            for k in stale:
                del _RATE_BUCKETS[k]
        if len(_FAILED_LOGINS) > 5000:
            stale_f = [k for k, v in _FAILED_LOGINS.items() if not v or now - v[-1] > 600]
            for k in stale_f:
                del _FAILED_LOGINS[k]


def _ensure_columns(db: sqlite3.Connection, table: str, columns: list[tuple[str, str]]) -> None:
    existing = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    for col, definition in columns:
        if col not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def initialize_local_gateway() -> None:
    with _connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_companies ("
            "id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_users ("
            "id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT, role TEXT, password_hash TEXT, company_id TEXT, "
            "status TEXT NOT NULL DEFAULT 'active', last_login TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_licenses ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, user_id TEXT NOT NULL UNIQUE, key_hash TEXT NOT NULL UNIQUE, "
            "key_last4 TEXT NOT NULL, status TEXT NOT NULL, expires_at TEXT NOT NULL, operations_limit INTEGER, "
            "operations_used INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_sessions ("
            "id TEXT PRIMARY KEY, user_id TEXT NOT NULL, license_id TEXT, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_audit ("
            "id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, action TEXT NOT NULL, resource_type TEXT NOT NULL, "
            "resource_id TEXT, company_id TEXT, reason TEXT, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_statements ("
            "id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, filename TEXT NOT NULL, created_at TEXT NOT NULL, "
            "payload TEXT NOT NULL, company_id TEXT, deleted_at TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_analyses ("
            "id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, company_id TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_ledger ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, entry_type TEXT NOT NULL, amount_paise INTEGER NOT NULL, "
            "idempotency_key TEXT NOT NULL UNIQUE, reference_id TEXT, description TEXT NOT NULL, created_by TEXT, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_invoices ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, invoice_number TEXT NOT NULL UNIQUE, sac_code TEXT NOT NULL DEFAULT '998314', "
            "subtotal_paise INTEGER NOT NULL, cgst_paise INTEGER NOT NULL, sgst_paise INTEGER NOT NULL, igst_paise INTEGER NOT NULL DEFAULT 0, "
            "total_paise INTEGER NOT NULL, company_gstin TEXT, razorpay_payment_id TEXT, description TEXT, status TEXT NOT NULL DEFAULT 'paid', "
            "issued_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_archive_requests ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, statement_id TEXT NOT NULL, requested_by TEXT NOT NULL, reason TEXT NOT NULL, "
            "approved_by TEXT, approval_status TEXT NOT NULL DEFAULT 'pending', download_token TEXT, token_expires_at TEXT, "
            "company_notified INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, resolved_at TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_alerts ("
            "id TEXT PRIMARY KEY, severity TEXT NOT NULL, category TEXT NOT NULL, message TEXT NOT NULL, "
            "company_id TEXT, acknowledged INTEGER NOT NULL DEFAULT 0, acknowledged_by TEXT, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_folders ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, owner_id TEXT NOT NULL, parent_id TEXT, "
            "name TEXT NOT NULL, full_path TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_enquiries ("
            "id TEXT PRIMARY KEY, customer_type TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, "
            "phone TEXT, organization TEXT, notes TEXT, status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL)"
        )

        db.execute(
            "CREATE TABLE IF NOT EXISTS local_company_settings ("
            f"company_id TEXT PRIMARY KEY, gstin TEXT, billing_mode TEXT NOT NULL DEFAULT '{DEFAULT_BILLING_MODE}', "
            f"operation_price_paise INTEGER NOT NULL DEFAULT {DEFAULT_OPERATION_PRICE_PAISE}, "
            f"credit_balance_paise INTEGER NOT NULL DEFAULT 0, reserved_balance_paise INTEGER NOT NULL DEFAULT 0, "
            "daily_token_budget INTEGER NOT NULL DEFAULT 200000, monthly_token_budget INTEGER NOT NULL DEFAULT 3000000, "
            "notify_on_archive_retrieval INTEGER NOT NULL DEFAULT 1, notes TEXT)"
        )
        _ensure_columns(
            db,
            "local_users",
            [
                ("company_id", "TEXT"),
                ("status", "TEXT NOT NULL DEFAULT 'active'"),
                ("last_login", "TEXT"),
                ("permissions", "TEXT NOT NULL DEFAULT '[]'"),
                ("mfa_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("mfa_secret", "TEXT"),
                ("last_totp_step", "INTEGER"),
                ("phone", "TEXT"),
            ],
        )
        _ensure_columns(
            db,
            "local_licenses",
            [
                ("license_type", "TEXT NOT NULL DEFAULT 'standard'"),
                ("custom_price_paise", "INTEGER"),
                ("activated_at", "TEXT"),
                ("notes", "TEXT"),
            ],
        )
        _ensure_columns(
            db,
            "local_sessions",
            [
                ("client_type", "TEXT NOT NULL DEFAULT 'web'"),
                ("last_seen_at", "TEXT"),
                ("replaced_reason", "TEXT"),
            ],
        )
        _ensure_columns(
            db,
            "local_statements",
            [
                ("company_id", "TEXT"),
                ("deleted_at", "TEXT"),
                ("folder_name", "TEXT NOT NULL DEFAULT 'Root'"),
                ("file_hash", "TEXT"),
                ("file_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("billing_status", "TEXT NOT NULL DEFAULT 'unbilled'"),
                ("operation_cost_paise", "INTEGER NOT NULL DEFAULT 0"),
                ("deletion_state", "TEXT NOT NULL DEFAULT 'active'"),
                ("archive_expires_at", "TEXT"),
                ("deleted_by", "TEXT"),
                ("tokens_used", "INTEGER NOT NULL DEFAULT 0"),
                ("estimated_cost_inr", "REAL NOT NULL DEFAULT 0"),
                ("ocr_engine", "TEXT"),
                ("needs_review_count", "INTEGER NOT NULL DEFAULT 0"),
                ("is_analyzed", "INTEGER NOT NULL DEFAULT 0"),
                ("bank_name", "TEXT"),
                ("bank_profile_id", "TEXT"),
                ("account_number_masked", "TEXT"),
                ("statement_period", "TEXT"),
                ("txn_count", "INTEGER NOT NULL DEFAULT 0"),
                ("updated_at", "TEXT"),
            ],
        )
        _ensure_columns(
            db,
            "local_audit",
            [
                ("actor_portal", "TEXT NOT NULL DEFAULT 'admin'"),
                ("before_state", "TEXT"),
                ("after_state", "TEXT"),
                ("prev_hash", "TEXT"),
                ("entry_hash", "TEXT"),
            ],
        )

        now_iso = datetime.now(timezone.utc).isoformat()
        seed_accounts = os.getenv("SEED_DEMO_ACCOUNTS", "false").lower() in {"1", "true", "yes"}
        company_row = db.execute("SELECT id FROM local_companies ORDER BY created_at LIMIT 1").fetchone()
        company_id: Optional[str] = company_row["id"] if company_row else None

        if seed_accounts:
            if not company_id:
                company_id = "company-demo"
                db.execute("INSERT INTO local_companies VALUES (?,?,?,?)", (company_id, "BankIntel Demo", "active", now_iso))
                db.execute(
                    "INSERT OR IGNORE INTO local_company_settings (company_id,gstin,billing_mode,operation_price_paise,credit_balance_paise) VALUES (?,?,?,?,?)",
                    (company_id, "29AABCB1234F1Z5", DEFAULT_BILLING_MODE, DEFAULT_OPERATION_PRICE_PAISE, 0),
                )
            else:
                db.execute("INSERT OR IGNORE INTO local_company_settings (company_id) VALUES (?)", (company_id,))

            seeded = [
                (
                    "admin-local",
                    os.getenv("LOCAL_ADMIN_EMAIL", "admin@bankintel.local"),
                    "Local Admin",
                    "admin",
                    os.getenv("LOCAL_ADMIN_PASSWORD", "AdminDemo123!"),
                    json.dumps(ALL_ADMIN_PERMS),
                ),
                (
                    "admin-auditor",
                    os.getenv("LOCAL_AUDITOR_EMAIL", "auditor@bankintel.local"),
                    "Compliance Approver",
                    "admin",
                    os.getenv("LOCAL_AUDITOR_PASSWORD", "AuditorDemo123!"),
                    json.dumps(["file_access", "archive_retrieve", "security_audit"]),
                ),
                (
                    "user-local",
                    os.getenv("LOCAL_USER_EMAIL", "user@bankintel.local"),
                    "Demo User",
                    "user",
                    os.getenv("LOCAL_USER_PASSWORD", "UserDemo123!"),
                    "[]",
                ),
            ]
            for user_id, email, name, role, password, perms in seeded:
                if not db.execute("SELECT 1 FROM local_users WHERE email=?", (email,)).fetchone():
                    db.execute(
                        "INSERT INTO local_users (id,email,name,role,password_hash,company_id,status,permissions) VALUES (?,?,?,?,?,?,?,?)",
                        (user_id, email, name, role, _password_hash(password), company_id, "active", perms),
                    )
            db.execute(
                "UPDATE local_users SET permissions=? WHERE id='admin-local' AND (permissions='[]' OR permissions IS NULL)",
                (json.dumps(ALL_ADMIN_PERMS),),
            )
            db.execute("UPDATE local_users SET company_id=? WHERE company_id IS NULL AND role != 'admin'", (company_id,))
            db.execute(
                "UPDATE local_statements SET company_id=(SELECT company_id FROM local_users WHERE local_users.id=local_statements.owner_id) WHERE company_id IS NULL"
            )
            demo_user = db.execute("SELECT id,company_id FROM local_users WHERE role='user' ORDER BY rowid LIMIT 1").fetchone()
            if demo_user and not db.execute("SELECT 1 FROM local_licenses WHERE user_id=?", (demo_user["id"],)).fetchone():
                key = "DEMO-BANKINTEL-TRIAL"
                trial_expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
                db.execute(
                    "INSERT INTO local_licenses (id,company_id,user_id,key_hash,key_last4,status,expires_at,operations_limit,license_type,activated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(uuid.uuid4()),
                        demo_user["company_id"],
                        demo_user["id"],
                        hashlib.sha256(key.encode()).hexdigest(),
                        key[-4:],
                        "active",
                        trial_expiry,
                        DEFAULT_TRIAL_LIMIT,
                        "trial",
                        now_iso,
                    ),
                )
        else:
            # Secure production bootstrap: provision first admin strictly via environment variables
            bootstrap_email = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
            bootstrap_password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
            has_admin = db.execute("SELECT 1 FROM local_users WHERE role='admin' LIMIT 1").fetchone()
            if not has_admin and bootstrap_email and len(bootstrap_password) >= 12:
                db.execute(
                    "INSERT INTO local_users (id,email,name,role,password_hash,company_id,status,permissions) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        str(uuid.uuid4()),
                        bootstrap_email,
                        os.getenv("BOOTSTRAP_ADMIN_NAME", "Platform Administrator"),
                        "admin",
                        _password_hash(bootstrap_password),
                        None,
                        "active",
                        json.dumps(ALL_ADMIN_PERMS),
                    ),
                )

        # Idempotent migration of legacy plaintext payloads and MFA secrets into AES-GCM envelopes
        for r in db.execute("SELECT id, payload FROM local_statements").fetchall():
            if r["payload"] and not is_encrypted_blob(r["payload"]):
                enc_stmt = encrypt_json_blob(json.loads(r["payload"]), aad=f"stmt:{r['id']}")
                db.execute("UPDATE local_statements SET payload=? WHERE id=?", (enc_stmt, r["id"]))

        for r in db.execute("SELECT id, payload FROM local_analyses").fetchall():
            if r["payload"] and not is_encrypted_blob(r["payload"]):
                enc_analysis = encrypt_json_blob(json.loads(r["payload"]), aad=f"analysis:{r['id']}")
                db.execute("UPDATE local_analyses SET payload=? WHERE id=?", (enc_analysis, r["id"]))

        for r in db.execute(
            "SELECT id, mfa_secret FROM local_users WHERE mfa_secret IS NOT NULL AND mfa_secret != ''"
        ).fetchall():
            if not is_encrypted_blob(r["mfa_secret"]):
                enc_secret = encrypt_text_secret(r["mfa_secret"], "mfa-secret-v1", f"mfa:{r['id']}")
                db.execute("UPDATE local_users SET mfa_secret=? WHERE id=?", (enc_secret, r["id"]))

        # Backfill legacy unchained audit rows only when no row has a hash yet
        has_hashed_audit = db.execute("SELECT 1 FROM local_audit WHERE entry_hash IS NOT NULL LIMIT 1").fetchone()
        if not has_hashed_audit:
            prev_hash = GENESIS_HASH
            for row in db.execute(
                "SELECT id,actor_id,action,resource_type,resource_id,company_id,reason,created_at "
                "FROM local_audit ORDER BY rowid ASC"
            ).fetchall():
                entry_hash = compute_audit_chain_hash(
                    prev_hash=prev_hash,
                    actor_id=row["actor_id"],
                    action=row["action"],
                    resource_type=row["resource_type"],
                    resource_id=row["resource_id"],
                    company_id=row["company_id"],
                    reason=row["reason"],
                    created_at=row["created_at"],
                )
                db.execute(
                    "UPDATE local_audit SET prev_hash=?, entry_hash=? WHERE id=?",
                    (prev_hash, entry_hash, row["id"]),
                )
                prev_hash = entry_hash

        # Backfill non-sensitive summary columns once so admin endpoints never need to decrypt all blobs
        for r in db.execute("SELECT id, payload FROM local_statements WHERE ocr_engine IS NULL").fetchall():
            try:
                p = decrypt_json_blob(r["payload"], aad=f"stmt:{r['id']}")
            except Exception:
                continue
            sc = _extract_summary_cols(p)
            db.execute(
                "UPDATE local_statements SET ocr_engine=?, needs_review_count=?, is_analyzed=?, bank_name=?, "
                "bank_profile_id=?, account_number_masked=?, statement_period=?, txn_count=?, updated_at=? WHERE id=?",
                (
                    sc["ocr_engine"], sc["needs_review_count"], sc["is_analyzed"], sc["bank_name"],
                    sc["bank_profile_id"], sc["account_number_masked"], sc["statement_period"],
                    sc["txn_count"], sc["updated_at"], r["id"],
                ),
            )

        # Performance indexes for hot lookup paths (SQLite & PostgreSQL compatible)
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_stmts_company_state_created ON local_statements (company_id, deletion_state, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_stmts_owner_state_created ON local_statements (owner_id, deletion_state, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_stmts_file_hash ON local_statements (company_id, file_hash)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_user_active ON local_sessions (user_id, active)",
            "CREATE INDEX IF NOT EXISTS idx_audit_created ON local_audit (created_at)",
            "CREATE INDEX IF NOT EXISTS idx_audit_company_created ON local_audit (company_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_ledger_company_created ON local_ledger (company_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_invoices_company_issued ON local_invoices (company_id, issued_at)",
            "CREATE INDEX IF NOT EXISTS idx_analyses_company_created ON local_analyses (company_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_licenses_status_exp ON local_licenses (status, expires_at)",
        ):
            try:
                db.execute(idx_sql)
            except Exception:
                continue

        _purge_expired_raw_data_in_db(db, days=RAW_RETENTION_DAYS)


# ============================================================================
# REQUEST / RESPONSE MODELS
# ============================================================================
class LoginBody(BaseModel):
    email: str
    password: str
    mfa_code: Optional[str] = None
    client_type: Literal["web", "desktop"] = "web"


class ActivateLicenseBody(BaseModel):
    email: str
    password: str
    license_key: str
    client_type: Literal["web", "desktop"] = "web"


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10)


class ReviewBody(BaseModel):
    transactions: list[ExtractedTransaction]


class AnalyzeBody(BaseModel):
    include_ai_insights: bool = False


class MultiAnalyzeBody(BaseModel):
    statement_ids: list[str] = Field(min_length=2, max_length=20)
    include_ai_insights: bool = False


class EnquiryBody(BaseModel):
    customer_type: Literal["individual", "company"] = "individual"
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=4, max_length=120)
    phone: Optional[str] = None
    organization: Optional[str] = None
    notes: Optional[str] = None


class ChatBody(BaseModel):
    question: str
    recent_turns: list[dict[str, str]] = Field(default_factory=list)


class FolderUpdateBody(BaseModel):
    folder_name: str = Field(min_length=1, max_length=120)


class FolderCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    parent_id: Optional[str] = None


class FolderRenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class TopupBody(BaseModel):
    amount_paise: int = Field(ge=10000, le=50_000_000)
    payment_method: str = "razorpay_checkout"
    razorpay_payment_id: Optional[str] = None
    razorpay_order_id: Optional[str] = None
    razorpay_signature: Optional[str] = None


class CompanyBody(BaseModel):
    name: str
    status: str = "active"
    gstin: Optional[str] = None
    billing_mode: Literal["annual_subscription", "custom_subscription", "prepaid", "postpaid"] = "annual_subscription"
    operation_price_paise: int = Field(default=DEFAULT_OPERATION_PRICE_PAISE, ge=0, le=100_000_000)
    daily_token_budget: int = Field(default=200_000, ge=1000)
    monthly_token_budget: int = Field(default=3_000_000, ge=1000)
    notify_on_archive_retrieval: bool = True
    notes: Optional[str] = None
    reason: Optional[str] = None


class CreditAdjustmentBody(BaseModel):
    entry_type: Literal["topup", "refund", "waiver", "adjustment"]
    amount_paise: int
    description: str = Field(min_length=3)
    reason: str = Field(min_length=3)
    issue_gst_invoice: bool = True
    razorpay_payment_id: Optional[str] = None


class UserBody(BaseModel):
    email: str
    name: str
    role: Literal["user", "admin"] = "user"
    company_id: Optional[str] = None
    status: Literal["active", "inactive", "suspended"] = "active"
    password: str = ""
    phone: Optional[str] = None
    permissions: list[str] = Field(default_factory=list)
    mfa_enabled: Optional[bool] = None
    reason: Optional[str] = None


class LicenseBody(BaseModel):
    user_id: str
    company_id: str
    days: int = Field(default=365, ge=1, le=3650)
    operations_limit: Optional[int] = Field(default=None, ge=1)
    license_type: Literal["standard", "trial", "custom", "complimentary"] = "standard"
    custom_price_paise: Optional[int] = Field(default=None, ge=0)
    reason: Optional[str] = None


class LicenseActionBody(BaseModel):
    action: Literal["renew", "suspend", "revoke", "reactivate", "convert_to_paid", "transfer"]
    days: int = Field(default=365, ge=1, le=3650)
    operations_limit: Optional[int] = None
    target_user_id: Optional[str] = None
    reason: str = Field(min_length=3)


class MfaVerifyBody(BaseModel):
    code: str


class MfaDisableBody(BaseModel):
    password: str = ""
    code: Optional[str] = None


class FileInspectBody(BaseModel):
    reason: str = Field(min_length=4)
    unmask_account: bool = False


class BankProfileEditBody(BaseModel):
    account_holder: Optional[str] = None
    bank_name: Optional[str] = None
    branch_name: Optional[str] = None
    ifsc_code: Optional[str] = None
    account_type: Optional[str] = None
    statement_period: Optional[str] = None
    reason: str = Field(min_length=4)


class ArchiveRequestBody(BaseModel):
    reason: str = Field(min_length=4)


class ArchiveDecisionBody(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: Optional[str] = None


# ============================================================================
# AUTH, AUDIT & PERMISSION HELPERS
# ============================================================================
def _audit(
    db: sqlite3.Connection,
    actor: dict | str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    company_id: str | None = None,
    reason: str | None = None,
    before_state: Any = None,
    after_state: Any = None,
) -> None:
    actor_id = actor["id"] if isinstance(actor, dict) else actor
    actor_portal = actor.get("role", "system") if isinstance(actor, dict) else "system"
    created_at = datetime.now(timezone.utc).isoformat()
    latest = db.execute("SELECT entry_hash FROM local_audit ORDER BY rowid DESC LIMIT 1").fetchone()
    prev_hash = latest["entry_hash"] if latest and latest["entry_hash"] else GENESIS_HASH
    entry_hash = compute_audit_chain_hash(
        prev_hash=prev_hash,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        company_id=company_id,
        reason=reason,
        created_at=created_at,
    )
    db.execute(
        "INSERT INTO local_audit (id,actor_id,action,resource_type,resource_id,company_id,reason,created_at,actor_portal,before_state,after_state,prev_hash,entry_hash) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            str(uuid.uuid4()),
            actor_id,
            action,
            resource_type,
            resource_id,
            company_id,
            reason,
            created_at,
            actor_portal,
            json.dumps(before_state) if before_state is not None else None,
            json.dumps(after_state) if after_state is not None else None,
            prev_hash,
            entry_hash,
        ),
    )


def _create_alert(
    db: sqlite3.Connection,
    severity: Literal["info", "warning", "critical"],
    category: str,
    message: str,
    company_id: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO local_alerts (id,severity,category,message,company_id,acknowledged,created_at) VALUES (?,?,?,?,?,0,?)",
        (str(uuid.uuid4()), severity, category, message, company_id, datetime.now(timezone.utc).isoformat()),
    )


def _parse_permissions(raw: str | list[str] | None) -> list[str]:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except Exception:
        return []


def _make_token(user: dict, client_type: str = "web", db=None) -> str:
    session_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    if db is not None:
        db.execute(
            "UPDATE local_sessions SET active=0, replaced_reason=? WHERE user_id=? AND active=1",
            (f"Replaced by new {client_type} login", user["id"]),
        )
        db.execute(
            "INSERT INTO local_sessions (id,user_id,license_id,active,created_at,client_type,last_seen_at) VALUES (?,?,?,1,?,?,?)",
            (session_id, user["id"], user.get("license_id"), now_iso, client_type, now_iso),
        )
    else:
        with _connect() as own_db:
            own_db.execute(
                "UPDATE local_sessions SET active=0, replaced_reason=? WHERE user_id=? AND active=1",
                (f"Replaced by new {client_type} login", user["id"]),
            )
            own_db.execute(
                "INSERT INTO local_sessions (id,user_id,license_id,active,created_at,client_type,last_seen_at) VALUES (?,?,?,1,?,?,?)",
                (session_id, user["id"], user.get("license_id"), now_iso, client_type, now_iso),
            )
    payload = {"sub": user["id"], "sid": session_id, "exp": int(time.time()) + 60 * 60 * 12}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    sig = hmac.new(SESSION_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Please sign in")
    try:
        body, sig = authorization[7:].split(".", 1)
        expected = hmac.new(SESSION_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("signature")
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if payload["exp"] < time.time():
            raise ValueError("expired")
    except (ValueError, KeyError, json.JSONDecodeError):
        raise HTTPException(401, "Session expired; sign in again")
    with _connect() as db:
        user = db.execute(
            "SELECT u.id,u.email,u.name,u.role,u.company_id,u.status,u.permissions,u.mfa_enabled,"
            "s.id AS session_id,s.client_type "
            "FROM local_users u JOIN local_sessions s ON s.user_id=u.id "
            "WHERE u.id=? AND s.id=? AND s.active=1",
            (payload["sub"], payload.get("sid")),
        ).fetchone()
        if not user:
            raise HTTPException(401, "Session was replaced by a newer login or revoked")
        db.execute("UPDATE local_sessions SET last_seen_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), user["session_id"]))
        if user["status"] != "active":
            raise HTTPException(403, "This account is inactive or suspended")
        result = dict(user)
        result["permissions"] = _parse_permissions(result.get("permissions"))
        result["mfa_enabled"] = bool(result.get("mfa_enabled"))
        result["read_only"] = False
        result["read_only_reason"] = None
        if result["role"] == "user":
            lic = db.execute("SELECT * FROM local_licenses WHERE user_id=?", (result["id"],)).fetchone()
            company = db.execute("SELECT status FROM local_companies WHERE id=?", (result.get("company_id"),)).fetchone()
            if not lic or lic["status"] != "active":
                raise HTTPException(403, "Your license is suspended or revoked")
            if company and company["status"] != "active":
                raise HTTPException(403, "Company access is suspended")
            if lic["expires_at"] <= datetime.now(timezone.utc).isoformat():
                result["read_only"] = True
                result["read_only_reason"] = "Your subscription or trial has expired. You have read-only access to view and download existing reports."
    return result


def _require_writable_license(user: dict) -> None:
    if user.get("read_only"):
        raise HTTPException(
            403,
            user.get("read_only_reason")
            or "Subscription expired — read-only report access only. Renew to upload or analyze new statements.",
        )


def require_admin(user: dict, permission: Optional[str] = None) -> None:
    if user["role"] != "admin":
        raise HTTPException(403, "Platform administrator access required")
    if permission and permission not in user.get("permissions", []):
        raise HTTPException(403, f"Missing required admin permission: {permission}")


def _load_statement(statement_id: str, user: dict, allow_admin: bool = True) -> dict:
    with _connect() as db:
        row = db.execute("SELECT * FROM local_statements WHERE id=?", (statement_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Statement not found")
    if row["deletion_state"] == "erased":
        raise HTTPException(410, "Statement has been permanently erased")
    if row["deleted_at"] or row["deletion_state"] != "active":
        raise HTTPException(404, "Statement not found in active workspace")
    if user["role"] != "admin":
        if row["owner_id"] != user["id"] or row["company_id"] != user.get("company_id"):
            with _connect() as db:
                _create_alert(
                    db,
                    "critical",
                    "tenant_isolation",
                    f"Blocked cross-tenant statement access by {user['email']} for statement {statement_id}",
                    user.get("company_id"),
                )
            raise HTTPException(403, "This statement belongs to another user or company")
    elif not allow_admin:
        raise HTTPException(403, "Direct un-audited access is prohibited")
    doc = dict(row)
    doc["payload"] = decrypt_json_blob(doc["payload"], aad=f"stmt:{statement_id}")
    return doc


def _save_payload(statement_id: str, payload: dict) -> None:
    enc = encrypt_json_blob(payload, aad=f"stmt:{statement_id}")
    sc = _extract_summary_cols(payload)
    with _connect() as db:
        db.execute(
            "UPDATE local_statements SET payload=?, ocr_engine=?, needs_review_count=?, is_analyzed=?, bank_name=?, "
            "bank_profile_id=?, account_number_masked=?, statement_period=?, txn_count=?, updated_at=? WHERE id=?",
            (
                enc, sc["ocr_engine"], sc["needs_review_count"], sc["is_analyzed"], sc["bank_name"],
                sc["bank_profile_id"], sc["account_number_masked"], sc["statement_period"],
                sc["txn_count"], sc["updated_at"], statement_id,
            ),
        )
    _pdf_cache_invalidate(statement_id)


def _parse_utc_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _redact_txns_raw_descriptions(txns: list[dict]) -> int:
    redacted = 0
    for txn in txns:
        if not isinstance(txn, dict):
            continue
        replacement = txn.get("description_masked") or "[REDACTED]"
        if txn.get("description_raw") != replacement:
            txn["description_raw"] = replacement
            redacted += 1
    return redacted


def _purge_expired_raw_data_in_db(db: sqlite3.Connection, days: int = RAW_RETENTION_DAYS) -> dict[str, int]:
    """
    Hard-delete uploaded bank statements, raw payloads, archive backups, and derived analyses
    older than `days` calendar days (approved 7-day deletion policy).
    Retains only hash-chained metadata-only audit logs with no raw financial PII.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    stmt_rows = db.execute(
        "SELECT id, created_at, deleted_at FROM local_statements"
    ).fetchall()
    deleted_statements = 0
    for row in stmt_rows:
        created_dt = _parse_utc_iso(row["created_at"])
        if created_dt is None or created_dt > cutoff:
            continue
        db.execute("DELETE FROM local_archive_requests WHERE statement_id=?", (row["id"],))
        db.execute("DELETE FROM local_statements WHERE id=?", (row["id"],))
        deleted_statements += 1

    analysis_rows = db.execute("SELECT id, created_at FROM local_analyses").fetchall()
    deleted_analyses = 0
    for row in analysis_rows:
        created_dt = _parse_utc_iso(row["created_at"])
        if created_dt is None or created_dt > cutoff:
            continue
        db.execute("DELETE FROM local_analyses WHERE id=?", (row["id"],))
        deleted_analyses += 1

    return {
        "purged_statements": deleted_statements,
        "deleted_analyses": deleted_analyses,
        "retention_days": days,
        "hard_deleted": True,
    }


def purge_expired_raw_data(days: int = RAW_RETENTION_DAYS) -> dict[str, int]:
    """Hard-delete original uploaded statements, backups, and analyses older than retention days."""
    with _connect() as db:
        return _purge_expired_raw_data_in_db(db, days=days)


def _record_ledger_and_charge(
    db: sqlite3.Connection,
    company_id: str,
    entry_type: str,
    amount_paise: int,
    idempotency_key: str,
    description: str,
    actor_id: str,
    reference_id: Optional[str] = None,
) -> bool:
    """Append-only idempotent ledger write. Returns True if newly inserted."""
    if db.execute("SELECT 1 FROM local_ledger WHERE idempotency_key=?", (idempotency_key,)).fetchone():
        return False
    db.execute(
        "INSERT INTO local_ledger VALUES (?,?,?,?,?,?,?,?,?)",
        (
            str(uuid.uuid4()),
            company_id,
            entry_type,
            amount_paise,
            idempotency_key,
            reference_id,
            description,
            actor_id,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    return True


def _get_company_with_settings(db: sqlite3.Connection, company_id: str) -> Optional[dict]:
    db.execute("INSERT OR IGNORE INTO local_company_settings (company_id) VALUES (?)", (company_id,))
    row = db.execute(
        "SELECT c.*, s.gstin, s.billing_mode, s.operation_price_paise, s.credit_balance_paise, "
        "s.reserved_balance_paise, s.daily_token_budget, s.monthly_token_budget, s.notify_on_archive_retrieval, s.notes "
        "FROM local_companies c LEFT JOIN local_company_settings s ON s.company_id=c.id WHERE c.id=?",
        (company_id,),
    ).fetchone()
    return dict(row) if row else None


def _create_gst_invoice(
    db: sqlite3.Connection,
    company_id: str,
    subtotal_paise: int,
    description: str,
    razorpay_payment_id: Optional[str] = None,
) -> dict:
    db.execute("INSERT OR IGNORE INTO local_company_settings (company_id) VALUES (?)", (company_id,))
    comp = db.execute("SELECT gstin FROM local_company_settings WHERE company_id=?", (company_id,)).fetchone()
    gstin = comp["gstin"] if comp else None
    cgst = round(subtotal_paise * 0.09)
    sgst = round(subtotal_paise * 0.09)
    igst = 0
    total = subtotal_paise + cgst + sgst + igst
    inv_num = f"BI-{datetime.now(timezone.utc).strftime('%Y%m')}-{secrets.token_hex(3).upper()}"
    inv_id = str(uuid.uuid4())
    issued = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO local_invoices (id,company_id,invoice_number,sac_code,subtotal_paise,cgst_paise,sgst_paise,igst_paise,total_paise,company_gstin,razorpay_payment_id,description,status,issued_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (inv_id, company_id, inv_num, "998314", subtotal_paise, cgst, sgst, igst, total, gstin, razorpay_payment_id, description, "paid", issued),
    )
    return {
        "id": inv_id,
        "invoice_number": inv_num,
        "subtotal_paise": subtotal_paise,
        "cgst_paise": cgst,
        "sgst_paise": sgst,
        "igst_paise": igst,
        "total_paise": total,
        "issued_at": issued,
    }


# ============================================================================
# AUTH & ACCOUNT LIFECYCLE ENDPOINTS
# ============================================================================
@router.post("/login")
def login(body: LoginBody, request: Request) -> dict:
    ip = resolve_client_ip(request)
    _rate_limit(f"login:{ip}", limit=30, window_seconds=60)

    with _connect() as db:
        row = db.execute("SELECT * FROM local_users WHERE email=?", (body.email.lower().strip(),)).fetchone()
        if not row or not _check_password(body.password, row["password_hash"]):
            now = time.time()
            fails = [t for t in _FAILED_LOGINS[body.email.lower()] if now - t < 300]
            fails.append(now)
            _FAILED_LOGINS[body.email.lower()] = fails
            if len(fails) >= 5:
                _create_alert(
                    db,
                    "warning",
                    "auth_bruteforce",
                    f"Repeated failed login attempts ({len(fails)} in 5m) for {body.email.lower()}",
                )
            raise HTTPException(401, "Email or password is incorrect")

        if row["status"] != "active":
            raise HTTPException(403, "This account is inactive or suspended")

        matched_totp_step: int | None = None
        if row["role"] == "admin" and row["mfa_enabled"] and row["mfa_secret"]:
            if not body.mfa_code:
                raise HTTPException(401, "MFA_REQUIRED: Enter your 6-digit authenticator code")
            mfa_secret = decrypt_text_secret(row["mfa_secret"], "mfa-secret-v1", f"mfa:{row['id']}")
            matched_totp_step = _verify_totp_with_step(mfa_secret, body.mfa_code)
            if matched_totp_step is None:
                raise HTTPException(401, "Invalid MFA authenticator code")
            if row["last_totp_step"] is not None and matched_totp_step <= int(row["last_totp_step"]):
                raise HTTPException(401, "MFA code already used; wait for the next 30-second code")

        license_id = None
        read_only = False
        read_only_reason: Optional[str] = None
        if row["role"] == "user":
            lic = db.execute("SELECT * FROM local_licenses WHERE user_id=?", (row["id"],)).fetchone()
            if not lic or lic["status"] != "active":
                raise HTTPException(403, "A valid active license is required")
            comp = db.execute("SELECT status FROM local_companies WHERE id=?", (row["company_id"],)).fetchone()
            if comp and comp["status"] != "active":
                raise HTTPException(403, "Your company account is currently suspended")
            if lic["expires_at"] <= datetime.now(timezone.utc).isoformat():
                read_only = True
                read_only_reason = "Your subscription or trial has expired. You have read-only access to view and download existing reports."
            license_id = lic["id"]

        if matched_totp_step is not None:
            db.execute(
                "UPDATE local_users SET last_login=?, last_totp_step=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), matched_totp_step, row["id"]),
            )
        else:
            db.execute("UPDATE local_users SET last_login=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), row["id"]))
        prior_active = db.execute(
            "SELECT client_type FROM local_sessions WHERE user_id=? AND active=1", (row["id"],)
        ).fetchone()
        user = {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "role": row["role"],
            "company_id": row["company_id"],
            "license_id": license_id,
            "permissions": _parse_permissions(row["permissions"]),
            "mfa_enabled": bool(row["mfa_enabled"]),
            "read_only": read_only,
            "read_only_reason": read_only_reason,
        }
        token = _make_token(user, body.client_type, db=db)
    return {
        "token": token,
        "user": user,
        "replaced_previous_session": bool(prior_active),
        "session_notice": (
            f"Signed in on {body.client_type}. Your previous {prior_active['client_type']} session was closed (single-session rule)."
            if prior_active
            else None
        ),
    }


@router.post("/activate-license")
def activate_license(body: ActivateLicenseBody) -> dict:
    key_hash = hashlib.sha256(body.license_key.strip().encode()).hexdigest()
    with _connect() as db:
        row = db.execute("SELECT * FROM local_users WHERE email=?", (body.email.lower().strip(),)).fetchone()
        if not row or not _check_password(body.password, row["password_hash"]):
            raise HTTPException(401, "Invalid credentials")
        lic = db.execute("SELECT * FROM local_licenses WHERE key_hash=? AND user_id=?", (key_hash, row["id"])).fetchone()
        if not lic or lic["status"] != "active" or lic["expires_at"] <= datetime.now(timezone.utc).isoformat():
            raise HTTPException(403, "License key is invalid, expired, or does not match this user")
        now_iso = datetime.now(timezone.utc).isoformat()
        db.execute("UPDATE local_licenses SET activated_at=? WHERE id=?", (now_iso, lic["id"]))
        db.execute("UPDATE local_users SET last_login=? WHERE id=?", (now_iso, row["id"]))
        _audit(db, {"id": row["id"], "role": row["role"]}, "license.activated", "license", lic["id"], row["company_id"])

    user = {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
        "company_id": row["company_id"],
        "license_id": lic["id"],
        "permissions": [],
        "mfa_enabled": False,
    }
    return {"token": _make_token(user, body.client_type), "user": user, "activated": True}


@router.post("/change-password")
def change_password(body: ChangePasswordBody, user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        row = db.execute("SELECT password_hash FROM local_users WHERE id=?", (user["id"],)).fetchone()
        if not row or not _check_password(body.current_password, row["password_hash"]):
            raise HTTPException(401, "Current password is incorrect")
        db.execute("UPDATE local_users SET password_hash=? WHERE id=?", (_password_hash(body.new_password), user["id"]))
        _audit(db, user, "user.password_changed", "user", user["id"], user.get("company_id"))
    return {"changed": True}


@router.post("/logout")
def logout(user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        db.execute("UPDATE local_sessions SET active=0, replaced_reason='User signed out' WHERE id=?", (user["session_id"],))
    return {"revoked": True}


@router.get("/me")
def me(user: dict = Depends(current_user)) -> dict:
    return user


# ============================================================================
# ADMIN PORTAL ENDPOINTS
# ============================================================================
@router.get("/admin/summary")
def admin_summary(user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    with _connect() as db:
        now = datetime.now(timezone.utc).isoformat()
        expiring = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        revenue = db.execute("SELECT COALESCE(SUM(total_paise),0) FROM local_invoices").fetchone()[0]
        credits = db.execute("SELECT COALESCE(SUM(credit_balance_paise),0) FROM local_company_settings").fetchone()[0]
        tokens = db.execute("SELECT COALESCE(SUM(tokens_used),0) FROM local_statements").fetchone()[0]
        ai_cost = db.execute("SELECT COALESCE(SUM(estimated_cost_inr),0) FROM local_statements").fetchone()[0]
        return {
            "companies": db.execute("SELECT COUNT(*) FROM local_companies").fetchone()[0],
            "active_companies": db.execute("SELECT COUNT(*) FROM local_companies WHERE status='active'").fetchone()[0],
            "suspended_companies": db.execute("SELECT COUNT(*) FROM local_companies WHERE status='suspended'").fetchone()[0],
            "users": db.execute("SELECT COUNT(*) FROM local_users WHERE role='user'").fetchone()[0],
            "admin_users": db.execute("SELECT COUNT(*) FROM local_users WHERE role='admin'").fetchone()[0],
            "active_users": db.execute("SELECT COUNT(*) FROM local_users WHERE role='user' AND status='active'").fetchone()[0],
            "inactive_users": db.execute("SELECT COUNT(*) FROM local_users WHERE role='user' AND status!='active'").fetchone()[0],
            "licenses": db.execute("SELECT COUNT(*) FROM local_licenses WHERE status='active' AND expires_at> ?", (now,)).fetchone()[0],
            "trial_licenses": db.execute("SELECT COUNT(*) FROM local_licenses WHERE status='active' AND license_type='trial' AND expires_at> ?", (now,)).fetchone()[0],
            "suspended_licenses": db.execute("SELECT COUNT(*) FROM local_licenses WHERE status IN ('suspended','revoked')").fetchone()[0],
            "expired_licenses": db.execute("SELECT COUNT(*) FROM local_licenses WHERE status='active' AND expires_at<= ?", (now,)).fetchone()[0],
            "expiring_licenses": db.execute("SELECT COUNT(*) FROM local_licenses WHERE status='active' AND expires_at> ? AND expires_at<= ?", (now, expiring)).fetchone()[0],
            "active_sessions": db.execute("SELECT COUNT(*) FROM local_sessions WHERE active=1").fetchone()[0],
            "active_statements": db.execute("SELECT COUNT(*) FROM local_statements WHERE deletion_state='active' AND deleted_at IS NULL").fetchone()[0],
            "archived_statements": db.execute("SELECT COUNT(*) FROM local_statements WHERE deletion_state IN ('archived','customer_hidden') OR deleted_at IS NOT NULL").fetchone()[0],
            "analyses_count": db.execute("SELECT COUNT(*) FROM local_analyses").fetchone()[0],
            "pending_archive_requests": db.execute("SELECT COUNT(*) FROM local_archive_requests WHERE approval_status='pending'").fetchone()[0],
            "open_alerts": db.execute("SELECT COUNT(*) FROM local_alerts WHERE acknowledged=0").fetchone()[0],
            "total_revenue_paise": revenue,
            "total_credits_paise": credits,
            "total_tokens_used": tokens,
            "total_ai_cost_inr": round(float(ai_cost or 0), 4),
            "recent_activity": [
                dict(r)
                for r in db.execute(
                    "SELECT id,actor_id,action,resource_type,resource_id,reason,created_at FROM local_audit ORDER BY created_at DESC LIMIT 10"
                ).fetchall()
            ],
        }


@router.get("/admin/health")
def admin_health(user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    disk_target = DB_PATH.parent if DB_PATH.parent.exists() else Path(".")
    usage = shutil.disk_usage(disk_target)
    pg_mode = is_postgres_configured()
    db_size_bytes = DB_PATH.stat().st_size if (not pg_mode and DB_PATH.exists()) else 0
    claude_configured = bool(os.getenv("ANTHROPIC_API_KEY", "").strip())
    razorpay_configured = not RAZORPAY_KEY_SECRET.startswith("rzp_test_secret_demo")
    with _connect() as db:
        active_sessions = db.execute("SELECT COUNT(*) FROM local_sessions WHERE active=1").fetchone()[0]
        needs_review_docs = db.execute(
            "SELECT COUNT(*) FROM local_statements WHERE deletion_state='active' AND needs_review_count > 0"
        ).fetchone()[0]
    return {
        "status": "healthy",
        "environment": os.getenv("APP_ENV", "development"),
        "engine_version": "1.0.0",
        "database": {
            "driver": "postgresql (neon)" if pg_mode else "sqlite-wal",
            "size_kb": round(db_size_bytes / 1024, 1),
            "status": "connected",
        },
        "storage": {"free_gb": round(usage.free / (1024**3), 2), "retention_days": ARCHIVE_RETENTION_DAYS},
        "ai_gateway": {
            "provider": "anthropic_claude" if claude_configured else "constrained_local_gateway",
            "claude_configured": claude_configured,
            "privacy_masking": "enforced",
        },
        "payments": {"provider": "razorpay", "mode": "live" if razorpay_configured else "sandbox_demo"},
        "active_sessions": active_sessions,
        "review_queue_documents": needs_review_docs,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/admin/supported-banks")
def admin_supported_banks(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    profile_to_ifsc = {pid: prefix for prefix, pid in IFSC_PREFIX_TO_PROFILE.items()}
    dedicated_ids = {"HDFC_V1", "TMB_V1", "CANARA_V1"}
    banks: list[dict] = []
    for pid, spec in BANK_PROFILES.items():
        if pid in dedicated_ids:
            parser_mode = "Dedicated coordinate parser"
        elif pid == "GENERIC_V1":
            parser_mode = "Generic PDF / CSV / TXT fallback"
        else:
            parser_mode = "Universal positioned table + RapidOCR"
        banks.append({
            "profile_id": spec.profile_id,
            "bank_name": spec.bank_name,
            "version": spec.version,
            "ifsc_prefix": profile_to_ifsc.get(pid),
            "parser_mode": parser_mode,
            "date_formats": spec.date_formats,
            "columns": spec.columns,
            "confidence_threshold": spec.confidence_threshold,
        })
    return banks


@router.get("/admin/reports-usage")
def admin_reports_usage(user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    with _connect() as db:
        companies = [
            dict(r)
            for r in db.execute(
                "SELECT c.*, COALESCE(s.billing_mode,'prepaid') AS billing_mode, "
                f"COALESCE(s.operation_price_paise,{DEFAULT_OPERATION_PRICE_PAISE}) AS operation_price_paise, "
                "COALESCE(s.credit_balance_paise,200000) AS credit_balance_paise, "
                "COALESCE(s.daily_token_budget,200000) AS daily_token_budget, "
                "COALESCE(s.monthly_token_budget,3000000) AS monthly_token_budget "
                "FROM local_companies c LEFT JOIN local_company_settings s ON s.company_id=c.id ORDER BY c.name"
            ).fetchall()
        ]
        statements = db.execute(
            "SELECT id,company_id,billing_status,operation_cost_paise,tokens_used,estimated_cost_inr,deletion_state,"
            "ocr_engine,needs_review_count,is_analyzed FROM local_statements"
        ).fetchall()
        invoices = db.execute("SELECT company_id,SUM(total_paise) AS billed_paise,COUNT(*) AS invoice_count FROM local_invoices GROUP BY company_id").fetchall()
        inv_map = {r["company_id"]: dict(r) for r in invoices}

    by_company: dict[str, dict] = {
        c["id"]: {
            "company_id": c["id"],
            "company_name": c["name"],
            "billing_mode": c["billing_mode"],
            "operation_price_paise": c["operation_price_paise"],
            "credit_balance_paise": c["credit_balance_paise"],
            "statements_active": 0,
            "statements_analyzed": 0,
            "needs_review_docs": 0,
            "operations_billed": 0,
            "billed_revenue_paise": inv_map.get(c["id"], {}).get("billed_paise", 0),
            "tokens_used": 0,
            "ai_cost_inr": 0.0,
            "daily_token_budget": c["daily_token_budget"],
            "monthly_token_budget": c["monthly_token_budget"],
        }
        for c in companies
    }
    ocr_engines: dict[str, int] = defaultdict(int)
    for s in statements:
        engine = s["ocr_engine"] or "unknown"
        ocr_engines[engine] += 1
        cid = s["company_id"]
        if cid in by_company:
            row = by_company[cid]
            if s["deletion_state"] == "active":
                row["statements_active"] += 1
            if s["is_analyzed"]:
                row["statements_analyzed"] += 1
            if (s["needs_review_count"] or 0) > 0:
                row["needs_review_docs"] += 1
            if s["billing_status"] == "charged":
                row["operations_billed"] += 1
            row["tokens_used"] += int(s["tokens_used"] or 0)
            row["ai_cost_inr"] = round(row["ai_cost_inr"] + float(s["estimated_cost_inr"] or 0), 4)

    return {"companies": list(by_company.values()), "ocr_engines": dict(ocr_engines)}


@router.get("/admin/companies")
def admin_companies(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT c.*, s.gstin, COALESCE(s.billing_mode,'prepaid') AS billing_mode, "
                f"COALESCE(s.operation_price_paise,{DEFAULT_OPERATION_PRICE_PAISE}) AS operation_price_paise, "
                "COALESCE(s.credit_balance_paise,200000) AS credit_balance_paise, "
                "COALESCE(s.daily_token_budget,200000) AS daily_token_budget, "
                "COALESCE(s.monthly_token_budget,3000000) AS monthly_token_budget, "
                "COALESCE(s.notify_on_archive_retrieval,1) AS notify_on_archive_retrieval, s.notes, "
                "(SELECT COUNT(*) FROM local_users u WHERE u.company_id=c.id AND u.role='user') AS users, "
                "(SELECT COUNT(*) FROM local_statements d WHERE d.company_id=c.id AND d.deleted_at IS NULL AND d.deletion_state='active') AS statements "
                "FROM local_companies c LEFT JOIN local_company_settings s ON s.company_id=c.id ORDER BY c.created_at DESC"
            ).fetchall()
        ]


@router.post("/admin/companies")
def create_company(body: CompanyBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    if not body.name.strip() or body.status not in {"active", "suspended"}:
        raise HTTPException(400, "Company name and valid status are required")
    company_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect() as db:
        db.execute("INSERT INTO local_companies VALUES (?,?,?,?)", (company_id, body.name.strip(), body.status, now_iso))
        db.execute(
            "INSERT INTO local_company_settings (company_id,gstin,billing_mode,operation_price_paise,credit_balance_paise,daily_token_budget,monthly_token_budget,notify_on_archive_retrieval,notes) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                company_id,
                body.gstin.strip().upper() if body.gstin else None,
                body.billing_mode,
                body.operation_price_paise,
                0,
                body.daily_token_budget,
                body.monthly_token_budget,
                1 if body.notify_on_archive_retrieval else 0,
                body.notes,
            ),
        )
        _audit(db, user, "company.created", "company", company_id, company_id, body.reason, None, body.model_dump())
    return {"id": company_id, "name": body.name.strip(), "status": body.status}


@router.patch("/admin/companies/{company_id}")
def update_company(company_id: str, body: CompanyBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    with _connect() as db:
        before = _get_company_with_settings(db, company_id)
        if not before:
            raise HTTPException(404, "Company not found")
        price_changed = before["operation_price_paise"] != body.operation_price_paise or before["billing_mode"] != body.billing_mode
        if price_changed and not (body.reason and body.reason.strip()):
            raise HTTPException(400, "A recorded reason is required when overriding pricing or billing mode")
        db.execute("UPDATE local_companies SET name=?,status=? WHERE id=?", (body.name.strip(), body.status, company_id))
        db.execute(
            "UPDATE local_company_settings SET gstin=?,billing_mode=?,operation_price_paise=?,daily_token_budget=?,monthly_token_budget=?,notify_on_archive_retrieval=?,notes=? WHERE company_id=?",
            (
                body.gstin.strip().upper() if body.gstin else None,
                body.billing_mode,
                body.operation_price_paise,
                body.daily_token_budget,
                body.monthly_token_budget,
                1 if body.notify_on_archive_retrieval else 0,
                body.notes,
                company_id,
            ),
        )
        if body.status == "suspended":
            db.execute(
                "UPDATE local_sessions SET active=0, replaced_reason='Company suspended' WHERE user_id IN (SELECT id FROM local_users WHERE company_id=?)",
                (company_id,),
            )
        after = _get_company_with_settings(db, company_id)
        _audit(db, user, "company.updated", "company", company_id, company_id, body.reason, before, after)
    return after or {}


@router.post("/admin/companies/{company_id}/credits")
def adjust_company_credits(company_id: str, body: CreditAdjustmentBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    with _connect() as db:
        comp = _get_company_with_settings(db, company_id)
        if not comp:
            raise HTTPException(404, "Company not found")
        delta = body.amount_paise
        if body.entry_type in {"topup", "refund", "waiver"} and body.amount_paise <= 0:
            raise HTTPException(400, "Amount must be positive for top-up, refund, or waiver")
        new_balance = int(comp["credit_balance_paise"]) + delta
        if new_balance < 0:
            raise HTTPException(400, "Credit adjustment would result in negative wallet balance")
        idem = f"admin-{body.entry_type}-{company_id}-{uuid.uuid4().hex[:12]}"
        _record_ledger_and_charge(db, company_id, body.entry_type, delta, idem, body.description, user["id"], body.razorpay_payment_id)
        db.execute("UPDATE local_company_settings SET credit_balance_paise=? WHERE company_id=?", (new_balance, company_id))
        inv = None
        if body.entry_type == "topup" and body.issue_gst_invoice:
            inv = _create_gst_invoice(db, company_id, delta, body.description, body.razorpay_payment_id)
        _audit(
            db,
            user,
            f"billing.{body.entry_type}",
            "company",
            company_id,
            company_id,
            body.reason,
            {"credit_balance_paise": comp["credit_balance_paise"]},
            {"credit_balance_paise": new_balance, "invoice": inv},
        )
    return {"company_id": company_id, "credit_balance_paise": new_balance, "invoice": inv}


@router.get("/admin/ledger")
def admin_ledger(company_id: Optional[str] = None, user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        if company_id:
            rows = db.execute(
                "SELECT l.*, c.name AS company_name FROM local_ledger l LEFT JOIN local_companies c ON c.id=l.company_id WHERE l.company_id=? ORDER BY l.created_at DESC LIMIT 200",
                (company_id,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT l.*, c.name AS company_name FROM local_ledger l LEFT JOIN local_companies c ON c.id=l.company_id ORDER BY l.created_at DESC LIMIT 200"
            ).fetchall()
        return [dict(r) for r in rows]


@router.get("/admin/invoices")
def admin_invoices(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT i.*, c.name AS company_name FROM local_invoices i LEFT JOIN local_companies c ON c.id=i.company_id ORDER BY i.issued_at DESC LIMIT 200"
            ).fetchall()
        ]


@router.get("/admin/invoices/{invoice_id}/pdf")
def admin_invoice_pdf(invoice_id: str, user: dict = Depends(current_user)) -> Response:
    require_admin(user)
    with _connect() as db:
        row = db.execute(
            "SELECT i.*, c.name AS company_name FROM local_invoices i JOIN local_companies c ON c.id=i.company_id WHERE i.id=?",
            (invoice_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Invoice not found")
    pdf = generate_gst_invoice_pdf(
        row["invoice_number"],
        row["company_name"],
        row["company_gstin"],
        row["sac_code"],
        row["subtotal_paise"],
        row["cgst_paise"],
        row["sgst_paise"],
        row["igst_paise"],
        row["total_paise"],
        row["razorpay_payment_id"],
        row["issued_at"],
        row["description"] or "BankIntel SaaS Services",
    )
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{row["invoice_number"]}.pdf"'})


@router.post("/enquiry")
def submit_enquiry(body: EnquiryBody, request: Request) -> dict:
    ip = request.client.host if request.client else "unknown"
    _rate_limit(f"enquiry:{ip}", limit=10, window_seconds=300)
    eid = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect() as db:
        db.execute(
            "INSERT INTO local_enquiries (id,customer_type,name,email,phone,organization,notes,status,created_at) VALUES (?,?,?,?,?,?,?,'new',?)",
            (eid, body.customer_type, body.name.strip(), body.email.lower().strip(), body.phone, body.organization, body.notes, now_iso),
        )
        _create_alert(db, "info", "customer_enquiry", f"New {body.customer_type} financier demo enquiry from {body.name} ({body.email})")
    return {"id": eid, "status": "received", "message": "Enquiry received. Our team will verify your details and issue a trial or annual license agreement."}


@router.get("/admin/enquiries")
def list_enquiries(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM local_enquiries ORDER BY created_at DESC LIMIT 100").fetchall()]


@router.get("/admin/users")
def admin_users(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        rows = db.execute(
            "SELECT u.id,u.email,u.name,u.role,u.company_id,u.status,u.last_login,u.permissions,u.mfa_enabled,u.phone,"
            "c.name AS company_name, l.id AS license_id, l.status AS license_status, l.license_type, l.expires_at, "
            "l.operations_limit, l.operations_used, l.custom_price_paise, l.key_last4, "
            "(SELECT COUNT(*) FROM local_sessions s WHERE s.user_id=u.id AND s.active=1) AS active_sessions "
            "FROM local_users u "
            "LEFT JOIN local_companies c ON c.id=u.company_id "
            "LEFT JOIN local_licenses l ON l.user_id=u.id "
            "ORDER BY u.role, u.email"
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        item["permissions"] = _parse_permissions(item.get("permissions"))
        item["mfa_enabled"] = bool(item.get("mfa_enabled"))
        result.append(item)
    return result


@router.post("/admin/users")
def create_user(body: UserBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    if body.role == "user" and not body.company_id:
        raise HTTPException(400, "Customer users must belong to a company")
    if len(body.password or "") < 10:
        raise HTTPException(400, "Password must be at least 10 characters")
    perms = [p for p in body.permissions if p in ALL_ADMIN_PERMS] if body.role == "admin" else []
    if body.role == "admin" and not perms:
        perms = ["platform_manage"]
    new_id = str(uuid.uuid4())
    try:
        with _connect() as db:
            db.execute(
                "INSERT INTO local_users (id,email,name,role,password_hash,company_id,status,permissions,phone,mfa_enabled) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id,
                    body.email.lower().strip(),
                    body.name.strip(),
                    body.role,
                    _password_hash(body.password),
                    body.company_id,
                    body.status,
                    json.dumps(perms),
                    body.phone,
                    1 if (body.role == "admin" and body.mfa_enabled) else 0,
                ),
            )
            _audit(db, user, "user.created", "user", new_id, body.company_id, body.reason, None, {"email": body.email, "role": body.role, "permissions": perms})
    except DB_INTEGRITY_ERROR as exc:
        raise HTTPException(409, "Email is already registered") from exc
    return {"id": new_id, "email": body.email.lower().strip(), "name": body.name.strip(), "role": body.role, "company_id": body.company_id, "status": body.status, "permissions": perms}


@router.patch("/admin/users/{user_id}")
def update_user(user_id: str, body: UserBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    with _connect() as db:
        existing = db.execute("SELECT * FROM local_users WHERE id=?", (user_id,)).fetchone()
        if not existing:
            raise HTTPException(404, "User not found")
        before = {"email": existing["email"], "name": existing["name"], "role": existing["role"], "status": existing["status"], "permissions": _parse_permissions(existing["permissions"])}
        perms = [p for p in body.permissions if p in ALL_ADMIN_PERMS] if body.role == "admin" else []
        if body.role == "admin" and not perms:
            perms = before["permissions"] or ["platform_manage"]
        db.execute(
            "UPDATE local_users SET email=?,name=?,role=?,company_id=?,status=?,permissions=?,phone=? WHERE id=?",
            (
                body.email.lower().strip(),
                body.name.strip(),
                body.role,
                body.company_id,
                body.status,
                json.dumps(perms),
                body.phone,
                user_id,
            ),
        )
        if body.password:
            if len(body.password) < 10:
                raise HTTPException(400, "New password must be at least 10 characters")
            db.execute("UPDATE local_users SET password_hash=? WHERE id=?", (_password_hash(body.password), user_id))
        if body.status != "active":
            db.execute("UPDATE local_sessions SET active=0, replaced_reason='User suspended or deactivated' WHERE user_id=?", (user_id,))
        after = {"email": body.email.lower().strip(), "name": body.name.strip(), "role": body.role, "status": body.status, "permissions": perms}
        _audit(db, user, "user.updated", "user", user_id, body.company_id, body.reason, before, after)
    return {"id": user_id, **after}


@router.post("/admin/mfa/setup")
def admin_mfa_setup(user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    enc_secret = encrypt_text_secret(secret, "mfa-secret-v1", f"mfa:{user['id']}")
    with _connect() as db:
        db.execute("UPDATE local_users SET mfa_secret=?, last_totp_step=NULL WHERE id=?", (enc_secret, user["id"]))
        _audit(db, user, "admin.mfa_secret_generated", "user", user["id"])
    uri = f"otpauth://totp/BankIntel:{user['email']}?secret={secret}&issuer=BankIntel"
    resp: dict[str, Any] = {"secret": secret, "otpauth_uri": uri}
    # Never expose live TOTP verification code in production API responses
    if os.getenv("APP_ENV", "development").strip().lower() != "production":
        resp["demo_current_code"] = _totp_code(secret)
    return resp


@router.post("/admin/mfa/verify")
def admin_mfa_verify(body: MfaVerifyBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    with _connect() as db:
        row = db.execute("SELECT mfa_secret FROM local_users WHERE id=?", (user["id"],)).fetchone()
        if not row or not row["mfa_secret"]:
            raise HTTPException(400, "Generate an MFA secret first")
        secret = decrypt_text_secret(row["mfa_secret"], "mfa-secret-v1", f"mfa:{user['id']}")
        if not _verify_totp(secret, body.code):
            raise HTTPException(400, "Invalid 6-digit MFA code")
        db.execute("UPDATE local_users SET mfa_enabled=1 WHERE id=?", (user["id"],))
        _audit(db, user, "admin.mfa_enabled", "user", user["id"])
    return {"mfa_enabled": True}


@router.post("/admin/mfa/disable")
def admin_mfa_disable(body: MfaDisableBody = MfaDisableBody(), user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    with _connect() as db:
        row = db.execute("SELECT password_hash, mfa_enabled, mfa_secret FROM local_users WHERE id=?", (user["id"],)).fetchone()
        if not row:
            raise HTTPException(404, "Admin user not found")
        if not body.password or not _check_password(body.password, row["password_hash"]):
            raise HTTPException(403, "Current password is required to disable MFA")
        if row["mfa_enabled"] and row["mfa_secret"]:
            if not body.code:
                raise HTTPException(403, "Current 6-digit authenticator code is required to disable MFA")
            mfa_secret = decrypt_text_secret(row["mfa_secret"], "mfa-secret-v1", f"mfa:{user['id']}")
            if not _verify_totp(mfa_secret, body.code):
                raise HTTPException(403, "Invalid 6-digit MFA code")
        db.execute("UPDATE local_users SET mfa_enabled=0, mfa_secret=NULL, last_totp_step=NULL WHERE id=?", (user["id"],))
        _audit(db, user, "admin.mfa_disabled", "user", user["id"], reason="Admin verified & requested MFA reset")
    return {"mfa_enabled": False}


@router.post("/admin/users/{user_id}/license")
def issue_license(user_id: str, body: LicenseBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    key = "BI-" + secrets.token_urlsafe(24)
    license_id = str(uuid.uuid4())
    expiry = (datetime.now(timezone.utc) + timedelta(days=body.days)).isoformat()
    with _connect() as db:
        target = db.execute("SELECT company_id,role FROM local_users WHERE id=?", (user_id,)).fetchone()
        if not target or target["role"] != "user" or target["company_id"] != body.company_id:
            raise HTTPException(400, "License company must match a registered customer user")
        db.execute("DELETE FROM local_licenses WHERE user_id=?", (user_id,))
        db.execute(
            "INSERT INTO local_licenses (id,company_id,user_id,key_hash,key_last4,status,expires_at,operations_limit,license_type,custom_price_paise,notes) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                license_id,
                body.company_id,
                user_id,
                hashlib.sha256(key.encode()).hexdigest(),
                key[-4:],
                "active",
                expiry,
                body.operations_limit,
                body.license_type,
                body.custom_price_paise,
                body.reason,
            ),
        )
        _audit(
            db,
            user,
            "license.issued",
            "license",
            license_id,
            body.company_id,
            body.reason,
            None,
            {"user_id": user_id, "license_type": body.license_type, "days": body.days, "operations_limit": body.operations_limit},
        )
    return {"id": license_id, "key": key, "expires_at": expiry, "status": "active", "license_type": body.license_type}


@router.patch("/admin/licenses/{license_id}")
def manage_license(license_id: str, body: LicenseActionBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    with _connect() as db:
        lic = db.execute("SELECT * FROM local_licenses WHERE id=?", (license_id,)).fetchone()
        if not lic:
            raise HTTPException(404, "License not found")
        before = dict(lic)

        if body.action == "renew":
            new_exp = (datetime.now(timezone.utc) + timedelta(days=body.days)).isoformat()
            db.execute(
                "UPDATE local_licenses SET status='active', expires_at=?, operations_limit=COALESCE(?, operations_limit) WHERE id=?",
                (new_exp, body.operations_limit, license_id),
            )
        elif body.action == "suspend":
            db.execute("UPDATE local_licenses SET status='suspended' WHERE id=?", (license_id,))
            db.execute("UPDATE local_sessions SET active=0, replaced_reason='License suspended by admin' WHERE user_id=?", (lic["user_id"],))
        elif body.action == "revoke":
            db.execute("UPDATE local_licenses SET status='revoked' WHERE id=?", (license_id,))
            db.execute("UPDATE local_sessions SET active=0, replaced_reason='License revoked by admin' WHERE user_id=?", (lic["user_id"],))
        elif body.action == "reactivate":
            if lic["status"] == "revoked":
                raise HTTPException(400, "Revoked licenses cannot be reactivated; issue a replacement license")
            db.execute("UPDATE local_licenses SET status='active' WHERE id=?", (license_id,))
        elif body.action == "convert_to_paid":
            new_exp = (datetime.now(timezone.utc) + timedelta(days=body.days)).isoformat()
            db.execute(
                "UPDATE local_licenses SET license_type='standard', status='active', expires_at=?, operations_limit=? WHERE id=?",
                (new_exp, body.operations_limit, license_id),
            )
        elif body.action == "transfer":
            if not body.target_user_id:
                raise HTTPException(400, "target_user_id is required to transfer a license")
            target = db.execute("SELECT * FROM local_users WHERE id=?", (body.target_user_id,)).fetchone()
            if not target or target["role"] != "user" or target["company_id"] != lic["company_id"]:
                raise HTTPException(400, "Replacement user must be an active customer user in the same company")
            if db.execute("SELECT 1 FROM local_licenses WHERE user_id=?", (body.target_user_id,)).fetchone():
                raise HTTPException(409, "Replacement user already holds a license")
            db.execute("UPDATE local_sessions SET active=0, replaced_reason='License transferred to replacement user' WHERE user_id=?", (lic["user_id"],))
            db.execute("UPDATE local_licenses SET user_id=? WHERE id=?", (body.target_user_id, license_id))

        after = dict(db.execute("SELECT * FROM local_licenses WHERE id=?", (license_id,)).fetchone())
        _audit(db, user, f"license.{body.action}", "license", license_id, lic["company_id"], body.reason, before, after)
    return after


@router.get("/admin/sessions")
def admin_sessions(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT s.*, u.email, u.name, u.role, c.name AS company_name "
                "FROM local_sessions s JOIN local_users u ON u.id=s.user_id "
                "LEFT JOIN local_companies c ON c.id=u.company_id "
                "WHERE s.active=1 ORDER BY s.created_at DESC"
            ).fetchall()
        ]


@router.delete("/admin/sessions/{session_id}")
def terminate_session(session_id: str, reason: str = Query(default="Admin forced sign-out"), user: dict = Depends(current_user)) -> dict:
    require_admin(user, "platform_manage")
    with _connect() as db:
        row = db.execute("SELECT * FROM local_sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Session not found")
        db.execute("UPDATE local_sessions SET active=0, replaced_reason=? WHERE id=?", (reason, session_id))
        _audit(db, user, "session.terminated", "session", session_id, None, reason)
    return {"terminated": True}


# ============================================================================
# AUDITED CUSTOMER FILES & BANK PROFILE EXTRACTOR (ADMIN)
# ============================================================================
@router.get("/admin/files")
def admin_list_files(
    company_id: Optional[str] = None,
    search: Optional[str] = None,
    user: dict = Depends(current_user),
) -> list[dict]:
    require_admin(user, "file_access")
    with _connect() as db:
        rows = db.execute(
            "SELECT s.id,s.owner_id,s.filename,s.created_at,s.company_id,s.folder_name,s.file_hash,s.file_size_bytes,"
            "s.billing_status,s.operation_cost_paise,s.deletion_state,s.bank_profile_id,s.bank_name,"
            "s.account_number_masked,s.statement_period,s.txn_count,s.needs_review_count,s.is_analyzed,"
            "c.name AS company_name, u.email AS owner_email "
            "FROM local_statements s "
            "LEFT JOIN local_companies c ON c.id=s.company_id "
            "LEFT JOIN local_users u ON u.id=s.owner_id "
            "WHERE s.deletion_state='active' AND s.deleted_at IS NULL "
            "ORDER BY s.created_at DESC LIMIT 200"
        ).fetchall()
    items = []
    q = (search or "").strip().lower()
    for r in rows:
        if company_id and r["company_id"] != company_id:
            continue
        if q and q not in r["filename"].lower() and q not in (r["bank_name"] or "").lower() and q not in (r["company_name"] or "").lower():
            continue
        items.append(
            {
                "id": r["id"],
                "filename": r["filename"],
                "company_id": r["company_id"],
                "company_name": r["company_name"],
                "owner_email": r["owner_email"],
                "folder_name": r["folder_name"],
                "created_at": r["created_at"],
                "file_size_bytes": r["file_size_bytes"],
                "bank_profile_id": r["bank_profile_id"],
                "bank_name": r["bank_name"],
                "account_number_masked": r["account_number_masked"],
                "statement_period": r["statement_period"],
                "transaction_count": int(r["txn_count"] or 0),
                "needs_review_count": int(r["needs_review_count"] or 0),
                "analyzed": bool(r["is_analyzed"]),
                "billing_status": r["billing_status"],
            }
        )
    return items


@router.post("/admin/files/{statement_id}/inspect")
def admin_inspect_file(statement_id: str, body: FileInspectBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "file_access")
    doc = _load_statement(statement_id, user, allow_admin=True)
    payload = doc["payload"]
    meta = dict(payload.get("extraction", {}).get("bank_metadata", {}))
    raw_acct = meta.pop("account_number_raw", None)
    with _connect() as db:
        _audit(
            db,
            user,
            "admin.file_unmasked_inspect" if body.unmask_account else "admin.file_inspect",
            "statement",
            statement_id,
            doc.get("company_id"),
            body.reason,
        )
    if body.unmask_account and raw_acct:
        meta["account_number_unmasked"] = raw_acct
    return {
        "id": doc["id"],
        "filename": doc["filename"],
        "company_id": doc.get("company_id"),
        "bank_metadata": meta,
        "ocr_engine": payload.get("extraction", {}).get("ocr_engine"),
        "page_count": payload.get("extraction", {}).get("page_count"),
        "tamper_signals": payload.get("extraction", {}).get("tamper_signals", []),
        "needs_review_count": payload.get("extraction", {}).get("needs_review_count", 0),
        "transaction_count": len(payload.get("extraction", {}).get("transactions", [])),
        "analyzed": bool(payload.get("analysis")),
    }


@router.patch("/admin/files/{statement_id}/bank-profile")
def admin_update_bank_profile(statement_id: str, body: BankProfileEditBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "file_access")
    doc = _load_statement(statement_id, user, allow_admin=True)
    payload = doc["payload"]
    meta = payload["extraction"]["bank_metadata"]
    before = dict(meta)
    for field in ("account_holder", "bank_name", "branch_name", "ifsc_code", "account_type", "statement_period"):
        val = getattr(body, field)
        if val is not None:
            meta[field] = val.strip()
    _save_payload(statement_id, payload)
    with _connect() as db:
        _audit(db, user, "bank_profile.updated", "statement", statement_id, doc.get("company_id"), body.reason, before, meta)
    return {"updated": True, "bank_metadata": meta}


@router.get("/admin/files/{statement_id}/bank-profile-pdf")
def admin_bank_profile_pdf(
    statement_id: str,
    reason: str = Query(min_length=4),
    unmask: bool = Query(default=False),
    user: dict = Depends(current_user),
) -> Response:
    require_admin(user, "file_access")
    doc = _load_statement(statement_id, user, allow_admin=True)
    payload = doc["payload"]
    meta = BankProfileMetadata(**payload["extraction"]["bank_metadata"])
    with _connect() as db:
        comp = db.execute("SELECT name FROM local_companies WHERE id=?", (doc.get("company_id"),)).fetchone()
        _audit(
            db,
            user,
            "bank_profile.pdf_downloaded",
            "statement",
            statement_id,
            doc.get("company_id"),
            f"{reason}{' [UNMASKED]' if unmask else ''}",
        )
    company_name = comp["name"] if comp else "Customer Company"
    data = generate_bank_details_pdf(
        company_name,
        doc["filename"],
        meta,
        unmasked_account_number=meta.account_number_raw if unmask else None,
    )
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="bank-profile-details.pdf"'})


# ============================================================================
# ARCHIVE VAULT & TWO-PERSON APPROVAL WORKFLOW
# ============================================================================
@router.get("/admin/archive")
def admin_archive_vault(user: dict = Depends(current_user)) -> dict:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        archived_rows = db.execute(
            "SELECT s.id,s.filename,s.company_id,s.deleted_at,s.archive_expires_at,s.deletion_state,s.deleted_by,s.file_size_bytes,"
            "c.name AS company_name, u.email AS owner_email "
            "FROM local_statements s LEFT JOIN local_companies c ON c.id=s.company_id LEFT JOIN local_users u ON u.id=s.owner_id "
            "WHERE s.deletion_state IN ('archived','customer_hidden','erased') OR s.deleted_at IS NOT NULL "
            "ORDER BY COALESCE(s.deleted_at, s.created_at) DESC LIMIT 200"
        ).fetchall()
        req_rows = db.execute(
            "SELECT r.*, s.filename, c.name AS company_name, req_u.email AS requested_by_email, app_u.email AS approved_by_email "
            "FROM local_archive_requests r "
            "JOIN local_statements s ON s.id=r.statement_id "
            "LEFT JOIN local_companies c ON c.id=r.company_id "
            "LEFT JOIN local_users req_u ON req_u.id=r.requested_by "
            "LEFT JOIN local_users app_u ON app_u.id=r.approved_by "
            "ORDER BY r.created_at DESC LIMIT 100"
        ).fetchall()
    return {
        "archived_files": [dict(r) for r in archived_rows],
        "retrieval_requests": [dict(r) for r in req_rows],
    }


@router.post("/admin/archive/{statement_id}/request")
def request_archive_retrieval(statement_id: str, body: ArchiveRequestBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        row = db.execute("SELECT * FROM local_statements WHERE id=?", (statement_id,)).fetchone()
        if not row or row["deletion_state"] == "active":
            raise HTTPException(404, "Archived statement not found")
        if row["deletion_state"] == "erased":
            raise HTTPException(410, "Statement has already been permanently erased")
        req_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO local_archive_requests (id,company_id,statement_id,requested_by,reason,approval_status,created_at) VALUES (?,?,?,?,?,'pending',?)",
            (req_id, row["company_id"], statement_id, user["id"], body.reason, now_iso),
        )
        _audit(db, user, "archive.retrieval_requested", "statement", statement_id, row["company_id"], body.reason)
        _create_alert(
            db,
            "info",
            "archive_two_person",
            f"Archive retrieval requested by {user['email']} for {row['filename']} (awaiting second approver)",
            row["company_id"],
        )
    return {"id": req_id, "approval_status": "pending"}


@router.post("/admin/archive/requests/{request_id}/decide")
def decide_archive_retrieval(request_id: str, body: ArchiveDecisionBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        req = db.execute("SELECT * FROM local_archive_requests WHERE id=?", (request_id,)).fetchone()
        if not req:
            raise HTTPException(404, "Archive retrieval request not found")
        if req["approval_status"] != "pending":
            raise HTTPException(409, "Request has already been resolved")
        if req["requested_by"] == user["id"]:
            _create_alert(
                db,
                "critical",
                "two_person_violation",
                f"Blocked self-approval attempt by {user['email']} on archive request {request_id}",
                req["company_id"],
            )
            raise HTTPException(403, "Two-person rule: a different admin approver must decide this request")

        now = datetime.now(timezone.utc)
        token = secrets.token_urlsafe(24) if body.decision == "approved" else None
        expires = (now + timedelta(minutes=15)).isoformat() if body.decision == "approved" else None
        comp = _get_company_with_settings(db, req["company_id"]) if req["company_id"] else None
        notified = 1 if (body.decision == "approved" and comp and comp["notify_on_archive_retrieval"]) else 0

        db.execute(
            "UPDATE local_archive_requests SET approved_by=?, approval_status=?, download_token=?, token_expires_at=?, company_notified=?, resolved_at=? WHERE id=?",
            (user["id"], body.decision, token, expires, notified, now.isoformat(), request_id),
        )
        _audit(
            db,
            user,
            f"archive.retrieval_{body.decision}",
            "archive_request",
            request_id,
            req["company_id"],
            body.reason or req["reason"],
            {"requested_by": req["requested_by"]},
            {"approved_by": user["id"], "company_notified": bool(notified)},
        )
    return {"id": request_id, "approval_status": body.decision, "download_token": token, "token_expires_at": expires, "company_notified": bool(notified)}


@router.get("/admin/archive/download/{token}")
def download_archived_via_token(token: str, user: dict = Depends(current_user)) -> Response:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        req = db.execute("SELECT * FROM local_archive_requests WHERE download_token=? AND approval_status='approved'", (token,)).fetchone()
        if not req or not req["token_expires_at"] or req["token_expires_at"] <= datetime.now(timezone.utc).isoformat():
            raise HTTPException(403, "Short-lived archive download link is invalid or expired")
        row = db.execute("SELECT * FROM local_statements WHERE id=?", (req["statement_id"],)).fetchone()
        if not row or row["deletion_state"] == "erased":
            raise HTTPException(404, "Archived file no longer available")
        _audit(db, user, "archive.short_lived_download", "statement", row["id"], row["company_id"], req["reason"])
    payload = decrypt_json_blob(row["payload"], aad=f"stmt:{row['id']}")
    export_json = json.dumps(
        {
            "statement_id": row["id"],
            "filename": row["filename"],
            "archived_at": row["deleted_at"],
            "archive_expires_at": row["archive_expires_at"],
            "bank_metadata": {k: v for k, v in payload.get("extraction", {}).get("bank_metadata", {}).items() if k != "account_number_raw"},
            "transaction_count": len(payload.get("extraction", {}).get("transactions", [])),
            "analysis": payload.get("analysis"),
        },
        indent=2,
    ).encode("utf-8")
    return Response(export_json, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="archived-{row["filename"]}.json"'})


@router.post("/admin/archive/{statement_id}/restore")
def restore_archived_statement(statement_id: str, body: ArchiveRequestBody, user: dict = Depends(current_user)) -> dict:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        row = db.execute("SELECT * FROM local_statements WHERE id=?", (statement_id,)).fetchone()
        if not row or row["deletion_state"] == "active":
            raise HTTPException(404, "Archived statement not found")
        if row["deletion_state"] == "erased":
            raise HTTPException(410, "Cannot restore a permanently erased statement")
        approved = db.execute(
            "SELECT 1 FROM local_archive_requests WHERE statement_id=? AND approval_status='approved'",
            (statement_id,),
        ).fetchone()
        if not approved:
            raise HTTPException(403, "Two-person approval is required before restoring an archived customer file")
        db.execute(
            "UPDATE local_statements SET deleted_at=NULL, archive_expires_at=NULL, deletion_state='active' WHERE id=?",
            (statement_id,),
        )
        _audit(db, user, "archive.restored", "statement", statement_id, row["company_id"], body.reason)
    return {"restored": True, "statement_id": statement_id}


@router.delete("/admin/archive/{statement_id}/erase")
def permanently_erase_statement(statement_id: str, reason: str = Query(min_length=4), user: dict = Depends(current_user)) -> dict:
    require_admin(user, "archive_retrieve")
    with _connect() as db:
        row = db.execute("SELECT * FROM local_statements WHERE id=?", (statement_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Statement not found")
        if row["deletion_state"] == "erased":
            return {"erased": True}
        scrubbed_payload = encrypt_json_blob(
            {"id": row["id"], "filename": "[ERASED]", "extraction": {"transactions": [], "bank_metadata": {}}, "analysis": None},
            aad=f"stmt:{row['id']}",
        )
        db.execute(
            "UPDATE local_statements SET filename='[PERMANENTLY ERASED]', payload=?, deletion_state='erased', file_hash=NULL WHERE id=?",
            (scrubbed_payload, statement_id),
        )
        _audit(db, user, "archive.permanently_erased", "statement", statement_id, row["company_id"], reason)
    return {"erased": True, "statement_id": statement_id}


# ============================================================================
# AUDIT LOG & SECURITY ALERTS
# ============================================================================
@router.get("/admin/audit")
def admin_audit(
    action: Optional[str] = None,
    company_id: Optional[str] = None,
    search: Optional[str] = None,
    user: dict = Depends(current_user),
) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        rows = db.execute("SELECT * FROM local_audit ORDER BY created_at DESC LIMIT 300").fetchall()
    result = []
    q = (search or "").strip().lower()
    for r in rows:
        if action and action not in r["action"]:
            continue
        if company_id and r["company_id"] != company_id:
            continue
        if q and q not in r["action"].lower() and q not in (r["reason"] or "").lower() and q not in (r["resource_id"] or "").lower() and q not in r["actor_id"].lower():
            continue
        result.append(dict(r))
    return result


@router.get("/admin/audit/export")
def export_audit_csv(user: dict = Depends(current_user)) -> Response:
    require_admin(user, "security_audit")
    with _connect() as db:
        rows = db.execute("SELECT id,created_at,actor_id,actor_portal,action,resource_type,resource_id,company_id,reason FROM local_audit ORDER BY created_at DESC LIMIT 2000").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "created_at", "actor_id", "actor_portal", "action", "resource_type", "resource_id", "company_id", "reason"])
    for r in rows:
        writer.writerow([r["id"], r["created_at"], r["actor_id"], r["actor_portal"], r["action"], r["resource_type"], r["resource_id"], r["company_id"], r["reason"]])
    return Response(buf.getvalue().encode("utf-8"), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="bankintel-audit-log.csv"'})


@router.get("/admin/audit/verify-chain")
def verify_admin_audit_chain(user: dict = Depends(current_user)) -> dict:
    require_admin(user, "security_audit")
    with _connect() as db:
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT id,actor_id,action,resource_type,resource_id,company_id,reason,created_at,prev_hash,entry_hash "
                "FROM local_audit ORDER BY rowid ASC"
            ).fetchall()
        ]
    return verify_audit_chain(rows)


@router.get("/admin/security/waf-events")
def list_waf_security_events(user: dict = Depends(current_user)) -> dict:
    require_admin(user, "security_audit")
    events = get_recent_waf_events()
    return {"count": len(events), "events": events}


@router.post("/admin/privacy/purge-expired")
def admin_purge_expired_raw_data(
    days: int = Query(default=RAW_RETENTION_DAYS, ge=0, le=3650),
    user: dict = Depends(current_user),
) -> dict:
    require_admin(user, "platform_manage")
    result = purge_expired_raw_data(days=days)
    with _connect() as db:
        _audit(
            db,
            user,
            "privacy.raw_pii_purged",
            "statement",
            None,
            reason=f"Purged raw PII older than {days} day(s)",
            after_state=result,
        )
    return result


@router.get("/admin/alerts")
def admin_alerts(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM local_alerts ORDER BY acknowledged ASC, created_at DESC LIMIT 100").fetchall()]


@router.post("/admin/alerts/{alert_id}/ack")
def ack_alert(alert_id: str, user: dict = Depends(current_user)) -> dict:
    require_admin(user)
    with _connect() as db:
        db.execute("UPDATE local_alerts SET acknowledged=1, acknowledged_by=? WHERE id=?", (user["id"], alert_id))
        _audit(db, user, "alert.acknowledged", "alert", alert_id)
    return {"acknowledged": True}


# ============================================================================
# CUSTOMER WORKSPACE, STATEMENTS, ANALYSES & BILLING
# ============================================================================
@router.get("/overview")
def overview(user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        if user["role"] == "admin":
            rows = db.execute("SELECT id,payload,created_at FROM local_statements WHERE deletion_state='active' AND deleted_at IS NULL").fetchall()
            balance_ops = "Admin"
        else:
            rows = db.execute(
                "SELECT id,payload,created_at FROM local_statements WHERE owner_id=? AND deletion_state='active' AND deleted_at IS NULL",
                (user["id"],),
            ).fetchall()
            comp = _get_company_with_settings(db, user["company_id"]) if user.get("company_id") else None
            lic = db.execute("SELECT operations_limit,operations_used FROM local_licenses WHERE user_id=?", (user["id"],)).fetchone()
            if comp and comp["billing_mode"] in {"annual_subscription", "custom_subscription"}:
                wallet_ops = 999
            elif comp and comp["operation_price_paise"] > 0:
                wallet_ops = comp["credit_balance_paise"] // comp["operation_price_paise"]
            else:
                wallet_ops = 999
            if lic and lic["operations_limit"] is not None:
                balance_ops = min(wallet_ops, max(0, lic["operations_limit"] - lic["operations_used"]))
            else:
                balance_ops = wallet_ops
    docs = [(decrypt_json_blob(row["payload"], aad=f"stmt:{row['id']}"), row["created_at"]) for row in rows]
    return {
        "statements": len(docs),
        "reports": sum(bool(d.get("analysis")) for d, _ in docs),
        "needs_review": sum(d.get("extraction", {}).get("needs_review_count", 0) for d, _ in docs),
        "operations_balance": balance_ops,
        "recent": [{"id": d["id"], "filename": d["filename"], "created_at": created_at, "analyzed": bool(d.get("analysis"))} for d, created_at in docs[-5:][::-1]],
    }


@router.get("/statements")
def list_statements(user: dict = Depends(current_user)) -> list[dict]:
    with _connect() as db:
        if user["role"] == "admin":
            rows = db.execute(
                "SELECT id,filename,created_at,payload,folder_name,billing_status,file_size_bytes FROM local_statements WHERE deletion_state='active' AND deleted_at IS NULL ORDER BY created_at DESC"
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id,filename,created_at,payload,folder_name,billing_status,file_size_bytes FROM local_statements WHERE owner_id=? AND deletion_state='active' AND deleted_at IS NULL ORDER BY created_at DESC",
                (user["id"],),
            ).fetchall()
    result = []
    for row in rows:
        p = decrypt_json_blob(row["payload"], aad=f"stmt:{row['id']}")
        meta = p.get("extraction", {}).get("bank_metadata", {})
        result.append(
            {
                "id": row["id"],
                "filename": row["filename"],
                "created_at": row["created_at"],
                "folder_name": row["folder_name"] or "Root",
                "billing_status": row["billing_status"],
                "file_size_bytes": row["file_size_bytes"],
                "bank_name": meta.get("bank_name"),
                "statement_period": meta.get("statement_period"),
                "transaction_count": len(p["extraction"].get("transactions", [])),
                "needs_review_count": p["extraction"].get("needs_review_count", 0),
                "analyzed": bool(p.get("analysis")),
            }
        )
    return result


@router.post("/statements")
async def upload_statement(
    file: UploadFile = File(...),
    pdf_password: Optional[str] = Form(default=None),
    folder_name: Optional[str] = Form(default="Root"),
    user: dict = Depends(current_user),
) -> dict:
    _require_writable_license(user)
    content = await file.read()
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "Files must be 25 MB or smaller")
    pdf_warnings = (
        inspect_pdf_upload(content, file.filename)
        if (file.filename or "").lower().endswith(".pdf") or content[:5] == b"%PDF-"
        else []
    )
    file_hash = hashlib.sha256(content).hexdigest()
    try:
        extraction = extract_statement(content, file.filename or "statement", pdf_password)
        if pdf_warnings:
            extraction.tamper_signals = list(dict.fromkeys(list(extraction.tamper_signals) + pdf_warnings))
    except PermissionError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    duplicate_warning = None
    with _connect() as db:
        dup = db.execute(
            "SELECT filename FROM local_statements WHERE company_id=? AND file_hash=? AND deletion_state='active' AND deleted_at IS NULL LIMIT 1",
            (user.get("company_id"), file_hash),
        ).fetchone()
        if dup:
            duplicate_warning = f"Identical file hash already uploaded as '{dup['filename']}'."

    sid = str(uuid.uuid4())
    payload = {
        "id": sid,
        "filename": file.filename or "statement",
        "extraction": extraction.model_dump(),
        "analysis": None,
        "ai_insight": None,
        "duplicate_warning": duplicate_warning,
    }
    enc_payload = encrypt_json_blob(payload, aad=f"stmt:{sid}")
    sc = _extract_summary_cols(payload)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect() as db:
        db.execute(
            "INSERT INTO local_statements (id,owner_id,filename,created_at,payload,company_id,folder_name,file_hash,file_size_bytes,"
            "ocr_engine,needs_review_count,is_analyzed,bank_name,bank_profile_id,account_number_masked,statement_period,txn_count,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid,
                user["id"],
                payload["filename"],
                now_iso,
                enc_payload,
                user.get("company_id"),
                (folder_name or "Root").strip() or "Root",
                file_hash,
                len(content),
                sc["ocr_engine"],
                sc["needs_review_count"],
                sc["is_analyzed"],
                sc["bank_name"],
                sc["bank_profile_id"],
                sc["account_number_masked"],
                sc["statement_period"],
                sc["txn_count"],
                now_iso,
            ),
        )
    extraction_response = copy.deepcopy(payload["extraction"])
    if isinstance(extraction_response.get("bank_metadata"), dict):
        extraction_response["bank_metadata"].pop("account_number_raw", None)
    return {"id": sid, "filename": payload["filename"], "extraction": extraction_response, "duplicate_warning": duplicate_warning}


@router.get("/statements/{statement_id}")
def get_statement(statement_id: str, user: dict = Depends(current_user)) -> dict:
    doc = _load_statement(statement_id, user)
    payload = dict(doc["payload"])
    # Never expose raw account number on normal customer statement payload
    meta = payload.get("extraction", {}).get("bank_metadata")
    if isinstance(meta, dict):
        meta.pop("account_number_raw", None)
    payload["folder_name"] = doc.get("folder_name") or "Root"
    payload["billing_status"] = doc.get("billing_status")
    return payload


@router.get("/folders")
def list_folders(user: dict = Depends(current_user)) -> list[dict]:
    company_id = user.get("company_id")
    with _connect() as db:
        if user["role"] == "admin":
            rows = db.execute("SELECT * FROM local_folders ORDER BY full_path").fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM local_folders WHERE company_id=? ORDER BY full_path",
                (company_id,),
            ).fetchall()
    return [dict(r) for r in rows]


@router.post("/folders")
def create_folder(body: FolderCreateBody, user: dict = Depends(current_user)) -> dict:
    clean_name = body.name.strip().replace("/", "-")
    if not clean_name or clean_name.lower() == "root" or clean_name.lower() == "all":
        raise HTTPException(400, "Choose a valid folder name (cannot be 'Root' or 'All')")
    company_id = user.get("company_id") or "company-demo"
    with _connect() as db:
        parent_path = ""
        if body.parent_id:
            parent = db.execute("SELECT * FROM local_folders WHERE id=? AND company_id=?", (body.parent_id, company_id)).fetchone()
            if not parent:
                raise HTTPException(404, "Parent folder not found")
            parent_path = parent["full_path"]
        full_path = f"{parent_path} / {clean_name}" if parent_path else clean_name
        if db.execute(
            "SELECT 1 FROM local_folders WHERE company_id=? AND lower(full_path)=lower(?)",
            (company_id, full_path),
        ).fetchone():
            raise HTTPException(409, f"Folder '{full_path}' already exists")
        folder_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO local_folders (id,company_id,owner_id,parent_id,name,full_path,created_at) VALUES (?,?,?,?,?,?,?)",
            (folder_id, company_id, user["id"], body.parent_id, clean_name, full_path, now_iso),
        )
        _audit(db, user, "folder.created", "folder", folder_id, company_id, after_state={"full_path": full_path})
    return {"id": folder_id, "company_id": company_id, "parent_id": body.parent_id, "name": clean_name, "full_path": full_path, "created_at": now_iso}


@router.patch("/folders/{folder_id}")
def rename_folder(folder_id: str, body: FolderRenameBody, user: dict = Depends(current_user)) -> dict:
    clean_name = body.name.strip().replace("/", "-")
    if not clean_name or clean_name.lower() in {"root", "all"}:
        raise HTTPException(400, "Choose a valid folder name")
    with _connect() as db:
        folder = db.execute("SELECT * FROM local_folders WHERE id=?", (folder_id,)).fetchone()
        if not folder or (user["role"] != "admin" and folder["company_id"] != user.get("company_id")):
            raise HTTPException(404, "Folder not found")
        old_path = folder["full_path"]
        parent_prefix = old_path.rsplit(" / ", 1)[0] if " / " in old_path else ""
        new_path = f"{parent_prefix} / {clean_name}" if parent_prefix else clean_name
        if db.execute(
            "SELECT 1 FROM local_folders WHERE company_id=? AND lower(full_path)=lower(?) AND id!=?",
            (folder["company_id"], new_path, folder_id),
        ).fetchone():
            raise HTTPException(409, f"Folder '{new_path}' already exists")

        db.execute("UPDATE local_folders SET name=?, full_path=? WHERE id=?", (clean_name, new_path, folder_id))
        # Update descendant folders and statements
        descendants = db.execute(
            "SELECT id, full_path FROM local_folders WHERE company_id=? AND full_path LIKE ?",
            (folder["company_id"], f"{old_path} / %"),
        ).fetchall()
        for desc in descendants:
            updated_desc_path = new_path + desc["full_path"][len(old_path) :]
            db.execute("UPDATE local_folders SET full_path=? WHERE id=?", (updated_desc_path, desc["id"]))
        db.execute(
            "UPDATE local_statements SET folder_name=? WHERE company_id=? AND folder_name=?",
            (new_path, folder["company_id"], old_path),
        )
        stmts_nested = db.execute(
            "SELECT id, folder_name FROM local_statements WHERE company_id=? AND folder_name LIKE ?",
            (folder["company_id"], f"{old_path} / %"),
        ).fetchall()
        for st in stmts_nested:
            db.execute(
                "UPDATE local_statements SET folder_name=? WHERE id=?",
                (new_path + st["folder_name"][len(old_path) :], st["id"]),
            )
        _audit(db, user, "folder.renamed", "folder", folder_id, folder["company_id"], before_state={"full_path": old_path}, after_state={"full_path": new_path})
    return {"id": folder_id, "name": clean_name, "full_path": new_path}


@router.delete("/folders/{folder_id}")
def delete_folder(folder_id: str, user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        folder = db.execute("SELECT * FROM local_folders WHERE id=?", (folder_id,)).fetchone()
        if not folder or (user["role"] != "admin" and folder["company_id"] != user.get("company_id")):
            raise HTTPException(404, "Folder not found")
        old_path = folder["full_path"]
        # Move any statements in this folder or its subfolders safely back to Root
        db.execute(
            "UPDATE local_statements SET folder_name='Root' WHERE company_id=? AND (folder_name=? OR folder_name LIKE ?)",
            (folder["company_id"], old_path, f"{old_path} / %"),
        )
        db.execute(
            "DELETE FROM local_folders WHERE company_id=? AND (id=? OR full_path LIKE ?)",
            (folder["company_id"], folder_id, f"{old_path} / %"),
        )
        _audit(db, user, "folder.deleted", "folder", folder_id, folder["company_id"], before_state={"full_path": old_path})
    return {"deleted": True, "moved_statements_to": "Root"}


@router.patch("/statements/{statement_id}/folder")
def move_statement_folder(statement_id: str, body: FolderUpdateBody, user: dict = Depends(current_user)) -> dict:
    _load_statement(statement_id, user)
    with _connect() as db:
        db.execute("UPDATE local_statements SET folder_name=? WHERE id=?", (body.folder_name.strip(), statement_id))
    return {"id": statement_id, "folder_name": body.folder_name.strip()}


@router.delete("/statements/{statement_id}")
def delete_statement_to_archive(statement_id: str, user: dict = Depends(current_user)) -> dict:
    doc = _load_statement(statement_id, user)
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=ARCHIVE_RETENTION_DAYS)).isoformat()
    with _connect() as db:
        db.execute(
            "UPDATE local_statements SET deleted_at=?, archive_expires_at=?, deletion_state='archived', deleted_by=? WHERE id=?",
            (now.isoformat(), expires, user["id"], statement_id),
        )
        _audit(db, user, "statement.archived_by_customer", "statement", statement_id, doc.get("company_id"), f"Customer deleted file ({ARCHIVE_RETENTION_DAYS}-day permanent deletion window)")
    return {"archived": True, "retention_days": ARCHIVE_RETENTION_DAYS, "archive_expires_at": expires}


@router.put("/statements/{statement_id}/transactions")
def update_transactions(statement_id: str, body: ReviewBody, user: dict = Depends(current_user)) -> dict:
    _require_writable_license(user)
    doc = _load_statement(statement_id, user)
    payload = doc["payload"]
    payload["extraction"]["transactions"] = [t.model_dump() for t in body.transactions]
    payload["extraction"]["needs_review_count"] = sum(t.needs_review for t in body.transactions)
    payload["analysis"] = None
    _save_payload(statement_id, payload)
    with _connect() as db:
        _audit(db, user, "statement.transactions_reviewed", "statement", statement_id, doc.get("company_id"))
    return {"saved": True, "needs_review_count": payload["extraction"]["needs_review_count"]}


@router.post("/statements/{statement_id}/analyze")
def analyze_statement(statement_id: str, body: AnalyzeBody, user: dict = Depends(current_user)) -> dict:
    _require_writable_license(user)
    doc = _load_statement(statement_id, user)
    payload = doc["payload"]
    extraction = payload["extraction"]
    meta = extraction["bank_metadata"]
    txns = [ExtractedTransaction(**t) for t in extraction["transactions"]]
    if not txns:
        raise HTTPException(
            422,
            "No transactions were extracted. The statement was not analyzed; this PDF layout needs a matching transaction parser.",
        )

    company_id = doc.get("company_id")
    already_billed = doc.get("billing_status") == "charged"
    op_cost = 0
    with _connect() as db:
        if user["role"] == "user" and company_id and not already_billed:
            comp = _get_company_with_settings(db, company_id)
            lic = db.execute("SELECT * FROM local_licenses WHERE user_id=?", (user["id"],)).fetchone()
            if lic and lic["operations_limit"] is not None and lic["operations_used"] >= lic["operations_limit"]:
                raise HTTPException(402, "License analysis limit reached. Contact your administrator to renew or upgrade.")
            is_subscription = bool(comp and comp["billing_mode"] in {"annual_subscription", "custom_subscription"})
            if is_subscription:
                op_cost = 0
            else:
                op_cost = int((lic["custom_price_paise"] if lic and lic["custom_price_paise"] is not None else comp["operation_price_paise"]) if comp else 0)
                if comp and comp["billing_mode"] == "prepaid" and op_cost > 0:
                    if comp["credit_balance_paise"] < op_cost:
                        raise HTTPException(402, f"Insufficient prepaid credits (need INR {op_cost/100:.2f}). Top up in Usage & Billing.")

    analysis = run_deterministic_analysis(txns, meta.get("opening_balance_paise"), meta.get("closing_balance_paise"))
    insight = None
    tokens_used = 0
    est_cost = 0.0
    if body.include_ai_insights:
        result = PrivacyGateway().summarize_analysis(analysis.model_dump(), [t.description_masked for t in txns])
        insight = result.text
        tokens_used = result.tokens_used
        est_cost = result.estimated_cost_inr

    payload["analysis"] = analysis.model_dump()
    payload["transactions"] = [t.model_dump() for t in txns]
    payload["ai_insight"] = insight
    _save_payload(statement_id, payload)

    with _connect() as db:
        if user["role"] == "user" and company_id and not already_billed:
            idem = f"op-charge-{statement_id}"
            if op_cost > 0 and _record_ledger_and_charge(
                db,
                company_id,
                "charge",
                -op_cost,
                idem,
                f"Statement analysis operation ({doc['filename']})",
                user["id"],
                statement_id,
            ):
                comp = _get_company_with_settings(db, company_id)
                if comp and comp["billing_mode"] == "prepaid":
                    db.execute(
                        "UPDATE local_company_settings SET credit_balance_paise=credit_balance_paise-? WHERE company_id=?",
                        (op_cost, company_id),
                    )
            db.execute("UPDATE local_licenses SET operations_used=operations_used+1 WHERE user_id=?", (user["id"],))
            db.execute(
                "UPDATE local_statements SET billing_status='charged', operation_cost_paise=?, tokens_used=tokens_used+?, estimated_cost_inr=estimated_cost_inr+? WHERE id=?",
                (op_cost, tokens_used, est_cost, statement_id),
            )
        elif tokens_used:
            db.execute(
                "UPDATE local_statements SET tokens_used=tokens_used+?, estimated_cost_inr=estimated_cost_inr+? WHERE id=?",
                (tokens_used, est_cost, statement_id),
            )

    return {"analysis": payload["analysis"], "transactions": payload["transactions"], "ai_insight": insight}


@router.get("/analyses")
def list_multi_analyses(user: dict = Depends(current_user)) -> list[dict]:
    with _connect() as db:
        if user["role"] == "admin":
            rows = db.execute("SELECT id,company_id,created_at,payload FROM local_analyses ORDER BY created_at DESC LIMIT 100").fetchall()
        else:
            rows = db.execute("SELECT id,company_id,created_at,payload FROM local_analyses WHERE company_id=? ORDER BY created_at DESC LIMIT 100", (user.get("company_id"),)).fetchall()
    result = []
    for row in rows:
        payload = decrypt_json_blob(row["payload"], aad=f"analysis:{row['id']}")
        result.append(
            {
                "id": row["id"],
                "company_id": row["company_id"],
                "created_at": row["created_at"],
                "document_names": payload["document_names"],
                "document_count": len(payload["document_names"]),
                "transaction_count": payload["analysis"]["transaction_count"],
            }
        )
    return result


@router.post("/analyses")
def analyze_multiple_statements(body: MultiAnalyzeBody, user: dict = Depends(current_user)) -> dict:
    _require_writable_license(user)
    if len(set(body.statement_ids)) != len(body.statement_ids):
        raise HTTPException(400, "Select each statement only once")
    documents = [_load_statement(statement_id, user) for statement_id in body.statement_ids]
    company_ids = {doc.get("company_id") for doc in documents}
    if len(company_ids) != 1 or None in company_ids:
        raise HTTPException(403, "A combined analysis can only include statements from the same company")
    company_id = company_ids.pop()
    with _connect() as db:
        company = db.execute("SELECT name,status FROM local_companies WHERE id=?", (company_id,)).fetchone()
    if not company or company["status"] != "active":
        raise HTTPException(403, "Company access is not active")

    rows: list[tuple[ExtractedTransaction, str]] = []
    seen_cross_file: set[tuple] = set()
    possible_duplicates = 0
    account_buckets: dict[str, dict[str, Any]] = {}
    for doc in documents:
        metadata = doc["payload"]["extraction"].get("bank_metadata", {})
        bank_nm = str(metadata.get("bank_name") or "Bank Account").strip()
        acct_masked = str(metadata.get("account_number_masked") or doc["filename"]).strip()
        account_identity = (bank_nm.lower(), acct_masked)
        acct_key = f"{bank_nm}::{acct_masked}"
        if acct_key not in account_buckets:
            account_buckets[acct_key] = {
                "bank_name": bank_nm,
                "account_number_masked": acct_masked,
                "document_names": [],
                "credits_paise": 0,
                "debits_paise": 0,
                "transaction_count": 0,
            }
        account_buckets[acct_key]["document_names"].append(doc["filename"])
        for raw_txn in doc["payload"]["extraction"].get("transactions", []):
            txn = ExtractedTransaction(**raw_txn)
            fingerprint = (*account_identity, txn.txn_date, txn.description_masked, txn.debit_paise, txn.credit_paise, txn.balance_paise)
            if all(account_identity) and txn.balance_paise is not None and fingerprint in seen_cross_file:
                possible_duplicates += 1
                continue
            elif all(account_identity) and txn.balance_paise is not None:
                seen_cross_file.add(fingerprint)
            account_buckets[acct_key]["credits_paise"] += txn.credit_paise
            account_buckets[acct_key]["debits_paise"] += txn.debit_paise
            account_buckets[acct_key]["transaction_count"] += 1
            rows.append((txn, doc["filename"]))
    if len(account_buckets) > 5:
        raise HTTPException(400, "A single consolidated financial analysis supports up to 5 bank accounts.")
    rows.sort(key=lambda pair: (pair[0].txn_date or "9999-99-99", pair[1], pair[0].page_number, pair[0].row_index))
    transactions = [row[0] for row in rows]
    if not transactions:
        raise HTTPException(422, "None of the selected PDFs contains extracted transactions")

    net_cash_flow = sum(txn.credit_paise - txn.debit_paise for txn in transactions)
    analysis = run_deterministic_analysis(transactions, 0, net_cash_flow, validate_balance_continuity=False)
    info = [ValidationIssue(code="MULTI_DOCUMENT_BALANCE_SCOPE", severity="info", message="Opening and closing balance reconciliation is not performed for a combined multi-document analysis.")]
    if possible_duplicates:
        info.append(ValidationIssue(code="POSSIBLE_OVERLAPPING_TRANSACTIONS", severity="warning", message=f"{possible_duplicates} transaction row(s) have matching date, description, amount, and balance across source PDFs. Check that the selected statements do not overlap."))
    analysis = analysis.model_copy(update={"reconciled": False, "balance_reconciliation_available": False, "validation_issues": [*analysis.validation_issues, *info]})
    insight = None
    if body.include_ai_insights:
        insight = PrivacyGateway().summarize_analysis(analysis.model_dump(), [txn.description_masked for txn in transactions]).text
    analysis_id = str(uuid.uuid4())
    names = [doc["filename"] for doc in documents]
    account_summaries = [
        {**v, "net_paise": v["credits_paise"] - v["debits_paise"]}
        for v in account_buckets.values()
    ]
    payload = {
        "analysis": analysis.model_dump(),
        "transactions": [txn.model_dump() for txn in transactions],
        "ai_insight": insight,
        "document_names": names,
        "account_summaries": account_summaries,
    }
    enc_payload = encrypt_json_blob(payload, aad=f"analysis:{analysis_id}")
    with _connect() as db:
        db.execute("INSERT INTO local_analyses VALUES (?,?,?,?,?)", (analysis_id, user["id"], company_id, datetime.now(timezone.utc).isoformat(), enc_payload))
        _audit(db, user, "analysis.created", "multi_document_analysis", analysis_id, company_id)
    return {"id": analysis_id, "company_name": company["name"], "document_names": names, "document_count": len(names), **payload}


@router.get("/analyses/{analysis_id}")
def get_multi_analysis(analysis_id: str, user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        row = db.execute("SELECT a.*,c.name AS company_name FROM local_analyses a JOIN local_companies c ON c.id=a.company_id WHERE a.id=?", (analysis_id,)).fetchone()
    if not row or (user["role"] != "admin" and row["company_id"] != user.get("company_id")):
        raise HTTPException(404, "Analysis not found")
    payload = decrypt_json_blob(row["payload"], aad=f"analysis:{analysis_id}")
    return {
        "id": row["id"],
        "company_name": row["company_name"],
        "created_at": row["created_at"],
        "document_count": len(payload.get("document_names", [])),
        **payload,
    }


@router.get("/analyses/{analysis_id}/report")
def download_multi_analysis_report(
    analysis_id: str,
    format: Literal["pdf", "xlsx"] = "pdf",
    mode: Literal["executive", "credit", "forensic"] = "executive",
    user: dict = Depends(current_user),
) -> Response:
    with _connect() as db:
        row = db.execute("SELECT a.*,c.name AS company_name FROM local_analyses a JOIN local_companies c ON c.id=a.company_id WHERE a.id=?", (analysis_id,)).fetchone()
    if not row or (user["role"] != "admin" and row["company_id"] != user.get("company_id")):
        raise HTTPException(404, "Analysis not found")
    if format == "xlsx":
        payload = decrypt_json_blob(row["payload"], aad=f"analysis:{analysis_id}")
        analysis = FinancialAnalysisResponse(**payload["analysis"])
        transactions = [ExtractedTransaction(**item) for item in payload["transactions"]]
        data = generate_analysis_xlsx(row["company_name"], analysis, transactions)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": 'attachment; filename="bankintel-combined-report.xlsx"'})
    cache_key = ("analysis", analysis_id, mode, str(row["created_at"]))
    cached = _pdf_cache_get(cache_key)
    if cached is not None:
        return Response(cached, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="bankintel-combined-{mode}-report.pdf"'})
    payload = decrypt_json_blob(row["payload"], aad=f"analysis:{analysis_id}")
    analysis = FinancialAnalysisResponse(**payload["analysis"])
    transactions = [ExtractedTransaction(**item) for item in payload["transactions"]]
    data = generate_analysis_pdf(row["company_name"], payload["document_names"], analysis, transactions, payload.get("ai_insight"), None, mode)
    _pdf_cache_put(cache_key, data)
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="bankintel-combined-{mode}-report.pdf"'})


@router.get("/reports")
def list_reports(user: dict = Depends(current_user)) -> list[dict]:
    statements = list_statements(user)
    return [s for s in statements if s["analyzed"]]


@router.get("/statements/{statement_id}/report")
def download_report(
    statement_id: str,
    format: Literal["pdf", "xlsx"] = "pdf",
    mode: Literal["executive", "credit", "forensic"] = "executive",
    user: dict = Depends(current_user),
) -> Response:
    rec = _load_statement(statement_id, user)
    doc = rec["payload"]
    if not doc.get("analysis"):
        raise HTTPException(409, "Analyze this statement before downloading its report")
    meta = BankProfileMetadata(**doc["extraction"]["bank_metadata"])
    report_entity = meta.account_holder or user["name"]
    if not meta.account_holder and rec.get("company_id"):
        with _connect() as db:
            comp_row = db.execute("SELECT name FROM local_companies WHERE id=?", (rec["company_id"],)).fetchone()
            if comp_row and comp_row["name"]:
                report_entity = comp_row["name"]
    if format == "xlsx":
        analysis = FinancialAnalysisResponse(**doc["analysis"])
        txns = [ExtractedTransaction(**t) for t in doc.get("transactions", [])]
        data = generate_analysis_xlsx(report_entity, analysis, txns)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": 'attachment; filename="bankintel-report.xlsx"'})
    cache_marker = str(rec.get("updated_at") or rec.get("created_at") or "")
    cache_key = ("statement", statement_id, mode, cache_marker)
    cached = _pdf_cache_get(cache_key)
    if cached is not None:
        return Response(cached, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="bankintel-{mode}-report.pdf"'})
    analysis = FinancialAnalysisResponse(**doc["analysis"])
    txns = [ExtractedTransaction(**t) for t in doc.get("transactions", [])]
    data = generate_analysis_pdf(
        report_entity,
        [doc["filename"]],
        analysis,
        txns,
        doc.get("ai_insight"),
        meta,
        mode,
    )
    _pdf_cache_put(cache_key, data)
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="bankintel-{mode}-report.pdf"'})


@router.get("/statements/{statement_id}/bank-profile")
def download_bank_profile(statement_id: str, reason: str = Query(default="Admin statement review"), user: dict = Depends(current_user)) -> Response:
    require_admin(user, "file_access")
    doc = _load_statement(statement_id, user)["payload"]
    extraction = doc["extraction"]
    with _connect() as db:
        _audit(db, user, "bank_profile.pdf_downloaded", "statement", statement_id, reason=reason)
    data = generate_bank_details_pdf(user["name"], doc["filename"], BankProfileMetadata(**extraction["bank_metadata"]))
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="bank-profile-details.pdf"'})


@router.post("/statements/{statement_id}/chat")
def chat_statement(statement_id: str, body: ChatBody, user: dict = Depends(current_user)) -> dict:
    _rate_limit(f"chat:{user['id']}", limit=20, window_seconds=60)
    doc = _load_statement(statement_id, user)["payload"]
    if not doc.get("analysis"):
        raise HTTPException(409, "Analyze this statement before asking questions")
    req = ChatbotRequest(
        tenant_id=user.get("company_id") or "local-workspace",
        user_id=user["id"],
        question=body.question,
        recent_turns=body.recent_turns,
        analysis_context=doc["analysis"],
    )
    return answer_finance_question(req).model_dump()


@router.post("/analyses/{analysis_id}/chat")
def chat_multi_analysis(analysis_id: str, body: ChatBody, user: dict = Depends(current_user)) -> dict:
    _rate_limit(f"chat:{user['id']}", limit=20, window_seconds=60)
    with _connect() as db:
        row = db.execute("SELECT * FROM local_analyses WHERE id=?", (analysis_id,)).fetchone()
    if not row or (user["role"] != "admin" and row["company_id"] != user.get("company_id")):
        raise HTTPException(404, "Analysis not found")
    payload = decrypt_json_blob(row["payload"], aad=f"analysis:{analysis_id}")
    req = ChatbotRequest(tenant_id=row["company_id"], user_id=user["id"], question=body.question, recent_turns=body.recent_turns, analysis_context=payload["analysis"])
    return answer_finance_question(req).model_dump()


@router.get("/billing")
def billing(user: dict = Depends(current_user)) -> dict:
    with _connect() as db:
        comp = _get_company_with_settings(db, user["company_id"]) if user.get("company_id") else None
        lic = db.execute("SELECT * FROM local_licenses WHERE user_id=?", (user["id"],)).fetchone()
        ledger = db.execute("SELECT * FROM local_ledger WHERE company_id=? ORDER BY created_at DESC LIMIT 30", (user.get("company_id"),)).fetchall()
        invoices = db.execute("SELECT * FROM local_invoices WHERE company_id=? ORDER BY issued_at DESC LIMIT 30", (user.get("company_id"),)).fetchall()
    mode = DEFAULT_BILLING_MODE if not comp else comp["billing_mode"]
    op_price = comp["operation_price_paise"] if comp else DEFAULT_OPERATION_PRICE_PAISE
    credit_bal = comp["credit_balance_paise"] if comp else 0
    is_subscription = mode in {"annual_subscription", "custom_subscription"}
    ops_remaining = 999 if is_subscription else ((credit_bal // op_price) if op_price > 0 else 999)
    if lic and lic["operations_limit"] is not None:
        ops_remaining = min(ops_remaining, max(0, lic["operations_limit"] - lic["operations_used"]))
    return {
        "mode": mode,
        "plan": (lic["license_type"].title() if lic else "Trial"),
        "license_expires_at": lic["expires_at"] if lic else None,
        "read_only": bool(user.get("read_only")),
        "read_only_reason": user.get("read_only_reason"),
        "annual_price_paise": DEFAULT_ANNUAL_PRICE_PAISE,
        "retention_days": RAW_RETENTION_DAYS,
        "operation_price_paise": op_price,
        "credit_balance_paise": credit_bal,
        "operations_remaining": ops_remaining,
        "operations_limit": lic["operations_limit"] if lic else None,
        "operations_used": lic["operations_used"] if lic else 0,
        "currency": "INR",
        "ledger": [dict(r) for r in ledger],
        "invoices": [dict(r) for r in invoices],
    }


@router.post("/billing/topup")
def customer_topup(body: TopupBody, user: dict = Depends(current_user)) -> dict:
    _require_writable_license(user)
    if not user.get("company_id"):
        raise HTTPException(400, "Company association required for billing top-up")
    app_env = os.getenv("APP_ENV", "development").lower()
    has_all_rzp = bool(body.razorpay_order_id and body.razorpay_payment_id and body.razorpay_signature)
    if app_env == "production" and not has_all_rzp:
        raise HTTPException(400, "Verified Razorpay order_id, payment_id, and signature are required in production")
    if has_all_rzp:
        expected = hmac.new(
            RAZORPAY_KEY_SECRET.encode(),
            f"{body.razorpay_order_id}|{body.razorpay_payment_id}".encode(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, body.razorpay_signature):
            raise HTTPException(400, "Invalid Razorpay payment signature")
    pay_ref = body.razorpay_payment_id or f"pay_demo_{secrets.token_hex(6)}"
    with _connect() as db:
        comp = _get_company_with_settings(db, user["company_id"])
        if not comp:
            raise HTTPException(404, "Company not found")
        inserted = _record_ledger_and_charge(
            db,
            user["company_id"],
            "topup",
            body.amount_paise,
            f"topup-{pay_ref}",
            f"Subscription / billing payment ({body.payment_method})",
            user["id"],
            pay_ref,
        )
        if not inserted:
            return {"credit_balance_paise": int(comp["credit_balance_paise"]), "duplicate_payment": True}
        new_bal = int(comp["credit_balance_paise"]) + body.amount_paise
        db.execute("UPDATE local_company_settings SET credit_balance_paise=? WHERE company_id=?", (new_bal, user["company_id"]))
        inv = _create_gst_invoice(db, user["company_id"], body.amount_paise, "BankIntel subscription payment", pay_ref)
        _audit(db, user, "billing.customer_topup", "company", user["company_id"], user["company_id"], after_state={"amount_paise": body.amount_paise, "invoice": inv["invoice_number"]})
    return {"credit_balance_paise": new_bal, "invoice": inv}


@router.get("/invoices/{invoice_id}/pdf")
def customer_invoice_pdf(invoice_id: str, user: dict = Depends(current_user)) -> Response:
    with _connect() as db:
        row = db.execute(
            "SELECT i.*, c.name AS company_name FROM local_invoices i JOIN local_companies c ON c.id=i.company_id WHERE i.id=?",
            (invoice_id,),
        ).fetchone()
    if not row or (user["role"] != "admin" and row["company_id"] != user.get("company_id")):
        raise HTTPException(404, "Invoice not found")
    pdf = generate_gst_invoice_pdf(
        row["invoice_number"],
        row["company_name"],
        row["company_gstin"],
        row["sac_code"],
        row["subtotal_paise"],
        row["cgst_paise"],
        row["sgst_paise"],
        row["igst_paise"],
        row["total_paise"],
        row["razorpay_payment_id"],
        row["issued_at"],
        row["description"] or "BankIntel SaaS Services",
    )
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{row["invoice_number"]}.pdf"'})


@router.post("/enquiry")
def submit_enquiry(body: EnquiryBody, request: Request) -> dict:
    ip = request.client.host if request.client else "unknown"
    _rate_limit(f"enquiry:{ip}", limit=10, window_seconds=300)
    eid = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect() as db:
        db.execute(
            "INSERT INTO local_enquiries (id,customer_type,name,email,phone,organization,notes,status,created_at) VALUES (?,?,?,?,?,?,?,'new',?)",
            (eid, body.customer_type, body.name.strip(), body.email.lower().strip(), body.phone, body.organization, body.notes, now_iso),
        )
        _create_alert(db, "info", "customer_enquiry", f"New {body.customer_type} financier demo enquiry from {body.name} ({body.email})")
    return {"id": eid, "status": "received", "message": "Enquiry received. Our team will verify your details and issue a trial or annual license agreement."}


@router.get("/admin/enquiries")
def list_enquiries(user: dict = Depends(current_user)) -> list[dict]:
    require_admin(user)
    with _connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM local_enquiries ORDER BY created_at DESC LIMIT 100").fetchall()]
