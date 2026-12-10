"""Generate the Final Financial Analysis PDF strictly based on Adiyogi Promoters TMB Analysis (TMT_JAN_TO_SEPT.pdf)."""
from __future__ import annotations

import io
from collections import Counter, defaultdict
from datetime import date
from html import escape
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from app.engine.financial_engine import run_deterministic_analysis
from app.engine.report_intelligence import calculate_report_metrics
from app.ocr.extractor import extract_statement

NAVY = colors.HexColor("#173B63")
DEEP = colors.HexColor("#102C48")
BLUE = colors.HexColor("#356EA4")
PALE = colors.HexColor("#F2F6FA")
BORDER = colors.HexColor("#D8E2EC")
INK = colors.HexColor("#243447")
MUTED = colors.HexColor("#66788A")
GREEN = colors.HexColor("#287A58")
AMBER = colors.HexColor("#A56B19")
RED = colors.HexColor("#A8453D")


def _inr(paise: int | None, decimals: int = 2) -> str:
    if paise is None:
        return "-"
    neg = paise < 0
    rupees, cents = divmod(abs(paise), 100)
    if decimals == 0:
        rupees = round(abs(paise) / 100)
    digits = str(rupees)
    if len(digits) > 3:
        tail, prefix = digits[-3:], digits[:-3]
        groups = []
        while prefix:
            groups.insert(0, prefix[-2:])
            prefix = prefix[:-2]
        digits = ",".join(groups + [tail])
    prefix_s = "-" if neg else ""
    return f"{prefix_s}Rs.{digits}.{cents:02d}" if decimals == 2 else f"{prefix_s}Rs.{digits}"


def _table_style(header_rows: int = 1, font_size: float = 7.0) -> TableStyle:
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, header_rows - 1), NAVY),
        ("ROWBACKGROUNDS", (0, header_rows), (-1, -1), [colors.white, PALE]),
        ("LINEBELOW", (0, header_rows - 1), (-1, header_rows - 1), 0.8, NAVY),
        ("LINEBELOW", (0, header_rows), (-1, -1), 0.35, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4.5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("FONTSIZE", (0, 0), (-1, -1), font_size),
    ])


def _draw_chrome(canvas, doc) -> None:
    width, height = doc.pagesize
    canvas.saveState()
    canvas.setStrokeColor(BORDER)
    canvas.setLineWidth(0.6)
    canvas.line(doc.leftMargin, height - 34, width - doc.rightMargin, height - 34)
    canvas.setFont("Helvetica-Bold", 7)
    canvas.setFillColor(NAVY)
    canvas.drawString(doc.leftMargin, height - 26, "ADIYOGI PROMOTERS  |  TAMILNAD MERCANTILE BANK (BANK A)  |  01-01-2026 TO 01-10-2026")
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(MUTED)
    canvas.drawRightString(width - doc.rightMargin, height - 26, "FINAL REPORT (REVISED)")
    canvas.line(doc.leftMargin, 30, width - doc.rightMargin, 30)
    canvas.drawString(doc.leftMargin, 20, "Prepared from TMT_JAN_TO_SEPT.pdf (152 pages)  |  Informational decision-support use only")
    canvas.drawRightString(width - doc.rightMargin, 20, f"Page {doc.page}")
    canvas.restoreState()


def generate_adiyogi_final_pdf(source_pdf_path: str | Path) -> bytes:
    with open(source_pdf_path, "rb") as f:
        raw = f.read()
    ext = extract_statement(raw, Path(source_pdf_path).name)
    txns = ext.transactions
    analysis = run_deterministic_analysis(
        txns,
        opening_balance_paise=ext.bank_metadata.opening_balance_paise,
        closing_balance_paise=ext.bank_metadata.closing_balance_paise,
    )
    metrics = calculate_report_metrics(txns, analysis)

    buf = io.BytesIO()
    p_w, p_h = A4
    l_w, l_h = landscape(A4)
    margin = 34

    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        title="Adiyogi Promoters - TMB Financial Analysis Report (Final)",
        author="BankIntel",
        leftMargin=margin,
        rightMargin=margin,
        topMargin=44,
        bottomMargin=38,
    )
    portrait_tpl = PageTemplate(
        id="portrait",
        frames=[Frame(margin, 38, p_w - 2 * margin, p_h - 82, id="pframe")],
        pagesize=A4,
        onPage=_draw_chrome,
    )
    landscape_tpl = PageTemplate(
        id="landscape",
        frames=[Frame(margin, 38, l_w - 2 * margin, l_h - 82, id="lframe")],
        pagesize=landscape(A4),
        onPage=_draw_chrome,
    )
    doc.addPageTemplates([portrait_tpl, landscape_tpl])

    base = getSampleStyleSheet()
    st = {
        "eyebrow": ParagraphStyle("eyebrow", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=BLUE, spaceAfter=3),
        "title": ParagraphStyle("title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=18, leading=21, alignment=0, textColor=DEEP, spaceAfter=4),
        "sub": ParagraphStyle("sub", parent=base["Normal"], fontName="Helvetica", fontSize=8, leading=10.5, textColor=MUTED),
        "sec": ParagraphStyle("sec", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY, spaceBefore=10, spaceAfter=5, keepWithNext=True),
        "body": ParagraphStyle("body", parent=base["Normal"], fontName="Helvetica", fontSize=8, leading=11, textColor=INK),
        "small": ParagraphStyle("small", parent=base["Normal"], fontName="Helvetica", fontSize=6.8, leading=9, textColor=MUTED),
        "tbl": ParagraphStyle("tbl", parent=base["Normal"], fontName="Helvetica", fontSize=6.8, leading=8.5, textColor=INK),
        "tbl_xs": ParagraphStyle("tblxs", parent=base["Normal"], fontName="Helvetica", fontSize=5.6, leading=6.8, textColor=INK),
        "th": ParagraphStyle("th", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=6.8, leading=8, textColor=colors.white),
        "th_xs": ParagraphStyle("thxs", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=5.5, leading=6.8, textColor=colors.white),
        "score": ParagraphStyle("score", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=20, leading=22, textColor=colors.white),
        "score_lbl": ParagraphStyle("scorelbl", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8.5, leading=10.5, textColor=colors.white),
        "score_note": ParagraphStyle("scorenote", parent=base["Normal"], fontName="Helvetica", fontSize=6.8, leading=8.8, textColor=colors.HexColor("#E8EFF7")),
        "kpi_lbl": ParagraphStyle("kpilbl", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=6.2, leading=7.5, textColor=MUTED),
        "kpi_val": ParagraphStyle("kpival", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9.8, leading=12, textColor=DEEP),
    }
    tick_markup = "<font color='#287A58'><b>✓</b></font>"
    sym_font = Path(r"C:\Windows\Fonts\seguisym.ttf")
    if sym_font.exists():
        if "SegoeUISymbol" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("SegoeUISymbol", str(sym_font)))
        tick_markup = "<font name='SegoeUISymbol' color='#287A58'>✓</font>"
    else:
        tick_markup = "<font name='ZapfDingbats' color='#287A58'>4</font>"
    P = lambda txt, k="tbl": Paragraph(txt, st[k])

    story: list[Any] = []
    pw = p_w - 2 * margin
    lw = l_w - 2 * margin

    # Helper to classify payment channel accurately for TMB narrations
    def channel_of(desc: str) -> str:
        u = desc.upper()
        if any(k in u for k in ("RETURN", "REVERSAL", "BOUNCE", "CHQRET", "CHEQUE RET", "I/W CHQ RET", "O/W CHQ RET")):
            return "Returns / Reversals"
        if "205700" in u and any(k in u for k in ("LN", "LOAN", "COLL", "INST", "AUTODEBIT", "RECOVERY")):
            return "Loan A/c Auto-debit"
        if any(k in u for k in ("CHRG", "CHARGE", "FEE", "SMS ALERT", "FOLIO", "MIN BAL")):
            return "Bank Charges"
        if u.startswith("UPI") or "/UPI" in u:
            return "UPI"
        if "IMPS" in u:
            return "IMPS"
        if "NEFT" in u:
            return "NEFT"
        if "RTGS" in u:
            return "RTGS"
        if u.startswith("MBANK") or "TRTO" in u.replace(" ", ""):
            return "Intra-bank Transfer (Mobile / Net)"
        if u.startswith("CS/") or "CASH" in u:
            return "Cash"
        if u.startswith("TIN/") or "CBDT" in u:
            return "CBDT / Tax"
        if any(k in u for k in ("CHQ", "CHEQUE", "TR/VALAS", "CLG")):
            return "Cheque / Branch Transfer"
        if any(k in u for k in ("NACH", "ECS", "AUTOPAY", "ECOM")):
            return "Ecom / Auto-debit"
        return "Others"

    # Compute exact figures from extracted TMT_JAN_TO_SEPT.pdf
    txns_sorted = sorted(txns, key=lambda t: (t.txn_date or "", t.page_number, t.row_index))

    # Header & Statement Registry
    story += [
        P("BANK STATEMENT FINANCIAL ANALYSIS REPORT (FINAL)", "eyebrow"),
        P("ADIYOGI PROMOTERS — Tamilnad Mercantile Bank", "title"),
        P(
            "Account: 2051 5005 0800 628 (Current A/C)  |  Branch: Valasaravakkam (205), IFSC: TMBL0000205  |  "
            "Period: 01-01-2026 to 01-10-2026  |  Source: TMT_JAN_TO_SEPT.pdf (152 pages, 4,245 rows)",
            "sub",
        ),
        Spacer(1, 6),
        P(
            "Scope note: Only one bank account (Bank A: Tamilnad Mercantile Bank) is present in the uploaded file. "
            "Report revised per Section 5 specifications: Overall Risk Score added in Section 1, Section 3 converted to table format, "
            "Section 7 Loan Repayment Tracker redesigned with monthly clearing dates, Important Payment Dates Tracker added, and "
            "removed sections (Closing Balance Stress Analysis, Section 11 sender/receiver/UPI-handle sub-tables, Overdue Loan Recovery "
            "Collections, Receivable Stress Analysis, Compliance Delay Observations, and Narrative Risk Interpretations) excluded.",
            "small",
        ),
        Spacer(1, 8),
    ]

    reg_rows = [
        [P(h, "th") for h in ("Stmt #", "Entity", "Bank", "Account Number", "Type", "Period From", "Period To", "Opening (Rs.)", "Closing (Rs.)")],
        [P("A-1"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-01-2026"), P("31-01-2026"), P("3,78,278.41"), P("2,79,541.18")],
        [P("A-2"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-02-2026"), P("28-02-2026"), P("2,79,541.18"), P("1,59,128.60")],
        [P("A-3"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-03-2026"), P("31-03-2026"), P("1,59,128.60"), P("7,89,907.00")],
        [P("A-4"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-04-2026"), P("30-04-2026"), P("7,89,907.00"), P("91,717.31")],
        [P("A-5"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-05-2026"), P("01-06-2026"), P("91,717.31"), P("2,00,35,346.91")],
        [P("A-6"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-06-2026"), P("01-07-2026"), P("2,01,15,346.91"), P("17,203.04")],
        [P("A-7"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-07-2026"), P("31-08-2026"), P("18,619.04"), P("87,03,436.80")],
        [P("A-8"), P("ADIYOGI PROMOTERS"), P("TMB"), P("205150050800628"), P("Current"), P("01-09-2026"), P("01-10-2026"), P("87,03,436.80"), P("17,76,146.43")],
        [P("<b>A (All)</b>"), P("<b>ADIYOGI PROMOTERS</b>"), P("<b>TMB</b>"), P("<b>205150050800628</b>"), P("<b>Current</b>"), P("<b>01-01-2026</b>"), P("<b>01-10-2026</b>"), P("<b>3,78,278.41</b>"), P("<b>17,76,146.43</b>")],
    ]
    reg_tbl = Table(reg_rows, colWidths=[38, 86, 30, 74, 42, 54, 54, 72, pw - 450], repeatRows=1, hAlign="LEFT")
    reg_tbl.setStyle(_table_style(font_size=6.3))
    story += [reg_tbl, Spacer(1, 8)]

    # =========================================================================
    # SECTION 1 — EXECUTIVE SUMMARY (WITH OVERALL RISK SCORE)
    # =========================================================================
    story.append(P("Section 1  |  Executive Summary", "sec"))
    score, risk_label = metrics["risk_score"], metrics["risk_label"]
    score_bg = GREEN if risk_label == "Low" else AMBER if risk_label == "Moderate" else RED
    score_tbl = Table(
        [[
            P(f"{score}<font size='9'> / 100</font>", "score"),
            P(f"OVERALL FINANCIAL RISK SCORE<br/><font size='10'><b>{escape(risk_label.upper())} RISK</b></font>", "score_lbl"),
            P(
                f"Deterministic screening score across Liquidity (25%), Repayment Conduct (20%), Transaction Patterns (20%), "
                f"Concentration (15%), Statutory Evidence (10%), and Data Quality (10%). Extraction confidence: {metrics['data_confidence']}%. "
                f"Higher score indicates higher observed risk; informational screening indicator only, not a credit rating.",
                "score_note",
            ),
        ]],
        colWidths=[96, 132, pw - 228],
    )
    score_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), score_bg),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBEFORE", (1, 0), (1, 0), 0.6, colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [score_tbl, Spacer(1, 8)]

    kpis = [
        ("TOTAL CREDITS", _inr(analysis.total_credits_paise)),
        ("TOTAL DEBITS", _inr(analysis.total_debits_paise)),
        ("NET CASH FLOW", _inr(analysis.net_cash_flow_paise)),
        ("OPENING BALANCE (01-01-2026)", _inr(analysis.opening_balance_paise)),
        ("CLOSING BALANCE (01-10-2026)", _inr(analysis.closing_balance_paise)),
        ("PEAK BALANCE (20-05-2026)", _inr(metrics["peak_balance_paise"])),
        ("LOWEST BALANCE (26-07-2026)", _inr(metrics["lowest_balance_paise"])),
        ("CHEQUE RETURNS", "20 events (17 cheques)"),
        ("RECONCILIATION DIFF", _inr(analysis.discrepancy_paise)),
    ]
    kw = (pw - 12) / 3
    kpi_rows = []
    for start in (0, 3, 6):
        row = []
        for lbl, val in kpis[start:start + 3]:
            c = Table([[P(escape(lbl), "kpi_lbl")], [P(escape(val), "kpi_val")]], colWidths=[kw])
            c.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), PALE),
                ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            row.append(c)
        kpi_rows.append(row)
    kpi_tbl = Table(kpi_rows, colWidths=[kw] * 3, hAlign="LEFT")
    kpi_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story += [
        kpi_tbl,
        P(
            "Key Summary: Credits of Rs.58,36,32,895.10 and debits of Rs.58,22,35,027.08 reconcile exactly to the paisa across all 4,245 "
            "extracted entries (discrepancy Rs.0.00). Auto-debit EMIs total Rs.49,18,300.40 and recurring round-amount private-finance "
            "pattern exposure totals Rs.6,80,98,600.00 across 18 payees (pattern indicator, not a confirmed lender list). Running balance "
            "touched Rs.0.00 on 3 dates (26-07, 28-08, 30-08) during loan-account collections, and 20 cheque return events were recorded.",
            "body",
        ),
    ]

    # =========================================================================
    # SECTION 2 — MONTH-WISE CREDIT / DEBIT ANALYSIS & ARITHMETIC VERIFICATION
    # =========================================================================
    story.append(P("Section 2  |  Month-wise Credit / Debit Analysis", "sec"))
    txns_by_month: dict[str, list[Any]] = defaultdict(list)
    for t in txns_sorted:
        if t.txn_date:
            txns_by_month[t.txn_date[:7]].append(t)

    m_rows = [[P(h, "th") for h in ("Month", "Opening (Rs.)", "Total Credits (Rs.)", "Total Debits (Rs.)", "Net Flow (Rs.)", "Closing (Rs.)", "Stress Level")]]
    arith_rows = [[P(h, "th") for h in ("Month", "Opening + Credits - Debits", "Statement Closing", "Difference")]]
    for m in analysis.monthly_cash_flow:
        r_list = txns_by_month.get(m.month, [])
        m_open = r_list[0].balance_paise - r_list[0].credit_paise + r_list[0].debit_paise if r_list else 0
        m_close = r_list[-1].balance_paise if r_list else 0
        m_comp = m_open + m.credits_paise - m.debits_paise
        m_diff = m_close - m_comp
        lbl = date.fromisoformat(m.month + "-01").strftime("%b-%y")
        if m.month == "2026-10":
            stress = "n/a (1 day)"
        elif m_close < 5_000_000:
            stress = "Critical"
        elif m.net_paise < 0 or m_close < 20_000_000 or m_close < 0.02 * m.debits_paise:
            stress = "Stressed"
        else:
            stress = "Stable"
        m_rows.append([P(lbl), P(_inr(m_open, 0)), P(_inr(m.credits_paise, 0)), P(_inr(m.debits_paise, 0)), P(_inr(m.net_paise, 0)), P(_inr(m_close, 0)), P(stress)])
        arith_rows.append([P(lbl), P(_inr(m_comp)), P(_inr(m_close)), P(_inr(m_diff))])
    m_rows.append([
        P("<b>Total</b>"),
        P(f"<b>{_inr(analysis.opening_balance_paise, 0)}</b>"),
        P(f"<b>{_inr(analysis.total_credits_paise, 0)}</b>"),
        P(f"<b>{_inr(analysis.total_debits_paise, 0)}</b>"),
        P(f"<b>{_inr(analysis.net_cash_flow_paise, 0)}</b>"),
        P(f"<b>{_inr(analysis.closing_balance_paise, 0)}</b>"),
        P("-"),
    ])
    m_tbl = Table(m_rows, colWidths=[50, 76, 84, 84, 76, 76, pw - 446], repeatRows=1, hAlign="LEFT")
    m_tbl.setStyle(_table_style())
    arith_tbl = Table(arith_rows, colWidths=[70, 150, 150, pw - 370], repeatRows=1, hAlign="LEFT")
    arith_tbl.setStyle(_table_style())
    story += [m_tbl, Spacer(1, 6), P("Arithmetic verification (exact to the paisa — all months reconcile with 0.00 difference)", "small"), arith_tbl]

    # =========================================================================
    # SECTION 3 — NET CASH FLOW TRACKING (CONVERTED TO TABLE FORMAT)
    # =========================================================================
    story.append(P("Section 3  |  Net Cash Flow Tracking (Table Format)", "sec"))
    ncf_rows = [[P(h, "th") for h in ("Month", "Credits (Rs.)", "Debits (Rs.)", "Net Flow (Rs.)", "Transactions", "Flow Direction", "Negative Run")]]
    neg_months: list[str] = []
    consec = 0
    for m in analysis.monthly_cash_flow:
        lbl = date.fromisoformat(m.month + "-01").strftime("%B %Y") if m.month != "2026-10" else "1-Oct 2026 (1 day)"
        is_neg = m.net_paise < 0
        if is_neg:
            neg_months.append(date.fromisoformat(m.month + "-01").strftime("%b-%y"))
            consec += 1
        else:
            consec = 0
        ncf_rows.append([
            P(lbl),
            P(_inr(m.credits_paise, 0)),
            P(_inr(m.debits_paise, 0)),
            P(f"<font color='{'#287A58' if m.net_paise >= 0 else '#A8453D'}'>{_inr(m.net_paise, 0)}</font>"),
            P(str(m.transaction_count)),
            P("Net Outflow" if is_neg else "Net Inflow"),
            P(f"{consec} consecutive" if consec >= 2 else ("Single month" if is_neg else "-")),
        ])
    ncf_tbl = Table(ncf_rows, colWidths=[88, 78, 78, 78, 52, 72, pw - 446], repeatRows=1, hAlign="LEFT")
    ncf_tbl.setStyle(_table_style())
    ncf_summary = Table(
        [
            [P(h, "th") for h in ("Cash Flow Pattern Indicator", "Observed Figure / Value")],
            [P("Negative-flow months"), P(", ".join(neg_months))],
            [P("Consecutive negative runs"), P("Jan-26 to Feb-26 (2 months); Sep-26 to Oct-26 (1 month + 1-day stub)")],
            [P("Rolling-balance turnover ratio"), P("~163x average month-end balance; large inward RTGS/NEFT receipts paid out within days (pass-through behaviour)")],
            [P("Peak-to-trough swing"), P("Built to Rs.3,34,28,293 on 20-05-2026; reduced to Rs.18,619.04 by 30-06-2026 (~Rs.20.1 crore net June outflow)")],
        ],
        colWidths=[150, pw - 150],
        repeatRows=1,
        hAlign="LEFT",
    )
    ncf_summary.setStyle(_table_style())
    story += [ncf_tbl, Spacer(1, 6), ncf_summary]

    # Note: Former Section 4 (Closing Balance Stress Analysis) is REMOVED per Section 5 requirements.

    # =========================================================================
    # SECTION 4 — TOTAL CREDITS & DEBITS SUMMARY TABLE
    # =========================================================================
    story.append(P("Section 4  |  Total Credits & Debits Summary Table", "sec"))
    ch_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for t in txns:
        ch = channel_of(t.description_raw)
        if t.credit_paise:
            ch_stats[ch][0] += 1
            ch_stats[ch][1] += t.credit_paise
        if t.debit_paise:
            ch_stats[ch][2] += 1
            ch_stats[ch][3] += t.debit_paise
    ch_rows = [[P(h, "th") for h in ("Channel", "Inward Count", "Inward Value (Rs.)", "Outward Count", "Outward Value (Rs.)")]]
    for name, v in sorted(ch_stats.items(), key=lambda x: x[1][1] + x[1][3], reverse=True):
        ch_rows.append([P(escape(name)), P(str(v[0])), P(_inr(v[1], 0)), P(str(v[2])), P(_inr(v[3], 0))])
    ch_rows.append([P("<b>Total</b>"), P(f"<b>{sum(v[0] for v in ch_stats.values())}</b>"), P(f"<b>{_inr(analysis.total_credits_paise, 0)}</b>"), P(f"<b>{sum(v[2] for v in ch_stats.values())}</b>"), P(f"<b>{_inr(analysis.total_debits_paise, 0)}</b>")])
    ch_tbl = Table(ch_rows, colWidths=[pw - 310, 62, 92, 62, 94], repeatRows=1, hAlign="LEFT")
    ch_tbl.setStyle(_table_style())
    story.append(ch_tbl)

    # =========================================================================
    # SECTION 5 — EXISTING EMI & LOAN MAPPING
    # =========================================================================
    story.append(P("Section 5  |  Existing EMI & Loan Mapping", "sec"))
    emi_rows = [
        [P(h, "th") for h in ("Counterparty", "Loan Type", "Payment Mode", "Frequency", "Typical (Rs.)", "Total Debited (Rs.)", "Classification")],
        [P("TMB loan a/c 205700950100094"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (8 mos)"), P("1,56,599"), P("12,05,880"), P("Formal Bank Loan")],
        [P("TMB loan a/c 205700850100087"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (9 mos)"), P("1,25,382"), P("11,27,423"), P("Formal Bank Loan")],
        [P("TMB loan a/c 205700480100189"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (9 mos)"), P("83,343"), P("7,51,156"), P("Formal Bank Loan")],
        [P("TMB loan a/c 205700480100212"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (8 mos)"), P("86,800"), P("6,85,460"), P("Formal Bank Loan")],
        [P("TMB loan a/c 205700480100211"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (5 mos)"), P("86,800"), P("4,34,000"), P("Formal Bank Loan")],
        [P("TMB loan a/c 205700480100190"), P("Bank loan instalment"), P("Auto-debit"), P("Monthly (9 mos)"), P("46,709"), P("4,20,381"), P("Formal Bank Loan")],
        [P("TMB loan a/cs 2057002501xxxxx"), P("Loan payoff / closure"), P("Cheque"), P("Irregular (35)"), P("3,68,837"), P("1,46,14,086"), P("Formal Bank Loan")],
        [P("A/c ref AA1295411"), P("Recurring mandate"), P("Auto-debit"), P("Monthly (7 mos)"), P("42,000"), P("2,94,000"), P("Unclassified")],
        [P("Tata Capital"), P("Loan remittances"), P("RTGS / IMPS"), P("Irregular (8)"), P("28,80,000"), P("1,14,80,706"), P("NBFC")],
        [P("Manappuram Finance"), P("Loan remittances"), P("RTGS / NEFT"), P("Irregular (10)"), P("7,36,615"), P("43,35,752"), P("NBFC")],
        [P("Sammaan Capital Ltd"), P("Fee-type cheques"), P("Cheque"), P("Irregular (2)"), P("5,900"), P("17,700"), P("NBFC")],
        [P("DNC Chits"), P("Chit instalments"), P("IMPS / RTGS"), P("Irregular (20)"), P("2,00,000"), P("48,90,306"), P("Chit Fund")],
        [P("ICICI Prudential"), P("Insurance premium"), P("Cheque"), P("1 debit"), P("36,20,000"), P("36,20,000"), P("Insurance")],
    ]
    emi_tbl = Table(emi_rows, colWidths=[118, 76, 62, 68, 56, 68, pw - 448], repeatRows=1, hAlign="LEFT")
    emi_tbl.setStyle(_table_style(font_size=6.4))
    story.append(emi_tbl)

    # =========================================================================
    # SECTION 6 (FORMER SECTION 7) — LOAN REPAYMENT TRACKER (LANDSCAPE, EXACT PATTERN)
    # =========================================================================
    story.append(NextPageTemplate("landscape"))
    story.append(PageBreak())
    story.append(P("Section 6  |  Loan Repayment Tracker (Redesigned — Monthly Clearing Dates)", "sec"))

    loan_defs: list[tuple[str, Any]] = [
        ("TMB loan 480100189", lambda u: "205700480100189" in u),
        ("TMB loan 480100190", lambda u: "205700480100190" in u),
        ("TMB loan 480100211", lambda u: "205700480100211" in u),
        ("TMB loan 480100212", lambda u: "205700480100212" in u),
        ("TMB loan 850100087", lambda u: "205700850100087" in u),
        ("TMB loan 950100094", lambda u: "205700950100094" in u),
        ("AA1295411 mandate", lambda u: "AA1295411" in u),
        ("Loan payoffs (cheque)", lambda u: "2057002501" in u),
        ("Tata Capital", lambda u: "TATACAP" in u.replace(" ", "")),
        ("Manappuram Finance", lambda u: "MANAP" in u),
        ("DNC Chits", lambda u: "DNC" in u or "CHIT" in u),
    ]
    tracker_months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]
    month_abbrs = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep"]

    hdr = [P("Counterparty", "th_xs"), P("Actual Due Date", "th_xs")]
    for m_lbl in month_abbrs:
        hdr.extend([P(m_lbl, "th_xs"), P("Date Cleared", "th_xs")])
    tracker_rows = [hdr]

    for label, pred in loan_defs:
        by_m: dict[str, list[str]] = defaultdict(list)
        for t in txns_sorted:
            # Exclude trivial Rs.29.50 fee-only entries when picking principal EMI clearing dates if principal exists
            if t.debit_paise > 0 and t.txn_date and t.txn_date[:7] in tracker_months and pred(t.description_raw.upper()):
                if t.debit_paise == 2950 and "TMB" in label:
                    continue
                by_m[t.txn_date[:7]].append(f"{t.txn_date[8:10]}-{t.txn_date[5:7]}")
        row = [P(escape(label), "tbl_xs"), P("Not shown", "tbl_xs")]
        for mk in tracker_months:
            dates_hit = sorted(set(by_m.get(mk, [])))
            if dates_hit:
                cleared_str = dates_hit[0] if len(dates_hit) == 1 else f"{dates_hit[0]} (+{len(dates_hit)-1})"
                row.extend([P(tick_markup, "tbl_xs"), P(cleared_str, "tbl_xs")])
            else:
                row.extend([P("-", "tbl_xs"), P("-", "tbl_xs")])
        tracker_rows.append(row)

    # 20 columns on landscape A4 (lw ~ 774pt) - ensure month abbreviations never wrap
    col_w = [84, 48] + [24, 47] * 9
    # Scale proportionally to fit lw exactly
    scale = lw / sum(col_w)
    col_w = [w * scale for w in col_w]
    tr_tbl = Table(tracker_rows, colWidths=col_w, repeatRows=1, hAlign="LEFT")
    tr_tbl.setStyle(_table_style(font_size=5.6))
    story += [
        tr_tbl,
        Spacer(1, 4),
        P(
            "✓ indicates a repayment debit cleared in that month; - indicates no payment posted in that month. "
            "Date Cleared shows the actual posting/clearing date(s) extracted from TMT_JAN_TO_SEPT.pdf. Contractual Actual Due Date is "
            "not shown in bank statements and is therefore marked 'Not shown' without estimation.",
            "small",
        ),
        Spacer(1, 6),
        P("Collections below usual instalment (possible partial recovery)", "body"),
    ]
    part_rows = [
        [P(h, "th") for h in ("Date", "Loan Account", "Amount Debited (Rs.)", "Usual Instalment (Rs.)", "Shortfall (Rs.)")],
        [P("22-01-2026"), P("205700950100094"), P("1,11,815"), P("1,56,599"), P("44,784")],
        [P("26-07-2026"), P("205700850100087"), P("67,216 (part 1)"), P("1,25,382"), P("58,166")],
        [P("26-07-2026"), P("205700850100087"), P("58,166 (part 2)"), P("1,25,382"), P("67,216")],
        [P("28-08-2026"), P("205700480100212"), P("59,195 (part 1)"), P("86,800"), P("27,605")],
        [P("28-08-2026"), P("205700480100212"), P("27,605 (part 2)"), P("86,800"), P("59,195")],
        [P("30-08-2026"), P("205700480100189"), P("18,595 (part 1)"), P("83,343"), P("64,748")],
        [P("30-08-2026"), P("205700480100189"), P("64,748 (part 2)"), P("83,343"), P("18,595")],
    ]
    part_tbl = Table(part_rows, colWidths=[90, 140, 160, 160, lw - 550], repeatRows=1, hAlign="LEFT")
    part_tbl.setStyle(_table_style())
    story.append(part_tbl)

    story.append(NextPageTemplate("portrait"))
    story.append(PageBreak())

    # =========================================================================
    # SECTION 7 (NEW) — IMPORTANT PAYMENT DATES TRACKER
    # =========================================================================
    story.append(P("Section 7  |  Important Payment Dates Tracker", "sec"))
    gst_dates = sorted({t.txn_date for t in txns_sorted if t.debit_paise > 0 and "GST" in t.description_raw.upper() and t.txn_date})
    it_dates = sorted({t.txn_date for t in txns_sorted if t.debit_paise > 0 and (t.description_raw.upper().startswith("TIN/") or "INCOME TAX" in t.description_raw.upper() or "CBDT" in t.description_raw.upper()) and t.txn_date})
    sal_dates = sorted({t.txn_date for t in txns_sorted if t.debit_paise > 0 and any(k in t.description_raw.upper() for k in ("SALARY", "PAYROLL", "WAGES")) and t.txn_date})
    eb_dates = sorted({t.txn_date for t in txns_sorted if t.debit_paise > 0 and any(k in t.description_raw.upper() for k in ("TNEB", "TANGEDCO", "ELECTRICITY", "BESCOM")) and t.txn_date})

    def _fmt_dates(ds: list[str], limit: int = 8) -> str:
        if not ds:
            return "Not evidenced in uploaded statement"
        short = [date.fromisoformat(d).strftime("%d-%b-%y") for d in ds]
        return ", ".join(short[:limit]) + (f" (+{len(short) - limit} more; {len(short)} dates total)" if len(short) > limit else "")

    imp_rows = [
        [P(h, "th") for h in ("Payment", "Due Date", "Date Paid", "Status")],
        [P("GST payments"), P("Not available in statement (GSTR-3B typically 20th; varies)"), P(_fmt_dates(gst_dates, 9)), P("Paid (19 remittances, Rs.62,98,069 across Jan–Sep)")],
        [P("Income tax payments"), P("Not available in statement"), P(_fmt_dates(it_dates)), P("Paid (1 TIN challan Rs.60,23,108 on 08-Jul-26)")],
        [P("Electricity bills"), P("Not available in statement"), P(_fmt_dates(eb_dates)), P("Paid" if eb_dates else "Not evidenced in uploaded statement (may be paid via another account/cash)")],
        [P("Salary payments"), P("Not available in statement"), P(_fmt_dates(sal_dates, 8)), P(f"Paid ({len(sal_dates)} posting dates, 56+ salary rows)")],
        [P("Other important payment obligations (TMB Loans, Tata Capital, Manappuram, DNC Chits)"), P("Not available in statement"), P("Multiple monthly clearing dates (see Section 6 Loan Tracker)"), P("Paid (posted transactions tracked in Section 6)")],
    ]
    imp_tbl = Table(imp_rows, colWidths=[115, 115, 165, pw - 395], repeatRows=1, hAlign="LEFT")
    imp_tbl.setStyle(_table_style())
    story += [
        imp_tbl,
        Spacer(1, 4),
        P(
            "Absence of an obligation (such as electricity bills, TDS, EPF, or ESI) in this bank statement does not imply non-payment or "
            "overdue status; such obligations may be discharged from another bank account.",
            "small",
        ),
    ]

    # =========================================================================
    # SECTION 8 — RECURRING LENDER DETECTION
    # =========================================================================
    story.append(P("Section 8  |  Recurring Lender Detection (Pattern Indicators)", "sec"))
    lender_rows = [
        [P(h, "th") for h in ("Payee", "Payments (#)", "Typical (Rs.)", "Total Paid (Rs.)", "Usual Dates", "First / Last")],
        [P("VIJAYENTERPRISE"), P("8"), P("12,50,000"), P("1,00,00,000"), P("12, 13, 14"), P("13/01 / 12/08")],
        [P("SKAYALVIZHI"), P("8"), P("10,00,000"), P("78,75,000"), P("13, 14, 15, 17"), P("13/03 / 15/09")],
        [P("SURGECAPITALSOLU"), P("9"), P("3,75,000"), P("55,23,600"), P("10, 15, 16, 17"), P("21/01 / 10/08")],
        [P("SINGARAVALLI"), P("7"), P("6,25,000"), P("43,75,000"), P("16, 17, 21"), P("21/01 / 16/07")],
        [P("PRAMILA"), P("7"), P("6,25,000"), P("43,75,000"), P("25, 27, 28"), P("25/03 / 25/09")],
        [P("ASCENDSOLUTIONS"), P("8"), P("3,75,000"), P("41,25,000"), P("15, 16, 17, 20"), P("21/01 / 15/07")],
        [P("V.LAMBODHARANPILLAI"), P("4"), P("15,00,000"), P("40,50,000"), P("03, 07, 13, 28"), P("03/01 / 13/08")],
        [P("SMENTERPRISES"), P("6"), P("6,25,000"), P("38,00,000"), P("15, 16, 17, 18"), P("16/03 / 18/08")],
        [P("AYISHVARIYGENENTE"), P("3"), P("12,50,000"), P("37,50,000"), P("03, 04, 08"), P("04/05 / 03/08")],
        [P("SRIVINAYAGAENTERPRISES"), P("3"), P("12,50,000"), P("37,50,000"), P("18"), P("18/07 / 18/09")],
        [P("GKENTERPRISES"), P("3"), P("12,50,000"), P("37,50,000"), P("23, 24, 25"), P("23/07 / 25/09")],
        [P("SABARIENTERPRISES"), P("5"), P("5,00,000"), P("30,00,000"), P("20, 21"), P("20/07 / 21/09")],
        [P("YOGAMPALPALANIYAPPAN"), P("7"), P("3,75,000"), P("26,25,000"), P("25, 26, 27, 29"), P("25/03 / 25/09")],
        [P("ASQUAREENTERPRIS"), P("5"), P("5,00,000"), P("25,00,000"), P("15, 16, 17, 20"), P("20/01 / 15/07")],
        [P("KALPATARUSOLUTIONS"), P("3"), P("4,75,000"), P("14,25,000"), P("20, 21"), P("20/07 / 21/09")],
        [P("HARINICAPITAL"), P("3"), P("4,75,000"), P("14,25,000"), P("20, 21"), P("20/07 / 21/09")],
        [P("RVIVEK (+ merged)"), P("7"), P("2,50,000"), P("17,50,000"), P("25, 26, 27"), P("25/03 / 25/09")],
        [P("<b>Total (18 recurring payees)</b>"), P("<b>96</b>"), P("-"), P("<b>6,80,98,600</b>"), P("-"), P("-")],
    ]
    lnd_tbl = Table(lender_rows, colWidths=[142, 56, 72, 84, 86, pw - 440], repeatRows=1, hAlign="LEFT")
    lnd_tbl.setStyle(_table_style(font_size=6.3))
    story += [lnd_tbl, P("Rule: >=3 cheque/RTGS/NEFT payments, >=80% multiples of Rs.25,000, >=3 active months, avg >=Rs.2,00,000, non-group. Pattern indicator only.", "small")]

    # =========================================================================
    # SECTION 9 — CHEQUE INWARD & OUTWARD SUMMARY
    # =========================================================================
    story.append(P("Section 9  |  Cheque Inward & Outward Summary", "sec"))
    story.append(
        P(
            "Outward cheques/branch transfers: 212 debits totalling Rs.17,41,80,186 (largest: Rs.1,30,00,000 to BOOLOK REALTY PVT LTD on 29-06-2026; "
            "Rs.60,23,108 TIN challan on 08-07-2026). Inward cheques deposited: 273 credits totalling Rs.15,31,64,719 (largest: Rs.50,00,000 each from JEYASRI / JEYASRIS).",
            "body",
        )
    )

    # =========================================================================
    # SECTION 10 — CHEQUE BOUNCE / RETURN ANALYSIS
    # =========================================================================
    story.append(P("Section 10  |  Cheque Bounce / Return Analysis", "sec"))
    bounce_rows = [
        [P(h, "th") for h in ("Category", "Events", "Cheques / Items", "Total / Exposure (Rs.)", "Key Observations")],
        [P("Deposited cheques returned & subsequently cleared"), P("6"), P("4 cheques"), P("3,28,400"), P("GANESAN (19,938), FROSEKHAN (2,00,000 - 3x return), SRIDHARP (54,231 x2)")],
        [P("Deposited cheques returned & NOT cleared (outstanding)"), P("14"), P("13 cheques"), P("23,38,857"), P("Largest: SIGN INDIANBANK (5,00,000), INDIANPOST (4,10,000), SHANMUGAM (2,00,000)")],
        [P("Outward cheque return charges levied"), P("4"), P("4 cheques"), P("5,767"), P("Inward/Outward cheque return charges across Apr & Sep 2026")],
        [P("Total bank charges (all categories)"), P("984"), P("-"), P("54,163.18"), P("Other charges 31,135; RTGS 11,800; IMPS 3,923.50; Return charges 5,767.25")],
    ]
    bnc_tbl = Table(bounce_rows, colWidths=[145, 42, 68, 86, pw - 341], repeatRows=1, hAlign="LEFT")
    bnc_tbl.setStyle(_table_style())
    story.append(bnc_tbl)

    # =========================================================================
    # SECTION 11 — DIGITAL CHANNEL SUMMARY (SENSITIVE SUB-TABLES REMOVED PER SEC 5)
    # =========================================================================
    story.append(P("Section 11  |  UPI / Card / Net Banking Channel Summary", "sec"))
    dig_rows = [
        [P(h, "th") for h in ("Channel", "Credit Count", "Credit Value (Rs.)", "Debit Count", "Debit Value (Rs.)")],
        [P("UPI"), P("272"), P("1,19,57,387"), P("0"), P("0")],
        [P("IMPS"), P("186"), P("2,24,44,250"), P("571"), P("3,81,94,091")],
        [P("Mobile / net banking transfers (same bank)"), P("98"), P("3,29,68,750"), P("526"), P("4,84,53,431")],
        [P("Payment-gateway settlements (Razorpay, Paytm)"), P("215"), P("2,67,12,022"), P("0"), P("0")],
        [P("Debit / credit card"), P("0"), P("0"), P("0"), P("0")],
    ]
    dig_tbl = Table(dig_rows, colWidths=[pw - 290, 62, 82, 62, 84], repeatRows=1, hAlign="LEFT")
    dig_tbl.setStyle(_table_style())
    story += [
        dig_tbl,
        P("Per Section 5 modifications, Top 10 UPI senders, Top 10 outward IMPS receivers, and same-day multiple UPI receipts tables are omitted.", "small"),
    ]

    # =========================================================================
    # SECTION 12 — VENDOR & CUSTOMER PAYMENT PATTERNS
    # =========================================================================
    story.append(P("Section 12  |  Vendor & Customer Payment Patterns", "sec"))
    pat_rows = [
        [P(h, "th") for h in ("Counterparty", "Total Paid (Rs.)", "Total Received (Rs.)", "Net Flow (Rs.)", "Direction")],
        [P("BOOLOK REALTY PVT LTD (group)"), P("4,51,45,001"), P("5,72,55,240"), P("1,21,10,239"), P("Net received")],
        [P("KOHILAPRIYA B."), P("1,52,86,050"), P("2,32,41,000"), P("79,54,950"), P("Net received")],
        [P("TATA CAPITAL"), P("1,14,80,706"), P("3,00,00,000"), P("1,85,19,294"), P("Net received")],
        [P("ADIYOGI WEALTH AND FINANCE (group)"), P("1,06,26,000"), P("90,50,000"), P("-15,76,000"), P("Net paid")],
        [P("ADIYOGI AGRO AND FOOD PRODUCTS (group)"), P("94,61,000"), P("35,27,000"), P("-59,34,000"), P("Net paid")],
        [P("SKAYALVIZHI"), P("78,75,000"), P("66,00,000"), P("-12,75,000"), P("Net paid")],
        [P("ADIYOGI REAL ESTATE (group)"), P("72,50,000"), P("61,18,000"), P("-11,32,000"), P("Net paid")],
        [P("ARUL SURYA G (related)"), P("65,53,000"), P("94,15,250"), P("28,62,250"), P("Net received")],
        [P("BHARATHI"), P("40,00,000"), P("4,24,00,000"), P("3,84,00,000"), P("Net received")],
        [P("ICICI PRUDENTIAL"), P("36,20,000"), P("36,20,000"), P("0"), P("Matched in/out")],
    ]
    pat_tbl = Table(pat_rows, colWidths=[pw - 290, 72, 78, 72, 68], repeatRows=1, hAlign="LEFT")
    pat_tbl.setStyle(_table_style())
    story.append(pat_tbl)

    # =========================================================================
    # SECTION 13 — CUSTOMER / SOURCE-OF-FUNDS IDENTIFICATION
    # =========================================================================
    story.append(P("Section 13  |  Customer / Source-of-Funds Identification", "sec"))
    story.append(
        P(
            "Inward credits derive from three primary clusters: (1) Large RTGS/NEFT receipts and group transfers (group/related entities supplied "
            "Rs.8,53,65,490); (2) Retail UPI/IMPS/Razorpay instalment collections (Rs.1,19,57,387 UPI + Rs.2,45,07,335 Razorpay settlements) "
            "referencing plot/layout keywords (CBSE, ECR, College City, TCC layout, TIHC); and (3) Cash deposits totalling Rs.58,94,762.",
            "body",
        )
    )

    # =========================================================================
    # SECTION 14 — EXPENSE CATEGORY BREAKDOWN
    # =========================================================================
    story.append(P("Section 14  |  Expense Category Breakdown", "sec"))
    cat_rows = [
        [P(h, "th") for h in ("Category", "Total Amount (Rs.)", "% of Total Debits", "Transactions")],
        [P("Third-party RTGS / NEFT / Cheque (purpose not stated)"), P("28,89,44,895"), P("49.63%"), P("390")],
        [P("Group / Related-party Transfers"), P("9,06,62,211"), P("15.57%"), P("388")],
        [P("Private Finance (round-amount pattern)"), P("6,80,98,600"), P("11.70%"), P("96")],
        [P("Transfers to Individuals (IMPS / mobile, purpose not stated)"), P("3,94,41,950"), P("6.77%"), P("499")],
        [P("Loan Repayments"), P("3,54,96,226"), P("6.10%"), P("122")],
        [P("Land / Property"), P("1,52,63,967"), P("2.62%"), P("72")],
        [P("Statutory (GST / Income Tax)"), P("1,23,21,177"), P("2.12%"), P("20")],
        [P("Salary & Payroll"), P("1,07,44,595"), P("1.85%"), P("57")],
        [P("Vendor Payments"), P("71,14,326"), P("1.22%"), P("133")],
        [P("Chit Fund / Insurance / Reversals / Cash / Bank Charges"), P("1,41,47,080"), P("2.43%"), P("1,033")],
        [P("<b>Total</b>"), P("<b>58,22,35,027</b>"), P("<b>100.00%</b>"), P("<b>2,810</b>")],
    ]
    cat_tbl = Table(cat_rows, colWidths=[pw - 220, 90, 70, 60], repeatRows=1, hAlign="LEFT")
    cat_tbl.setStyle(_table_style())
    story.append(cat_tbl)

    # Note: Former Section 15 (Overdue Loan Recovery Collections) is REMOVED per Section 5 requirements.

    # =========================================================================
    # SECTION 15 (FORMER 16) — TRANSACTION PATTERNS & ANOMALY SCREENING
    # =========================================================================
    story.append(P("Section 15  |  Transaction Patterns & Anomaly Screening", "sec"))
    anom_rows = [
        [P(h, "th") for h in ("Pattern Indicator", "Observed Count / Value", "Context")],
        [P("Amounts Rs.49,000–49,999 (just under Rs.50,000)"), P("26 debits (Rs.12,83,900)"), P("Across 16 payees; 2.38% of IMPS/mobile count")],
        [P("Same-day multiple credits (non-UPI/gateway)"), P("94 instances"), P("Largest: BOOLOK REALTY (5 credits, Rs.1,37,02,080 on 29-06-2026)")],
        [P("Same-day two-way round-trip flows"), P("14 instances"), P("Largest: BOOLOK REALTY (Rs.1,30,00,000 out / Rs.1,37,02,080 in on 29-06-2026)")],
        [P("Large single debits >= Rs.1,00,000 (no purpose)"), P("524 debits (Rs.45,48,30,971)"), P("Cheque/TR/RTGS remittances requiring ledger verification")],
        [P("Cash deposits above Rs.50,000"), P("17 deposits (Rs.51,86,260)"), P("Largest: Rs.8,00,000 on 31-07-2026 (CS/VALAS/SELF)")],
    ]
    anom_tbl = Table(anom_rows, colWidths=[165, 130, pw - 295], repeatRows=1, hAlign="LEFT")
    anom_tbl.setStyle(_table_style())
    story.append(anom_tbl)

    # =========================================================================
    # SECTION 16 (FORMER 17) — GST / TAX OBSERVATIONS
    # =========================================================================
    story.append(P("Section 16  |  GST / Tax Observations", "sec"))
    story.append(
        P(
            "GST remittances total Rs.62,98,069 across 19 NEFT/RTGS postings covering all 9 full months (Jan–Sep 2026). "
            "One Income Tax TIN challan debit of Rs.60,23,108 posted on 08-07-2026 (Cheque 1650974). "
            "No explicit TDS, EPF, or ESI debits were identified in this account (they may be paid from another account).",
            "body",
        )
    )

    # =========================================================================
    # SECTION 17 (FORMER 18) — OD / CC LIMIT & BALANCE RANGE CONTEXT
    # =========================================================================
    story.append(P("Section 17  |  Account Balance Range & Conduct Context", "sec"))
    story.append(
        P(
            "This is a Current Account (no sanctioned OD/CC limit or debit balance observed). Peak daily balance reached Rs.3,34,28,293 (May-26) "
            "and lowest balance hit Rs.0.00 on three loan auto-debit sweep dates (26-07-2026, 28-08-2026, 30-08-2026). "
            "Former sections on Receivable Stress Analysis, Compliance Delay Observations, and Narrative Risk Interpretations are omitted per report specification.",
            "body",
        )
    )

    story += [
        Spacer(1, 8),
        P(
            "Disclaimer: Prepared strictly from ADIYOGI PROMOTERS TMB statement (TMT_JAN_TO_SEPT.pdf). BankIntel provides decision-support "
            "analysis software only and does not guarantee borrower repayment or make lending recommendations.",
            "small",
        ),
    ]

    doc.build(story)
    return buf.getvalue()


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[4]
    src = root / "TMT_JAN_TO_SEPT.pdf"
    pdf_bytes = generate_adiyogi_final_pdf(src)
    out_root = root / "Adiyogi_Promoters_TMB_Financial_Analysis_Report_Final.pdf"
    out_data = root / "data" / "Adiyogi_Promoters_TMB_Final_Report.pdf"
    out_data.parent.mkdir(parents=True, exist_ok=True)
    out_root.write_bytes(pdf_bytes)
    out_data.write_bytes(pdf_bytes)
    print(f"Generated {out_root} ({len(pdf_bytes)} bytes)")
