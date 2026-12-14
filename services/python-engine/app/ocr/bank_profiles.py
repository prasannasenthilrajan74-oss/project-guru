from __future__ import annotations

import re
from app.models import BankProfileSpec

BANK_PROFILES: dict[str, BankProfileSpec] = {
    "HDFC_V1": BankProfileSpec(
        profile_id="HDFC_V1",
        version="1.0.0",
        bank_name="HDFC Bank",
        identifiers=["HDFC BANK", "HDFCBANK"],
        date_formats=["%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"],
        columns=["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
        confidence_threshold=0.85,
    ),
    "TMB_V1": BankProfileSpec(
        profile_id="TMB_V1",
        version="1.0.0",
        bank_name="Tamilnad Mercantile Bank",
        identifiers=["TAMILNAD MERCANTILE BANK", "TMBANK", "TMBL"],
        date_formats=["%d/%m/%Y", "%d-%m-%Y"],
        columns=["Date", "Value Date", "Chq", "Remarks", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "CANARA_V1": BankProfileSpec(
        profile_id="CANARA_V1",
        version="1.0.0",
        bank_name="Canara Bank",
        identifiers=["CANARA BANK", "CANARABANK.COM", "CANARABANK.NET.IN"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%d %b %Y"],
        columns=["Txn Date", "Value Date", "Cheque No.", "Description", "Branch Code", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "ICICI_V1": BankProfileSpec(
        profile_id="ICICI_V1",
        version="1.0.0",
        bank_name="ICICI Bank",
        identifiers=["ICICI BANK", "ICICIBANK"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"],
        columns=["S No.", "Value Date", "Transaction Date", "Cheque Number", "Transaction Remarks", "Withdrawal Amount", "Deposit Amount", "Balance"],
        confidence_threshold=0.85,
    ),
    "SBI_V1": BankProfileSpec(
        profile_id="SBI_V1",
        version="1.0.0",
        bank_name="State Bank of India",
        identifiers=["STATE BANK OF INDIA", "ONLINESBI", "SBI BANK"],
        date_formats=["%d %b %Y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d"],
        columns=["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "AXIS_V1": BankProfileSpec(
        profile_id="AXIS_V1",
        version="1.0.0",
        bank_name="Axis Bank",
        identifiers=["AXIS BANK", "AXISBANK"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"],
        columns=["Tran Date", "Chq No", "Particulars", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "KOTAK_V1": BankProfileSpec(
        profile_id="KOTAK_V1",
        version="1.0.0",
        bank_name="Kotak Mahindra Bank",
        identifiers=["KOTAK MAHINDRA BANK", "KOTAK BANK"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%d %b %Y"],
        columns=["Date", "Description", "Chq / Ref No", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "INDIAN_BANK_V1": BankProfileSpec(
        profile_id="INDIAN_BANK_V1",
        version="1.0.0",
        bank_name="Indian Bank",
        identifiers=["INDIAN BANK", "INDIANBANK"],
        date_formats=["%d/%m/%Y", "%d-%m-%Y", "%d %b %Y"],
        columns=["Date", "Particulars", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "IOB_V1": BankProfileSpec(
        profile_id="IOB_V1",
        version="1.0.0",
        bank_name="Indian Overseas Bank",
        identifiers=["INDIAN OVERSEAS BANK", "IOB.IN"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y"],
        columns=["Date", "Particulars", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "BOB_V1": BankProfileSpec(
        profile_id="BOB_V1",
        version="1.0.0",
        bank_name="Bank of Baroda",
        identifiers=["BANK OF BARODA", "BOBWORLD"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y"],
        columns=["Tran Date", "Particulars", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "KVB_V1": BankProfileSpec(
        profile_id="KVB_V1",
        version="1.0.0",
        bank_name="Karur Vysya Bank",
        identifiers=["KARUR VYSYA BANK", "KARUR VYSYA", "KVBL.CO.IN", "KVBLH", "KVBLR"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y"],
        columns=["Transaction Date", "Value Date", "Branch", "Cheque No", "Description", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "GENERIC_V1": BankProfileSpec(
        profile_id="GENERIC_V1",
        version="1.0.0",
        bank_name="Generic Bank Format",
        identifiers=[],
        date_formats=["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d %b %Y", "%d-%b-%Y"],
        columns=["Date", "Description", "Debit", "Credit", "Balance"],
        confidence_threshold=0.75,
    ),
}

IFSC_PREFIX_TO_PROFILE: dict[str, str] = {
    "HDFC": "HDFC_V1",
    "TMBL": "TMB_V1",
    "CNRB": "CANARA_V1",
    "ICIC": "ICICI_V1",
    "SBIN": "SBI_V1",
    "UTIB": "AXIS_V1",
    "KKBK": "KOTAK_V1",
    "IDIB": "INDIAN_BANK_V1",
    "IOBA": "IOB_V1",
    "BARB": "BOB_V1",
    "KVBL": "KVB_V1",
}

_RE_HEADER_IFSC = re.compile(r"(?:RTGS/NEFT\s*IFSC|IFSC?(?:\s*Code)?)\s*[:\-]?\s*([A-Z]{4}0[A-Z0-9]{6})", re.IGNORECASE)


def detect_bank_profile(text: str) -> tuple[BankProfileSpec, float]:
    """Identify the bank format profile using explicit header IFSC first, then header/layout scoring."""
    lines = text.splitlines()
    header = "\n".join(lines[:45]).upper()

    # 1. Explicit IFSC field in account metadata header is authoritative (never confused by counterparty IFSCs)
    ifsc_m = _RE_HEADER_IFSC.search(header)
    if ifsc_m:
        prefix = ifsc_m.group(1).upper()[:4]
        pid = IFSC_PREFIX_TO_PROFILE.get(prefix)
        if pid and pid in BANK_PROFILES:
            return BANK_PROFILES[pid], 0.98

    # 2. Score header hits across all bank profiles using full bank names / URLs
    scores: list[tuple[int, str]] = []
    for pid, spec in BANK_PROFILES.items():
        if pid == "GENERIC_V1":
            continue
        hits = sum(1 for token in spec.identifiers if token in header)
        if hits > 0:
            scores.append((hits * 10 + (2 if spec.bank_name.upper() in header else 0), pid))

    # 3. Structural table-header clues if bank name wasn't printed in top 45 lines
    if "WITHDRAWAL AMT." in header and "DEPOSIT AMT." in header and "NARRATION" in header:
        scores.append((15, "HDFC_V1"))
    if "TXN DATE" in header and "BRANCH" in header and "CHEQUE NO." in header:
        scores.append((12, "CANARA_V1"))
    if "TRANS" in header and "WITHDRAWS" in header and "DEPOSIT" in header:
        scores.append((12, "CANARA_V1"))
    if "ACCOUNT HOLDER(S) NAME" in header and "BALANCE B/F" in header:
        scores.append((16, "KVB_V1"))
    if "REMARKS" in header and "VALUE DATE" in header and "CHQ" in header:
        scores.append((12, "TMB_V1"))

    if scores:
        scores.sort(reverse=True)
        best_score, best_pid = scores[0]
        return BANK_PROFILES[best_pid], min(0.98, 0.85 + min(13, best_score) * 0.01)

    # 4. Last-resort full-document scan using full bank names only (never bare IFSCs)
    upper = text.upper()
    for pid, spec in BANK_PROFILES.items():
        if pid == "GENERIC_V1":
            continue
        if any(token in upper for token in spec.identifiers if len(token) >= 8):
            return spec, 0.86

    return BANK_PROFILES["GENERIC_V1"], 0.72
