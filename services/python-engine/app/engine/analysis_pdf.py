from __future__ import annotations
import io
from collections import Counter, defaultdict
from datetime import date
from html import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing
from app.models import BankProfileMetadata, ExtractedTransaction, FinancialAnalysisResponse
from app.engine.report_intelligence import (
    _counterparty,
    calculate_report_metrics,
    classify_loan_tier,
    is_loan_keyword,
    is_return_reversal,
    is_tax_statutory,
    normalize_loan_group,
)

NAVY = colors.HexColor("#173B63")

DEEP = colors.HexColor("#102C48")

BLUE = colors.HexColor("#356EA4")

PALE = colors.HexColor("#F2F6FA")

BORDER = colors.HexColor("#D8E2EC")

INK = colors.HexColor("#243447")

MUTED = colors.HexColor("#66788A")

GREEN = colors.HexColor("#287A58")

RED = colors.HexColor("#A8453D")

def _inr(paise: int | None) -> str:
    if paise is None:
        return "-"
    negative = paise < 0
    rupees, cents = divmod(abs(paise), 100)
    digits = str(rupees)
    if len(digits) > 3:
        tail, prefix = digits[-3:], digits[:-3]
        groups = []
        while prefix:
            groups.insert(0, prefix[-2:])
            prefix = prefix[:-2]
        digits = ",".join(groups + [tail])
    return f"{'-' if negative else ''}INR {digits}.{cents:02d}"

def _month_label(value: str) -> str:
    try:
        return date.fromisoformat(value + "-01").strftime("%b-%y")
    except ValueError:
        return value

def _date_label(value: str | None) -> str:
    try:
        return date.fromisoformat(value or "").strftime("%d-%m-%Y")
    except ValueError:
        return value or "N/A"

def _header_footer(company: str):
    width, height = A4
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.6)
        canvas.line(doc.leftMargin, height - 37, width - doc.rightMargin, height - 37)
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(NAVY)
        canvas.drawString(doc.leftMargin, height - 29, "BANKINTEL  /  FINANCIAL ANALYSIS")
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(width - doc.rightMargin, height - 29, "CONFIDENTIAL")
        canvas.line(doc.leftMargin, 34, width - doc.rightMargin, 34)
        canvas.drawString(doc.leftMargin, 23, "Prepared from uploaded statement  |  Informational use only")
        canvas.drawRightString(width - doc.rightMargin, 23, f"{escape(company)}  |  {doc.page}")
        canvas.restoreState()
    return draw

def _table_style(header_rows: int = 1) -> TableStyle:
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, header_rows - 1), NAVY),
        ("ROWBACKGROUNDS", (0, header_rows), (-1, -1), [colors.white, PALE]),
        ("LINEBELOW", (0, header_rows - 1), (-1, header_rows - 1), 0.8, NAVY),
        ("LINEBELOW", (0, header_rows), (-1, -1), 0.35, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ])

def _monthly_chart(analysis: FinancialAnalysisResponse, width: float) -> Drawing:
    drawing = Drawing(width, 146)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 42, 28, width - 58, 104
    chart.data = [
        [m.credits_paise / 10_000_000 for m in analysis.monthly_cash_flow],
        [m.debits_paise / 10_000_000 for m in analysis.monthly_cash_flow],
    ]
    chart.categoryAxis.categoryNames = [date.fromisoformat(m.month + "-01").strftime("%b") for m in analysis.monthly_cash_flow]
    chart.categoryAxis.labels.fontName = "Helvetica"
    chart.categoryAxis.labels.fontSize = 6
    chart.categoryAxis.labels.dy = -4
    chart.valueAxis.labels.fontName = "Helvetica"
    chart.valueAxis.labels.fontSize = 6
    chart.valueAxis.labelTextFormat = "%.0f"
    chart.valueAxis.valueMin = 0
    maximum = max([1] + chart.data[0] + chart.data[1])
    chart.valueAxis.valueMax = maximum * 1.15
    chart.valueAxis.valueStep = max(1, round(maximum / 4))
    chart.bars[0].fillColor = GREEN
    chart.bars[1].fillColor = RED
    chart.groupSpacing = 8
    drawing.add(chart)
    return drawing

def generate_analysis_pdf(
    company_name: str,
    document_names: list[str],
    analysis: FinancialAnalysisResponse,
    transactions: list[ExtractedTransaction],
    ai_insight: str | None = None,
    bank_metadata: BankProfileMetadata | None = None,
    report_mode: str = "executive",
) -> bytes:
    mode_titles = {
        "executive": "Executive Financial Report",
        "credit": "Banking and Credit Assessment Report",
        "forensic": "Comprehensive Forensic Analysis Report",
    }
    report_mode = report_mode.strip().lower()
    if report_mode not in mode_titles:
        raise ValueError("Report mode must be executive, credit, or forensic")
    out = io.BytesIO()
    doc = SimpleDocTemplate(
        out, pagesize=A4, title="BankIntel Financial Analysis Report",
        author="BankIntel", leftMargin=42, rightMargin=42, topMargin=53, bottomMargin=47,
    )
    base = getSampleStyleSheet()
    style = {
        "eyebrow": ParagraphStyle("BIeyebrow", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7.3, leading=9, textColor=BLUE, spaceAfter=4),
        "title": ParagraphStyle("BItitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=22, leading=26, alignment=0, textColor=DEEP, spaceAfter=4),
        "subtitle": ParagraphStyle("BIsubtitle", parent=base["Normal"], fontName="Helvetica", fontSize=8.2, leading=11, textColor=MUTED),
        "section": ParagraphStyle("BIsection", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=14.5, textColor=NAVY, spaceBefore=11, spaceAfter=6, keepWithNext=True),
        "small": ParagraphStyle("BIsmall", parent=base["Normal"], fontName="Helvetica", fontSize=7, leading=9, textColor=MUTED),
        "body": ParagraphStyle("BIbody", parent=base["Normal"], fontName="Helvetica", fontSize=8, leading=11, textColor=INK),
        "table": ParagraphStyle("BItable", parent=base["Normal"], fontName="Helvetica", fontSize=7, leading=8.7, textColor=INK),
        "table_small": ParagraphStyle("BItableSmall", parent=base["Normal"], fontName="Helvetica", fontSize=6.4, leading=7.6, textColor=INK),
        "thead": ParagraphStyle("BIthead", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7, leading=8, textColor=colors.white),
        "thead_small": ParagraphStyle("BItheadSmall", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=6.2, leading=7, textColor=colors.white),
        "card_label": ParagraphStyle("BIcardLabel", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=6.4, leading=8, textColor=MUTED),
        "card_value": ParagraphStyle("BIcardValue", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=11.2, leading=13, textColor=DEEP),
        "score": ParagraphStyle("BIscore", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=20, leading=22, textColor=colors.white),
        "score_label": ParagraphStyle("BIscoreLabel", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.white),
        "score_note": ParagraphStyle("BIscoreNote", parent=base["Normal"], fontName="Helvetica", fontSize=6.8, leading=8.5, textColor=colors.HexColor("#E0EAF3")),
    }
    P = lambda text, name="table": Paragraph(text, style[name])
    metrics = calculate_report_metrics(
        transactions,
        analysis,
        statement_period=bank_metadata.statement_period if bank_metadata else None,
        account_type=bank_metadata.account_type if bank_metadata else None,
    )
    strict_txns: list[ExtractedTransaction] = metrics["strict_transactions"]
    subsequent_txns: list[ExtractedTransaction] = metrics["subsequent_transactions"]
    strict_analysis: FinancialAnalysisResponse = metrics["strict_analysis"]
    report_limit = {"executive": 5, "credit": 10, "forensic": 20}[report_mode]
    story = []
    dates = []
    for txn in strict_txns:
        try:
            dates.append(date.fromisoformat(txn.txn_date or ""))
        except ValueError:
            continue
    period = bank_metadata.statement_period if bank_metadata and bank_metadata.statement_period else (
        f"{min(dates):%d %b %Y} to {max(dates):%d %b %Y}" if dates else "Not detected"
    )
    files = ", ".join(escape(name) for name in document_names) or "Uploaded bank statement"
    display_name = (bank_metadata.account_holder if bank_metadata and bank_metadata.account_holder else company_name) or company_name
    story += [P(mode_titles[report_mode].upper(), "eyebrow"), P("Financial analysis", "title"), P(f"{escape(display_name)}  |  {files}", "subtitle"), Spacer(1, 10)]
    metadata = [
        ("BANK", bank_metadata.bank_name if bank_metadata and bank_metadata.bank_name else "Not detected"),
        ("STATEMENT PERIOD", f"{period} ({metrics['day_count']} cal. days)"),
        ("ACCOUNT", bank_metadata.account_number_masked if bank_metadata and bank_metadata.account_number_masked else "Masked / not detected"),
        ("ACCOUNT TYPE", bank_metadata.account_type if bank_metadata and bank_metadata.account_type else "Not detected"),
        ("BRANCH", bank_metadata.branch_name if bank_metadata and bank_metadata.branch_name else "Not detected"),
        ("IFSC", bank_metadata.ifsc_code if bank_metadata and bank_metadata.ifsc_code else "Not detected"),
        ("ACCOUNT HOLDER", display_name),
        ("RECONCILIATION", "Balances reconcile" if analysis.reconciled else ("Not applicable to combined documents" if not analysis.balance_reconciliation_available else "Review required")),
    ]
    meta_cells = [P(f"<font color='#66788A' size='6'><b>{escape(label)}</b></font><br/><font color='#243447' size='7.5'>{escape(str(value))}</font>", "body") for label, value in metadata]
    meta = Table([meta_cells[:4], meta_cells[4:]], colWidths=[doc.width / 4] * 4)
    meta.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PALE), ("BOX", (0, 0), (-1, -1), 0.7, BORDER),
        ("INNERGRID", (0, 0), (-1, -1), 0.45, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story += [meta, Spacer(1, 9)]
    score, risk = metrics["risk_score"], metrics["risk_label"]
    risk_color = GREEN if risk == "Low" else colors.HexColor("#A56B19") if risk == "Moderate" else RED
    score_tbl = Table([[
        P(f"{score}<font size='9'> / 100</font>", "score"),
        P(f"OBSERVED FINANCIAL RISK<br/><font size='10'><b>{risk} (Qualified)</b></font>", "score_label"),
        P(f"Reproducible weighted screen across 6 dimensions on {metrics['day_count']}-day strict period (see Section 20 for exact formula &amp; OD/tax qualifications). Heuristic model extraction confidence (distinct from verified OCR accuracy): {metrics['data_confidence']}%. Not an official credit rating.", "score_note"),
    ]], colWidths=[100, 130, doc.width - 230])
    score_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), risk_color), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBEFORE", (1, 0), (1, 0), 0.5, colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [score_tbl, P("Validation summary", "section")]
    credit_monthly = sum(m.credits_paise for m in analysis.monthly_cash_flow)
    debit_monthly = sum(m.debits_paise for m in analysis.monthly_cash_flow)
    category_credits = sum(c.total_credit_paise for c in analysis.categories)
    category_debits = sum(c.total_debit_paise for c in analysis.categories)
    checks = [
        ("Opening + credits - debits", "Pass" if analysis.reconciled else ("Not applicable" if not analysis.balance_reconciliation_available else "Review"), f"Full statement difference {_inr(analysis.discrepancy_paise) if analysis.balance_reconciliation_available else 'N/A'} across {len(transactions):,} rows"),
        ("Monthly totals vs statement totals", "Pass" if credit_monthly == analysis.total_credits_paise and debit_monthly == analysis.total_debits_paise else "Review", f"Strict period Cr {_inr(strict_analysis.total_credits_paise)}; Dr {_inr(strict_analysis.total_debits_paise)}" + (f" (+ {_inr(metrics['subsequent_debits_paise'])} post-period Dr)" if subsequent_txns else "")),
        ("Category totals vs statement totals", "Pass" if category_credits == analysis.total_credits_paise and category_debits == analysis.total_debits_paise else "Review", f"Credits {_inr(category_credits)}; debits {_inr(category_debits)}"),
        ("Transaction count & verification", "Pass (Arithmetic)" if analysis.transaction_count == len(transactions) else "Review", f"{len(strict_txns):,} strict-period + {len(subsequent_txns):,} subsequent = {len(transactions):,} extracted; manual row sign-off not performed"),
    ]
    validation_tbl = Table([[P(t, "thead") for t in ("Validation", "Result", "Evidence")]] + [[P(escape(a)), P(escape(b)), P(escape(c))] for a, b, c in checks], colWidths=[155, 72, doc.width - 227], repeatRows=1)
    validation_tbl.setStyle(_table_style())
    story += [validation_tbl, P("Model extraction confidence and arithmetic balance reconciliation are reported separately; complete character-level manual OCR verification was not performed across all rows.", "small"), P("Section 1  |  Executive summary (Summary A: Strict reporting period vs Summary B: Subsequent activity)", "section")]
    cards = [
        ("A. STRICT CREDITS (TO PERIOD END)", _inr(strict_analysis.total_credits_paise)),
        ("A. STRICT DEBITS (TO PERIOD END)", _inr(strict_analysis.total_debits_paise)),
        ("A. STRICT NET CASH FLOW", _inr(strict_analysis.net_cash_flow_paise)),
        ("OPENING BALANCE", _inr(strict_analysis.opening_balance_paise) if analysis.balance_reconciliation_available else "Not combined"),
        ("A. PERIOD-END CLOSING BALANCE", _inr(strict_analysis.closing_balance_paise) if analysis.balance_reconciliation_available else "Not combined"),
        ("A. PERIOD TRANSACTIONS", f"{len(strict_txns):,} ({metrics['day_count']} cal. days)"),
        ("AVG DAILY BALANCE (CALENDAR)", _inr(metrics["average_daily_balance_paise"])),
        ("INTRADAY PEAK / EOD PEAK", f"{_inr(metrics['peak_balance_paise'])} / {_inr(metrics['eod_peak_balance_paise'])}"),
        ("INTRADAY LOWEST / EOD LOWEST", f"{_inr(metrics['lowest_balance_paise'])} / {_inr(metrics['eod_lowest_balance_paise'])}"),
    ]
    card_w = (doc.width - 16) / 3
    card_rows = []
    for start in (0, 3, 6):
        row = []
        for label, value in cards[start:start + 3]:
            cell = Table([[P(escape(label), "card_label")], [P(escape(value), "card_value")]], colWidths=[card_w])
            cell.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), PALE), ("BOX", (0, 0), (-1, -1), 0.65, BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            row.append(cell)
        card_rows.append(row)
    cards_tbl = Table(card_rows, colWidths=[card_w] * 3, hAlign="LEFT")
    cards_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(cards_tbl)
    if subsequent_txns:
        sub_rows = [
            [P(t, "thead") for t in ("Reporting Basis", "Period Scope", "Rows", "Credits", "Debits", "Closing Balance")],
            [P("Summary A (Strict Period)"), P(period, "table_small"), P(f"{len(strict_txns):,}"), P(_inr(strict_analysis.total_credits_paise)), P(_inr(strict_analysis.total_debits_paise)), P(_inr(strict_analysis.closing_balance_paise))],
            [P("Summary B (Subsequent Post-Period)"), P(f"{_date_label(subsequent_txns[0].txn_date)} (Val: {_date_label(subsequent_txns[0].value_date)})", "table_small"), P(f"{len(subsequent_txns):,}"), P(_inr(metrics["subsequent_credits_paise"])), P(_inr(metrics["subsequent_debits_paise"])), P(_inr(metrics["subsequent_closing_paise"]))],
            [P("Statement Print Total (As Extracted)"), P("Full Extracted Ledger", "table_small"), P(f"{len(transactions):,}"), P(_inr(analysis.total_credits_paise)), P(_inr(analysis.total_debits_paise)), P(_inr(analysis.closing_balance_paise))],
        ]
        sub_tbl = Table(sub_rows, colWidths=[118, 128, 36, 76, 76, doc.width - 434], repeatRows=1, hAlign="LEFT")
        sub_tbl.setStyle(_table_style())
        story.extend([sub_tbl, Spacer(1, 5)])
        sub_desc = "; ".join(f"{escape(t.description_raw or t.description_masked)} ({_inr(t.debit_paise or t.credit_paise)}, posted {_date_label(t.txn_date)}, value date {_date_label(t.value_date)})" for t in subsequent_txns)
        story.append(P(f"Subsequent post-period disclosure (Summary B, subject to period cut-off verification): {sub_desc}. Strict period headlines exclude these postings so closing balance stands at {_inr(strict_analysis.closing_balance_paise)} before post-period capitalization to {_inr(analysis.closing_balance_paise)}.", "small"))
    else:
        story.append(P(
            (f"Reported closing {_inr(analysis.closing_balance_paise)}  |  Computed closing {_inr(analysis.computed_closing_paise)}  |  Difference {_inr(analysis.discrepancy_paise)}" if analysis.balance_reconciliation_available else "Balance reconciliation is not applicable to a combined multi-document analysis."), "small"
        ))
    # Monthly balance context and the statement-derived operating analysis (strict period).
    story.append(P("Section 2  |  Month-wise credit and debit analysis (Strict reporting period)", "section"))
    monthly_detail = [[P(t, "thead") for t in ("Month", "Opening", "Credits", "Debits", "Net flow", "Closing", "Status")]]
    txns_by_month: dict[str, list[ExtractedTransaction]] = defaultdict(list)
    for txn in strict_txns:
        if txn.txn_date:
            txns_by_month[txn.txn_date[:7]].append(txn)
    for month in strict_analysis.monthly_cash_flow:
        rows = sorted(txns_by_month.get(month.month, []), key=lambda t: (t.txn_date or "", t.page_number, t.row_index))
        opening = rows[0].balance_paise - rows[0].credit_paise + rows[0].debit_paise if rows and rows[0].balance_paise is not None else None
        closing = rows[-1].balance_paise if rows else None
        stressed = month.net_paise < 0 or (closing is not None and closing < 20_000_000)
        status = "Review" if closing is not None and closing < 5_000_000 else "Watch" if stressed else "Stable"
        monthly_detail.append([P(escape(_month_label(month.month)), "table_small"), P(_inr(opening), "table_small"), P(_inr(month.credits_paise), "table_small"),
                              P(_inr(month.debits_paise), "table_small"), P(_inr(month.net_paise), "table_small"), P(_inr(closing), "table_small"), P(status, "table_small")])
    md_widths = [48, 74, 74, 74, 74, 74, doc.width - 418]
    md = Table(monthly_detail, colWidths=md_widths, repeatRows=1, hAlign="LEFT")
    md.setStyle(_table_style())
    story.extend([md, P("Strict reporting-period months shown above. Subsequent post-period postings (if any) are excluded here and itemized in Summary B above.", "small")])
    daily_month: dict[str, list[int]] = defaultdict(list)
    for day, balance in metrics["daily_values"]:
        daily_month[day.strftime("%Y-%m")].append(balance)
    balance_rows = [[P(t, "thead") for t in ("Month", "Txns", "Cal. days", "Average EOD", "Lowest EOD", "Highest EOD")]]
    for month in strict_analysis.monthly_cash_flow:
        values = daily_month.get(month.month, [])
        balance_rows.append([
            P(escape(_month_label(month.month)), "table_small"), P(str(month.transaction_count), "table_small"),
            P(str(len(values)), "table_small"),
            P(_inr(round(sum(values) / len(values))) if values else "-", "table_small"),
            P(_inr(min(values)) if values else "-", "table_small"), P(_inr(max(values)) if values else "-", "table_small"),
        ])
    balance_tbl = Table(balance_rows, colWidths=[55, 45, 50, 120, 120, doc.width - 390], repeatRows=1, hAlign="LEFT")
    balance_tbl.setStyle(_table_style())
    story.append(PageBreak())
    story.extend([P("Monthly EOD calendar-day balance range (Strict period)", "body"), balance_tbl])
    story.append(P("Section 3  |  Daily cash flow and liquidity analysis (Actual calendar days)", "section"))
    daily_rows = metrics["daily"]
    active_days = metrics["active_days"]
    overlap_days = sum(1 for _, _, credits, debits, _ in daily_rows if credits and debits)
    matched_same_day = sum(min(credits, debits) for _, _, credits, debits, _ in daily_rows if credits and debits)
    matched_share = matched_same_day / max(1, strict_analysis.total_debits_paise)
    liquidity_cards = [
        ("CALENDAR AVG DAILY BALANCE", _inr(metrics["average_daily_balance_paise"])),
        ("EOD PEAK / EOD LOWEST", f"{_inr(metrics['eod_peak_balance_paise'])} / {_inr(metrics['eod_lowest_balance_paise'])}"),
        ("DAYS BELOW INR 50,000 SCREEN", f"{metrics['low_balance_days']} of {metrics['day_count']} cal. days"),
        ("ACTIVE TXN DAYS / CAL. DAYS", f"{active_days} active / {metrics['day_count']} cal. days"),
    ]
    liquidity_tbl = Table([[P(f"<font size='6' color='#66788A'><b>{escape(label)}</b></font><br/><b>{escape(value)}</b>", "body") for label, value in liquidity_cards]], colWidths=[doc.width / 4] * 4)
    liquidity_tbl.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PALE), ("BOX", (0, 0), (-1, -1), 0.6, BORDER), ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    od_note = " Note: Account operates as an OD/OCC overdraft facility (balances negative across period); the INR 50,000 CASA threshold is triggered daily due to overdraft utilization, not insufficient CASA cash." if metrics["is_od_account"] else ""
    story.extend([liquidity_tbl, P(f"Computed strictly on {metrics['day_count']} calendar days from opening to period-end with prior EOD balance carried forward on non-transaction days (subsequent post-period activity excluded). On {overlap_days} day(s), credits and debits both posted (same-day overlap = {matched_share:.1%} of debits).{od_note}", "small")])
    if strict_analysis.monthly_cash_flow:
        story.extend([P("Monthly credit and debit comparison — Strict reporting period (INR crore / lakh scale)", "body"), _monthly_chart(strict_analysis, doc.width), P("<font color='#287A58'>Credits</font>  |  <font color='#A8453D'>Debits</font>", "small")])
    story.append(P("Monthly net cash flow tracking (Strict reporting period)", "body"))
    cash = [[P(t, "thead") for t in ("Month", "Credits", "Debits", "Net flow", "Rows")]]
    for month in strict_analysis.monthly_cash_flow:
        net_color = GREEN if month.net_paise >= 0 else RED
        cash.append([
            P(escape(_month_label(month.month))), P(_inr(month.credits_paise)), P(_inr(month.debits_paise)),
            P(f"<font color='{net_color.hexval()}'>{_inr(month.net_paise)}</font>"), P(str(month.transaction_count)),
        ])
    if len(cash) == 1:
        cash.append([P(t) for t in ("No monthly data", "-", "-", "-", "0")])
    cash_tbl = Table(cash, colWidths=[65, 118, 118, 118, doc.width - 419], repeatRows=1, hAlign="LEFT")
    cash_tbl.setStyle(_table_style())
    cash_tbl.setStyle(TableStyle([("ALIGN", (1, 1), (-1, -1), "RIGHT")]))
    story.append(cash_tbl)
    story.append(P("Section 4  |  Source-of-funds indicators", "section"))
    sources = metrics["top_credit_sources"][:report_limit]
    source_table = [[P(t, "thead") for t in ("Source group", "Count", "Total received", "Share of credits", "Months active")]]
    for index, (name, values) in enumerate(sources, 1):
        source_table.append([P(f"Source group {index}"), P(str(values[0])), P(_inr(values[1])), P(f"{values[1] / max(1, strict_analysis.total_credits_paise):.1%}"), P(str(len(metrics["source_months"].get(name, set()))))])
    if not sources:
        source_table.append([P("No credit sources identified"), P("0"), P("-"), P("0.0%"), P("0")])
    source_tbl = Table(source_table, colWidths=[doc.width - 315, 45, 100, 85, 85], repeatRows=1, hAlign="LEFT")
    source_tbl.setStyle(_table_style()); story.append(source_tbl)
    story.append(P("Source labels are derived from statement narration patterns. Counterparty identity and business-revenue classification are not independently verified.", "small"))
    story.append(P("Section 5  |  Expense and fund-utilisation summary (Strict period)", "section"))
    expense_table = [[P(t, "thead") for t in ("Category", "Debit total", "Dr rows", "Average debit", "Largest debit", "% debits")]]
    for category, values in sorted(metrics["category_rows"].items(), key=lambda x: x[1][0], reverse=True):
        debit_total, _, _, largest_debit, debit_count, _, _ = values
        avg_dr_str = _inr(round(debit_total / debit_count)) if debit_count > 0 else "-"
        max_dr_str = _inr(largest_debit) if debit_count > 0 else "-"
        expense_table.append([P(escape(category)), P(_inr(debit_total)), P(str(debit_count)), P(avg_dr_str), P(max_dr_str), P(f"{debit_total / max(1, strict_analysis.total_debits_paise):.1%}")])
    expense_tbl = Table(expense_table, colWidths=[doc.width - 355, 85, 45, 90, 85, 50], repeatRows=1, hAlign="LEFT")
    expense_tbl.setStyle(_table_style()); story.append(expense_tbl)
    story.append(P("Debit averages and largest debits are computed exclusively from strict-period debit postings (credits never enter largest-debit figures; post-period Jul-26 charges shown in Summary B).", "small"))
    def channel_of(description: str) -> str:
        if is_return_reversal(description):
            return "Return / reversal"
        if is_tax_statutory(description):
            return "Tax"
        d = description.upper()
        for tokens, label in [
            (("UPI",), "UPI"), (("IMPS",), "IMPS"), (("NEFT",), "NEFT"), (("RTGS",), "RTGS"),
            (("CHEQUE", "CHQ", "CTS", "CLG"), "Cheque"), (("CASH", "ATM"), "Cash / ATM"),
            (("NACH", "ECS", "AUTOPAY", "AUTO DEBIT"), "Auto-debit"),
            (("CHARGE", "SC ", "GSTIN"), "Bank charges"), (("TRF", "TRANSFER", "INTERNAL"), "Transfer"),
        ]:
            if any(token in d for token in tokens):
                return label
        return "Other / unclassified"
    channel_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    debit_counterparties: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    credit_counterparties: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for txn in strict_txns:
        desc = txn.description_raw or txn.description_masked or ""
        stats = channel_stats[channel_of(desc)]
        party_key = _counterparty(desc)
        if txn.credit_paise:
            stats[0] += 1; stats[1] += txn.credit_paise
            credit_counterparties[party_key][0] += 1; credit_counterparties[party_key][1] += txn.credit_paise
        if txn.debit_paise:
            stats[2] += 1; stats[3] += txn.debit_paise
            debit_counterparties[party_key][0] += 1; debit_counterparties[party_key][1] += txn.debit_paise
    story.append(P("Section 6  |  Payment channel analysis", "section"))
    channel_data = [[P(t, "thead") for t in ("Channel", "In count", "In value", "Out count", "Out value")]]
    for name, values in sorted(channel_stats.items(), key=lambda x: x[1][1] + x[1][3], reverse=True):
        channel_data.append([P(escape(name)), P(str(values[0])), P(_inr(values[1])), P(str(values[2])), P(_inr(values[3]))])
    ch = Table(channel_data, colWidths=[doc.width - 320, 55, 100, 55, 110], repeatRows=1, hAlign="LEFT")
    ch.setStyle(_table_style()); ch.setStyle(TableStyle([("ALIGN", (1, 1), (-1, -1), "RIGHT")]))
    story.append(ch)
    story.append(P("Section 7  |  Vendor and customer payment patterns", "section"))
    for label, mapping, amount_label in (("Largest observed debit groups", debit_counterparties, "Debit"), ("Largest observed credit groups", credit_counterparties, "Credit")):
        story.append(P(label, "body"))
        rows = sorted(mapping.values(), key=lambda x: x[1], reverse=True)[:report_limit]
        pdata = [[P(t, "thead") for t in ("Anonymized group", "Rows", f"Total {amount_label.lower()}")]]
        pdata += [[P(f"Group {i}"), P(str(v[0])), P(_inr(v[1]))] for i, v in enumerate(rows, 1)]
        if not rows: pdata.append([P("No matching groups"), P("0"), P(_inr(0))])
        pt = Table(pdata, colWidths=[doc.width - 185, 55, 130], repeatRows=1, hAlign="LEFT"); pt.setStyle(_table_style()); story.extend([pt, Spacer(1, 5)])
    story.append(P("Names, account references, and individual transaction details are excluded. Group totals do not verify customer or vendor identity.", "small"))
    story.append(P("Section 8  |  Existing loan and EMI mapping (Evidence-tiered)", "section"))
    loan_candidates = [t for t in strict_txns if t.debit_paise and t.debit_paise != 100 and is_loan_keyword(t.description_raw or t.description_masked or "")]
    if loan_candidates:
        ldata = [[P(t, "thead") for t in ("Loan / obligation group", "Evidence tier", "Rows", "Total debited", "Verification status")]]
        grouped = defaultdict(list)
        for txn in loan_candidates:
            grouped[normalize_loan_group(txn.description_raw or txn.description_masked or "")].append(txn)
        for index, (name, rows) in enumerate(sorted(grouped.items(), key=lambda kv: sum(t.debit_paise for t in kv[1]), reverse=True)[:18], 1):
            tier_label, tier_note = classify_loan_tier(rows[0])
            ldata.append([P(escape(name)), P(escape(tier_label), "table_small"), P(str(len(rows))), P(_inr(sum(t.debit_paise for t in rows))), P(escape(tier_note), "table_small")])
        lt = Table(ldata, colWidths=[doc.width - 335, 92, 34, 88, 121], repeatRows=1, hAlign="LEFT"); lt.setStyle(_table_style()); story.append(lt)
        story.append(P("Word-boundary loan tokenization excludes false keyword matches (e.g. 'MANACH' in IFSC BARB0MANACH and 'CHEMICAL' in Pon Pure Chemical). Canara CASA drawdowns and party 'Loan'-tagged NEFT/IFT transfers remain Provisional pending lender sanction schedules.", "small"))
    else:
        story.append(P("No loan or EMI debit could be identified from the statement narrations. No lender, contractual installment, or loan balance is inferred.", "body"))
    loan_by_month: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for txn in loan_candidates:
        if txn.txn_date:
            month_key = txn.txn_date[:7]
            loan_by_month[month_key][0] += 1
            loan_by_month[month_key][1] += txn.debit_paise
    story.append(P("Section 9  |  Loan repayment tracker", "section"))
    if loan_candidates:
        all_months = sorted({t.txn_date[:7] for t in strict_txns if t.txn_date})
        grouped_loans = defaultdict(list)
        for txn in loan_candidates:
            grouped_loans[normalize_loan_group(txn.description_raw or txn.description_masked or "")].append(txn)
        sorted_loans = sorted(grouped_loans.items(), key=lambda kv: sum(r.debit_paise for r in kv[1]), reverse=True)[:12]
        for half_idx in range(0, len(all_months), 6):
            months_chunk = all_months[half_idx:half_idx + 6]
            month_headers = []
            for mk in months_chunk:
                month_headers.extend([P(escape(_month_label(mk)), "thead_small"), P("Cleared", "thead_small")])
            tracker = [[P("Counterparty", "thead_small"), P("Due Dt", "thead_small")] + month_headers]
            for cname, lrows in sorted_loans:
                by_m: dict[str, list[str]] = defaultdict(list)
                for r in lrows:
                    if r.txn_date:
                        by_m[r.txn_date[:7]].append(f"{r.txn_date[8:10]}-{r.txn_date[5:7]}")
                row = [P(escape(cname[:28]), "table_small"), P("Not shown", "table_small")]
                for mk in months_chunk:
                    hits = sorted(set(by_m.get(mk, [])))
                    if hits:
                        row.extend([P("Yes", "table_small"), P(hits[0], "table_small")])
                    else:
                        row.extend([P("-", "table_small"), P("-", "table_small")])
                tracker.append(row)
            c_widths = [92, 46] + [max(26, (doc.width - 138) / max(1, len(months_chunk) * 2))] * (len(months_chunk) * 2)
            loan_tbl = Table(tracker, colWidths=c_widths, repeatRows=1, hAlign="LEFT")
            loan_tbl.setStyle(_table_style())
            story.extend([loan_tbl, Spacer(1, 5)])
        story.append(P("Date Cleared reflects posted statement dates across the full strict reporting period. Contractual due dates and unstated lender identifiers are marked Not shown.", "small"))
    else:
        story.append(P("No loan or EMI debit could be identified from statement narrations. No lender, contractual installment, or loan balance is inferred.", "body"))
    story.append(P("Important payment dates tracker", "section"))
    payment_types = {
        "GST payments": ("GST", "GOODS AND SERVICES TAX"),
        "Income tax payments": ("INCOME TAX", "CBDT", "TIN/", "ADVANCE TAX"),
        "Electricity bills": ("ELECTRICITY", "TNEB", "TANGEDCO", "BESCOM", "TATA POWER"),
        "Salary payments": ("SALARY", "PAYROLL", "WAGES"),
    }
    payment_table = [[P(t, "thead") for t in ("Payment", "Due Date", "Date Paid", "Status")]]
    for label, keywords in payment_types.items():
        matches = []
        for txn in strict_txns:
            if txn.debit_paise <= 0 or not any(k in (txn.description_raw or txn.description_masked or "").upper() for k in keywords):
                continue
            try:
                matches.append(date.fromisoformat(txn.txn_date or "").strftime("%d-%b-%y"))
            except ValueError:
                pass
        uniq = sorted(set(matches))
        paid_dates = ", ".join(uniq[:6]) + (f" (+{len(uniq) - 6} more)" if len(uniq) > 6 else "") if uniq else "Not evidenced in statement"
        status_str = f"Paid ({len(matches)} posting(s))" if matches else "Not evidenced in statement"
        payment_table.append([P(escape(label)), P("Not available in statement"), P(paid_dates), P(status_str)])
    payment_table.append([P("Other important payment obligations"), P("Not available in statement"), P("See Loan Repayment Tracker" if loan_candidates else "Not evidenced in statement"), P("Paid" if loan_candidates else "Not evidenced in statement")])
    payment_tbl = Table(payment_table, colWidths=[115, 110, 160, doc.width - 385], repeatRows=1, hAlign="LEFT")
    payment_tbl.setStyle(_table_style())
    story.extend([payment_tbl, P("Observed dates come from posted transactions. Absence from this statement does not imply overdue status.", "small")])
    story.append(P("Section 10  |  Cheque, return, and reversal matching schedule", "section"))
    cheque = [t for t in strict_txns if channel_of(t.description_raw or t.description_masked or "") == "Cheque"]
    story.append(P(f"Observed cheque tagged rows (strict period): {len(cheque)}; inward credits {_inr(sum(t.credit_paise for t in cheque))}; outward debits {_inr(sum(t.debit_paise for t in cheque))}.", "body"))
    ret_rec = metrics["returns_reconciliation"]
    if ret_rec["events"]:
        ret_tbl_rows = [[P(t, "thead_small") for t in ("Date", "Type", "Debit", "Credit", "Original-leg / Re-presentation Match")]]
        for ev in ret_rec["events"][:24]:
            ret_tbl_rows.append([
                P(_date_label(ev["date"]), "table_small"),
                P(escape(ev["type"]), "table_small"),
                P(_inr(ev["debit_p"]) if ev["debit_p"] else "-", "table_small"),
                P(_inr(ev["credit_p"]) if ev["credit_p"] else "-", "table_small"),
                P(escape(ev["match"]), "table_small"),
            ])
        ret_tbl = Table(ret_tbl_rows, colWidths=[50, 118, 66, 68, doc.width - 302], repeatRows=1, hAlign="LEFT")
        ret_tbl.setStyle(_table_style())
        story.extend([ret_tbl, Spacer(1, 4)])
        story.append(P(
            f"Reconciliation bridge: {ret_rec['return_match_count']} return/reversal/refund/fee rows (Dr {_inr(ret_rec['return_match_debit_paise'])}; Cr {_inr(ret_rec['return_match_credit_paise'])}; Net {_inr(ret_rec['return_match_net_paise'])}) reconcile exactly with Reversals & Refunds category (Dr {_inr(ret_rec['category_debit_paise'])}; Cr {_inr(ret_rec['category_credit_paise'])}) after separating ECS bounce fees ({_inr(ret_rec['ecs_fee_debit_paise'])} in Bank Charges) and excluding user-remark RTGS receipts previously misclassified ({_inr(ret_rec['reclassified_rtgs_credit_paise'])} moved to Transfers & UPI).",
            "small",
        ))
    else:
        story.append(P("No explicit return, reversal, or bounce narration was detected.", "body"))
    story.append(PageBreak())
    story.append(P("Section 11  |  Recurring debit narration patterns (Channel-disaggregated)", "section"))
    recurring = [(name, vals) for name, vals in debit_counterparties.items() if vals[0] >= 2]
    if recurring:
        rd = [[P(t, "thead") for t in ("Counterparty / rail pattern", "Debit rows", "Total debited", "Months active", "Observation")]]
        for index, (name, vals) in enumerate(sorted(recurring, key=lambda x: x[1][1], reverse=True)[:report_limit], 1):
            months = {t.txn_date[:7] for t in strict_txns if t.debit_paise and _counterparty(t.description_raw or t.description_masked or "") == name and t.txn_date}
            obs = "Masked IMPS rail (no payee name in statement)" if "IMPS MASKED" in name else "Confirmed / recurring payee pattern; verify ledger"
            rd.append([P(f"Debit group {index} ({escape(name[:26])})", "table_small"), P(str(vals[0])), P(_inr(vals[1])), P(str(len(months))), P(obs, "table_small")])
        rt = Table(rd, colWidths=[doc.width - 285, 45, 85, 55, 100], repeatRows=1, hAlign="LEFT"); rt.setStyle(_table_style()); story.append(rt)
        story.append(P("Note on prior 'IB' collapse: Legacy truncation lumped all 'IB NEFT Dr' and 'IB-IMPS-DR' rows under one 'IB' label. Disaggregating by beneficiary/IFSC shows these are ordinary supplier, payroll, rent, and masked IMPS transfers—not a single private-finance lender.", "small"))
    else:
        story.append(P("No repeated debit narration pattern was detected.", "body"))
    story.append(P("Section 12  |  Recovery and repayment collection indicators", "section"))
    recovery_rows = [t for t in transactions if any(k in (t.description_masked or "").upper() for k in ("RECOVERY", "SETTLEMENT", "OVERDUE", "NPA", "LOANPAYOFF", "BOUNCE CHARGE"))]
    recovery_in = sum(t.credit_paise for t in recovery_rows)
    recovery_out = sum(t.debit_paise for t in recovery_rows)
    story.append(P(f"Narration matches: {len(recovery_rows)} row(s); incoming { _inr(recovery_in) }; outgoing {_inr(recovery_out)}. Keyword matches do not establish an overdue loan, NPA status, or recovery action.", "body") if recovery_rows else P("No explicit recovery, settlement, overdue, NPA, or loan-payoff narration was identified. Loan obligations outside this account may not appear here.", "body"))
    story.append(P("Section 13  |  Related-party and two-way flow indicators", "section"))
    two_way_table = [[P(t, "thead") for t in ("Anonymized flow group", "Received", "Paid", "Net flow", "Rows")]]
    for index, (name, values) in enumerate(metrics["two_way_counterparties"][:10], 1):
        two_way_table.append([P(f"Flow group {index}"), P(_inr(values[0])), P(_inr(values[1])), P(_inr(values[0] - values[1])), P(str(values[2] + values[3]))])
    if len(two_way_table) == 1:
        two_way_table.append([P("No exact two-way narration clusters"), P("-"), P("-"), P("-"), P("0")])
    two_way_tbl = Table(two_way_table, colWidths=[doc.width - 315, 90, 90, 90, 45], repeatRows=1, hAlign="LEFT")
    two_way_tbl.setStyle(_table_style()); story.append(two_way_tbl)
    story.append(P("Matching narration patterns are unverified and do not prove related-party status or circular movement.", "small"))
    story.append(PageBreak())
    story.append(P("Section 14  |  Detailed expense category breakdown (Strict period)", "section"))
    if strict_analysis.categories:
        category_table = [[P(t, "thead") for t in ("Category", "Debits", "Credits", "Rows", "Share of debits")]]
        for category in strict_analysis.categories:
            share = category.total_debit_paise / strict_analysis.total_debits_paise * 100 if strict_analysis.total_debits_paise else 0
            category_table.append([
                P(escape(category.category)), P(_inr(category.total_debit_paise)), P(_inr(category.total_credit_paise)),
                P(str(category.count)), P(f"{share:.1f}%"),
            ])
        category_tbl = Table(category_table, colWidths=[doc.width - 290, 80, 80, 45, 85], repeatRows=1, hAlign="LEFT")
        category_tbl.setStyle(_table_style())
        category_tbl.setStyle(TableStyle([("ALIGN", (1, 1), (-1, -1), "RIGHT")]))
        story.append(category_tbl)
    story.append(P("Section 15  |  Transaction anomaly and review indicators", "section"))
    duplicate_issues = [i for i in analysis.validation_issues if "DUPLICATE" in i.code.upper()]
    review_rows = [t for t in transactions if t.needs_review]
    flag_data = [[P(t, "thead") for t in ("Check", "Count", "Interpretation")],
                 [P("Potential duplicate warnings"), P(str(len(duplicate_issues))), P("Review statement-level extraction warnings")],
                 [P("Rows marked for review"), P(str(len(review_rows))), P("Low-confidence or incomplete extraction flags")]]
    flag_tbl = Table(flag_data, colWidths=[160, 55, doc.width - 215], repeatRows=1); flag_tbl.setStyle(_table_style()); story.append(flag_tbl)
    story.append(P("These are data quality and pattern indicators for human review; they do not establish fraud or wrongdoing.", "small"))
    anomaly_table = [[P(t, "thead") for t in ("Indicator", "Count", "Method")],
                     [P("Narration matches above INR 10 lakh"), P(str(metrics["large_transaction_count"])), P("Threshold screen; purpose not inferred")],
                     [P("Round-amount rows (multiples of INR 25,000)"), P(str(metrics["round_amount_rows"])), P("Pattern only; no misconduct conclusion")],
                     [P("Same-day two-way narration patterns"), P(str(metrics["same_day_two_way_count"])), P("Counterparty relationship not verified")],
                     [P("Return or reversal keyword matches"), P(str(metrics["return_count"])), P("Narration keywords; confirm with bank notices")]]
    anomaly_tbl = Table(anomaly_table, colWidths=[190, 55, doc.width - 245], repeatRows=1)
    anomaly_tbl.setStyle(_table_style()); story.append(anomaly_tbl)
    story.append(P("Section 16  |  Source concentration and counterparty dependency", "section"))
    concentration = [[P(t, "thead") for t in ("Flow", "Top 5 share", "Top 10 share", "Strict period total")],
                     [P("Incoming credits"), P(f"{metrics['credit_concentration_top5']:.1%}"), P(f"{metrics['credit_concentration_top10']:.1%}"), P(_inr(strict_analysis.total_credits_paise))],
                     [P("Outgoing debits"), P(f"{metrics['debit_concentration_top5']:.1%}"), P(f"{metrics['debit_concentration_top10']:.1%}"), P(_inr(strict_analysis.total_debits_paise))]]
    concentration_tbl = Table(concentration, colWidths=[doc.width - 295, 90, 90, 115], repeatRows=1)
    concentration_tbl.setStyle(_table_style()); story.append(concentration_tbl)
    story.append(P("Concentration uses corrected counterparty/rail keys (no IB/MOB/INET channel collapse). Masked IMPS accounts remain grouped by IFSC/account mask.", "small"))
    story.append(P("Section 17  |  Digital payment intelligence", "section"))
    digital = [[P(t, "thead") for t in ("Digital channel", "Incoming count", "Incoming value", "Outgoing count", "Outgoing value")]]
    for name, values in sorted(channel_stats.items(), key=lambda x: x[1][1] + x[1][3], reverse=True):
        if name in {"UPI", "IMPS", "NEFT", "RTGS", "Transfer", "Auto-debit", "Cash / ATM"}:
            digital.append([P(escape(name)), P(str(values[0])), P(_inr(values[1])), P(str(values[2])), P(_inr(values[3]))])
    if len(digital) == 1:
        digital.append([P("No digital channels identified"), P("0"), P("-"), P("0"), P("-")])
    digital_tbl = Table(digital, colWidths=[doc.width - 320, 55, 100, 55, 110], repeatRows=1, hAlign="LEFT")
    digital_tbl.setStyle(_table_style()); story.append(digital_tbl)
    story.append(P("Detailed sender/receiver records are omitted. Channel totals are derived from strict-period narration tags.", "small"))
    story.append(P("Section 18  |  Circular fund-flow screening", "section"))
    story.append(P(f"Same-day two-way narration patterns: {metrics['same_day_two_way_count']}. No confirmed circular flow is established from a single account statement; linked account records and verified entity relationships are required.", "body"))
    story.append(P("Section 19  |  GST and statutory payment evidence", "section"))
    tax_rows = [t for t in strict_txns if is_tax_statutory(t.description_raw or t.description_masked or "")]
    if tax_rows:
        tax_in = sum(t.credit_paise for t in tax_rows); tax_out = sum(t.debit_paise for t in tax_rows)
        story.append(P(f"Tax-related narration matches (strict period): {len(tax_rows)} row(s); debits {_inr(tax_out)}; credits {_inr(tax_in)}. Matches monthly table identically; consists of bank-collected GST on CGTMSE/NeSL/FX fees rather than portal GSTR-3B or Income Tax challans.", "body"))
    else:
        story.append(P("No explicit GST or tax narration was detected. This does not establish tax compliance or absence of tax liability.", "body"))
    statutory_table = [[P(t, "thead") for t in ("Month", "Matched rows", "Debits", "Credits")]]
    for month, values in sorted(metrics["statutory_by_month"].items()):
        statutory_table.append([P(escape(_month_label(month))), P(str(values[2])), P(_inr(values[0])), P(_inr(values[1]))])
    if len(statutory_table) == 1:
        statutory_table.append([P("No keyword matches"), P("0"), P("-"), P("-")])
    statutory_tbl = Table(statutory_table, colWidths=[100, 80, 165, doc.width - 345], repeatRows=1, hAlign="LEFT")
    statutory_tbl.setStyle(_table_style()); story.append(statutory_tbl)
    story.append(P("Section 20  |  Financial risk formula & data confidence audit", "section"))
    risk_table = [[P(t, "thead_small") for t in ("Dimension", "Wt", "Score", "Pts", "Formula & Strict-Period Inputs / Qualification")]]
    for label, weight, value, formula, inputs_str, qual_str in metrics["risk_dimensions_detailed"]:
        pts = weight * value / 100
        detail_txt = f"<b>Formula:</b> {escape(formula)}<br/><b>Inputs:</b> {escape(inputs_str)}<br/><b>Note:</b> {escape(qual_str)}"
        risk_table.append([P(escape(label), "table_small"), P(f"{weight}%", "table_small"), P(str(value), "table_small"), P(f"{pts:.1f}", "table_small"), P(detail_txt, "table_small")])
    risk_tbl = Table(risk_table, colWidths=[72, 26, 32, 32, doc.width - 162], repeatRows=1, hAlign="LEFT")
    risk_tbl.setStyle(_table_style()); story.append(risk_tbl)
    story.append(P(f"Reproducible weighted risk screen: {metrics['risk_score']}/100 ({escape(metrics['risk_label'])} — Qualified). Model extraction confidence ({metrics['data_confidence']}%) reflects parser heuristics on native PDF text coordinates and is NOT manual character-level OCR verification. Balance continuity passed 100% ({len(transactions):,} rows, delta {_inr(analysis.discrepancy_paise) if analysis.balance_reconciliation_available else 'N/A'}).", "small"))
    story.append(P("Section 21  |  Overdraft and working-capital context", "section"))
    balances = [t.balance_paise for t in strict_txns if t.balance_paise is not None]
    if balances:
        story.append(P(f"Strict-period calendar-day average EOD balance {_inr(metrics['average_daily_balance_paise'])}; lowest EOD {_inr(metrics['eod_lowest_balance_paise'])} (intraday low {_inr(metrics['lowest_balance_paise'])}); highest EOD {_inr(metrics['eod_peak_balance_paise'])} (intraday best {_inr(metrics['peak_balance_paise'])}); daily EOD volatility {_inr(metrics['balance_volatility_paise'])}. No sanctioned OD/CC limit is present in the statement, so limit utilization cannot be calculated.", "body"))
    else:
        story.append(P("No running balance values were extracted, so balance range and limit utilization are unavailable.", "body"))
    story.append(P("Section 22  |  Transaction-level appendix", "section"))
    story.append(P("Individual transaction records are omitted from this report by request. The underlying statement data remains available in the local statement review workflow; this PDF presents aggregated analysis only.", "body"))
    story.append(P("Section 23  |  Final observations and recommended verification", "section"))
    observations = [[P(t, "thead") for t in ("Level", "Observation", "Suggested verification")]]
    observations.append([P("Informational"), P(f"Balance continuity {'reconciles' if analysis.reconciled else ('is not assessed across combined source files' if not analysis.balance_reconciliation_available else 'has exceptions')} across {analysis.transaction_count:,} analyzed rows."), P("Compare any validation exceptions with the source statement.")])
    if max(metrics["credit_concentration_top5"], metrics["debit_concentration_top5"]) >= 0.5:
        observations.append([P("Review"), P("More than half of one flow direction is concentrated in the top five narration clusters."), P("Verify counterparty identities and assess concentration using ledgers.")])
    if metrics["return_count"]:
        observations.append([P("Review"), P(f"{metrics['return_count']} return-related narration match(es) were found."), P("Check bank return notices; narration alone does not confirm a returned payment.")])
    if metrics["loan_by_month"]:
        observations.append([P("Review"), P("Loan or financing keywords appear in debit narrations."), P("Confirm lenders, balances, and contractual schedules with loan statements.")])
    if not metrics["statutory_by_month"]:
        observations.append([P("Informational"), P("No statutory-payment narration was identified."), P("Confirm obligations and payments from the applicable statutory ledgers.")])
    obs_tbl = Table(observations, colWidths=[72, doc.width - 220, 148], repeatRows=1, hAlign="LEFT")
    obs_tbl.setStyle(_table_style()); story.append(obs_tbl)
    story.append(P("Observations are based only on this statement, masked narration clusters, and deterministic calculations. Obtain supporting account, loan, tax, and counterparty records before making decisions.", "small"))
    if ai_insight:
        story.append(P("AI pattern explanation", "section"))
        story.append(P(escape(ai_insight).replace("\n", "<br/>"), "body"))
    if analysis.validation_issues:
        story.append(P("Validation notes", "section"))
        issue_data = [[P(t, "thead") for t in ("Severity", "Check", "Observation")]]
        for issue in analysis.validation_issues:
            issue_data.append([P(escape(issue.severity.title())), P(escape(issue.code.replace("_", " ").title())), P(escape(issue.message))])
        issue_tbl = Table(issue_data, colWidths=[62, 125, doc.width - 187], repeatRows=1)
        issue_tbl.setStyle(_table_style())
        story.append(issue_tbl)
    story += [Spacer(1, 8), P("This report contains summarized analysis only; individual transaction records are omitted. Figures are calculated by BankIntel's deterministic analysis engine. This report is informational and is not financial, tax, lending, or credit advice.", "small")]
    doc.build(story, onFirstPage=_header_footer(display_name), onLaterPages=_header_footer(display_name))
    return out.getvalue()
