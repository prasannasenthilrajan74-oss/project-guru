export type Page =
  | "Overview"
  | "Statements"
  | "Reports"
  | "Usage & billing"
  | "Companies"
  | "Users & licenses"
  | "Billing & ledger"
  | "Files & archive"
  | "Reports & usage"
  | "Activity";

export type ReportMode = "executive" | "credit" | "forensic";

export type User = {
  id: string;
  email: string;
  name: string;
  role: "admin" | "user";
  company_id?: string | null;
  permissions?: string[];
  mfa_enabled?: boolean;
  read_only?: boolean;
  read_only_reason?: string | null;
};

export type Txn = {
  page_number: number;
  row_index: number;
  txn_date: string | null;
  value_date?: string | null;
  transaction_id?: string | null;
  description_raw: string;
  description_masked: string;
  debit_paise: number;
  credit_paise: number;
  balance_paise: number | null;
  category: string;
  payment_channel?: string;
  payment_purpose?: string;
  classification_evidence?: string | null;
  classification_version?: string | null;
  reference_number?: string | null;
  cheque_number?: string | null;
  extraction_method?: string | null;
  direction_verified?: boolean;
  confidence: number;
  needs_review: boolean;
  review_reason?: string | null;
};

export type Statement = {
  id: string;
  filename: string;
  created_at: string;
  folder_name?: string;
  billing_status?: string;
  file_size_bytes?: number;
  bank_name?: string | null;
  statement_period?: string | null;
  transaction_count: number;
  needs_review_count: number;
  analyzed: boolean;
};

export type Folder = {
  id: string;
  company_id: string;
  owner_id: string;
  parent_id?: string | null;
  name: string;
  full_path: string;
  created_at: string;
};

export type Analysis = {
  reconciled: boolean;
  balance_reconciliation_available?: boolean;
  opening_balance_paise: number;
  closing_balance_paise: number;
  computed_closing_paise: number;
  discrepancy_paise: number;
  total_credits_paise: number;
  total_debits_paise: number;
  net_cash_flow_paise: number;
  transaction_count: number;
  monthly_cash_flow: {
    month: string;
    credits_paise: number;
    debits_paise: number;
    net_paise: number;
    transaction_count: number;
  }[];
  categories: {
    category: string;
    total_debit_paise: number;
    total_credit_paise: number;
    count: number;
  }[];
  validation_issues: { severity: string; code: string; message: string }[];
};

export type AccountSummary = {
  bank_name: string;
  account_number_masked: string;
  document_names: string[];
  credits_paise: number;
  debits_paise: number;
  net_paise: number;
  transaction_count: number;
};

export type Doc = {
  id: string;
  filename: string;
  folder_name?: string;
  billing_status?: string;
  duplicate_warning?: string | null;
  extraction: {
    bank_metadata: Record<string, unknown>;
    transactions: Txn[];
    needs_review_count: number;
    page_count: number;
    ocr_engine: string;
    tamper_signals: string[];
  };
  analysis_id?: string;
  source_document_names?: string[];
  account_summaries?: AccountSummary[];
  analysis: Analysis | null;
  transactions?: Txn[];
  ai_insight?: string | null;
};

export type Company = {
  id: string;
  name: string;
  status: string;
  created_at?: string;
  gstin?: string | null;
  billing_mode: "prepaid" | "postpaid";
  operation_price_paise: number;
  credit_balance_paise: number;
  daily_token_budget: number;
  monthly_token_budget: number;
  notify_on_archive_retrieval: number | boolean;
  notes?: string | null;
  users: number;
  statements: number;
};

export type SupportedBank = {
  profile_id: string;
  bank_name: string;
  version: string;
  ifsc_prefix?: string | null;
  parser_mode: string;
  date_formats: string[];
  columns: string[];
  confidence_threshold: number;
};

export type ManagedUser = {
  id: string;
  email: string;
  name: string;
  role: "admin" | "user";
  company_id: string | null;
  company_name?: string;
  status: string;
  phone?: string | null;
  permissions: string[];
  mfa_enabled: boolean;
  license_id?: string | null;
  license_status?: string | null;
  license_type?: string | null;
  expires_at?: string | null;
  operations_limit?: number | null;
  operations_used?: number | null;
  custom_price_paise?: number | null;
  key_last4?: string | null;
  active_sessions?: number;
  last_login?: string | null;
};

export type ActiveSession = {
  id: string;
  user_id: string;
  email: string;
  name: string;
  role: string;
  company_name?: string | null;
  client_type: string;
  created_at: string;
  last_seen_at?: string | null;
};

export type LedgerEntry = {
  id: string;
  company_id: string;
  company_name?: string;
  entry_type: string;
  amount_paise: number;
  idempotency_key: string;
  reference_id?: string | null;
  description: string;
  created_by?: string | null;
  created_at: string;
};

export type GstInvoice = {
  id: string;
  company_id: string;
  company_name?: string;
  invoice_number: string;
  sac_code: string;
  subtotal_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  igst_paise: number;
  total_paise: number;
  company_gstin?: string | null;
  razorpay_payment_id?: string | null;
  description?: string | null;
  status: string;
  issued_at: string;
};

export type AdminFileRow = {
  id: string;
  filename: string;
  company_id: string;
  company_name?: string;
  owner_email?: string;
  folder_name?: string;
  created_at: string;
  file_size_bytes: number;
  bank_profile_id?: string;
  bank_name?: string | null;
  account_number_masked?: string | null;
  statement_period?: string | null;
  transaction_count: number;
  needs_review_count: number;
  analyzed: boolean;
  billing_status: string;
};

export type InspectedFile = {
  id: string;
  filename: string;
  company_id: string;
  bank_metadata: Record<string, unknown>;
  ocr_engine: string;
  page_count: number;
  tamper_signals: string[];
  needs_review_count: number;
  transaction_count: number;
  analyzed: boolean;
};

export type ArchiveFile = {
  id: string;
  filename: string;
  company_id: string;
  company_name?: string;
  owner_email?: string;
  deleted_at?: string | null;
  archive_expires_at?: string | null;
  deletion_state: string;
  file_size_bytes?: number;
};

export type ArchiveRequest = {
  id: string;
  company_id: string;
  company_name?: string;
  statement_id: string;
  filename: string;
  requested_by: string;
  requested_by_email?: string;
  reason: string;
  approved_by?: string | null;
  approved_by_email?: string | null;
  approval_status: "pending" | "approved" | "rejected" | "expired";
  download_token?: string | null;
  token_expires_at?: string | null;
  company_notified?: number;
  created_at: string;
  resolved_at?: string | null;
};

export type SecurityAlert = {
  id: string;
  severity: "info" | "warning" | "critical";
  category: string;
  message: string;
  company_id?: string | null;
  acknowledged: number;
  acknowledged_by?: string | null;
  created_at: string;
};

export type AuditEntry = {
  id: string;
  actor_id: string;
  actor_portal?: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  company_id?: string | null;
  reason: string | null;
  before_state?: string | null;
  after_state?: string | null;
  created_at: string;
};

export type CombinedReport = {
  id: string;
  created_at: string;
  document_names: string[];
  document_count: number;
  transaction_count: number;
};

export type AdminHealth = {
  status: string;
  environment: string;
  engine_version: string;
  database: { driver: string; size_kb: number; status: string };
  storage: { free_gb: number; retention_days: number };
  ai_gateway: { provider: string; gemini_configured: boolean; privacy_masking: string };
  payments: { provider: string; mode: string };
  active_sessions: number;
  review_queue_documents: number;
  checked_at: string;
};

export type CompanyUsageRow = {
  company_id: string;
  company_name: string;
  billing_mode: string;
  operation_price_paise: number;
  credit_balance_paise: number;
  statements_active: number;
  statements_analyzed: number;
  needs_review_docs: number;
  operations_billed: number;
  billed_revenue_paise: number;
  tokens_used: number;
  ai_cost_inr: number;
  daily_token_budget: number;
  monthly_token_budget: number;
};

export type CustomerBilling = {
  mode: string;
  plan: string;
  license_expires_at?: string | null;
  operation_price_paise: number;
  credit_balance_paise: number;
  operations_remaining: number;
  currency: string;
  ledger: LedgerEntry[];
  invoices: GstInvoice[];
};
