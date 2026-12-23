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
        date_formats=["%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y"],
        columns=["Transaction Date", "Value Date", "Branch", "Cheque No", "Description", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "BOI_V1": BankProfileSpec(
        profile_id="BOI_V1",
        version="1.0.0",
        bank_name="Bank of India",
        identifiers=["BANK OF INDIA", "BANKOFINDIA", "STARCONNECT"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y"],
        columns=["Date", "Description", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "CUB_V1": BankProfileSpec(
        profile_id="CUB_V1",
        version="1.0.0",
        bank_name="City Union Bank",
        identifiers=["CITY UNION BANK", "CITYUNIONBANK", "KUMBAKONAM"],
        date_formats=["%d/%m/%Y", "%d-%m-%Y"],
        columns=["Date", "Description", "Cheque No", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "IDBI_V1": BankProfileSpec(
        profile_id="IDBI_V1",
        version="1.0.0",
        bank_name="IDBI Bank",
        identifiers=["IDBI BANK", "IDBIBANK", "33AABCI8842G1ZM"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y"],
        columns=["Date", "Particulars", "Chq. no", "Withdrawals", "Deposits", "Balance"],
        confidence_threshold=0.85,
    ),
    "IDFC_V1": BankProfileSpec(
        profile_id="IDFC_V1",
        version="1.0.0",
        bank_name="IDFC FIRST Bank",
        identifiers=["IDFC FIRST BANK", "IDFCFIRSTBANK", "IDFC BANK"],
        date_formats=["%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y"],
        columns=["Transaction Date", "Value Date", "Particulars", "Cheque No", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "INDUSIND_V1": BankProfileSpec(
        profile_id="INDUSIND_V1",
        version="1.0.0",
        bank_name="IndusInd Bank",
        identifiers=["INDUSIND BANK", "INDUSIND"],
        date_formats=["%d %b %Y", "%d-%b-%Y", "%d/%m/%Y"],
        columns=["Date", "Type", "Description", "Debit", "Credit", "Balance"],
        confidence_threshold=0.85,
    ),
    "PNB_V1": BankProfileSpec(
        profile_id="PNB_V1",
        version="1.0.0",
        bank_name="Punjab National Bank",
        identifiers=["PUNJAB NATIONAL BANK", "PNBINDIA"],
        date_formats=["%d-%m-%Y", "%d/%m/%Y"],
        columns=["Txn No.", "Txn Date", "Description", "Branch Name", "Cheque No.", "Dr Amount", "Cr Amount", "Balance"],
        confidence_threshold=0.85,
    ),
    "SCB_V1": BankProfileSpec(
        profile_id="SCB_V1",
        version="1.0.0",
        bank_name="Standard Chartered Bank",
        identifiers=["STANDARD CHARTERED BANK", "STANDARD CHARTERED", "SC.COM"],
        date_formats=["%d %b %Y", "%d-%b-%Y", "%d/%m/%Y"],
        columns=["Date", "Description", "Withdrawal", "Deposit", "Balance"],
        confidence_threshold=0.85,
    ),
    "UNION_V1": BankProfileSpec(
        profile_id="UNION_V1",
        version="1.0.0",
        bank_name="Union Bank of India",
        identifiers=["UNION BANK OF INDIA", "UNIONBANKOFINDIA"],
        date_formats=["%d/%m/%Y", "%d-%m-%Y"],
        columns=["Date", "Remarks", "Tran Id-1", "UTR Number", "Instr. ID", "Withdrawals", "Deposits", "Balance"],
        confidence_threshold=0.85,
    ),
    "YES_V1": BankProfileSpec(
        profile_id="YES_V1",
        version="1.0.0",
        bank_name="YES Bank",
        identifiers=["YES BANK LTD", "YES BANK", "YESBANK"],
        date_formats=["%d %b %Y", "%d/%m/%Y", "%d-%m-%Y"],
        columns=["Transaction Date", "Value Date", "Cheque No/Reference No", "Description", "Withdrawals", "Deposits", "Running Balance"],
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
    "BKID": "BOI_V1",
    "CIUB": "CUB_V1",
    "IBKL": "IDBI_V1",
    "IDFB": "IDFC_V1",
    "INDB": "INDUSIND_V1",
    "PUNB": "PNB_V1",
    "SCBL": "SCB_V1",
    "UBIN": "UNION_V1",
    "YESB": "YES_V1",
}

_RE_HEADER_IFSC = re.compile(
    r"(?:RTGS/NEFT\s*IFSC|IFS(?:C)?(?:\s*Code)?)\s*[:\-]?\s*([A-Z]{4}0[A-Z0-9]{6})",
    re.IGNORECASE,
)


def _extract_metadata_header(text: str) -> str:
    """Slice strictly to the account metadata header BEFORE the first transaction table row."""
    lines = text.splitlines()
    out: list[str] = []
    for ln in lines[:65]:
        u = ln.upper()
        # Stop once we hit the transaction table header row so counterparty IFSCs never leak in
        has_bal = "BALANCE" in u or "CLOSING" in u
        has_dc = ("DEBIT" in u or "WITHDRAW" in u or "DR AMOUNT" in u) and (
            "CREDIT" in u or "DEPOSIT" in u or "CR AMOUNT" in u
        )
        has_txn_row = bool(
            re.match(r"^\s*\d{2}[-/]\d{2}[-/]\d{2,4}\b", ln)
            or re.match(r"^\s*\d{2}[-/\s][A-Za-z]{3}[-/\s]'?\d{2,4}\b", ln)
            or re.match(r"^\s*[A-Za-z]{3}\s+\d{1,2},?\s+\d{4}\b", ln)
        )
        has_standalone_table_hdr = u.strip() in {"TXN DATE", "VALUE DATE", "PARTICULARS", "REF. NO.", "B/F..."}
        if has_txn_row or has_standalone_table_hdr or (has_bal and has_dc and len(out) >= 3):
            break
        out.append(ln)
    return "\n".join(out).upper()


def detect_bank_profile(text: str) -> tuple[BankProfileSpec, float]:
    """Identify the bank format profile using header-only IFSC first, then header brand/layout scoring."""
    header = _extract_metadata_header(text)
    if not header.strip():
        header = "\n".join(text.splitlines()[:40]).upper()

    # 1. Explicit IFSC / IFS field strictly inside metadata header (never transaction narrations)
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

    # 3. Structural table-header clues if bank name wasn't printed in top header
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
    if "CURRENT BALANCE" in header and "ST. PERIOD" in header and "TRANS.TYPE" in header:
        scores.append((15, "KVB_V1"))

    if scores:
        scores.sort(reverse=True)
        best_score, best_pid = scores[0]
        return BANK_PROFILES[best_pid], min(0.98, 0.85 + min(13, best_score) * 0.01)

    # 4. Page-1/footer unambiguous bank fingerprints (GSTIN, official domains, KVB bottom metadata block)
    upper_all = text.upper()
    if "33AABCI8842G1ZM" in upper_all or "WWW.IDBIBANK.IN" in upper_all or "WWW.IDBI.COM" in upper_all:
        return BANK_PROFILES["IDBI_V1"], 0.96
    if "ST. PERIOD" in upper_all and "TRANS.TYPE" in upper_all and "JOINT HOLDER(S)" in upper_all:
        return BANK_PROFILES["KVB_V1"], 0.96

    # 5. Last-resort header-extended scan using full bank names (>= 10 chars) only
    extended = "\n".join(text.splitlines()[:120]).upper()
    for pid, spec in BANK_PROFILES.items():
        if pid == "GENERIC_V1":
            continue
        if any(token in extended for token in spec.identifiers if len(token) >= 10):
            return spec, 0.86

    return BANK_PROFILES["GENERIC_V1"], 0.72
