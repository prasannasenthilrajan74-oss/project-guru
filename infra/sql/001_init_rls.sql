-- BankIntel PostgreSQL Schema with Row-Level Security (RLS)
-- Enforces strict multi-tenant isolation using app.current_tenant_id session setting.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ============================================================================
-- 1. COMPANIES (TENANTS) & USERS & ROLES
-- ============================================================================
CREATE TABLE IF NOT EXISTS companies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    gstin TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    billing_mode TEXT NOT NULL DEFAULT 'prepaid' CHECK (billing_mode IN ('prepaid', 'postpaid')),
    operation_price_paise INTEGER NOT NULL DEFAULT 20000,
    credit_balance_paise BIGINT NOT NULL DEFAULT 0,
    reserved_balance_paise BIGINT NOT NULL DEFAULT 0,
    daily_token_budget INTEGER NOT NULL DEFAULT 200000,
    monthly_token_budget INTEGER NOT NULL DEFAULT 3000000,
    notify_on_archive_retrieval BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID REFERENCES companies(id) ON DELETE CASCADE,
    email TEXT NOT NULL UNIQUE,
    phone TEXT,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL, -- Argon2id / scrypt encoded hash
    portal TEXT NOT NULL CHECK (portal IN ('customer', 'admin')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'pending')),
    -- Admin separated permissions: platform_manage, file_access, archive_retrieve, security_audit
    permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
    mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mfa_secret_encrypted TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 2. LICENSING & SINGLE-SESSION ENFORCEMENT
-- ============================================================================
CREATE TABLE IF NOT EXISTS licenses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    assigned_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    key_hash TEXT NOT NULL UNIQUE, -- HMAC-SHA256 hash of license key; plaintext never stored/logged
    key_last4 TEXT NOT NULL,
    license_type TEXT NOT NULL CHECK (license_type IN ('standard', 'trial', 'custom', 'complimentary', 'suspended', 'revoked', 'expired')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'revoked', 'expired')),
    max_operations INTEGER, -- optional cap for trial/custom
    operations_used INTEGER NOT NULL DEFAULT 0,
    custom_price_paise INTEGER,
    expires_at TIMESTAMPTZ NOT NULL,
    activated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tenant_id UUID REFERENCES companies(id) ON DELETE CASCADE,
    license_id UUID REFERENCES licenses(id) ON DELETE CASCADE,
    client_type TEXT NOT NULL CHECK (client_type IN ('web', 'desktop')),
    refresh_token_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    replaced_reason TEXT,
    mfa_verified BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

-- Only one active session per user/license across web and desktop
CREATE UNIQUE INDEX IF NOT EXISTS idx_single_active_session_user
    ON user_sessions (user_id) WHERE is_active = TRUE;

-- ============================================================================
-- 3. FOLDERS & DOCUMENTS (TENANT-ISOLATED)
-- ============================================================================
CREATE TABLE IF NOT EXISTS folders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    parent_id UUID REFERENCES folders(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_by UUID NOT NULL REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    folder_id UUID REFERENCES folders(id) ON DELETE SET NULL,
    uploaded_by UUID NOT NULL REFERENCES users(id),
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    original_filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    object_key TEXT NOT NULL,
    archive_object_key TEXT,
    file_hash TEXT NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    bank_profile_id TEXT,
    statement_period TEXT,
    processing_status TEXT NOT NULL DEFAULT 'queued'
        CHECK (processing_status IN ('queued', 'extracting', 'validating', 'needs_review', 'completed', 'failed')),
    billing_status TEXT NOT NULL DEFAULT 'unbilled'
        CHECK (billing_status IN ('unbilled', 'reserved', 'charged', 'released', 'waived')),
    operation_id UUID,
    deletion_state TEXT NOT NULL DEFAULT 'active'
        CHECK (deletion_state IN ('active', 'customer_hidden', 'archived', 'erased')),
    deleted_at TIMESTAMPTZ,
    archive_expires_at TIMESTAMPTZ,
    tamper_signals JSONB NOT NULL DEFAULT '[]'::jsonb,
    duplicate_warning TEXT
);

-- ============================================================================
-- 4. EXTRACTED TRANSACTIONS, BANK PROFILE METADATA & ANALYSIS RESULTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS bank_profile_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    account_holder TEXT,
    bank_name TEXT,
    branch_name TEXT,
    account_number_encrypted TEXT, -- AES-256-GCM encrypted
    account_number_masked TEXT,    -- ****1234
    ifsc_code TEXT,
    account_type TEXT,
    statement_period TEXT,
    currency TEXT DEFAULT 'INR',
    opening_balance_paise BIGINT,
    closing_balance_paise BIGINT,
    confidence NUMERIC(5,4) NOT NULL DEFAULT 0,
    source_references JSONB NOT NULL DEFAULT '[]'::jsonb,
    extracted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by UUID REFERENCES users(id),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS extracted_transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    row_index INTEGER NOT NULL,
    txn_date DATE,
    description_raw TEXT NOT NULL,
    description_masked TEXT NOT NULL,
    debit_paise BIGINT NOT NULL DEFAULT 0,
    credit_paise BIGINT NOT NULL DEFAULT 0,
    balance_paise BIGINT,
    category TEXT NOT NULL DEFAULT 'Uncategorized',
    is_recurring BOOLEAN NOT NULL DEFAULT FALSE,
    confidence NUMERIC(5,4) NOT NULL DEFAULT 1.0,
    needs_review BOOLEAN NOT NULL DEFAULT FALSE,
    reviewed_by UUID REFERENCES users(id),
    reviewed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS analysis_reports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    document_ids JSONB NOT NULL,
    engine_version TEXT NOT NULL,
    reconciled BOOLEAN NOT NULL,
    summary_json JSONB NOT NULL,
    ai_insights_json JSONB,
    created_by UUID NOT NULL REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 5. BILLING, RAZORPAY & APPEND-ONLY LEDGER
-- ============================================================================
CREATE TABLE IF NOT EXISTS billing_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('topup', 'subscription', 'reserve', 'charge', 'release', 'refund', 'waiver', 'adjustment')),
    amount_paise BIGINT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    reference_id TEXT,
    description TEXT NOT NULL,
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Prevent updates or deletes on append-only billing_ledger
CREATE OR REPLACE FUNCTION prevent_ledger_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'billing_ledger is append-only; mutations are prohibited';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_billing_ledger_immutable ON billing_ledger;
CREATE TRIGGER trg_billing_ledger_immutable
    BEFORE UPDATE OR DELETE ON billing_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

CREATE TABLE IF NOT EXISTS razorpay_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    tenant_id UUID REFERENCES companies(id),
    payload_hash TEXT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS gst_invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    invoice_number TEXT NOT NULL UNIQUE,
    sac_code TEXT NOT NULL DEFAULT '998314',
    subtotal_paise BIGINT NOT NULL,
    cgst_paise BIGINT NOT NULL,
    sgst_paise BIGINT NOT NULL,
    igst_paise BIGINT NOT NULL DEFAULT 0,
    total_paise BIGINT NOT NULL,
    company_gstin TEXT,
    razorpay_payment_id TEXT,
    issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 6. ARCHIVE TWO-PERSON APPROVAL & APPEND-ONLY AUDIT LOG
-- ============================================================================
CREATE TABLE IF NOT EXISTS archive_retrieval_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    requested_by UUID NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL,
    approved_by UUID REFERENCES users(id),
    approval_status TEXT NOT NULL DEFAULT 'pending' CHECK (approval_status IN ('pending', 'approved', 'rejected', 'expired')),
    download_token_hash TEXT,
    token_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    approved_at TIMESTAMPTZ,
    CONSTRAINT chk_two_person_rule CHECK (approved_by IS NULL OR approved_by <> requested_by)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID,
    actor_user_id UUID REFERENCES users(id),
    actor_portal TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT,
    reason TEXT,
    before_state JSONB,
    after_state JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;
CREATE TRIGGER trg_audit_logs_immutable
    BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

-- ============================================================================
-- 7. ROW-LEVEL SECURITY (RLS) POLICIES
-- ============================================================================
ALTER TABLE folders ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE bank_profile_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE extracted_transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE analysis_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE gst_invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE archive_retrieval_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;

-- Apply tenant policies even when a migration or application connection owns
-- these tables. Production application roles must still remain non-superuser.
ALTER TABLE folders FORCE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE bank_profile_records FORCE ROW LEVEL SECURITY;
ALTER TABLE extracted_transactions FORCE ROW LEVEL SECURITY;
ALTER TABLE analysis_reports FORCE ROW LEVEL SECURITY;
ALTER TABLE billing_ledger FORCE ROW LEVEL SECURITY;
ALTER TABLE gst_invoices FORCE ROW LEVEL SECURITY;
ALTER TABLE archive_retrieval_requests FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation_folders ON folders
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_documents ON documents
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_bank_profiles ON bank_profile_records
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_transactions ON extracted_transactions
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_reports ON analysis_reports
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_ledger ON billing_ledger
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_invoices ON gst_invoices
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_archive_requests ON archive_retrieval_requests
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);

CREATE POLICY tenant_isolation_audit_logs ON audit_logs
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
