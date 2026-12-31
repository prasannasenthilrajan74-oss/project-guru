from __future__ import annotations

import re
from collections import defaultdict
from typing import Optional

from app.models import (
    CategoryBreakdown,
    ExtractedTransaction,
    FinancialAnalysisResponse,
    MonthlyCashFlow,
    RecurringCandidate,
    ValidationIssue,
)

ENGINE_VERSION = "1.0.0"
CLASSIFICATION_VERSION = "2.2.0"

_WORD_CHARGE_RE = re.compile(
    r"\b(?:FEE|FEES|AMC|CHRG|CHGS|SC|CIBIL\s+CHARGES|BANK\s+CHARGES|PROCESSING\s+FEE|RETURN\s+CHARGE|PENAL\s+INT)\b"
)
_BOUNDARY_LOAN_RE = re.compile(r"(?<![A-Z0-9])(?:EMI|NACH|ECS|ACH|L&T\s*FIN|LTFS)(?![A-Z0-9])")
_BOUNDARY_TRAVEL_RE = re.compile(
    r"\b(?:UBER|OLA|INDIGO|IRCTC|AIRLINE|AIRWAYS|HOTEL|HOTELS|SWIGGY|ZOMATO|FUEL|PETROL|DIESEL|FASTAG)\b"
)
_FEE_REVERSAL_RE = re.compile(r"\b(?:REV|REVERSAL|REFUND|REBATE|WAIVER|CASHBACK|REIMB)\b")

# Evaluates financial purpose BEFORE generic transfer rails so "SC NEFT", "IMPS SC",
# "IMPSCHARGE", and "REV: IMPS TRANSACTION CHARGES" never fall into Transfers & UPI.
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Reversals & Refunds",
        (
            "NEFT RETURN",
            "RTGS-RETURN",
            "RTGS RETURN",
            "BY CLG(REJ)",
            "ECS RETURN",
            "ECS RTN",
            "NACH RETURN",
            "NACH RTN",
            "ACH RETURN",
            "ACH RTN",
            "CHQ RET",
            "CHQ RETURN",
            "CHEQUE RET",
            "CHEQUE RETURN",
            "IW RET",
            "OW RET",
            "CLG RET",
            "INWARD RETURN",
            "OUTWARD RETURN",
            "GEFU CHQ RETURN",
            "INSUFFICIENT FUND",
            "FUNDS INSUFFICIENT",
            "EXCEEDS ARRANGEMENT",
            "REFER TO DRAWER",
            "SIGNATURE DIFF",
            "PAYMENT STOPPED",
            "DISHONOUR",
            "BOUNCED",
            "MANDATE FAIL",
            "-DR REV",
            "DR REV/",
            "REV : IMPS TRANSACTION",
            "REV: IMPS TRANSACTION",
            "REVERSAL",
            "_REFUND",
        ),
    ),
    ("Tax & Statutory", ("GSTNEW", "TINNEW", "ICEGATE", "GST:CGTMSE", "GST:NESL", "GST CHARGES", "GST CHALLAN", "CGST", "SGST", "IGST", "INCOME TAX", "CBDT", "CHALLAN", "EPFO", "ESIC", "PROF TAX")),
    (
        "Bank Charges",
        (
            "GST CHARGE",
            "CHARGE COLLECTION",
            "RTGS IB CHARGES",
            "INWARD CHEQUE RETURN",
            "IMPS CHARGES",
            "NEFT CHARGES",
            "ECLGS STAMP",
            "CERSAI",
            "IMPS SC",
            "IMPSCHARGE",
            "IMPS CHRG",
            "SC NEFT",
            "NEFT SC",
            "NEFT CHRG",
            "SC RTGS",
            "RTGS SC",
            "RTGS CHRG",
            "ECS MANDATE SC",
            "ECS DR RTN SC",
            "GODOWN SC",
            "PASSHEETCHARGES",
            "CHQBOOKISSUE",
            "CASH HANDLING",
            "CASH WITHDRAWAL CHG",
            "SERVICE CHARGE",
            "FBK CHARGES",
            "CIBIL CHARGES",
            "SMS CHARGES",
            "SMS ALERT",
            "SMS CHRG",
            "FOLIO AMT",
            "MIN BAL",
            "RETURN CHARGE",
            "ATM / IMPS TRANSACTION",
            "COM:NESL FEE",
            "PENAL INT",
            "PENALTY",
            "COMMISSION",
            "COM:CGTMSE",
        ),
    ),
    ("Payroll & Salary", ("SALARY", "PAYROLL", "WAGES", "STIPEND", "BONUS", "SAL ", "SAL/", "STAFF ")),
    (
        "Loan & EMI",
        (
            "LOAN",
            "LOANCOLL",
            "DEBIT INTEREST",
            "OD INT",
            "CC INT",
            "INTEREST",
            "DRAWDOWN",
            "DRAWNDOWN",
            "E-MANDATE",
            "EMANDATE",
            "AUTO DEBIT",
            "AUTODEBIT",
            "L&T FINANCE",
            "L&T FIN",
            "LNTFIN",
            "NEOGROWTH",
            "TATA CAPITAL",
            "LENDINGKART",
            "INDIFI",
            "FLEXILOANS",
            "UGRO CAPITAL",
            "UGRO",
            "CAPITAL FLOAT",
            "HERO FINCORP",
            "HDB FIN",
            "HOME CREDIT",
            "MAHINDRA FIN",
            "SUNDARAM FIN",
            "MUTHOOT",
            "MANAPPURAM",
            "FULLERTON",
            "SMFG",
            "MAS FINANCIAL",
            "INCRED",
            "NORTHERN ARC",
            "VIVRITI",
            "PROTIUM",
            "AMBIT FIN",
            "GODREJFINANCE",
            "POONAWALLAFIN",
            "ADITYABIRLAFINANCE",
            "ADITYABIRFINL",
            "BAJAJ FIN",
            "CHOLAMANDALAM",
            "SHRIRAM FIN",
            "SHRIRAM",
        ),
    ),
    ("Rent & Utilities", ("RENT", "LEASE", "ELECTRICITY", "TANGEDCO", "TNEB", "BESCOM", "TATA POWER", "WATER", "BROADBAND", "AIRTEL", "JIO", "ACT FIBER")),
    ("Cloud & Software", ("AWS", "AMAZON WEB", "AZURE", "GOOGLE CLOUD", "GITHUB", "SAAS", "RAZORPAY", "ZOHO", "TALLY", "KARZA")),
    ("Travel & Dining", ()),
    (
        "Internal Transfers",
        ("IB OAT", "IB IFT", "OWN ACCOUNT", "FROM CASA", "BY XFER", "TR VALAS", "EBANK TR", "FUNDS TRANSFER", "SWEEP", "INTERNAL"),
    ),
    ("Cash & ATM", ("CASH DEPOSIT", "CASH WITHDRAWAL", "CASH DEP", "CASH WDL", "CS CHETB", "CS VALAS", "ATM WDL", "CDM")),
    ("Cheque & Clearing", ("BY CLG", "TO CLG", "CTS ", "CHEQUE", "CHQ PAID", "CHQ ")),
    ("Transfers & UPI", ("UPI", "NEFT", "RTGS", "IMPS", "KVBLR", "KVBLH", "AA0FOTT", "FOTT", "MBANK", "INET-", "MOB-", "TRANSFER")),
]

CHANNEL_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("UPI", ("UPI", "@OK", "@YBL", "@AXL", "@IBL")),
    ("IMPS", ("IMPS", "MBANK", "INET-IMPS", "MOB-IMPS")),
    ("NEFT", ("NEFT", "KVBLH")),
    ("RTGS", ("RTGS", "KVBLR")),
    ("Cash / ATM", ("CASH", "ATM", "CDM", "CS CHETB", "CS VALAS")),
    ("Cheque / Clearing", ("CLG:", "BY CLG", "TO CLG", "CHEQUE", "CHQ", "CTS")),
    ("Auto-Debit / NACH", ("NACH", "ECS", "AUTOPAY", "AUTO DEBIT")),
    ("Internal Transfer", ("IB OAT", "IB IFT", "OWN ACCOUNT", "CASA", "BY XFER", "TR VALAS", "EBANK TR", "FUNDS TRANSFER")),
    ("Trade / Forex", ("AA0FOTT", "FOTT", "E08MBAP", "IMP BILL", "FBK ")),
]


def detect_payment_channel(description: str) -> tuple[str, str]:
    """Identify the underlying payment rail separately from financial purpose."""
    upper = (description or "").upper()
    for channel, tokens in CHANNEL_RULES:
        for tok in tokens:
            if tok in upper:
                return channel, tok
    if _WORD_CHARGE_RE.search(upper) or any(tok in upper for tok in ("CHARGES", "PENALTY", "INTEREST", "FOLIO", "SMS ")):
        return "Bank System", "BANK_SYSTEM"
    return "Other", "UNMATCHED_CHANNEL"


def classify_transaction(
    description: str,
    debit_paise: int = 0,
    credit_paise: int = 0,
) -> tuple[str, str, str, str]:
    """
    Classify a narration into (category, payment_channel, payment_purpose, evidence).
    Separates payment rail from financial purpose and prevents bank charges on NEFT/IMPS
    from being misclassified as Transfers & UPI.
    """
    upper = (description or "").upper()
    channel, channel_tok = detect_payment_channel(upper)

    is_credit_only = credit_paise > 0 and debit_paise == 0
    matched_cat = "Operating & General"
    matched_kw: Optional[str] = None
    for category, keywords in CATEGORY_RULES:
        if category == "Bank Charges" and is_credit_only and not _FEE_REVERSAL_RE.search(upper):
            # Inward customer receipts (e.g. laptop hire income, sales, rentals) must never be misclassified as Bank Charges
            continue
        if category == "Travel & Dining":
            tm = _BOUNDARY_TRAVEL_RE.search(upper)
            if tm is not None:
                matched_cat = "Travel & Dining"
                matched_kw = tm.group(0)
                break
            continue
        if category == "Rent & Utilities" and is_credit_only and any(k in upper for k in ("HIRE", "RENT", "LEASE")) and not any(k in upper for k in ("REV", "REFUND")):
            # Hire / rental income is trade turnover, not a premises expense
            continue
        hit = next((kw for kw in keywords if kw in upper), None)
        if hit is not None:
            matched_cat = category
            matched_kw = hit
            break
        if category == "Loan & EMI":
            bm = _BOUNDARY_LOAN_RE.search(upper)
            if bm is not None:
                matched_cat = "Loan & EMI"
                matched_kw = bm.group(0)
                break
        if category == "Bank Charges":
            wm = _WORD_CHARGE_RE.search(upper)
            if wm is not None and "COFFE" not in upper and not (wm.group(0) == "FEE" and "DUTY FEE" in upper):
                matched_cat = "Bank Charges"
                matched_kw = wm.group(0)
                break

    direction_label = "Inward Receipt" if credit_paise > 0 and debit_paise == 0 else "Outward Payment" if debit_paise > 0 and credit_paise == 0 else "Adjustment"
    if matched_cat == "Bank Charges":
        purpose = "Bank Service Charges / Penalties"
    elif matched_cat == "Tax & Statutory":
        purpose = "Statutory & Tax Payment"
    elif matched_cat == "Loan & EMI":
        purpose = "Debt Service / Interest / NACH"
    elif matched_cat == "Payroll & Salary":
        purpose = "Payroll & Staff Disbursement"
    elif matched_cat == "Rent & Utilities":
        purpose = "Rent, Premises & Utilities"
    elif matched_cat == "Internal Transfers":
        purpose = "Internal / Intra-Bank Fund Movement"
    elif matched_cat == "Reversals & Refunds":
        purpose = "Failed Transaction Reversal / Refund"
    elif matched_cat == "Cash & ATM":
        purpose = "Cash Deposit" if credit_paise > 0 else "Cash Withdrawal"
    elif matched_cat == "Cheque & Clearing":
        purpose = f"Cheque Clearing ({direction_label})"
    elif matched_cat == "Transfers & UPI":
        purpose = f"Counterparty {channel} ({direction_label})"
    else:
        purpose = f"General {direction_label}"

    evidence = (
        f"Keyword '{matched_kw}' -> {matched_cat} [channel: {channel} via '{channel_tok}']"
        if matched_kw
        else f"Fallback -> {matched_cat} [channel: {channel}]"
    )
    return matched_cat, channel, purpose, evidence


def categorize_transaction(description: str) -> str:
    cat, _, _, _ = classify_transaction(description)
    return cat


def _normalize_merchant_key(description: str) -> str:
    cleaned = re.sub(r"\[[A-Z_]+_REDACTED\]", " ", description)
    cleaned = re.sub(r"[^A-Za-z ]+", " ", cleaned.upper())
    stop = {"UPI", "NEFT", "IMPS", "RTGS", "DR", "CR", "TO", "FROM", "PAYMENT", "INV"}
    tokens = [t for t in cleaned.split() if t not in stop]
    return " ".join(tokens[:3]) or "UNKNOWN"


def run_deterministic_analysis(
    transactions: list[ExtractedTransaction],
    opening_balance_paise: Optional[int] = None,
    closing_balance_paise: Optional[int] = None,
    validate_balance_continuity: bool = True,
) -> FinancialAnalysisResponse:
    """
    Pure deterministic financial engine. AI is NEVER used for arithmetic or reconciliation.
    Uses exact integer paise math to eliminate floating-point rounding drift.
    """
    issues: list[ValidationIssue] = []

    if not transactions:
        open_p = opening_balance_paise or 0
        close_p = closing_balance_paise if closing_balance_paise is not None else open_p
        return FinancialAnalysisResponse(
            engine_version=ENGINE_VERSION,
            reconciled=(open_p == close_p),
            opening_balance_paise=open_p,
            closing_balance_paise=close_p,
            computed_closing_paise=open_p,
            discrepancy_paise=close_p - open_p,
            total_credits_paise=0,
            total_debits_paise=0,
            net_cash_flow_paise=0,
            average_debit_paise=0,
            average_credit_paise=0,
            transaction_count=0,
            monthly_cash_flow=[],
            categories=[],
            recurring_candidates=[],
            validation_issues=[
                ValidationIssue(code="NO_TRANSACTIONS", severity="warning", message="No transactions found in document.")
            ],
        )

    # Infer opening balance from first transaction if omitted
    if opening_balance_paise is None:
        first = transactions[0]
        if first.balance_paise is not None:
            opening_balance_paise = first.balance_paise - first.credit_paise + first.debit_paise
        else:
            opening_balance_paise = 0

    # Infer closing balance from last transaction if omitted
    if closing_balance_paise is None:
        last = transactions[-1]
        closing_balance_paise = last.balance_paise if last.balance_paise is not None else opening_balance_paise

    running_balance = opening_balance_paise
    total_credits = 0
    total_debits = 0
    debit_count = 0
    credit_count = 0

    seen_rows: set[tuple[Optional[str], str, int, int, Optional[int]]] = set()
    monthly_map: dict[str, dict[str, int]] = defaultdict(lambda: {"credits": 0, "debits": 0, "count": 0})
    cat_map: dict[str, dict[str, int]] = defaultdict(lambda: {"debit": 0, "credit": 0, "count": 0})
    recurring_tracker: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)

    prev_date: Optional[str] = None

    for txn in transactions:
        if txn.txn_date is None:
            issues.append(
                ValidationIssue(
                    code="MISSING_DATE",
                    severity="error",
                    message="Transaction missing valid date",
                    page_number=txn.page_number,
                    row_index=txn.row_index,
                )
            )
        else:
            if prev_date and txn.txn_date < prev_date:
                issues.append(
                    ValidationIssue(
                        code="DATE_OUT_OF_ORDER",
                        severity="warning",
                        message=f"Date {txn.txn_date} precedes previous row date {prev_date}",
                        page_number=txn.page_number,
                        row_index=txn.row_index,
                    )
                )
            prev_date = txn.txn_date

        if txn.debit_paise < 0 or txn.credit_paise < 0:
            issues.append(
                ValidationIssue(
                    code="NEGATIVE_AMOUNT",
                    severity="error",
                    message="Negative debit/credit amount detected",
                    page_number=txn.page_number,
                    row_index=txn.row_index,
                )
            )

        if txn.debit_paise > 0 and txn.credit_paise > 0:
            issues.append(
                ValidationIssue(
                    code="BOTH_DEBIT_AND_CREDIT",
                    severity="warning",
                    message="Row contains both debit and credit values",
                    page_number=txn.page_number,
                    row_index=txn.row_index,
                )
            )

        dup_key = (
            txn.txn_date,
            txn.description_masked.strip().lower(),
            txn.debit_paise,
            txn.credit_paise,
            txn.balance_paise,
        )
        if dup_key in seen_rows:
            issues.append(
                ValidationIssue(
                    code="POTENTIAL_DUPLICATE_ROW",
                    severity="warning",
                    message="Potential duplicate transaction row detected (observation for review)",
                    page_number=txn.page_number,
                    row_index=txn.row_index,
                )
            )
        seen_rows.add(dup_key)

        total_credits += txn.credit_paise
        total_debits += txn.debit_paise
        if txn.debit_paise > 0:
            debit_count += 1
        if txn.credit_paise > 0:
            credit_count += 1

        running_balance = running_balance + txn.credit_paise - txn.debit_paise
        if validate_balance_continuity and txn.balance_paise is not None:
            if txn.balance_paise != running_balance:
                msg = (
                    f"Row balance mismatch: expected {running_balance/100:.2f}, "
                    f"statement shows {txn.balance_paise/100:.2f}"
                )
                issues.append(
                    ValidationIssue(
                        code="BALANCE_CONTINUITY_MISMATCH",
                        severity="error",
                        message=msg,
                        page_number=txn.page_number,
                        row_index=txn.row_index,
                    )
                )
                txn.needs_review = True
                txn.direction_verified = False
                txn.review_reason = txn.review_reason or msg
            else:
                txn.direction_verified = True

        month_key = txn.txn_date[:7] if txn.txn_date and len(txn.txn_date) >= 7 else "Unknown"
        monthly_map[month_key]["credits"] += txn.credit_paise
        monthly_map[month_key]["debits"] += txn.debit_paise
        monthly_map[month_key]["count"] += 1

        raw_or_masked = txn.description_raw or txn.description_masked
        cls_cat, cls_channel, cls_purpose, cls_evidence = classify_transaction(
            raw_or_masked, txn.debit_paise, txn.credit_paise
        )
        is_manual = (txn.classification_evidence or "").lower().startswith("manual")
        if is_manual and txn.category:
            cat = txn.category
        elif txn.category in ("", "Uncategorized") or txn.classification_version != CLASSIFICATION_VERSION:
            cat = cls_cat
        else:
            cat = txn.category

        txn.category = cat
        if not txn.payment_channel or txn.payment_channel == "Other":
            txn.payment_channel = cls_channel
        if not is_manual:
            txn.payment_purpose = cls_purpose
            txn.classification_evidence = txn.classification_evidence or cls_evidence
        txn.classification_version = CLASSIFICATION_VERSION
        cat_map[cat]["debit"] += txn.debit_paise
        cat_map[cat]["credit"] += txn.credit_paise
        cat_map[cat]["count"] += 1

        m_key = _normalize_merchant_key(txn.description_masked)
        if txn.debit_paise > 0:
            recurring_tracker[(m_key, "debit")].append((month_key, txn.debit_paise))
        if txn.credit_paise > 0:
            recurring_tracker[(m_key, "credit")].append((month_key, txn.credit_paise))

    computed_closing = opening_balance_paise + total_credits - total_debits
    discrepancy = closing_balance_paise - computed_closing
    reconciled = validate_balance_continuity and discrepancy == 0 and not any(i.code == "BALANCE_CONTINUITY_MISMATCH" for i in issues)

    if validate_balance_continuity and discrepancy != 0:
        issues.append(
            ValidationIssue(
                code="CLOSING_RECONCILIATION_MISMATCH",
                severity="error",
                message=(
                    f"Opening ({opening_balance_paise/100:.2f}) + Credits ({total_credits/100:.2f}) "
                    f"- Debits ({total_debits/100:.2f}) = {computed_closing/100:.2f} != "
                    f"Closing ({closing_balance_paise/100:.2f})"
                ),
            )
        )

    monthly_list = [
        MonthlyCashFlow(
            month=m,
            credits_paise=v["credits"],
            debits_paise=v["debits"],
            net_paise=v["credits"] - v["debits"],
            transaction_count=v["count"],
        )
        for m, v in sorted(monthly_map.items())
    ]

    cat_list = [
        CategoryBreakdown(
            category=c,
            total_debit_paise=v["debit"],
            total_credit_paise=v["credit"],
            count=v["count"],
        )
        for c, v in sorted(cat_map.items(), key=lambda kv: kv[1]["debit"] + kv[1]["credit"], reverse=True)
    ]

    recurring_list: list[RecurringCandidate] = []
    recurring_keys: set[str] = set()
    for (merchant, direction), occurrences in recurring_tracker.items():
        if len(occurrences) >= 2 and merchant != "UNKNOWN":
            avg_amt = sum(amt for _, amt in occurrences) // len(occurrences)
            months = sorted(set(m for m, _ in occurrences))
            recurring_list.append(
                RecurringCandidate(
                    merchant_pattern=merchant,
                    frequency_count=len(occurrences),
                    average_amount_paise=avg_amt,
                    direction=direction,  # type: ignore[arg-type]
                    months=months,
                )
            )
            recurring_keys.add(merchant)

    for txn in transactions:
        if _normalize_merchant_key(txn.description_masked) in recurring_keys:
            txn.is_recurring = True

    return FinancialAnalysisResponse(
        engine_version=ENGINE_VERSION,
        reconciled=reconciled,
        opening_balance_paise=opening_balance_paise,
        closing_balance_paise=closing_balance_paise,
        computed_closing_paise=computed_closing,
        discrepancy_paise=discrepancy,
        total_credits_paise=total_credits,
        total_debits_paise=total_debits,
        net_cash_flow_paise=total_credits - total_debits,
        average_debit_paise=(total_debits // debit_count) if debit_count else 0,
        average_credit_paise=(total_credits // credit_count) if credit_count else 0,
        transaction_count=len(transactions),
        monthly_cash_flow=monthly_list,
        categories=cat_list,
        recurring_candidates=recurring_list,
        validation_issues=issues,
    )
