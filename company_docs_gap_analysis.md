# BankIntel — Current Project vs. Company Documentation Comparison

**Reviewed Company Documentation (`company documentation/` & Plan Docs):**
- `company documentation/For legal checks.pdf` (*Corporate and Legal Brief*, 14 Dec 2026)
- `company documentation/Internal Ref Business plan.pdf` (*Business Plan*, 14 Dec 2026)
- `company documentation/Progress check.pdf` (*Project Status & Implementation Roadmap*, 14 Dec 2026)
- `company documentation/Business plan for legal uses.pdf` (*Business Plan v2.0*, 14 Dec 2026)
- Cross-referenced with `BankIntel_Final_Product_Plan.docx`, `PRODUCTION_READINESS.md`, `docker-compose.yml`, `apps/web/`, `apps/desktop/`, and `services/python-engine/`

---

## 1. What We Are Doing (Aligned With Documentation)

| Area | Documentation Requirement | Current Project Implementation |
|---|---|---|
| **Core Positioning** | Decision-support software (not a lender), converting raw PDF bank statements into structured reports without inventing missing data. | Implemented across `services/python-engine/app/engine/financial_engine.py`, `report_intelligence.py`, `analysis_pdf.py`, and AI disclaimers (`chatbot.py`). |
| **Conversational Workflow** | Left-side catalogue with separate borrower chats, folder organization, PDF upload (up to 5 accounts), consolidated analysis, Q&A chatbot, PDF & Excel export. | Implemented in `apps/web/src/components/StatementsPage.tsx` (`slice(0, 5)` batch limit, folders/subfolders, combined analysis flow, PDF in 3 modes — Executive, Credit, Forensic — plus Excel & CSV exports). |
| **Financial Report Content & Removals** | Prominent overall risk score in Executive Summary, tabular Net Cash Flow, Loan Repayment Tracker (`✓` / `–` + actual Date Cleared), Important Payment Dates Tracker (`Paid` / `Pending` / `Not evidenced`), and permanent removal of Closing Balance Stress Analysis, Overdue Loan Recovery, Receivable Stress, Compliance Delay Observations, Narrative Observations, and Top-10 UPI/IMPS spam blocks. | Implemented in `analysis_pdf.py` & `report_intelligence.py`, plus all 12 recent Vasco `Rules v2.1` fixes (Ex-Liquidity 5-part vs. With-Liquidity dual risk score, `50 = 50` unified EMIs across Sec 4/5/7/15, NBFC vs. party-loan bridge, Trade-only Top 15, INR lakh chart scale, itemized HV & same-day pairs, 6 Pre-Release Checks). |
| **OCR, Scanned PDFs & Accuracy** | Fix scanned/image OCR (docs noted `34/35` passing tests with scanned PDF failing) and eliminate balance/direction/classification discrepancies. | Upgraded `extractor.py` (`RapidOCR ONNX`, running-balance delta direction validation, `KVB_V1`, `AXIS_V1`, Canara Retail & Corporate, `HDFC_V1`, `TMB_V1` — 12 bank profiles total). Automated test suite now passes **40/40 tests** (`pytest`), including scanned PDF/image tests. |
| **Company & Individual Access** | Support solo financiers and company-wide shared workspace access to reports, keeping different borrower analyses isolated. | Multi-tenant `company_id` isolation, individual & company accounts, folder separation, and single active session per user implemented in `local_gateway.py`. |
| **Privacy, Encryption & Governance** | Encrypt data at rest (`AES-GCM`), HTTPS/security headers, MFA for admins, audit trails, masked AI context, and GST invoicing (`SAC 998314`). | Implemented in `security/crypto.py` (`AES-GCM` with AAD & key rotation), `security/waf_middleware.py` (SQLi/XSS/CMDi/rate limiting + security headers), TOTP admin MFA, two-person archive approval, hash-chained audit logs, `privacy_gateway.py` PII redaction, and SAC `998314` 18% GST invoices. |
| **Enquiry & Admin Control** | Website enquiry/demo facility, license issue/suspend/revoke/transfer, and supported-bank visibility. | `/local/enquiries`, Admin Portal (`AdminPortal.tsx`) with license lifecycle, two-person archive retrieval, pricing overrides, ledger, and `/local/admin/supported-banks`. |

---

## 2. What We Are Doing Differently (Codebase vs. Company Docs)

### A. AI Provider Mismatch (`Google Gemini` vs. `Anthropic Claude`)
- **Company Documentation (`14 Dec 2026`):** All 4 briefs specify **Anthropic Claude** as the AI provider restricted to report/extracted data.
- **Current Project:** Uses **Google Gemini** (`GEMINI_API_KEY`, `gemini-2.5-flash` in `privacy_gateway.py`, `chatbot.py`, `docker-compose.yml`, `PRODUCTION_READINESS.md`, and `BankIntel_Final_Product_Plan.docx`) with deterministic fallback (`_deterministic_qa`).
- **Why this matters:** Legal Privacy Notices and Data Processing Agreements must name the actual third-party AI sub-processor.

### B. Revenue & Billing Model (`Prepaid Credits ₹200/op` vs. `Annual Unlimited ₹1.5L–₹3.0L Subscription`)
- **Company Documentation:** Targets **Fixed Annual Subscriptions (`INR 1,50,000–3,00,000/yr`, unlimited analyses)** and **Customised Subscriptions**. `Progress check.pdf` lists *"Replacement of prepaid credits with subscription billing"* as **Not started**.
- **Current Project (`local_gateway.py`, `App.tsx`, `AdminPortal.tsx`):** Implements a **prepaid wallet model** charging **`₹200` (`DEFAULT_OPERATION_PRICE_PAISE = 20000`) per billable operation**, custom per-company `operation_price_paise` overrides, and license `operations_limit` caps.

### C. Viewer Layout (`Chat-Only Bubble Stream` vs. `Split Chatbot Left + Live PDF Right`)
- **Company Documentation:** Describes a Claude-style **split-screen workspace** with the AI chatbot on the left and the generated PDF report open automatically on the right.
- **Current Project (`StatementsPage.tsx`):** Deliberately streamlined into a **single conversational chat feed** with an executive summary card, starter question chips, and **Download PDF / Excel / CSV** buttons (following the earlier usability simplification for non-technical/older financiers). Currently, there is no live side-by-side PDF pane in the web UI.

### D. Trial Limits, Expiry Behaviour & Seeded Demo State
- **Company Documentation:** Specifies a **3-analysis free trial**, **read-only access on expiry** (within retention), and complete removal of demo credentials + secure first-admin setup.
- **Current Project (`local_gateway.py:350-367`, `690-694`):**
  - Auto-seeds `DEMO-BANKINTEL-TRIAL` with `operations_limit = 100` expiring `2099-12-31`, plus default demo logins (`admin@bankintel.local`, `auditor@bankintel.local`, `user@bankintel.local`) unless `SEED_DEMO_ACCOUNTS=false`.
  - Expired/suspended licenses currently throw `HTTP 403` at login (`local_gateway.py:693`), blocking read-only viewing of prior reports.

### E. Data Deletion vs. Field Redaction (`7-Day Deletion`)
- **Company Documentation:** Promises that **original bank statements and their backup copies are automatically deleted after 7 days**, while derived data/report retention needs clarification.
- **Current Project (`local_gateway.py:64-65, 763-812`):** `_purge_expired_raw_data_in_db` **does not delete `local_statements` rows or encrypted backups after 7 days** — it redacts `description_raw` and `account_number_raw` inside encrypted blobs (`RAW_RETENTION_DAYS = 7`) while retaining anonymized transactions and reports up to `ARCHIVE_RETENTION_DAYS = 365`, and is not yet wired to an automatic daily cron/worker in local mode.

### F. Backend Service & Container Drift (`docker-compose.yml` vs. `services/`)
- **Company Documentation (`Progress check.pdf` p.6 & `BankIntel_Final_Product_Plan.docx`):** Notes an old `docker-compose.yml` reference to a nonexistent Node service (`./services/api`).
- **Current Project:** `./services/api` does not exist under `services/`; `services/python-engine` (FastAPI) handles all auth, gateway, billing, OCR, PDF, and AI endpoints, yet `docker-compose.yml` still defines an `api` container pointing to `./services/api`.

### G. Target Market Scope Inside Documents
- **Latest `14 Dec 2026` Docs:** Narrow Phase 2 strictly to **NBFCs and private finance companies across India**, marking CA firms, loan consultants, and independent analysts as *not confirmed*.
- **Earlier Master Prompt & Business Plan (`business_plan.md`):** Still include CA firms, loan consultants, and independent financial analysts in Phase 2.

---

## 3. What Can Be Improved (Prioritized Gaps)

### Priority 1 — Critical Security, Billing & Legal Launch Blockers
1. **Fix Razorpay Top-Up Idempotency & Server-Side Order Verification (`local_gateway.py:2619-2655`):**
   - **Bug found in code:** `_record_ledger_and_charge()` returns `False` on a duplicate `idempotency_key` (`topup-{pay_ref}`), **but `customer_topup()` ignores the return value** and still adds `body.amount_paise` to `credit_balance_paise` and issues another GST invoice. Check `if not inserted:` and abort/return idempotently (`409` or cached invoice).
   - **Amount validation & Webhooks:** Add a server-side Razorpay Order creation endpoint (`orders.create`), store expected order amounts in SQLite/Postgres, reject client-supplied amounts at capture, and implement the `/billing/razorpay/webhook` handler verifying `RAZORPAY_WEBHOOK_SECRET` (currently defined at line 61 but unused).
2. **Secure First-Admin Provisioning & Remove Seeded Defaults in Production:**
   - Require explicit bootstrap CLI/one-time setup token when initializing an empty DB in production (`SEED_DEMO_ACCOUNTS=false`), and refuse startup if `APP_ENV=production` still sees demo accounts or default secrets.
3. **Add Clickwrap Consent & Legal Record Capture:**
   - Because `For legal checks.pdf` confirms *no separate signed paper subscription agreement* is planned, capture explicit **Terms & Conditions, Privacy Policy, and Borrower-Permission attestation** timestamps + version hashes on user registration and statement upload (`local_users` / `local_statements`).
4. **Fix 7-Day Deletion Consistency & Scheduler:**
   - Align code and legal copy cleanly: either hard-delete raw uploaded files/statement blobs + backups at day 7 (via scheduled background worker + AWS S3 lifecycle rule in `infra/terraform/main.tf`), or update all customer privacy notices to state *"7-day raw PII redaction + 365-day encrypted archive"*. Also ensure `purge_expired_raw_data()` runs automatically on a daily cron schedule, not just on app startup.

### Priority 2 — Commercial & SaaS Licensing Readiness
5. **Implement Annual Subscription Plans, `3`-Analysis Trial & Read-Only Expiry:**
   - Add `annual_unlimited` (`INR 1.5L–3.0L`) and `custom` plan tiers alongside prepaid credits; set public trial defaults to **`3` analyses**; allow expired trial/subscription users to log in with **read-only report access** (blocking only new uploads/analyses) rather than `HTTP 403`.
6. **Multi-Device Limit Controls (`apps/desktop` + `local_sessions`):**
   - Company docs require a configurable **registered device limit** for the installed Windows desktop app. Extend `local_sessions` / `local_devices` to bind device fingerprints and enforce max registered devices per license alongside single active login.
7. **Finish Windows Desktop Packaging (`apps/desktop`):**
   - Verify end-to-end Tauri 2 installer build, signed auto-updater endpoint configuration, and OS Credential Manager token storage against the cloud/production API URL.
8. **Clean Up `docker-compose.yml` & Hosting Deployment:**
   - Remove the stale `./services/api` block in `docker-compose.yml`, point web proxy rules directly to `python-engine` (`run_prod.py`), and finalize AWS Mumbai / Indian cloud deployment (`infra/terraform/main.tf`).

### Priority 3 — Product Accuracy, Report & UX Enhancements
9. **Optional Side-by-Side Split PDF Preview Toggle (`StatementsPage.tsx`):**
   - Keep the simple chat-first view as the default for solo financiers, and add a single `"Open Report Side-by-Side"` button so desktop/institutional users also get the Claude-style split view described in the docs (`chatbot left + PDF viewer right`) without cluttering the screen.
10. **Inter-Account Self-Transfer Deduplication in 2–5 Account Consolidation:**
    - Automatically detect and exclude cross-account transfers between the borrower's own uploaded account numbers (using extracted account numbers / IFSC / counterparty narration) inside combined analysis so consolidated turnover is never double-counted.
11. **"Inputs Needed" UI Override Form (`Sanctioned OD Limit`, `Loan Due Dates`, `Tax Calendar`):**
    - Let financiers enter the known OD limit and loan due days directly on the analysis screen so scores immediately switch from `Provisional` (`Ex-Liquidity` fallback) to exact limit-utilisation scoring (`days > 90%` of limit).
12. **Reconcile AI Vendor & Phase 2 Segment Copy Across All Docs:**
    - Update `company documentation/*.pdf` if sticking with **Google Gemini** (`gemini-2.5-flash`), or add an Anthropic Claude adapter inside `privacy_gateway.py` if Claude is mandatory commercially, and align Phase 2 target segments across all business/legal briefs before legal consultation.
