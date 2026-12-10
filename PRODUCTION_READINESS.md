# BankIntel Production Readiness & Client Launch Guide

## 1. Production Architecture Overview
- **Web Portal (`apps/web`)**: React + TypeScript + Vite SPA containing both the Customer Workspace and Enterprise Admin Portal.
- **Desktop Shell (`apps/desktop`)**: Tauri 2 Windows shell using OS Credential Manager (`keyring`) and single-session enforcement.
- **Processing, Financial Engine & API (`services/python-engine`)**:
  - FastAPI + SQLite WAL (standalone/single-node) or PostgreSQL with Row-Level Security (`infra/sql/001_init_rls.sql`).
  - Deterministic Python `Decimal`/paise reconciliation engine (`app/engine/financial_engine.py`).
  - Executive / Credit / Forensic PDF & Excel report generators (`app/engine/analysis_pdf.py`, `app/engine/reports.py`).
  - Privacy Gateway & Restricted Finance Chatbot (`app/ai/privacy_gateway.py`, `app/ai/chatbot.py`).
- **AWS Infrastructure (`infra/terraform/main.tf`)**: VPC, KMS keys, Private S3 Active & 1-Year Archive buckets, SQS + DLQ, Secrets Manager, Cognito, ECS Cluster, WAF.

## 2. Production Environment Variables (Required)
Before starting with `run_prod.py` or Docker, configure:
```powershell
$env:APP_ENV = "production"
$env:LOCAL_SESSION_SECRET = "<random-64-char-hex-secret>"
$env:SERVICE_HMAC_SECRET = "<random-64-char-hex-secret>"
$env:WEB_ALLOWED_ORIGINS = "https://app.yourdomain.in"
$env:SEED_DEMO_ACCOUNTS = "false"
$env:GEMINI_API_KEY = "<your-paid-tier-gemini-key>"
$env:RAZORPAY_KEY_ID = "<rzp_live_key_id>"
$env:RAZORPAY_KEY_SECRET = "<rzp_live_key_secret>"
$env:RAZORPAY_WEBHOOK_SECRET = "<rzp_webhook_secret>"
```

## 3. Build & Start Production Server (Single-Command)
```powershell
npm.cmd run build
npm.cmd run start:prod
```
The production server validates that secrets are not left at development defaults, disables Swagger `/docs`, enforces security headers (`X-Frame-Options: DENY`, `nosniff`, `no-store`), and serves the compiled SPA at `/` alongside the API.

## 4. Admin Portal Security & Governance Checklist
1. **Separated RBAC Permissions**: Create dedicated admins with only `platform_manage`, `file_access`, `archive_retrieve`, or `security_audit` as needed.
2. **Mandatory Admin MFA**: Each admin enables TOTP MFA under **Users & licenses -> Admin MFA Security (TOTP)**.
3. **Two-Person Archive Retrieval**: Keep at least two admins with `archive_retrieve` permission (`requested_by != approved_by` is enforced server-side).
4. **Audited File & Bank Profile Access**: Every file inspection, account unmask, bank profile edit, and pricing override requires a recorded reason and writes to the append-only audit log (exportable as CSV).
5. **Billing & GST Invoices**: Per-operation price defaults to ₹200 (20000 paise) and is configurable per company with before/after audit logging. Top-ups generate GST Tax Invoices (SAC `998314`, 18% GST).

## 5. Verification Commands
```powershell
npm.cmd run test:web
npm.cmd run test:engine
npm.cmd run build
```
