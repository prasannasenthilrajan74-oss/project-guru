from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

import pymupdf as fitz

from app.ai.privacy_gateway import mask_sensitive_text
from app.models import ExtractedTransaction

# Supports Indian & international date formats including "01 Jun '25", "01/Jun/2025", "Jan 02 2026"
_DATE_FMTS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d.%m.%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d/%b/%Y",
    "%d %b %y",
    "%d-%b-%y",
    "%d/%b/%y",
    "%d %B %Y",
    "%d-%B-%Y",
    "%d/%B/%Y",
    "%b %d %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%B %d, %Y",
)

_RE_DATE_EXTRACT = re.compile(
    r"(\d{4}[-/]\d{2}[-/]\d{2}"
    r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"
    r"|\d{1,2}[\s/-][A-Za-z]{3,9}[\s/-]'?\d{2,4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
)
_RE_MONEY_CELL = re.compile(
    r"^[+\-]?[\s]*(?:₹|Rs\.?|INR)?[\s]*[\d,]+(?:\.\d{1,2})?(?:\s*(?:CR|DR)\.?)?$|^\([\d,]+(?:\.\d{1,2})?\)$",
    re.IGNORECASE,
)


def parse_date_flexible(raw: str | None) -> Optional[str]:
    if not raw:
        return None
    cleaned = " ".join(str(raw).replace("\n", " ").split()).strip().rstrip(",;:")
    if not cleaned or cleaned in {"-", "--", "–", "—"}:
        return None
    # Collapse hyphen-wrapped or slash-wrapped dates like "01-Jun- 2025" / "01/Jun/ 2025"
    cleaned = re.sub(r"([-/])\s+", r"\1", cleaned)
    # Collapse split years in wrapped cells like "04/Jun/20 25" or "01/Jul/202 5"
    cleaned = re.sub(r"([A-Za-z]{3,9}[-/\s]20\d?)\s+(\d{1,2})\b", r"\1\2", cleaned)
    # Normalize "01 Jun '25" -> "01 Jun 25"
    cleaned = re.sub(r"'(\d{2})\b", r"\1", cleaned)
    m = _RE_DATE_EXTRACT.search(cleaned)
    if not m:
        return None
    cand = m.group(1).strip()
    for fmt in _DATE_FMTS:
        try:
            return datetime.strptime(cand, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_amount_paise(raw: str | None) -> tuple[Optional[int], Optional[str]]:
    """
    Parse monetary cell into (paise, explicit_polarity) where explicit_polarity is 'CR'/'DR'/None.
    Preserves trailing Dr./Cr., leading +/-, and parentheses negatives.
    """
    if raw is None:
        return None, None
    s = " ".join(str(raw).replace("\n", " ").split()).strip()
    if not s or s in {"-", "--", "–", "—", "N/A", "NA"}:
        return 0, None
    # Collapse wrapped decimals like "9,05,760. 44" or "14,10,000 .00" -> "9,05,760.44"
    s = re.sub(r"(\d)\.\s+(\d{1,2})\b", r"\1.\2", s)
    s = re.sub(r"(\d)\s+\.(\d{1,2})\b", r"\1.\2", s)
    s = re.sub(r"(\d),\s+(\d{2,3})\b", r"\1,\2", s)
    s = re.sub(r"(\d)\s+,(\d{2,3})\b", r"\1,\2", s)

    pol: Optional[str] = None
    m_pol = re.search(r"\s*(CR|DR)\.?$", s, re.IGNORECASE)
    if m_pol:
        pol = m_pol.group(1).upper()
        s = s[: m_pol.start()].strip()

    s = s.replace(",", "").replace("₹", "").replace("INR", "").replace("Rs.", "").replace("Rs", "").strip()
    if not s or s in {"-", "--", "–", "—"}:
        return 0, pol

    neg_sign = False
    if s.startswith("(") and s.endswith(")"):
        neg_sign = True
        s = s[1:-1].strip()
    elif s.startswith("+"):
        pol = pol or "CR"
        s = s[1:].strip()
    elif s.startswith("-"):
        neg_sign = True
        s = s[1:].strip()

    try:
        val = int((Decimal(s) * 100).quantize(Decimal("1")))
        return (-val if neg_sign else val), pol
    except (InvalidOperation, ValueError):
        return None, pol


def _balance_to_signed_paise(raw: str | None) -> Optional[int]:
    val, pol = parse_amount_paise(raw)
    if val is None:
        return None
    if pol == "DR" and val > 0:
        return -val
    if pol == "CR" and val < 0:
        return abs(val)
    return val


def _map_table_headers(header_row: list[str | None]) -> Optional[dict[str, int]]:
    """Semantically map any Indian bank's table header row into canonical column indices."""
    def _clean_hdr(val: str | None) -> str:
        t = re.sub(r"\s+", " ", str(val or "").replace("\n", " ").lower()).strip(" .:-/()")
        # Heal PDF mid-word wraps such as "Withdra\nwal (Dr)", "Depo\nsit", "Bal\nance"
        for broken, fixed in (
            ("withdra wal", "withdrawal"),
            ("withdraw al", "withdrawal"),
            ("depo sit", "deposit"),
            ("bal ance", "balance"),
            ("particu lars", "particulars"),
            ("trans action", "transaction"),
            ("narra tion", "narration"),
            ("descrip tion", "description"),
            ("che que", "cheque"),
            ("amou nt", "amount"),
            ("deb it", "debit"),
            ("cred it", "credit"),
        ):
            t = t.replace(broken, fixed)
        return t

    norm = [_clean_hdr(c) for c in header_row]
    cols: dict[str, int] = {}

    for idx, tok in enumerate(norm):
        if not tok:
            continue
        # Normalize special chars for matching
        t = re.sub(r"[₹]", "", tok).strip()
        if "value" in t and ("date" in t or "dt" in t):
            cols.setdefault("value_date", idx)
        elif ("post" in t and "date" in t):
            cols.setdefault("posted_date", idx)
        elif ("txn" in t or "tran" in t or "transaction" in t or t == "date") and "value" not in t and "post" not in t and "no" not in t and "id" not in t and "detail" not in t and "remark" not in t:
            cols.setdefault("date", idx)
        elif ("chq" in t or "cheque" in t or "ref" in t or "inst" in t or "utr" in t or "instr" in t) and "desc" not in t and "particular" not in t and "remark" not in t and "date" not in t:
            cols.setdefault("ref", idx)
        elif any(k in t for k in ("description", "narration", "particular", "remark", "transaction detail", "details")):
            if "date" not in t and "balance" not in t and "withdraw" not in t and "deposit" not in t:
                if "desc" not in cols or len(t) > len(norm[cols["desc"]]):
                    cols["desc"] = idx
        elif "debit/credit" in t or "dr/cr" in t or "d/c" in t:
            # Distinguishes Kotak single signed amount "DEBIT/CREDIT(₹)" vs Axis flag "Debit/Credit"
            cols.setdefault("dc_or_signed", idx)
        elif ("withdraw" in t or "debit" in t or t.startswith("dr ") or t == "dr") and "credit" not in t and "deposit" not in t and "date" not in t:
            cols.setdefault("debit", idx)
        elif ("deposit" in t or "credit" in t or t.startswith("cr ") or t == "cr") and "debit" not in t and "withdraw" not in t and "date" not in t:
            cols.setdefault("credit", idx)
        elif t in {"amount", "amt", "amount inr", "transaction amount"}:
            cols.setdefault("amount", idx)
        elif "balance" in t:
            cols.setdefault("balance", idx)
        elif t == "type":
            cols.setdefault("type_col", idx)

    if "date" not in cols and "value_date" in cols:
        cols["date"] = cols["value_date"]

    has_money = ("debit" in cols and "credit" in cols) or ("amount" in cols) or ("dc_or_signed" in cols)
    if "date" in cols and "balance" in cols and has_money:
        return cols
    return None


def _is_summary_or_header_row(row: list[str | None]) -> bool:
    joined = " ".join(str(c or "") for c in row).upper()
    if any(
        stop in joined
        for stop in (
            "CLOSING BALANCE",
            "STATEMENT SUMMARY",
            "TOTAL DEBIT",
            "TOTAL CREDIT",
            "END OF STATEMENT",
            "END OF REPORT",
            "GRAND TOTAL",
            "PAGE TOTAL",
            "UNLESS THE CONSTITUENT",
        )
    ):
        return True
    return False


_RE_BF_MARKER = re.compile(
    r"^\s*(?:OPENING\s+BALANCE|BALANCE\s+BROUGHT\s+FORWARD|BROUGHT\s+FORWARD|BALANCE\s+B\s*/\s*F|B\s*/\s*F\.{0,3})\b"
    r"|(?<![A-Za-z])B\s*/\s*F(?![A-Za-z])",
    re.IGNORECASE,
)


def _is_opening_bf_row(desc_u: str) -> bool:
    if not desc_u or len(desc_u) > 60:
        return False
    if any(k in desc_u for k in ("NEFT", "RTGS", "IMPS", "UPI", "BIL/", "MOPS", "FEE", "CHARGE")):
        return False
    return bool(_RE_BF_MARKER.search(desc_u))


def _split_merged_multiline_row(row: list[str | None], colmap: dict[str, int]) -> list[list[str | None]]:
    """
    Split PDF table cells where PyMuPDF find_tables() collapsed multiple transactions
    into one multi-line row (common in IndusInd & IDBI borderless tables).
    Only splits when date and balance newline counts match exactly.
    """
    if not row or max(colmap["date"], colmap["balance"]) >= len(row):
        return [row]
    date_cell = str(row[colmap["date"]] or "").strip()
    bal_cell = str(row[colmap["balance"]] or "").strip()
    if "\n" not in date_cell or "\n" not in bal_cell:
        return [row]
    d_lines = [ln.strip() for ln in date_cell.splitlines() if parse_date_flexible(ln)]
    b_lines = [ln.strip() for ln in bal_cell.splitlines() if ln.strip() and parse_amount_paise(ln)[0] is not None]
    n = len(d_lines)
    if n < 2 or len(b_lines) != n:
        return [row]

    # Split numeric columns strictly when they match n lines
    split_cols: dict[int, list[str]] = {colmap["date"]: d_lines, colmap["balance"]: b_lines}
    for key in ("debit", "credit", "amount", "dc_or_signed", "value_date", "ref"):
        idx = colmap.get(key)
        if idx is not None and idx < len(row):
            lines = [ln.strip() for ln in str(row[idx] or "").splitlines() if ln.strip()]
            if len(lines) == n:
                split_cols[idx] = lines
            elif len(lines) == 0:
                split_cols[idx] = [""] * n
            else:
                # Unequal numeric lines — do not risk corrupting amounts; bail out so positioned parser handles it
                return []

    # Group description lines heuristically only when cleanly divisible or equal to n
    desc_idx = colmap.get("desc")
    if desc_idx is not None and desc_idx < len(row):
        desc_lines = [ln.strip() for ln in str(row[desc_idx] or "").splitlines() if ln.strip()]
        if len(desc_lines) == n:
            split_cols[desc_idx] = desc_lines
        elif desc_lines:
            # Bucket proportionally (best-effort; word-coordinate parser overrides when better)
            chunk_sz = len(desc_lines) / n
            split_cols[desc_idx] = [
                " ".join(desc_lines[int(round(i * chunk_sz)) : int(round((i + 1) * chunk_sz))])
                for i in range(n)
            ]

    out: list[list[str | None]] = []
    for i in range(n):
        new_row: list[str | None] = []
        for c_idx in range(len(row)):
            if c_idx in split_cols:
                new_row.append(split_cols[c_idx][i])
            else:
                new_row.append("")
        out.append(new_row)
    return out


def _parse_rows_with_colmap(
    rows: list[list[str | None]],
    colmap: dict[str, int],
    page_number: int,
    known_names: list[str],
    row_counter: int,
    prev_bal: Optional[int],
) -> tuple[list[ExtractedTransaction], int, Optional[int]]:
    txns: list[ExtractedTransaction] = []
    expanded: list[list[str | None]] = []
    for r in rows:
        expanded.extend(_split_merged_multiline_row(r, colmap))
    for row in expanded:
        if not row or len(row) <= max(colmap["date"], colmap["balance"]):
            continue
        raw_desc_cell = str(row[colmap["desc"]] or "") if "desc" in colmap and colmap["desc"] < len(row) else ""
        desc = " ".join(raw_desc_cell.replace("\n", " ").split()).strip()
        desc_u = desc.upper()

        # Check opening balance / B/F row BEFORE requiring a valid date (Axis row 1 & SCB row 1 have no/dash date)
        if _is_opening_bf_row(desc_u):
            bf_bal = _balance_to_signed_paise(row[colmap["balance"]])
            if bf_bal is not None:
                prev_bal = bf_bal
            continue

        raw_date = row[colmap["date"]] if colmap["date"] < len(row) else ""
        txn_date = parse_date_flexible(raw_date)
        value_date = (
            parse_date_flexible(row[colmap["value_date"]])
            if "value_date" in colmap and colmap["value_date"] < len(row)
            else None
        )
        if not txn_date and value_date:
            txn_date = value_date
        if not txn_date:
            continue

        # Skip repeated table headers inside multi-page merged tables
        if _map_table_headers(row) is not None:
            continue
        if _is_summary_or_header_row(row):
            continue
        ref_cell = str(row[colmap["ref"]] or "").replace("\n", " ").strip() if "ref" in colmap and colmap["ref"] < len(row) else ""
        cheque_no = ref_cell if ref_cell and re.fullmatch(r"[A-Za-z0-9/-]{4,24}", ref_cell) else None
        balance = _balance_to_signed_paise(row[colmap["balance"]])

        debit = 0
        credit = 0
        explicit_pol: Optional[str] = None
        if "debit" in colmap and "credit" in colmap:
            dr_raw = row[colmap["debit"]] if colmap["debit"] < len(row) else None
            cr_raw = row[colmap["credit"]] if colmap["credit"] < len(row) else None
            dr_v, _ = parse_amount_paise(dr_raw)
            cr_v, _ = parse_amount_paise(cr_raw)
            debit = abs(dr_v) if dr_v and dr_v != 0 else 0
            credit = abs(cr_v) if cr_v and cr_v != 0 else 0
            # Handle rare negative-in-column reversal entries (e.g. Canara -35,000.00 in Debit)
            if dr_v is not None and dr_v < 0 and credit == 0:
                credit, debit = -dr_v, 0
            elif cr_v is not None and cr_v < 0 and debit == 0:
                debit, credit = -cr_v, 0
        elif "amount" in colmap:
            amt_v, explicit_pol = parse_amount_paise(row[colmap["amount"]] if colmap["amount"] < len(row) else None)
            if amt_v is None:
                continue
            dc_tok = ""
            if "dc_or_signed" in colmap and colmap["dc_or_signed"] < len(row):
                dc_tok = str(row[colmap["dc_or_signed"]] or "").strip().upper()
            elif "type_col" in colmap and colmap["type_col"] < len(row):
                dc_tok = str(row[colmap["type_col"]] or "").strip().upper()
            pol = dc_tok if dc_tok in {"CR", "DR"} else ("CR" if "CREDIT" in dc_tok else ("DR" if "DEBIT" in dc_tok else explicit_pol))
            if pol == "CR" or (pol is None and amt_v > 0 and "CR" in desc_u):
                credit = abs(amt_v)
            elif pol == "DR" or amt_v < 0:
                debit = abs(amt_v)
            else:
                debit = abs(amt_v)
        elif "dc_or_signed" in colmap:
            # Single signed column like Kotak "DEBIT/CREDIT(₹)" (+6,000.00 / -1,250.00)
            s_raw = str(row[colmap["dc_or_signed"]] or "").strip()
            s_val, s_pol = parse_amount_paise(s_raw)
            if s_val is None:
                continue
            if s_pol == "CR" or (s_pol is None and s_raw.startswith("+")):
                credit = abs(s_val)
            elif s_pol == "DR" or s_val < 0 or s_raw.startswith("-"):
                debit = abs(s_val)
            else:
                debit = abs(s_val)

        # Also check "Type" column (e.g. IndusInd "Transfer Credit" / "Transfer Debit")
        if "type_col" in colmap and colmap["type_col"] < len(row) and debit == 0 and credit == 0:
            continue
        if balance is None and debit == 0 and credit == 0:
            continue
        if debit == 0 and credit == 0:
            continue

        # Running-balance delta ALWAYS governs direction when exact match proves it
        direction_verified = False
        if balance is not None and prev_bal is not None:
            delta = balance - prev_bal
            if delta == credit - debit:
                direction_verified = True
            elif (debit == 0 or credit == 0):
                amt = credit or debit
                if delta == amt:
                    credit, debit = amt, 0
                    direction_verified = True
                elif delta == -amt:
                    debit, credit = amt, 0
                    direction_verified = True

        # Preserve useful non-date/non-money type prefix for context if desc is empty
        if not desc and "type_col" in colmap and colmap["type_col"] < len(row):
            desc = " ".join(str(row[colmap["type_col"]] or "").split()).strip()
        desc = desc or "Transaction"

        # Handle IndusInd trailing "Transfer Debit" / "Transfer Credit" rows missing narration
        row_counter += 1
        needs_rev = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0) or (prev_bal is not None and not direction_verified)
        reason = "Verify debit/credit/balance against statement" if needs_rev else None
        if balance is not None:
            prev_bal = balance

        txns.append(
            ExtractedTransaction(
                page_number=page_number,
                row_index=row_counter,
                txn_date=txn_date,
                value_date=value_date,
                cheque_number=cheque_no,
                description_raw=desc,
                description_masked=mask_sensitive_text(desc, known_names),
                debit_paise=debit,
                credit_paise=credit,
                balance_paise=balance,
                confidence=0.97 if not needs_rev else 0.72,
                needs_review=needs_rev,
                direction_verified=direction_verified,
                review_reason=reason,
            )
        )
    return txns, row_counter, prev_bal


def extract_transactions_from_table_lists(
    page_tables: list[tuple[int, list[list[str | None]]]],
    known_names: list[str],
    opening_balance_paise: Optional[int] = None,
) -> list[ExtractedTransaction]:
    """
    Parse transactions from extracted 2D table arrays (either PyMuPDF find_tables()
    or OpenCV grid-cell OCR tables). Persists column mapping across pages without headers.
    """
    transactions: list[ExtractedTransaction] = []
    colmap: Optional[dict[str, int]] = None
    prev_bal: Optional[int] = opening_balance_paise
    row_counter = 0

    for page_number, rows in page_tables:
        if not rows:
            continue
        start_idx = 0
        # Look for header row within top 5 rows of each table
        found_hdr = False
        for i, row in enumerate(rows[:5]):
            mapped = _map_table_headers(row)
            if mapped:
                colmap = mapped
                start_idx = i + 1
                found_hdr = True
                break
        if colmap is None:
            continue
        if not found_hdr and len(rows) > 0:
            # Skip non-transaction summary tables with mismatched column count
            if len(rows[0]) < max(colmap["date"], colmap["balance"]) + 1:
                continue

        chunk, row_counter, prev_bal = _parse_rows_with_colmap(
            rows[start_idx:],
            colmap,
            page_number,
            known_names,
            row_counter,
            prev_bal,
        )
        transactions.extend(chunk)

    return _ensure_chronological(transactions)


def _count_directional_matches(seq: list[ExtractedTransaction]) -> tuple[int, int]:
    """Return (forward_matches, reverse_matches) using exact running-balance continuity."""
    fwd = 0
    rev = 0
    for i in range(1, len(seq)):
        prev_t, cur_t = seq[i - 1], seq[i]
        if prev_t.balance_paise is None or cur_t.balance_paise is None:
            continue
        if prev_t.balance_paise + cur_t.credit_paise - cur_t.debit_paise == cur_t.balance_paise:
            fwd += 1
        if cur_t.balance_paise + prev_t.credit_paise - prev_t.debit_paise == prev_t.balance_paise:
            rev += 1
    return fwd, rev


def _ensure_chronological(transactions: list[ExtractedTransaction]) -> list[ExtractedTransaction]:
    """
    Detect reverse-chronological statements — either full-statement (e.g. IOB) or
    stitched month-by-month reverse blocks (e.g. Yes Bank) — and order oldest-first.
    Uses running-balance continuity rather than naive string dates alone.
    """
    if len(transactions) < 2:
        return transactions

    fwd_all, rev_all = _count_directional_matches(transactions)
    dates = [t.txn_date for t in transactions if t.txn_date]
    ordered = list(transactions)

    # Check if months themselves are in ascending order (stitched monthly PDFs like Yes Bank)
    months_seen: list[str] = []
    for t in transactions:
        ym = t.txn_date[:7] if t.txn_date and len(t.txn_date) >= 7 else None
        if ym and (not months_seen or months_seen[-1] != ym):
            months_seen.append(ym)
    stitched_months_asc = len(months_seen) >= 2 and months_seen[0] < months_seen[-1]

    if not stitched_months_asc and ((len(dates) >= 2 and dates[0] > dates[-1]) or (rev_all > fwd_all and rev_all >= 2)):
        ordered.reverse()
    elif rev_all > fwd_all or stitched_months_asc:
        # Check contiguous (YYYY-MM) blocks for stitched monthly reverse-chronological PDFs
        result: list[ExtractedTransaction] = []
        block: list[ExtractedTransaction] = []
        cur_ym: Optional[str] = None

        def _flush(blk: list[ExtractedTransaction]) -> None:
            if len(blk) >= 2:
                f_b, r_b = _count_directional_matches(blk)
                if r_b > f_b and (r_b >= 2 or (len(blk) == 2 and f_b == 0)):
                    blk.reverse()
            result.extend(blk)

        for t in ordered:
            ym = t.txn_date[:7] if t.txn_date and len(t.txn_date) >= 7 else cur_ym
            if cur_ym is not None and ym != cur_ym:
                _flush(block)
                block = []
            cur_ym = ym
            block.append(t)
        _flush(block)
        ordered = result

    # Re-run balance-delta verification and numbering after any reordering
    if ordered is not transactions:
        prev_bal: Optional[int] = None
        for idx, t in enumerate(ordered, start=1):
            t.row_index = idx
            if t.balance_paise is not None and prev_bal is not None:
                delta = t.balance_paise - prev_bal
                amt = t.credit_paise or t.debit_paise
                if delta == t.credit_paise - t.debit_paise:
                    t.direction_verified = True
                    t.needs_review = False
                    t.review_reason = None
                    t.confidence = max(t.confidence, 0.96)
                elif amt > 0 and (t.debit_paise == 0 or t.credit_paise == 0):
                    if delta == amt:
                        t.credit_paise, t.debit_paise = amt, 0
                        t.direction_verified = True
                        t.needs_review = False
                        t.review_reason = None
                    elif delta == -amt:
                        t.debit_paise, t.credit_paise = amt, 0
                        t.direction_verified = True
                        t.needs_review = False
                        t.review_reason = None
            prev_bal = t.balance_paise
        return ordered
    return transactions


def parse_pdf_via_find_tables(
    file_bytes: bytes,
    known_names: list[str],
    opening_balance_paise: Optional[int] = None,
    skip_pages: set[int] | None = None,
    pdf_password: Optional[str] = None,
) -> list[ExtractedTransaction]:
    """
    Stage 3 Primary: Extract all vector-table pages via PyMuPDF find_tables()
    regardless of page size (A4, Legal, Landscape, h=1900, w=1550).
    """
    skip_pages = skip_pages or set()
    page_tables: list[tuple[int, list[list[str | None]]]] = []
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    try:
        if doc.is_encrypted:
            if not pdf_password or not doc.authenticate(pdf_password):
                return []
        for pno, page in enumerate(doc, start=1):
            if pno in skip_pages:
                continue
            if len((page.get_text("text") or "").strip()) < 20:
                continue
            try:
                found = page.find_tables()
            except Exception:
                continue
            if not found or not found.tables:
                continue
            for tbl in found.tables:
                rows = tbl.extract()
                if rows:
                    page_tables.append((pno, rows))
    finally:
        doc.close()

    return extract_transactions_from_table_lists(page_tables, known_names, opening_balance_paise)


def extract_full_document_kv(text: str) -> dict[str, object]:
    """
    Stage 3b: Capture extended non-transaction header/metadata fields across all Indian banks:
    OD Limit, Drawing Power, Interest Rate, MICR Code, Customer/CIF ID, and arbitrary key:value pairs.
    """
    kv: dict[str, str] = {}
    header_lines = text.splitlines()[:80]
    for ln in header_lines:
        s = " ".join(ln.split()).strip()
        if not s or len(s) > 140:
            continue
        if ":" in s and not re.match(r"^\d{2}[-/]\d{2}[-/]\d{2,4}", s):
            left, right = s.split(":", 1)
            k = left.strip(" -.")
            v = right.strip(" -.")
            if 2 <= len(k) <= 38 and 1 <= len(v) <= 80 and not any(c.isdigit() for c in k):
                kv.setdefault(k, v)

    od_limit_paise: Optional[int] = None
    m_od = re.search(
        r"(?:OD|Overdraft|Sanctioned|CC)\s*Limit\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([\d,]+(?:\.\d{1,2})?)",
        text[:3000],
        re.IGNORECASE,
    )
    if m_od:
        val, _ = parse_amount_paise(m_od.group(1))
        if val is not None and val > 0:
            od_limit_paise = val

    drawing_power_paise: Optional[int] = None
    m_dp = re.search(
        r"Drawing\s*Power\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([\d,]+(?:\.\d{1,2})?)",
        text[:3000],
        re.IGNORECASE,
    )
    if m_dp:
        val, _ = parse_amount_paise(m_dp.group(1))
        if val is not None and val > 0:
            drawing_power_paise = val

    interest_rate_pct: Optional[float] = None
    m_ir = re.search(
        r"Interest\s*Rate(?:\s*\([^)]*\))?\s*[:\-]?\s*(\d{1,2}(?:\.\d{1,2})?)\s*%?",
        text[:3000],
        re.IGNORECASE,
    )
    if m_ir:
        try:
            rate = float(m_ir.group(1))
            if 0.0 < rate <= 45.0:
                interest_rate_pct = rate
        except ValueError:
            pass

    micr_code: Optional[str] = None
    m_micr = re.search(r"MICR(?:\s*Code)?\s*[:\-]?\s*(\d{9})\b", text[:3000], re.IGNORECASE)
    if m_micr:
        micr_code = m_micr.group(1)

    customer_id: Optional[str] = None
    m_cid = re.search(r"(?:Customer|Cust|CIF|CRN)\s*(?:ID|No\.?|Number)?\s*[:\-]?\s*([A-Z0-9X*]{5,18})", text[:3000], re.IGNORECASE)
    if m_cid:
        customer_id = m_cid.group(1).strip()

    return {
        "od_limit_paise": od_limit_paise,
        "drawing_power_paise": drawing_power_paise,
        "interest_rate_pct": interest_rate_pct,
        "micr_code": micr_code,
        "customer_id": customer_id,
        "raw_header_kv": kv,
    }
