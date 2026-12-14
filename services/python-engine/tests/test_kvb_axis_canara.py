from pathlib import Path
import pymupdf
import pytest

from app.engine.analysis_pdf import generate_analysis_pdf
from app.engine.financial_engine import run_deterministic_analysis
from app.engine.report_intelligence import calculate_report_metrics
from app.ocr.extractor import extract_statement

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "samples"
KVB_PDF = SAMPLES_DIR / "kvb-report.pdf"
AXIS_PDF = SAMPLES_DIR / "AXIS BANK - NOV'25 TO OCT'26.pdf"
CANARA_CORP_PDF = SAMPLES_DIR / "CANARA BANK - SEPT'25 TO OCT'26.pdf"


def test_running_balance_delta_overrides_column_position():
    """Direction must always follow running-balance delta even if column x-coordinate is shifted."""
    doc = pymupdf.open()
    page = doc.new_page(width=840, height=600)
    items = [
        (30, 40, "Account Holder(s) Name"),
        (30, 55, "ACME EXPORTS"),
        (30, 75, "Account Number"),
        (30, 90, "1153223000009999"),
        (30, 110, "Branch"),
        (30, 125, "CHENNAI MAIN"),
        (30, 145, "Opening Balance ( Balance B/F )"),
        (30, 160, "-1,00,000.00"),
        (30, 180, "From Date"),
        (100, 180, "01-04-2026"),
        (180, 180, "To Date"),
        (230, 180, "30-04-2026"),
        # KVB table headers
        (33, 210, "Transaction"), (121, 210, "Value"), (171, 210, "Branch"),
        (205, 210, "Cheque"), (277, 210, "Description"),
        (463, 210, "Debit"), (535, 210, "Credit"), (621, 210, "Balance"),
        # Row 1: Balance goes -100,000 -> -75,000 (+25,000 Credit), even though amount placed at Debit x=460!
        (33, 235, "05-04-2026"), (121, 235, "05-04-2026"), (171, 235, "9999"),
        (277, 235, "RTGS CR-HDFC0000240-BUYER"), (460, 235, "25,000.00"), (603, 235, "-75,000.00"),
        # Row 2: Balance goes -75,000 -> -90,000 (-15,000 Debit), even though amount placed at Credit x=530!
        (33, 260, "06-04-2026"), (121, 260, "06-04-2026"), (171, 260, "9999"),
        (277, 260, "KVBLR52026040612345678-VENDOR"), (530, 260, "15,000.00"), (603, 260, "-90,000.00"),
    ]
    for x, y, txt in items:
        page.insert_text((x, y), txt, fontsize=9)

    ext = extract_statement(doc.tobytes(), "kvb_delta_test.pdf")
    assert ext.bank_profile_id == "KVB_V1"
    assert len(ext.transactions) == 2
    assert ext.transactions[0].credit_paise == 2_500_000
    assert ext.transactions[0].debit_paise == 0
    assert ext.transactions[0].direction_verified is True
    assert ext.transactions[1].debit_paise == 1_500_000
    assert ext.transactions[1].credit_paise == 0
    assert ext.transactions[1].direction_verified is True
    assert ext.needs_review_count == 0


@pytest.mark.skipif(not KVB_PDF.exists(), reason="kvb-report.pdf sample not present")
def test_kvb_ground_truth_regression():
    ext = extract_statement(KVB_PDF.read_bytes(), KVB_PDF.name)
    assert ext.bank_profile_id == "KVB_V1"
    assert ext.bank_metadata.bank_name == "Karur Vysya Bank"
    assert ext.bank_metadata.branch_name == "CHENNAI MAIN"
    assert ext.bank_metadata.account_number_raw == "1153223000001472"
    assert ext.bank_metadata.account_type == "OD/CC"
    assert ext.statement_period == "01-04-2026 to 15-10-2026"
    assert ext.needs_review_count == 0

    txns = ext.transactions
    assert len(txns) == 946
    assert sum(1 for t in txns if t.credit_paise > 0) == 285
    assert sum(1 for t in txns if t.debit_paise > 0) == 661

    res = run_deterministic_analysis(
        txns,
        ext.bank_metadata.opening_balance_paise,
        ext.bank_metadata.closing_balance_paise,
    )
    assert res.reconciled is True
    assert res.discrepancy_paise == 0
    assert res.opening_balance_paise == -973_113_075
    assert res.closing_balance_paise == -975_151_236
    assert res.total_credits_paise == 15_543_160_100
    assert res.total_debits_paise == 15_545_198_261

    metrics = calculate_report_metrics(txns, res, ext.statement_period, ext.bank_metadata.account_type)
    assert metrics["day_count"] == 198
    oct_days = sum(1 for d, _ in metrics["daily_values"] if d.year == 2026 and d.month == 10)
    assert oct_days == 15

    # FOTT remittances vs FX/GST charges
    fott_rem = [t for t in txns if t.payment_channel == "Trade / Forex" and t.category != "Bank Charges"]
    fott_chg = [t for t in txns if t.payment_channel == "Trade / Forex" and t.category == "Bank Charges"]
    assert len(fott_rem) == 35
    assert sum(t.debit_paise for t in fott_rem) == 4_532_994_224
    assert len(fott_chg) == 37
    assert sum(t.debit_paise for t in fott_chg) == 3_627_325

    # RTGS out, RTGS in, RTGS return, and RTGS IB charges
    rtgs_out = [t for t in txns if t.payment_channel == "RTGS" and t.category != "Bank Charges" and t.debit_paise > 0]
    rtgs_in_all = [t for t in txns if t.payment_channel == "RTGS" and t.credit_paise > 0]
    rtgs_ret = [t for t in rtgs_in_all if t.category == "Reversals & Refunds"]
    assert len(rtgs_out) == 9
    assert sum(t.debit_paise for t in rtgs_out) == 915_000_000
    assert len(rtgs_in_all) == 59
    assert sum(t.credit_paise for t in rtgs_in_all) == 7_889_117_500
    assert len(rtgs_ret) == 1
    assert rtgs_ret[0].txn_date == "2026-05-05"
    assert rtgs_ret[0].credit_paise == 21_000_000

    # Cheques and returns
    chq_in_ret = [t for t in txns if "BY CLG(REJ)" in (t.description_raw or "").upper()]
    chq_out = [t for t in txns if "TO CLG" in (t.description_raw or "").upper() and t.debit_paise > 0]
    assert len(chq_in_ret) == 4
    assert sum(t.credit_paise for t in chq_in_ret) == 425_000_000
    assert len(chq_out) == 5
    assert sum(t.debit_paise for t in chq_out) == 550_000_000

    # GST, TDS, Customs
    gst = [t for t in txns if t.category == "Tax & Statutory" and "GSTNEW" in (t.description_raw or "").upper()]
    tds = [t for t in txns if t.category == "Tax & Statutory" and "TINNEW" in (t.description_raw or "").upper()]
    icegate = [t for t in txns if t.category == "Tax & Statutory" and "ICEGATE" in (t.description_raw or "").upper()]
    assert len(gst) == 9
    assert sum(t.debit_paise for t in gst) == 897_315_000
    assert len(tds) == 6
    assert sum(t.debit_paise for t in tds) == 14_799_200
    assert len(icegate) == 28
    assert sum(t.debit_paise for t in icegate) == 652_951_700

    pdf_bytes = generate_analysis_pdf("CHENNAI CRUMB INDUSTRIES", [KVB_PDF.name], res, txns, bank_metadata=ext.bank_metadata)
    assert pdf_bytes[:4] == b"%PDF"


@pytest.mark.skipif(not AXIS_PDF.exists(), reason="Axis sample PDF not present")
def test_axis_bank_statement_reconciles():
    ext = extract_statement(AXIS_PDF.read_bytes(), AXIS_PDF.name)
    assert ext.bank_profile_id == "AXIS_V1"
    assert ext.bank_metadata.account_number_raw == "918020085581355"
    assert len(ext.transactions) == 1968
    assert ext.needs_review_count == 0
    res = run_deterministic_analysis(ext.transactions, ext.bank_metadata.opening_balance_paise, ext.bank_metadata.closing_balance_paise)
    assert res.reconciled is True
    assert res.discrepancy_paise == 0


@pytest.mark.skipif(not CANARA_CORP_PDF.exists(), reason="Canara Corp sample PDF not present")
def test_canara_corporate_statement_reconciles():
    ext = extract_statement(CANARA_CORP_PDF.read_bytes(), CANARA_CORP_PDF.name)
    assert ext.bank_profile_id == "CANARA_V1"
    assert ext.bank_metadata.account_number_raw == "125008113490"
    assert ext.bank_metadata.account_type == "MSME-OD/OCC"
    assert len(ext.transactions) == 129
    assert ext.needs_review_count == 0
    res = run_deterministic_analysis(ext.transactions, ext.bank_metadata.opening_balance_paise, ext.bank_metadata.closing_balance_paise)
    assert res.reconciled is True
    assert res.discrepancy_paise == 0


VASCO_PDF = Path(__file__).resolve().parents[3] / "Statements" / "Vasco_big_bag_enterprises.pdf"


@pytest.mark.skipif(not VASCO_PDF.exists(), reason="Vasco sample PDF not present")
def test_vasco_v21_report_consistency():
    from app.engine.report_intelligence import classify_counterparty_type

    ext = extract_statement(VASCO_PDF.read_bytes(), VASCO_PDF.name)
    res = run_deterministic_analysis(ext.transactions, ext.bank_metadata.opening_balance_paise, ext.bank_metadata.closing_balance_paise)
    m = calculate_report_metrics(ext.transactions, res, ext.statement_period, ext.bank_metadata.account_type)

    assert len(m["strict_transactions"]) == 2965
    assert len(m["subsequent_transactions"]) == 2
    assert m["day_count"] == 365

    # 1. Dual score (with liquidity vs 5-part ex-liquidity)
    assert m["risk_score"] == 39
    assert m["risk_score_ex_liquidity"] == 23

    # 2. Fixed EMIs unified 50 = 28,87,291 across Sec 4 & Sec 5
    sec4_fixed = m["purpose_rows"]["Fixed Loan EMIs (NACH/TIIC)"]
    assert sec4_fixed[2] == 50
    assert sec4_fixed[0] == 288_729_100
    assert m["fixed_emi_paise"] == 288_729_100

    # 3. NBFC credits reconciled separately from Prompt 'Loan' + large credits counted-in tie-out
    nbfc = m["source_of_funds"]["NBFC / Lender Disbursements & Refunds"]
    assert nbfc == [5, 621_894_400]
    assert sum(e["txn"].credit_paise for e in m["large_unexplained_entries"]) == 641_500_000
    assert sum(v[1] for _, v in m["unattributed_debit_breakdown"]) == m["unattributed_debit_paise"]

    # 4. Compliance evidence held at 50 (0 direct challans)
    comp = next(d for d in m["risk_dimensions_detailed"] if d[0] == "Compliance evidence")
    assert comp[2] == 50
    assert len(m["direct_statutory_months"]) == 0

    # 6. Top 15 Trade counterparties contain Trade type only
    assert all(classify_counterparty_type(name) == "Trade" for name, _ in m["top_trade_credit_sources"][:15])
    assert all(classify_counterparty_type(name) == "Trade" for name, _ in m["top_trade_debit_payees"][:15])

    # 9. Itemized pattern counts
    assert len(m["large_credit_rows"]) + len(m["large_debit_rows"]) == 10
    assert len(m["same_day_two_way_pairs"]) == 3

    pdf_bytes = generate_analysis_pdf("VASCO BIO BAG ENTERPRISES", [VASCO_PDF.name], res, ext.transactions, bank_metadata=ext.bank_metadata)
    assert pdf_bytes[:4] == b"%PDF"

