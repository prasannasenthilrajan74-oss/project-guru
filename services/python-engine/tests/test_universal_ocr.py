from __future__ import annotations

from pathlib import Path

import numpy as np
import pymupdf as fitz
import pytest

from app.models import ExtractedTransaction
from app.ocr.bank_profiles import BANK_PROFILES, IFSC_PREFIX_TO_PROFILE, detect_bank_profile
from app.ocr.extractor import extract_statement
from app.ocr.image_ocr import classify_page_mode, preprocess_scan_image
from app.ocr.universal_parser import (
    _ensure_chronological,
    _is_opening_bf_row,
    _map_table_headers,
    _split_merged_multiline_row,
    extract_full_document_kv,
    parse_amount_paise,
    parse_date_flexible,
)

BANK_WISE_DIR = Path(__file__).resolve().parents[3] / "statements bank wise"


def test_header_only_ifsc_prevents_counterparty_hijacking():
    """Counterparty IFSCs inside transaction narrations must never hijack the bank profile."""
    for prefix, expected_pid in IFSC_PREFIX_TO_PROFILE.items():
        if expected_pid not in BANK_PROFILES:
            continue
        sample = (
            f"STATEMENT OF ACCOUNT\n"
            f"Account Holder: ACME TRADERS\n"
            f"Account Number: 123456789012\n"
            f"IFSC Code: {prefix}0001234\n"
            f"Date   Narration   Debit   Credit   Balance\n"
            f"01/06/2025  NEFT CR-HDFC0000999-COUNTERPARTY-AXISBANK-ICICIBANK  0.00  50000.00  50000.00\n"
            f"02/06/2025  RTGS DR-SBIN0000111-STATE BANK OF INDIA  10000.00  0.00  40000.00\n"
        )
        profile, conf = detect_bank_profile(sample)
        assert profile.profile_id == expected_pid, f"Expected {expected_pid} for {prefix}, got {profile.profile_id}"
        assert conf >= 0.95


def test_idbi_gstin_and_kvb_footer_fingerprints():
    idbi_text = (
        "CUSTOMER ID : 78134290\n"
        "SUMMARY OF ACCOUNTS\n"
        "DATE PARTICULARS CHQ. NO WITHDRAWALS DEPOSITS BALANCE\n"
        "State GSTIN No\n33AABCI8842G1ZM\n"
    )
    prof, conf = detect_bank_profile(idbi_text)
    assert prof.profile_id == "IDBI_V1"
    assert conf >= 0.95

    kvb_text = (
        "ACCOUNT STATEMENT\n"
        "TXN DATE\nVALUE DATE\nPARTICULARS\nREF. NO.\nDEBIT\nCREDIT\nBALANCE\n"
        "01-OCT-2025  01-OCT-2025  B/F...  -  -  -  944.87\n"
        "04-OCT-2025  IMPS-527743124230-HDFC BANK-IFB  0.00  25000.00  25944.87\n"
        "St. Period : 01-Oct-2025 to 31-Dec-2025\n"
        "Trans.Type : Both\n"
        "Joint Holder(s) : ACME STEEL\n"
    )
    prof2, conf2 = detect_bank_profile(kvb_text)
    assert prof2.profile_id == "KVB_V1"
    assert conf2 >= 0.95


def test_parse_date_flexible_edge_cases():
    assert parse_date_flexible("01/Jun/2025") == "2025-06-01"
    assert parse_date_flexible("04/Jun/20\n25") == "2025-06-04"
    assert parse_date_flexible("01/Jul/202\n5") == "2025-07-01"
    assert parse_date_flexible("Jan 02 2026") == "2026-01-02"
    assert parse_date_flexible("Jan 02, 2026") == "2026-01-02"
    assert parse_date_flexible("01 Jun '25") == "2025-06-01"
    assert parse_date_flexible("01-Jun-\n2025") == "2025-06-01"
    assert parse_date_flexible("--") is None


def test_parse_amount_paise_wrapped_and_polarity():
    assert parse_amount_paise("9,05,760.\n44") == (90576044, None)
    assert parse_amount_paise("14,10,000\n.00") == (141000000, None)
    assert parse_amount_paise("1,40,793.56 Cr") == (14079356, "CR")
    assert parse_amount_paise("97,400.75 Dr") == (9740075, "DR")
    assert parse_amount_paise("(25,000.50)") == (-2500050, None)
    assert parse_amount_paise("-") == (0, None)


def test_map_table_headers_wrapped_words():
    header = ["Txn Date", "Remarks", "Withdra\nwal (Dr)", "Depo\nsit (Cr)", "Bal\nance"]
    colmap = _map_table_headers(header)
    assert colmap is not None
    assert colmap["date"] == 0
    assert colmap["desc"] == 1
    assert colmap["debit"] == 2
    assert colmap["credit"] == 3
    assert colmap["balance"] == 4


def test_bf_marker_does_not_drop_real_fee_transactions():
    assert _is_opening_bf_row("B/F...") is True
    assert _is_opening_bf_row("AT CHENNAI -MUGAPPAIR ,B/F") is True
    assert _is_opening_bf_row("OPENING BALANCE") is True
    # Real ICICI fee narration containing "B/F" substring MUST NOT be treated as opening balance
    assert _is_opening_bf_row("BIL/ONL/001087187667/SBI MOPS(B/FEE") is False
    assert _is_opening_bf_row("NEFT CR-B/F TRADERS PVT LTD") is False


def test_split_merged_multiline_row():
    colmap = {"date": 0, "desc": 1, "debit": 2, "credit": 3, "balance": 4}
    merged = [
        "05 Dec 2025\n07 Dec 2025",
        "Salary\nRent",
        "-\n1,000.00",
        "50,000.00\n-",
        "50,000.00\n49,000.00",
    ]
    rows = _split_merged_multiline_row(merged, colmap)
    assert len(rows) == 2
    assert rows[0][0] == "05 Dec 2025" and rows[0][4] == "50,000.00"
    assert rows[1][0] == "07 Dec 2025" and rows[1][4] == "49,000.00"


def test_ensure_chronological_stitched_monthly_reverse_blocks():
    """Matches Yes Bank pattern: months ascend (Oct -> Nov), rows inside each month descend."""
    def _mk(date: str, dr: int, cr: int, bal: int, idx: int) -> ExtractedTransaction:
        return ExtractedTransaction(
            page_number=1,
            row_index=idx,
            txn_date=date,
            description_raw=f"Row {idx}",
            description_masked=f"Row {idx}",
            debit_paise=dr,
            credit_paise=cr,
            balance_paise=bal,
            needs_review=True,
        )

    stitched = [
        # October reversed: 100 -> +500 = 600 -> -200 = 400
        _mk("2025-10-31", 20000, 0, 40000, 1),
        _mk("2025-10-10", 0, 50000, 60000, 2),
        # November reversed: 400 -> +1000 = 1400 -> -300 = 1100
        _mk("2025-11-30", 30000, 0, 110000, 3),
        _mk("2025-11-05", 0, 100000, 140000, 4),
    ]
    ordered = _ensure_chronological(stitched)
    assert [t.txn_date for t in ordered] == ["2025-10-10", "2025-10-31", "2025-11-05", "2025-11-30"]
    assert [t.balance_paise for t in ordered] == [60000, 40000, 140000, 110000]
    assert all(not t.needs_review for t in ordered[1:])


def test_extract_full_document_kv():
    text = (
        "Branch: SME BRANCH, SIVAKASI\n"
        "OD Limit: INR 2,00,00,000.00\n"
        "Drawing Power: 83,00,000.00\n"
        "Interest Rate(% p.a.): 9.9\n"
        "MICR Code: 600002014\n"
        "CIF No: 8899112233\n"
    )
    kv = extract_full_document_kv(text)
    assert kv["od_limit_paise"] == 2000000000
    assert kv["drawing_power_paise"] == 830000000
    assert kv["interest_rate_pct"] == 9.9
    assert kv["micr_code"] == "600002014"
    assert kv["customer_id"] == "8899112233"


def test_classify_page_mode_and_preprocess_smoke():
    doc = fitz.open()
    p_dig = doc.new_page()
    p_dig.insert_text((40, 40), " ".join(["word"] * 60))
    assert classify_page_mode(p_dig) == "digital"

    p_blank = doc.new_page()
    arr = np.full((120, 200, 3), 240, dtype=np.uint8)
    arr[30:40, 20:180] = 20
    pix = fitz.Pixmap(fitz.csRGB, 200, 120, arr.tobytes(), False)
    p_blank.insert_image(p_blank.rect, pixmap=pix)
    assert classify_page_mode(p_blank) in {"scanned", "hybrid"}
    doc.close()

    pre, _skew = preprocess_scan_image(arr)
    assert pre is not None and pre.shape[:2] == arr.shape[:2]


@pytest.mark.skipif(not BANK_WISE_DIR.exists(), reason="statements bank wise fixture folder not present")
@pytest.mark.parametrize(
    ("filename", "expected_profile", "min_rows"),
    [
        ("IOB current.pdf", "IOB_V1", 180),
        ("Induslnd current.pdf", "INDUSIND_V1", 900),
        ("IDBI current.pdf", "IDBI_V1", 690),
        ("icici OD.pdf", "ICICI_V1", 1900),
    ],
)
def test_fast_bank_wise_statements_reconcile_zero_flags(filename: str, expected_profile: str, min_rows: int):
    path = BANK_WISE_DIR / filename
    if not path.exists():
        pytest.skip(f"{filename} missing")
    res = extract_statement(path.read_bytes(), filename)
    assert res.bank_profile_id == expected_profile
    assert len(res.transactions) >= min_rows
    assert sum(1 for t in res.transactions if t.needs_review) == 0
    op = res.bank_metadata.opening_balance_paise or 0
    cl = res.bank_metadata.closing_balance_paise or 0
    net = op + sum(t.credit_paise for t in res.transactions) - sum(t.debit_paise for t in res.transactions)
    assert net == cl
