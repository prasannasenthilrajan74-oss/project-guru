from __future__ import annotations

import pymupdf

from app.engine.analysis_pdf import generate_analysis_pdf
from app.engine.financial_engine import classify_transaction, run_deterministic_analysis
from app.engine.report_intelligence import calculate_report_metrics
from app.models import BankProfileMetadata, ExtractedTransaction


def _txn(
    idx: int,
    dt: str,
    desc: str,
    debit_rs: float = 0.0,
    credit_rs: float = 0.0,
    bal_rs: float = 0.0,
) -> ExtractedTransaction:
    dr_p = round(debit_rs * 100)
    cr_p = round(credit_rs * 100)
    cat, ch, purp, ev = classify_transaction(desc, dr_p, cr_p)
    return ExtractedTransaction(
        page_number=1,
        row_index=idx,
        txn_date=dt,
        description_raw=desc,
        description_masked=desc,
        debit_paise=dr_p,
        credit_paise=cr_p,
        balance_paise=round(bal_rs * 100),
        category=cat,
        payment_channel=ch,
        payment_purpose=purp,
        classification_evidence=ev,
        confidence=0.98,
    )


def test_solaris_and_hire_income_classification_fixes():
    cat_solaris, _, _, _ = classify_transaction("NEFT CR-HDFC0000123-SOLARIS SYSTEMS PVT LTD-INV 44", credit_paise=500_000_00)
    assert cat_solaris != "Travel & Dining"

    cat_ola, _, _, _ = classify_transaction("UPI/DR/1234/OLA CABS/YESB/ola@ybl", debit_paise=45_000)
    assert cat_ola == "Travel & Dining"

    cat_hire, _, _, _ = classify_transaction("NEFT CR-ICIC0000011-ACME CORP-LAPTOP HIRE INCOME SC", credit_paise=250_000_00)
    assert cat_hire not in ("Bank Charges", "Rent & Utilities")


def test_win_tech_loans_returns_name_merge_round_flag_and_zero_vasco_leak():
    rows = [
        _txn(1, "2026-04-02", "NEFT CR-HDFC0001001-VENTRA HEALTH-INV 1", credit_rs=1_210_000, bal_rs=1_210_000),
        _txn(2, "2026-04-05", "NEFT CR-HDFC0001001-VENTRA HEALTH SOLUTIONS PVT LTD-INV 2", credit_rs=1_430_000, bal_rs=2_640_000),
        _txn(3, "2026-04-05", "NEFT DR-HDFC0001001-VENTRAHEALTH-ADJUSTMENT", debit_rs=100_000, bal_rs=2_540_000),
        _txn(4, "2026-04-10", "NACH DR-L&T FINANCE LIMITED-EMI 9981", debit_rs=450_000, bal_rs=2_090_000),
        _txn(5, "2026-04-12", "ACH DR-NEOGROWTH CREDIT PVT LTD-LOAN EMI", debit_rs=350_000, bal_rs=1_740_000),
        _txn(6, "2026-04-15", "NEFT CR-ICIC0002002-PIXSTONE IMAGES PVT LTD", credit_rs=1_000_000, bal_rs=2_740_000),
        _txn(7, "2026-04-20", "NEFT CR-ICIC0002002-PIXSTONE IMAGES PVT LTD", credit_rs=1_000_000, bal_rs=3_740_000),
        _txn(8, "2026-04-25", "NEFT CR-ICIC0002002-PIXSTONE IMAGES PVT LTD", credit_rs=700_000, bal_rs=4_440_000),
        _txn(9, "2026-04-28", "CHQ RETURN 445511 INSUFFICIENT FUNDS", credit_rs=0, debit_rs=50_000, bal_rs=4_390_000),
    ]
    res = run_deterministic_analysis(rows)
    assert res.reconciled is True

    m = calculate_report_metrics(
        rows,
        res,
        statement_period="01-04-2026 to 30-04-2026",
        account_type="Current",
        account_holder="WIN TECHNOLOGIES",
    )

    # 1. Loans recognized (L&T Finance + NeoGrowth)
    assert m["fixed_emi_paise"] == 800_000 * 100
    assert m["monthly_avg_emi_paise"] == 800_000 * 100

    # 2. Returned cheque counted
    assert m["own_bounce_count"] >= 1

    # 3. Ventra Health merged across 3 variants & same-day two-way detected on 2026-04-05
    ventra_entries = [item for item in m["top_trade_credit_sources"] if "VENTRA" in item[0].upper()]
    assert len(ventra_entries) == 1
    assert ventra_entries[0][1][1] == 2_640_000 * 100
    assert m["same_day_two_way_count"] >= 1

    # 4. Round-amount high-concentration flag catches Pixstone Images automatically
    assert any("PIXSTONE" in f["name"].upper() for f in m["round_concentration_flags"])
    assert any("PIXSTONE" in c.upper() or "ROUND" in c.upper() for c in m["top_concerns"])

    # 5. Generated PDF must contain ZERO Vasco hardcoded strings and must mask account number
    meta = BankProfileMetadata(
        bank_name="ICICI Bank",
        account_holder="WIN TECHNOLOGIES",
        account_number_raw="1234567890123456",
        account_number_masked="1234567890123456",
        statement_period="01-04-2026 to 30-04-2026",
        account_type="Current",
        extracted_at="2026-04-30T00:00:00Z",
    )
    pdf_bytes = generate_analysis_pdf("WIN TECHNOLOGIES", ["win.pdf"], res, rows, bank_metadata=meta)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    full_text = "\n".join(page.get_text("text") for page in doc)
    for forbidden in ("Aditya Birla", "Prompt Elevators", "14,60,560", "62,18,944", "Report 2", "Report 3", "1234567890123456", "Samrddhi", "Prashanth R", "Ambrose"):
        assert forbidden.lower() not in full_text.lower(), f"Hardcoded leak found in PDF: {forbidden}"
    assert "XXXX-XXXX-3456" in full_text
    assert "ADJUSTED TRADE TURNOVER" in full_text
