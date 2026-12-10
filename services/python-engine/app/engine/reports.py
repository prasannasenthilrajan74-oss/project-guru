from __future__ import annotations

import io
from collections import Counter, defaultdict
from datetime import date
from html import escape
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import KeepTogether, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models import BankProfileMetadata, ExtractedTransaction, FinancialAnalysisResponse


def _fmt_inr(paise: int | None) -> str:
    if paise is None:
        return "N/A"
    negative = paise < 0
    amount = abs(paise)
    rupees, cents = divmod(amount, 100)
    digits = str(rupees)
    if len(digits) > 3:
        last = digits[-3:]
        prefix = digits[:-3]
        groups = []
        while prefix:
            groups.insert(0, prefix[-2:])
            prefix = prefix[:-2]
        digits = ",".join(groups + [last])
    return f"{'-' if negative else ''}INR {digits}.{cents:02d}"


def _generate_analysis_pdf_legacy(
    company_name: str,
    document_names: list[str],
    analysis: FinancialAnalysisResponse,
    transactions: list[ExtractedTransaction],
    ai_insight: str | None = None,
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), title="BankIntel Statement Analysis Report")
    styles = getSampleStyleSheet()
    elements: list[Any] = []

    elements.append(Paragraph("<b>BANK STATEMENT FINANCIAL ANALYSIS REPORT</b>", styles["Title"]))
    elements.append(
        Paragraph(
            f"Company: {company_name} | Engine Version: {analysis.engine_version} | "
            f"Balance reconciliation: {'YES' if analysis.reconciled else ('Not applicable to combined documents' if not analysis.balance_reconciliation_available else 'NO (Review Required)')}",
            styles["Normal"],
        )
    )
    elements.append(Paragraph(f"Documents: {', '.join(document_names)}", styles["Normal"]))
    elements.append(Spacer(1, 12))

    # This score is a transparent statement-quality/cash-flow indicator, not a
    # credit score. Lower scores mean more items need review.
    risk_score = 100
    risk_score -= min(35, abs(analysis.discrepancy_paise) // 100_000 + (0 if analysis.reconciled else 15))
    risk_score -= min(25, sum(1 for i in analysis.validation_issues if i.severity == "error") * 5)
    month_count = max(1, len(analysis.monthly_cash_flow))
    negative_months = sum(1 for m in analysis.monthly_cash_flow if m.net_paise < 0)
    risk_score -= min(25, round(negative_months / month_count * 25))
    risk_score = max(0, min(100, risk_score))
    risk_label = "Low" if risk_score >= 75 else "Moderate" if risk_score >= 50 else "Elevated"

    summary_data = [
        ["Section 1 | Executive Summary", "Value"],
        ["Overall Risk Score (0–100)", f"{risk_score}/100 — {risk_label}"],
        ["Opening Balance", _fmt_inr(analysis.opening_balance_paise) if analysis.balance_reconciliation_available else "Not combined across source documents"],
        ["Total Credits", _fmt_inr(analysis.total_credits_paise)],
        ["Total Debits", _fmt_inr(analysis.total_debits_paise)],
        ["Net Cash Flow", _fmt_inr(analysis.net_cash_flow_paise)],
        ["Closing Balance (Reported)", _fmt_inr(analysis.closing_balance_paise) if analysis.balance_reconciliation_available else "Not combined across source documents"],
        ["Closing Balance (Computed)", _fmt_inr(analysis.computed_closing_paise) if analysis.balance_reconciliation_available else "Not applicable"],
        ["Discrepancy", _fmt_inr(analysis.discrepancy_paise) if analysis.balance_reconciliation_available else "Not applicable"],
        ["Transactions Processed", str(analysis.transaction_count)],
    ]
    tbl = Table(summary_data, colWidths=[300, 400], repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
            ]
        )
    )
    elements.append(tbl)
    elements.append(Paragraph(
        "Risk score is a BankIntel screening indicator based on reconciliation, validation errors, "
        "and the share of months with negative net cash flow. It is not a lending or credit decision.",
        styles["Normal"],
    ))
    elements.append(Spacer(1, 14))

    # Section 3: use a comparable month-by-month table rather than narrative text.
    elements.append(Paragraph("<b>Section 3 | Net Cash Flow Tracking</b>", styles["Heading2"]))
    cash_rows = [["Month", "Credits", "Debits", "Net Flow", "Transactions"]]
    for month in analysis.monthly_cash_flow:
        cash_rows.append([
            month.month, _fmt_inr(month.credits_paise), _fmt_inr(month.debits_paise),
            _fmt_inr(month.net_paise), str(month.transaction_count),
        ])
    if len(cash_rows) == 1:
        cash_rows.append(["No monthly data", "—", "—", "—", "0"])
    cash_tbl = Table(cash_rows, colWidths=[90, 150, 150, 150, 100], repeatRows=1)
    cash_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
    ]))
    elements.extend([cash_tbl, Spacer(1, 14)])

    # Section 7: actual clear dates come from posted transactions. The due day
    # is inferred from the most common observed day for that counterparty.
    loan_rows: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    loan_days: dict[str, list[int]] = defaultdict(list)
    for txn in transactions:
        text = (txn.description_masked or "").upper()
        if txn.debit_paise <= 0 or not any(k in text for k in ("LOAN", "EMI", "NACH", "FINANCE", "CHIT")):
            continue
        try:
            parsed = date.fromisoformat(txn.txn_date or "")
        except ValueError:
            continue
        counterparty = (text[:32].strip() or "Loan payment")
        loan_rows[counterparty][parsed.strftime("%b")].append(parsed.strftime("%d-%m"))
        loan_days[counterparty].append(parsed.day)
    elements.append(Paragraph("<b>Section 7 | Loan Repayment Tracker</b>", styles["Heading2"]))
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    loan_headers = ["Counterparty", "Actual Due Date"] + [v for m in months for v in (m, "Date Cleared")]
    loan_data = [loan_headers]
    for counterparty, cleared_by_month in sorted(loan_rows.items()):
        due_day = Counter(loan_days[counterparty]).most_common(1)[0][0]
        row = [counterparty, f"Day {due_day} (inferred)"]
        for month in months:
            cleared = cleared_by_month.get(month, [])
            row.extend(["✓" if cleared else "—", ", ".join(cleared) if cleared else "—"])
        loan_data.append(row)
    if len(loan_data) == 1:
        loan_data.append(["No identifiable loan payments", "Not available"] + [v for _ in months for v in ("—", "—")])
    loan_widths = [120, 60] + [20, 28] * 12
    loan_tbl = Table(loan_data, colWidths=loan_widths, repeatRows=1)
    loan_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 5.5),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.lightgrey),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.extend([loan_tbl, Paragraph("✓ indicates a debit was observed in that month. Due day is the most frequent observed payment day; verify against the lender schedule.", styles["Normal"]), Spacer(1, 14)])

    # Section 8: tracker is evidence-based. No scheduled due date is asserted
    # unless it appears in the statement (statement data normally has paid date only).
    elements.append(Paragraph("<b>Important Payment Dates Tracker</b>", styles["Heading2"]))
    important_kinds = {
        "GST": ("GST", "GOODS AND SERVICES TAX"),
        "Income tax": ("INCOME TAX", "CBDT", "TIN CHALLAN", "ADVANCE TAX"),
        "Electricity": ("ELECTRICITY", "TNEB", "BESCOM", "TATA POWER"),
        "Salary": ("SALARY", "PAYROLL", "WAGES"),
    }
    payment_rows = [["Payment", "Due Date", "Date Paid", "Status"]]
    for label, keywords in important_kinds.items():
        matches = []
        for txn in transactions:
            try:
                paid = date.fromisoformat(txn.txn_date or "")
            except ValueError:
                continue
            if txn.debit_paise > 0 and any(k in (txn.description_masked or "").upper() for k in keywords):
                matches.append(paid.strftime("%d-%m-%Y"))
        payment_rows.append([label, "Not stated", ", ".join(matches) if matches else "No payment found", "Observed" if matches else "Not found"])
    payment_rows.append(["Other important payments", "Not stated", "See transaction detail", "Review"])
    pay_tbl = Table(payment_rows, colWidths=[160, 130, 270, 100], repeatRows=1)
    pay_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
    ]))
    elements.extend([pay_tbl, Paragraph("Statement dates show observed payment dates only. Due dates require a schedule or user-provided input.", styles["Normal"]), Spacer(1, 14)])

    if ai_insight:
        elements.append(Paragraph("<b>AI Pattern Explanation (Constrained by Verified Facts)</b>", styles["Heading2"]))
        elements.append(Paragraph(ai_insight, styles["Normal"]))
        elements.append(Spacer(1, 12))

    if analysis.categories:
        elements.append(Paragraph("<b>Category Breakdown</b>", styles["Heading2"]))
        cat_rows = [["Category", "Debits", "Credits", "Count"]]
        for c in analysis.categories:
            cat_rows.append([c.category, _fmt_inr(c.total_debit_paise), _fmt_inr(c.total_credit_paise), str(c.count)])
        cat_tbl = Table(cat_rows, colWidths=[180, 110, 110, 80])
        cat_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ]
            )
        )
        elements.append(cat_tbl)
        elements.append(Spacer(1, 14))

    elements.append(Paragraph("<b>Validated Transactions (Masked Descriptions)</b>", styles["Heading2"]))
    txn_rows = [["Ref", "Date", "Description (Masked)", "Debit", "Credit", "Balance"]]
    for t in transactions[:100]:
        txn_rows.append(
            [
                f"P{t.page_number}:R{t.row_index}",
                t.txn_date or "N/A",
                (t.description_masked or "")[:45],
                _fmt_inr(t.debit_paise) if t.debit_paise else "-",
                _fmt_inr(t.credit_paise) if t.credit_paise else "-",
                _fmt_inr(t.balance_paise),
            ]
        )
    txn_tbl = Table(txn_rows, colWidths=[50, 68, 175, 70, 70, 75])
    txn_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
            ]
        )
    )
    elements.append(txn_tbl)
    elements.append(Spacer(1, 10))
    elements.append(
        Paragraph(
            "<i>Disclaimer: Informational report only. Financial figures computed deterministically by BankIntel.</i>",
            styles["Normal"],
        )
    )
    doc.build(elements)
    return buf.getvalue()


def generate_analysis_xlsx(
    company_name: str,
    analysis: FinancialAnalysisResponse,
    transactions: list[ExtractedTransaction],
) -> bytes:
    wb = Workbook()
    ws_summary = wb.active
    ws_summary.title = "Summary"
    ws_summary.append(["BankIntel Deterministic Financial Summary"])
    ws_summary["A1"].font = Font(bold=True, size=13)
    ws_summary.append(["Company", company_name])
    # Statement and tenant supplied strings must remain text in Excel. openpyxl
    # otherwise treats strings beginning with '=' as formulas.
    ws_summary["B2"].data_type = "s"
    ws_summary.append(["Engine Version", analysis.engine_version])
    ws_summary.append(["Reconciled", "YES" if analysis.reconciled else ("Not applicable to combined documents" if not analysis.balance_reconciliation_available else "NO")])
    ws_summary.append(["Opening Balance (INR)", analysis.opening_balance_paise / 100 if analysis.balance_reconciliation_available else "Not combined across source documents"])
    ws_summary.append(["Total Credits (INR)", analysis.total_credits_paise / 100])
    ws_summary.append(["Total Debits (INR)", analysis.total_debits_paise / 100])
    ws_summary.append(["Closing Balance (INR)", analysis.closing_balance_paise / 100 if analysis.balance_reconciliation_available else "Not combined across source documents"])
    ws_summary.append(["Discrepancy (INR)", analysis.discrepancy_paise / 100 if analysis.balance_reconciliation_available else "Not applicable"])

    ws_cat = wb.create_sheet("Categories")
    ws_cat.append(["Category", "Debits (INR)", "Credits (INR)", "Count"])
    for c in analysis.categories:
        ws_cat.append([c.category, c.total_debit_paise / 100, c.total_credit_paise / 100, c.count])
        ws_cat.cell(ws_cat.max_row, 1).data_type = "s"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def generate_bank_details_pdf(
    company_name: str,
    source_document: str,
    metadata: BankProfileMetadata,
    unmasked_account_number: str | None = None,
) -> bytes:
    """Admin-only Bank Profile Details PDF generated 100% inside BankIntel infrastructure."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="BankIntel Bank Profile Record")
    styles = getSampleStyleSheet()
    elements: list[Any] = [
        Paragraph("<b>BankIntel - Verified Bank Profile Record (Admin)</b>", styles["Title"]),
        Paragraph(f"Company: {company_name} | Source Document: {source_document}", styles["Normal"]),
        Paragraph(f"Extracted At: {metadata.extracted_at} | Overall Confidence: {metadata.confidence:.2%}", styles["Normal"]),
        Spacer(1, 12),
    ]

    acct_display = unmasked_account_number or metadata.account_number_masked or "N/A"
    rows = [
        ["Field", "Extracted Value"],
        ["Account Holder", metadata.account_holder or "N/A"],
        ["Bank Name", metadata.bank_name or "N/A"],
        ["Branch", metadata.branch_name or "N/A"],
        ["Account Number", acct_display],
        ["IFSC Code", metadata.ifsc_code or "N/A"],
        ["Account Type", metadata.account_type or "N/A"],
        ["Statement Period", metadata.statement_period or "N/A"],
        ["Currency", metadata.currency],
        ["Opening Balance", _fmt_inr(metadata.opening_balance_paise)],
        ["Closing Balance", _fmt_inr(metadata.closing_balance_paise)],
    ]
    tbl = Table(rows, colWidths=[180, 300])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    elements.append(tbl)
    elements.append(Spacer(1, 12))
    elements.append(Paragraph("<b>Source References & Confidence</b>", styles["Heading3"]))
    for ref in metadata.source_references:
        elements.append(Paragraph(f"- {ref.get('field')}: page {ref.get('page')} (confidence {ref.get('confidence')})", styles["Normal"]))
    doc.build(elements)
    return buf.getvalue()


def generate_gst_invoice_pdf(
    invoice_number: str,
    company_name: str,
    company_gstin: str | None,
    sac_code: str,
    subtotal_paise: int,
    cgst_paise: int,
    sgst_paise: int,
    igst_paise: int,
    total_paise: int,
    razorpay_payment_id: str | None,
    issued_at: str,
    description: str = "BankIntel SaaS Prepaid Operations & License Services",
) -> bytes:
    """Generate a GST-compliant Tax Invoice PDF."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f"Tax Invoice {invoice_number}")
    styles = getSampleStyleSheet()
    elements: list[Any] = [
        Paragraph("<b>TAX INVOICE - BANKINTEL PLATFORM</b>", styles["Title"]),
        Paragraph(f"Invoice Number: <b>{escape(invoice_number)}</b> | Issued: {escape(issued_at[:19].replace('T', ' '))} UTC", styles["Normal"]),
        Paragraph("Supplier: BankIntel Cloud Analytics Pvt. Ltd. | Supplier GSTIN: 29AABCB1234F1Z5 | SAC: " + escape(sac_code), styles["Normal"]),
        Paragraph(f"Billed To: <b>{escape(company_name)}</b> | Customer GSTIN: {escape(company_gstin or 'Unregistered / B2C')}", styles["Normal"]),
        Paragraph(f"Payment Reference: {escape(razorpay_payment_id or 'Manual / Ledger Settlement')}", styles["Normal"]),
        Spacer(1, 14),
    ]
    rows = [
        ["Description", "SAC", "Taxable Value", "CGST (9%)", "SGST (9%)", "IGST (18%)", "Total"],
        [
            description[:44],
            sac_code,
            _fmt_inr(subtotal_paise),
            _fmt_inr(cgst_paise),
            _fmt_inr(sgst_paise),
            _fmt_inr(igst_paise),
            _fmt_inr(total_paise),
        ],
    ]
    tbl = Table(rows, colWidths=[150, 48, 72, 62, 62, 62, 72])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    elements.extend([
        tbl,
        Spacer(1, 16),
        Paragraph("<i>This is a computer-generated GST tax invoice. Verify GST treatment with your chartered accountant prior to filing.</i>", styles["Normal"]),
    ])
    doc.build(elements)
    return buf.getvalue()


# Keep the public report API stable while using the redesigned layout.
from app.engine.analysis_pdf import generate_analysis_pdf
