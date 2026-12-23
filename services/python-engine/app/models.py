from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class BankProfileSpec(BaseModel):
    profile_id: str
    version: str
    bank_name: str
    identifiers: list[str]
    date_formats: list[str]
    columns: list[str]
    confidence_threshold: float = 0.85


class ExtractedTransaction(BaseModel):
    page_number: int
    row_index: int
    txn_date: Optional[str] = None
    value_date: Optional[str] = None
    transaction_id: Optional[str] = None
    description_raw: str
    description_masked: str
    debit_paise: int = 0
    credit_paise: int = 0
    balance_paise: Optional[int] = None
    category: str = "Uncategorized"
    payment_channel: str = "Other"
    payment_purpose: str = "Operating & General"
    classification_evidence: Optional[str] = None
    classification_version: Optional[str] = None
    reference_number: Optional[str] = None
    cheque_number: Optional[str] = None
    extraction_method: Optional[str] = None
    direction_verified: bool = False
    is_recurring: bool = False
    confidence: float = 1.0
    needs_review: bool = False
    review_reason: Optional[str] = None


class BankProfileMetadata(BaseModel):
    account_holder: Optional[str] = None
    bank_name: Optional[str] = None
    branch_name: Optional[str] = None
    account_number_raw: Optional[str] = None
    account_number_masked: Optional[str] = None
    ifsc_code: Optional[str] = None
    micr_code: Optional[str] = None
    customer_id: Optional[str] = None
    account_type: Optional[str] = None
    statement_period: Optional[str] = None
    currency: str = "INR"
    opening_balance_paise: Optional[int] = None
    closing_balance_paise: Optional[int] = None
    od_limit_paise: Optional[int] = None
    drawing_power_paise: Optional[int] = None
    interest_rate_pct: Optional[float] = None
    raw_header_kv: dict[str, str] = Field(default_factory=dict)
    confidence: float = 0.0
    source_references: list[dict[str, Any]] = Field(default_factory=list)
    extracted_at: str


class ExtractionResponse(BaseModel):
    bank_profile_id: str
    statement_period: Optional[str] = None
    page_count: int
    ocr_engine: str
    ocr_pages: list[int] = Field(default_factory=list)
    tamper_signals: list[str] = Field(default_factory=list)
    bank_metadata: BankProfileMetadata
    transactions: list[ExtractedTransaction]
    needs_review_count: int


class MonthlyCashFlow(BaseModel):
    month: str
    credits_paise: int
    debits_paise: int
    net_paise: int
    transaction_count: int


class CategoryBreakdown(BaseModel):
    category: str
    total_debit_paise: int
    total_credit_paise: int
    count: int


class RecurringCandidate(BaseModel):
    merchant_pattern: str
    frequency_count: int
    average_amount_paise: int
    direction: Literal["debit", "credit"]
    months: list[str]


class ValidationIssue(BaseModel):
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    page_number: Optional[int] = None
    row_index: Optional[int] = None


class FinancialAnalysisResponse(BaseModel):
    engine_version: str
    reconciled: bool
    balance_reconciliation_available: bool = True
    opening_balance_paise: int
    closing_balance_paise: int
    computed_closing_paise: int
    discrepancy_paise: int
    total_credits_paise: int
    total_debits_paise: int
    net_cash_flow_paise: int
    average_debit_paise: int
    average_credit_paise: int
    transaction_count: int
    monthly_cash_flow: list[MonthlyCashFlow]
    categories: list[CategoryBreakdown]
    recurring_candidates: list[RecurringCandidate]
    validation_issues: list[ValidationIssue]


class AnalyzeRequest(BaseModel):
    tenant_id: str
    document_ids: list[str]
    opening_balance_paise: Optional[int] = None
    closing_balance_paise: Optional[int] = None
    transactions: list[ExtractedTransaction]
    include_ai_insights: bool = True


class ChatbotRequest(BaseModel):
    tenant_id: str
    user_id: str
    question: str
    analysis_context: dict[str, Any]
    recent_turns: list[dict[str, str]] = Field(default_factory=list)


class ChatbotResponse(BaseModel):
    refused: bool
    refusal_reason: Optional[str] = None
    answer: str
    disclaimer: str
    provider: str
    tokens_used: int = 0
    estimated_cost_inr: float = 0.0
    masked_prompt_preview: Optional[str] = None
