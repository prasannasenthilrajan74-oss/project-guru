from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional

import numpy as np
import pymupdf as fitz
from PIL import Image

from app.ai.privacy_gateway import mask_account_number, mask_sensitive_text
from app.engine.financial_engine import CLASSIFICATION_VERSION, classify_transaction
from app.models import (
    BankProfileMetadata,
    ExtractedTransaction,
    ExtractionResponse,
)
from app.ocr.bank_profiles import detect_bank_profile

_OCR_INSTANCE = None


def _get_ocr_engine():
    """Lazy-load RapidOCR (ONNX PaddleOCR) once per worker."""
    global _OCR_INSTANCE
    if _OCR_INSTANCE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_INSTANCE = RapidOCR()
    return _OCR_INSTANCE


RE_DATE_LINE = re.compile(
    r"^(?P<date>\d{4}[-/]\d{2}[-/]\d{2}|\d{2}[./-]\d{2}[./-]\d{2,4}|\d{2}[\s-][A-Za-z]{3}[\s-]\d{2,4})\s+(?P<rest>.+)$"
)
RE_AMOUNT = re.compile(r"^-?[\d,]+(?:\.\d{1,2})?(?:CR|DR)?$|^\([\d,]+(?:\.\d{1,2})?\)$|^[-–—]$", re.IGNORECASE)
RE_ACCOUNT_NO = re.compile(r"(?:Account\s*(?:No|Number|#)?[:\s]+)([0-9X*\s-]{6,22})", re.IGNORECASE)
RE_IFSC = re.compile(r"(?:IFSC(?:\s*Code)?[:\s]+)([A-Z]{4}0[A-Z0-9]{6})", re.IGNORECASE)
RE_HOLDER = re.compile(r"(?<!Branch\s)(?:Account\s*Holder(?:'?s)?(?:\s*Name)?|Customer\s*Name|Account\s*Name|Name)[:\s]+([A-Za-z0-9 .,&'-]{3,60})", re.IGNORECASE)
RE_BRANCH = re.compile(r"(?:Branch(?:\s*Name)?[:\s]+)([A-Za-z0-9 .,'-]{3,60})", re.IGNORECASE)
RE_PERIOD = re.compile(r"(?:Statement\s*Period|Period|Searched\s*By)[:\s]+([A-Za-z0-9 /:-]{6,50})", re.IGNORECASE)
RE_ACCT_TYPE = re.compile(r"(?:Account\s*Type|Product\s*Name)[:\s]+([A-Za-z0-9 /-]{3,40})", re.IGNORECASE)
RE_OPENING = re.compile(
    r"Opening\s*Balance\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*(-?(?:[0-9]{1,3}(?:,[0-9]{2,3})*|[0-9]+)\.\d{2})",
    re.IGNORECASE,
)
RE_CLOSING = re.compile(
    r"Closing\s*Balance\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*(-?(?:[0-9]{1,3}(?:,[0-9]{2,3})*|[0-9]+)\.\d{2})",
    re.IGNORECASE,
)


def _to_paise(raw: str) -> Optional[int]:
    cleaned = (
        raw.strip()
        .replace(",", "")
        .replace("₹", "")
        .replace("INR", "")
        .replace("Rs.", "")
        .replace("Rs", "")
        .strip()
    )
    if not cleaned or cleaned in {"-", "--", "–", "—", "N/A"}:
        return 0
    cleaned = re.sub(r"\s*(CR|DR)$", "", cleaned, flags=re.IGNORECASE).strip()
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1].strip()
    try:
        dec = Decimal(cleaned)
        value = int((dec * 100).quantize(Decimal("1")))
        return -value if negative else value
    except (InvalidOperation, ValueError):
        return None


def _normalize_date(raw: str) -> Optional[str]:
    raw = raw.strip().rstrip(",;:")
    # Strip trailing time component if present (e.g. "01-07-2025 08:35:17")
    if " " in raw and re.search(r"\d{2}:\d{2}", raw):
        raw = raw.split()[0]
    for fmt in (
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
        "%d %b %y",
        "%d-%b-%y",
    ):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _ocr_image_to_words(image_rgb: np.ndarray, scale_x: float = 1.0, scale_y: float = 1.0) -> tuple[str, list[tuple], float]:
    """Run RapidOCR on an RGB numpy image and return (text, pymupdf_word_tuples, avg_conf)."""
    ocr = _get_ocr_engine()
    result, _ = ocr(image_rgb)
    if not result:
        return "", [], 0.0

    word_tuples: list[tuple] = []
    confs: list[float] = []
    for box, text, score in result:
        txt = str(text or "").strip()
        if not txt:
            continue
        conf = float(score or 0.0)
        confs.append(conf)
        xs = [float(pt[0]) * scale_x for pt in box]
        ys = [float(pt[1]) * scale_y for pt in box]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        # Split multi-word OCR boxes horizontally proportional to character lengths
        parts = txt.split()
        if len(parts) == 1:
            word_tuples.append((x0, y0, x1, y1, parts[0], 0, 0, conf))
        else:
            total_chars = max(1, sum(len(p) for p in parts) + len(parts) - 1)
            cursor = x0
            span = max(1.0, x1 - x0)
            for idx, part in enumerate(parts):
                w_len = len(part)
                px0 = cursor
                px1 = cursor + span * (w_len / total_chars)
                word_tuples.append((px0, y0, px1, y1, part, 0, idx, conf))
                cursor = px1 + span * (1 / total_chars)

    # Reconstruct readable text lines ordered top-to-bottom, left-to-right
    lines_map: dict[int, list[tuple]] = {}
    for w in word_tuples:
        lines_map.setdefault(round(float(w[1]) / 6), []).append(w)
    text_lines = []
    for _, lw in sorted(lines_map.items()):
        lw_sorted = sorted(lw, key=lambda item: float(item[0]))
        text_lines.append(" ".join(str(item[4]) for item in lw_sorted))

    avg_conf = sum(confs) / len(confs) if confs else 0.0
    return "\n".join(text_lines), word_tuples, avg_conf


def _parse_hdfc_word_pages(
    pages: list[list[tuple]], known_names: list[str]
) -> list[ExtractedTransaction]:
    """Read HDFC's positioned statement columns from PyMuPDF word coordinates."""
    transactions: list[ExtractedTransaction] = []
    row_number = 0
    money_re = re.compile(r"^-?[\d,]+\.\d{2}(?:CR|DR)?$|^\([\d,]+\.\d{2}\)$", re.IGNORECASE)
    template_centers: dict[str, float] = {}

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        lines: dict[int, list[tuple]] = {}
        for word in words:
            line_key = round(float(word[1]) / 3)
            lines.setdefault(line_key, []).append(word)
        ordered = sorted(lines.items())

        header_line = None
        centers: dict[str, float] = {}
        for line_key, line_words in ordered:
            line_words = sorted(line_words, key=lambda w: float(w[0]))
            lower = [str(w[4]).lower().strip(".:/") for w in line_words]
            if "date" in lower and "narration" in lower and "withdrawal" in lower and "deposit" in lower and "closing" in lower:
                header_line = line_key
                normalized = [str(w[4]).lower().strip(".:/") for w in line_words]

                def span_center(label: str, include_next_amt: bool = False) -> Optional[float]:
                    try:
                        pos = normalized.index(label)
                    except ValueError:
                        return None
                    span = [line_words[pos]]
                    if include_next_amt and pos + 1 < len(line_words) and normalized[pos + 1].startswith("amt"):
                        span.append(line_words[pos + 1])
                    return (min(float(w[0]) for w in span) + max(float(w[2]) for w in span)) / 2

                for name, label, include_next in (
                    ("date", "date", False), ("narration", "narration", False),
                    ("debit", "withdrawal", True), ("credit", "deposit", True),
                    ("balance", "closing", True),
                ):
                    center = span_center(label, include_next)
                    if center is not None:
                        centers[name] = center
                reference = next((w for w in line_words if str(w[4]).lower().startswith(("chq", "ref"))), None)
                if reference:
                    centers["reference"] = (float(reference[0]) + float(reference[2])) / 2
                template_centers = centers.copy()
                break
        if header_line is None and template_centers:
            centers = template_centers.copy()
            header_line = -1
        if header_line is None or not all(k in centers for k in ("date", "narration", "debit", "credit", "balance")):
            continue

        def nearest_money_column(x: float) -> str:
            return min(("debit", "credit", "balance"), key=lambda name: abs(x - centers[name]))

        date_limit = (centers["date"] + centers["narration"]) / 2
        description_start = max(45.0, centers["date"] + 15.0)
        description_limit = centers.get("reference", centers["narration"] + 120) - 20
        date_rows: list[tuple[int, str, list[tuple]]] = []
        for line_key, line_words in ordered:
            if line_key <= header_line:
                continue
            date_word = next((w for w in line_words if float(w[0]) < date_limit and _normalize_date(str(w[4]))), None)
            if date_word:
                date_rows.append((line_key, _normalize_date(str(date_word[4])) or "", line_words))

        for index, (line_key, txn_date, line_words) in enumerate(date_rows):
            values: dict[str, int] = {}
            columns_seen: set[str] = set()
            description_words: list[tuple[int, float, str]] = []
            for word in line_words:
                x = float(word[0])
                token = str(word[4]).strip()
                if x > description_start and x < description_limit and not _normalize_date(token):
                    if not money_re.fullmatch(token) and token not in {"-", "–", "—"}:
                        description_words.append((line_key, x, token))
                if money_re.fullmatch(token):
                    column = nearest_money_column((float(word[0]) + float(word[2])) / 2)
                    parsed = _to_paise(token)
                    if parsed is not None:
                        values[column] = parsed
                        columns_seen.add(column)

            next_line = date_rows[index + 1][0] if index + 1 < len(date_rows) else float("inf")
            for continuation_key, continuation_words in ordered:
                if continuation_key <= line_key or continuation_key >= next_line or continuation_key * 3 >= 780:
                    continue
                for word in continuation_words:
                    x = float(word[0])
                    token = str(word[4]).strip()
                    if description_start < x < description_limit and not _normalize_date(token) and not money_re.fullmatch(token):
                        if token not in {"-", "–", "—"}:
                            description_words.append((continuation_key, x, token))

            if not columns_seen:
                continue
            row_number += 1
            description = " ".join(token for _, _, token in sorted(description_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"
            debit = values.get("debit", 0)
            credit = values.get("credit", 0)
            balance = values.get("balance")
            needs_review = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0)
            transactions.append(ExtractedTransaction(
                page_number=page_number,
                row_index=row_number,
                txn_date=txn_date,
                description_raw=description,
                description_masked=mask_sensitive_text(description, known_names),
                debit_paise=debit,
                credit_paise=credit,
                balance_paise=balance,
                confidence=0.96 if not needs_review else 0.65,
                needs_review=needs_review,
                review_reason="Verify amount or closing balance extracted from HDFC statement" if needs_review else None,
            ))
    return transactions


def _parse_tmb_word_pages(
    pages: list[list[tuple]], known_names: list[str]
) -> list[ExtractedTransaction]:
    """Parse Tamilnad Mercantile Bank's positioned Date/Remarks/amount table."""
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?[\d,]+\.\d{2}(?:CR|DR)?$", re.IGNORECASE)
    date_re = re.compile(r"^\d{2}/\d{2}/\d{4}$")
    template: dict[str, float] = {}

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        lines: dict[int, list[tuple]] = {}
        for word in words:
            lines.setdefault(round(float(word[1]) / 3), []).append(word)
        ordered = sorted(lines.items())
        header_line: int | None = None
        centers = template.copy()
        for line_key, line_words in ordered:
            normalized = [str(w[4]).lower().strip(".:/") for w in line_words]
            if "remarks" in normalized and "debit" in normalized and "credit" in normalized and "balance" in normalized:
                def center(label: str) -> float:
                    token = next(w for w in line_words if str(w[4]).lower().strip(".:/") == label)
                    return (float(token[0]) + float(token[2])) / 2
                centers = {name: center(name) for name in ("debit", "credit", "balance")}
                date_words = [w for w in line_words if str(w[4]).lower().strip(".:/") == "date"]
                centers["date"] = (float(min(date_words, key=lambda w: float(w[0]))[0]) + float(min(date_words, key=lambda w: float(w[0]))[2])) / 2 if date_words else 60.0
                template = centers.copy()
                header_line = line_key
                break
        if header_line is None:
            header_line = min((key for key, _ in ordered), default=-1) - 1
        if not all(k in centers for k in ("date", "debit", "credit", "balance")):
            continue

        date_limit = (centers["date"] + 121.0) / 2 if centers["date"] < 100 else 100.0
        date_rows: list[tuple[int, str, float]] = []
        for line_key, line_words in ordered:
            if line_key <= header_line:
                continue
            found = next((str(w[4]) for w in sorted(line_words, key=lambda w: float(w[0]))
                          if float(w[0]) < date_limit and date_re.fullmatch(str(w[4]))), None)
            if found:
                normalized_date = _normalize_date(found)
                if normalized_date:
                    date_word = next(w for w in sorted(line_words, key=lambda w: float(w[0]))
                                     if float(w[0]) < date_limit and date_re.fullmatch(str(w[4])))
                    date_rows.append((line_key, normalized_date, float(date_word[1])))

        for row_idx, (line_key, txn_date, row_y) in enumerate(date_rows, start=1):
            next_y = date_rows[row_idx][2] if row_idx < len(date_rows) else float("inf")
            amount_end = min(next_y - 8, row_y + 18)
            description_end = min(next_y - 8, row_y + 27)
            amounts: dict[str, int] = {}
            description_words: list[tuple[int, float, str]] = []
            for continuation_key, line_words in ordered:
                for word in line_words:
                    x = (float(word[0]) + float(word[2])) / 2
                    y = float(word[1])
                    token = str(word[4]).strip()
                    if row_y - 8 <= y < amount_end and money_re.fullmatch(token):
                        column = min(("debit", "credit", "balance"), key=lambda name: abs(x - centers[name]))
                        value = _to_paise(token)
                        if value is not None:
                            amounts[column] = value
                    if row_y - 8 <= y < description_end and 230 <= x < centers["debit"] - 25 and not date_re.fullmatch(token):
                        description_words.append((continuation_key, float(word[0]), token))

            debit = amounts.get("debit", 0)
            credit = amounts.get("credit", 0)
            balance = amounts.get("balance")
            description = " ".join(token for _, _, token in sorted(description_words)) or "Transaction"
            if any(marker in description.upper() for marker in ("TOTAL", "END OF STATEMENT", "OPENING BALANCE", "CLOSING BALANCE")):
                continue
            needs_review = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0)
            transactions.append(ExtractedTransaction(
                page_number=page_number,
                row_index=row_idx,
                txn_date=txn_date,
                description_raw=description,
                description_masked=mask_sensitive_text(description, known_names),
                debit_paise=debit,
                credit_paise=credit,
                balance_paise=balance,
                confidence=0.9 if not needs_review else 0.55,
                needs_review=needs_review,
                review_reason="Missing amount or balance, or ambiguous debit/credit columns" if needs_review else None,
            ))
    return transactions


def _parse_canara_word_pages(
    pages: list[list[tuple]], known_names: list[str]
) -> list[ExtractedTransaction]:
    """Parse Canara Bank positioned Txn Date/Description/Debit/Credit/Balance statements."""
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?[\d,]+\.\d{2}(?:CR|DR)?$", re.IGNORECASE)
    date_re = re.compile(r"^\d{2}-\d{2}-\d{4}$")
    template: dict[str, float] = {}

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        lines: dict[int, list[tuple]] = {}
        for word in words:
            lines.setdefault(round(float(word[1]) / 3), []).append(word)
        ordered = sorted(lines.items())

        header_line: int | None = None
        centers = template.copy()
        for line_key, line_words in ordered:
            normalized = [str(w[4]).lower().strip(".:/") for w in line_words]
            if (
                "txn" in normalized
                and "description" in normalized
                and "debit" in normalized
                and "credit" in normalized
                and "balance" in normalized
            ):
                def col_mid(label: str) -> float:
                    tok = next(w for w in line_words if str(w[4]).lower().strip(".:/") == label)
                    return (float(tok[0]) + float(tok[2])) / 2

                centers = {
                    "txn_x": col_mid("txn"),
                    "desc_x": col_mid("description"),
                    "debit": col_mid("debit"),
                    "credit": col_mid("credit"),
                    "balance": col_mid("balance"),
                }
                centers["branch_x"] = col_mid("branch") if "branch" in normalized else centers["debit"] - 65.0
                template = centers.copy()
                header_line = line_key
                break

        if header_line is None or not all(k in centers for k in ("debit", "credit", "balance", "branch_x")):
            continue

        date_limit = 90.0
        desc_start = 240.0
        desc_end = centers["branch_x"] - 15.0
        money_min_x = centers["branch_x"] + 25.0

        date_rows: list[tuple[int, str, float]] = []
        for line_key, line_words in ordered:
            if line_key <= header_line:
                continue
            sorted_lw = sorted(line_words, key=lambda w: float(w[0]))
            date_word = next((w for w in sorted_lw if float(w[0]) < date_limit and date_re.fullmatch(str(w[4]))), None)
            if date_word:
                norm_date = _normalize_date(str(date_word[4]))
                if norm_date:
                    date_rows.append((line_key, norm_date, float(date_word[1])))

        for row_idx, (line_key, txn_date, row_y) in enumerate(date_rows, start=1):
            next_y = date_rows[row_idx][2] if row_idx < len(date_rows) else 800.0
            amounts: dict[str, int] = {}
            description_words: list[tuple[int, float, str]] = []
            value_date_words: list[tuple[float, str]] = []
            cheque_col_tokens: list[tuple[float, str]] = []

            for cont_key, line_words in ordered:
                if cont_key < line_key - 1:
                    continue
                for word in line_words:
                    y = float(word[1])
                    if y < row_y - 4 or y >= next_y - 4 or y >= 770:
                        continue
                    x0 = float(word[0])
                    x_mid = (x0 + float(word[2])) / 2
                    token = str(word[4]).strip()

                    if abs(y - row_y) <= 8 and date_limit <= x0 < 155.0:
                        value_date_words.append((x0, token))
                    elif abs(y - row_y) <= 8 and 155.0 <= x0 < desc_start and re.fullmatch(r"\d{4,16}", token):
                        cheque_col_tokens.append((x0, token))
                    elif abs(y - row_y) <= 8 and x_mid >= money_min_x and money_re.fullmatch(token):
                        col = min(("debit", "credit", "balance"), key=lambda name: abs(x_mid - centers[name]))
                        val = _to_paise(token)
                        if val is not None:
                            amounts[col] = val
                    elif desc_start <= x0 < desc_end:
                        description_words.append((cont_key, x0, token))

            value_date = _normalize_date(" ".join(tok for _, tok in sorted(value_date_words)))
            cheque_col = "".join(tok for _, tok in sorted(cheque_col_tokens)) if cheque_col_tokens else None

            debit = amounts.get("debit", 0)
            credit = amounts.get("credit", 0)
            reversed_column_entry = False
            # Normalize negative reversal entries in Debit column (e.g. Canara IMPS-DR REV) into positive Credit
            if debit < 0 and credit == 0:
                credit = -debit
                debit = 0
                reversed_column_entry = True
            elif credit < 0 and debit == 0:
                debit = -credit
                credit = 0
                reversed_column_entry = True
            balance = amounts.get("balance")
            description = " ".join(tok for _, _, tok in sorted(description_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"
            needs_review = reversed_column_entry or balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0)
            review_reason = (
                "Negative column reversal entry auto-reconciled to opposite side; verify against statement"
                if reversed_column_entry
                else ("Verify amount or closing balance extracted from Canara Bank statement" if needs_review else None)
            )
            transactions.append(
                ExtractedTransaction(
                    page_number=page_number,
                    row_index=row_idx,
                    txn_date=txn_date,
                    value_date=value_date,
                    cheque_number=cheque_col,
                    description_raw=description,
                    description_masked=mask_sensitive_text(description, known_names),
                    debit_paise=debit,
                    credit_paise=credit,
                    balance_paise=balance,
                    confidence=0.92 if reversed_column_entry else (0.96 if not needs_review else 0.65),
                    needs_review=needs_review,
                    review_reason=review_reason,
                )
            )
    return transactions


def _parse_generic_positioned_pages(
    pages: list[list[tuple]], known_names: list[str], ocr_mode: bool = False
) -> list[ExtractedTransaction]:
    """
    Universal positioned table extractor for SBI, ICICI, Axis, Kotak, Indian Bank, IOB,
    Bank of Baroda, and OCR'd scanned statements.
    """
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?(?:₹|Rs\.?)?[\d,]+\.\d{2}(?:CR|DR)?$|^\([\d,]+\.\d{2}\)$", re.IGNORECASE)
    template: dict[str, float] = {}
    row_counter = 0

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        y_bin = 6 if ocr_mode else 4
        lines: dict[int, list[tuple]] = {}
        for word in words:
            lines.setdefault(round(float(word[1]) / y_bin), []).append(word)
        ordered = sorted(lines.items())

        header_line: int | None = None
        centers = template.copy()
        for line_key, line_words in ordered:
            lw_sorted = sorted(line_words, key=lambda w: float(w[0]))
            norm = [str(w[4]).lower().strip(".:/-") for w in lw_sorted]
            has_date = any(tok in {"date", "txn", "tran", "transaction"} for tok in norm)
            has_desc = any(tok in {"description", "narration", "particulars", "remarks", "details"} for tok in norm)
            has_bal = any(tok in {"balance", "closing"} for tok in norm)
            has_dc = (
                any(tok in {"debit", "withdrawal", "withdrawals", "dr"} for tok in norm)
                and any(tok in {"credit", "deposit", "deposits", "cr"} for tok in norm)
            )
            has_single_amt = any(tok in {"amount", "amt"} for tok in norm)

            if has_date and has_bal and (has_dc or has_single_amt) and (has_desc or len(lw_sorted) >= 4):
                def find_x(candidates: tuple[str, ...]) -> Optional[float]:
                    for w in lw_sorted:
                        t = str(w[4]).lower().strip(".:/-")
                        if t in candidates:
                            return (float(w[0]) + float(w[2])) / 2
                    return None

                c_date = find_x(("date", "txn", "tran", "transaction"))
                c_desc = find_x(("description", "narration", "particulars", "remarks", "details"))
                c_deb = find_x(("debit", "withdrawal", "withdrawals", "dr"))
                c_cred = find_x(("credit", "deposit", "deposits", "cr"))
                c_amt = find_x(("amount", "amt"))
                c_bal = find_x(("balance", "closing"))
                if c_date is not None and c_bal is not None and ((c_deb is not None and c_cred is not None) or c_amt is not None):
                    centers = {"date": c_date, "balance": c_bal}
                    if c_desc is not None:
                        centers["desc"] = c_desc
                    if c_deb is not None and c_cred is not None:
                        centers["debit"] = c_deb
                        centers["credit"] = c_cred
                    else:
                        centers["amount"] = c_amt  # type: ignore[assignment]
                    template = centers.copy()
                    header_line = line_key
                    break

        if header_line is None and template:
            header_line = min((k for k, _ in ordered), default=-1) - 1
        if "date" not in centers or "balance" not in centers:
            continue

        money_cols = [c for c in ("debit", "credit", "amount", "balance") if c in centers]
        first_money_x = min(centers[c] for c in money_cols)
        date_limit = max(95.0, centers["date"] + 55.0)
        desc_start = centers["date"] + 25.0
        desc_end = first_money_x - 25.0

        date_rows: list[tuple[int, str, float]] = []
        for line_key, line_words in ordered:
            if line_key <= header_line:
                continue
            lw_sorted = sorted(line_words, key=lambda w: float(w[0]))
            dw = next((w for w in lw_sorted if float(w[0]) < date_limit and _normalize_date(str(w[4]))), None)
            if dw:
                nd = _normalize_date(str(dw[4]))
                if nd:
                    date_rows.append((line_key, nd, float(dw[1])))

        for idx, (line_key, txn_date, row_y) in enumerate(date_rows):
            next_y = date_rows[idx + 1][2] if idx + 1 < len(date_rows) else 820.0
            values: dict[str, int] = {}
            desc_words: list[tuple[int, float, str]] = []
            row_confs: list[float] = []
            row_tags: list[str] = []

            for cont_key, line_words in ordered:
                for word in line_words:
                    y = float(word[1])
                    if y < row_y - (8 if ocr_mode else 4) or y >= next_y - 4 or y >= 785:
                        continue
                    x0 = float(word[0])
                    x_mid = (x0 + float(word[2])) / 2
                    tok = str(word[4]).strip()
                    if len(word) >= 8 and isinstance(word[7], (int, float)):
                        row_confs.append(float(word[7]))
                    if abs(y - row_y) <= (10 if ocr_mode else 7) and x_mid >= desc_end and money_re.fullmatch(tok):
                        col = min(money_cols, key=lambda name: abs(x_mid - centers[name]))
                        val = _to_paise(tok)
                        if val is not None:
                            values[col] = val
                            if tok.upper().endswith(("CR", "DR")):
                                row_tags.append(tok.upper()[-2:])
                    elif abs(y - row_y) <= 8 and tok.upper() in {"CR", "DR"} and x_mid >= desc_end:
                        row_tags.append(tok.upper())
                    elif desc_start <= x0 < desc_end and not _normalize_date(tok) and tok not in {"-", "–", "—"}:
                        desc_words.append((cont_key, x0, tok))

            if not values:
                continue
            row_counter += 1
            desc = " ".join(t for _, _, t in sorted(desc_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"
            if any(m in desc.upper() for m in ("OPENING BALANCE", "CLOSING BALANCE", "BROUGHT FORWARD", "CARRIED FORWARD", "TOTAL")):
                continue

            debit = values.get("debit", 0)
            credit = values.get("credit", 0)
            if "amount" in values and "debit" not in values and "credit" not in values:
                amt = values["amount"]
                if "CR" in row_tags and "DR" not in row_tags:
                    credit = amt
                elif "DR" in row_tags and "CR" not in row_tags:
                    debit = amt
                else:
                    is_cr = any(kw in desc.upper() for kw in ("CR", "CREDIT", "DEPOSIT", "NEFT IN", "IMPS IN", "UPI/CR"))
                    credit = amt if is_cr else 0
                    debit = 0 if is_cr else amt

            if debit < 0 and credit == 0:
                credit, debit = -debit, 0
            balance = values.get("balance")
            avg_ocr_conf = (sum(row_confs) / len(row_confs)) if row_confs else 0.92
            needs_rev = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0) or avg_ocr_conf < 0.80
            reason = None
            if avg_ocr_conf < 0.80:
                reason = f"Low OCR confidence ({avg_ocr_conf:.2f}); verify extracted values"
            elif needs_rev:
                reason = "Verify debit/credit/balance columns"

            transactions.append(
                ExtractedTransaction(
                    page_number=page_number,
                    row_index=row_counter,
                    txn_date=txn_date,
                    description_raw=desc,
                    description_masked=mask_sensitive_text(desc, known_names),
                    debit_paise=debit,
                    credit_paise=credit,
                    balance_paise=balance,
                    confidence=round(min(0.96, avg_ocr_conf), 4) if not needs_rev else round(min(0.75, avg_ocr_conf), 4),
                    needs_review=needs_rev,
                    review_reason=reason,
                )
            )
    return transactions


_RE_UTR_REF = re.compile(
    r"\b(?:[A-Z]{4,5}[A-Z0-9]{10,20}|AXI[a-zA-Z0-9]{12,32}|\d{12})\b"
)
_RE_CHEQUE_NO = re.compile(
    r"(?:CHQ|CHEQUE|CTS|CLG)[^\dA-Z]{0,12}(\d{5,8})\b",
    re.IGNORECASE,
)


def _extract_reference_and_cheque(description: str) -> tuple[Optional[str], Optional[str]]:
    """Extract banking reference/UTR and cheque numbers cleanly from raw narration."""
    if not description:
        return None, None
    chq_m = _RE_CHEQUE_NO.search(description)
    cheque_no = chq_m.group(1) if chq_m else None
    ref_no: Optional[str] = None
    for m in _RE_UTR_REF.finditer(description):
        cand = m.group(0)
        # Skip 11-char IFSC codes (handled separately)
        if re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", cand):
            continue
        ref_no = cand
        break
    return ref_no, cheque_no


def _validate_and_reconcile_continuity(
    transactions: list[ExtractedTransaction],
    opening_balance_paise: Optional[int] = None,
) -> None:
    """
    Use deterministic running-balance continuity to:
      1. Verify debit/credit direction against running balance on every row.
      2. Resolve ambiguous single-column debit/credit signs when continuity proves it.
      3. Flag any remaining balance discontinuities so OCR errors never pass silently.
    """
    prev_bal: Optional[int] = opening_balance_paise
    for txn in transactions:
        if txn.balance_paise is None:
            prev_bal = None
            continue
        if prev_bal is not None:
            expected = prev_bal + txn.credit_paise - txn.debit_paise
            if expected == txn.balance_paise:
                txn.direction_verified = True
            else:
                # Check if flipping debit <-> credit resolves continuity exactly
                flipped = prev_bal + txn.debit_paise - txn.credit_paise
                if flipped == txn.balance_paise and (txn.needs_review or txn.debit_paise == 0 or txn.credit_paise == 0):
                    txn.debit_paise, txn.credit_paise = txn.credit_paise, txn.debit_paise
                    txn.direction_verified = True
                    if txn.review_reason and "sign" in txn.review_reason.lower():
                        txn.needs_review = False
                        txn.review_reason = None
                        txn.confidence = max(txn.confidence, 0.90)
                    elif not txn.needs_review:
                        txn.needs_review = True
                        txn.review_reason = "Debit/credit direction auto-aligned to running balance; verify against statement"
                else:
                    txn.needs_review = True
                    txn.direction_verified = False
                    txn.confidence = min(txn.confidence, 0.65)
                    txn.review_reason = (
                        f"Balance continuity discrepancy (expected {expected / 100:.2f}, found {txn.balance_paise / 100:.2f})"
                    )
        prev_bal = txn.balance_paise


def _enrich_extracted_transactions(
    transactions: list[ExtractedTransaction],
    extraction_method: str,
) -> None:
    """Attach channel, financial purpose, classification evidence, reference IDs, and deterministic txn IDs."""
    for txn in transactions:
        raw = txn.description_raw or txn.description_masked
        ref_no, chq_no = _extract_reference_and_cheque(raw)
        cat, channel, purpose, evidence = classify_transaction(raw, txn.debit_paise, txn.credit_paise)
        seed = f"{txn.page_number}|{txn.row_index}|{txn.txn_date or ''}|{txn.debit_paise}|{txn.credit_paise}|{txn.balance_paise}|{raw}"
        digest = hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:10].upper()

        txn.transaction_id = f"TXN-{txn.page_number:03d}-{txn.row_index:04d}-{digest}"
        txn.reference_number = ref_no
        txn.cheque_number = txn.cheque_number or chq_no
        txn.category = cat
        txn.payment_channel = channel
        txn.payment_purpose = purpose
        txn.classification_evidence = evidence
        txn.classification_version = CLASSIFICATION_VERSION
        txn.extraction_method = extraction_method


def _extract_bank_metadata(text: str, bank_name: str) -> BankProfileMetadata:
    acct_match = RE_ACCOUNT_NO.search(text)
    ifsc_match = RE_IFSC.search(text)
    holder_match = RE_HOLDER.search(text)
    branch_match = RE_BRANCH.search(text)
    period_match = RE_PERIOD.search(text)
    type_match = RE_ACCT_TYPE.search(text)
    open_match = RE_OPENING.search(text)
    close_match = RE_CLOSING.search(text)

    acct_raw = re.sub(r"[\s-]", "", acct_match.group(1)) if acct_match else None
    holder = holder_match.group(1).strip().splitlines()[0] if holder_match else None
    branch = branch_match.group(1).strip().splitlines()[0] if branch_match else None
    period = period_match.group(1).strip().splitlines()[0] if period_match else None
    opening_paise = _to_paise(open_match.group(1)) if open_match else None
    closing_paise = _to_paise(close_match.group(1)) if close_match else None

    fields_found = sum(
        1
        for x in [acct_raw, ifsc_match, holder, branch, period, opening_paise is not None, closing_paise is not None]
        if x
    )
    confidence = round(min(0.99, 0.45 + fields_found * 0.08), 4)
    refs = []
    if acct_raw:
        refs.append({"field": "account_number", "page": 1, "confidence": 0.95})
    if ifsc_match:
        refs.append({"field": "ifsc_code", "page": 1, "confidence": 0.96})
    if opening_paise is not None:
        refs.append({"field": "opening_balance", "page": 1, "confidence": 0.94})
    if closing_paise is not None:
        refs.append({"field": "closing_balance", "page": 1, "confidence": 0.94})

    return BankProfileMetadata(
        account_holder=holder,
        bank_name=bank_name,
        branch_name=branch,
        account_number_raw=acct_raw,
        account_number_masked=mask_account_number(acct_raw),
        ifsc_code=ifsc_match.group(1).upper() if ifsc_match else None,
        account_type=type_match.group(1).title() if type_match else "Current",
        statement_period=period,
        currency="INR",
        opening_balance_paise=opening_paise,
        closing_balance_paise=closing_paise,
        confidence=confidence,
        source_references=refs,
        extracted_at=datetime.now(timezone.utc).isoformat(),
    )


def _parse_pipe_or_csv_lines(lines: list[str], page_num: int, known_names: list[str]) -> list[ExtractedTransaction]:
    txns: list[ExtractedTransaction] = []
    row_idx = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if "|" in stripped:
            parts = [p.strip() for p in stripped.split("|")]
            if len(parts) >= 5:
                norm_date = _normalize_date(parts[0])
                if norm_date:
                    row_idx += 1
                    desc = parts[1]
                    debit = _to_paise(parts[2])
                    credit = _to_paise(parts[3])
                    bal = _to_paise(parts[4])
                    needs_review = debit is None or credit is None or bal is None
                    txns.append(
                        ExtractedTransaction(
                            page_number=page_num,
                            row_index=row_idx,
                            txn_date=norm_date,
                            description_raw=desc,
                            description_masked=mask_sensitive_text(desc, known_names),
                            debit_paise=debit or 0,
                            credit_paise=credit or 0,
                            balance_paise=bal,
                            confidence=0.72 if needs_review else 0.96,
                            needs_review=needs_review,
                            review_reason="Invalid numeric amount" if needs_review else None,
                        )
                    )
                    continue

        m = RE_DATE_LINE.match(stripped)
        if m:
            norm_date = _normalize_date(m.group("date"))
            if not norm_date:
                continue
            tokens = m.group("rest").split()
            numeric_tail: list[str] = []
            while tokens and RE_AMOUNT.match(tokens[-1]):
                numeric_tail.insert(0, tokens.pop())
            if len(numeric_tail) >= 2:
                row_idx += 1
                desc = " ".join(tokens).strip() or "Transaction"
                if len(numeric_tail) >= 3:
                    debit = _to_paise(numeric_tail[-3]) or 0
                    credit = _to_paise(numeric_tail[-2]) or 0
                    bal = _to_paise(numeric_tail[-1])
                    conf = 0.93
                    needs_rev = False
                    reason = None
                else:
                    amt = _to_paise(numeric_tail[0]) or 0
                    bal = _to_paise(numeric_tail[1])
                    is_credit = any(kw in desc.upper() for kw in ("CR", "CREDIT", "DEPOSIT", "NEFT IN", "IMPS IN", "SALARY"))
                    debit = 0 if is_credit else amt
                    credit = amt if is_credit else 0
                    conf = 0.68
                    needs_rev = True
                    reason = "Ambiguous debit/credit column; verify sign"

                txns.append(
                    ExtractedTransaction(
                        page_number=page_num,
                        row_index=row_idx,
                        txn_date=norm_date,
                        description_raw=desc,
                        description_masked=mask_sensitive_text(desc, known_names),
                        debit_paise=debit,
                        credit_paise=credit,
                        balance_paise=bal,
                        confidence=conf,
                        needs_review=needs_rev,
                        review_reason=reason,
                    )
                )
    return txns


def _parse_csv_bytes(raw_bytes: bytes) -> tuple[str, list[ExtractedTransaction]]:
    text = raw_bytes.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    txns: list[ExtractedTransaction] = []
    if reader.fieldnames:
        lower_fields = {f.lower().strip(): f for f in reader.fieldnames}
        date_col = lower_fields.get("date") or lower_fields.get("txn date") or lower_fields.get("transaction date")
        desc_col = lower_fields.get("description") or lower_fields.get("narration") or lower_fields.get("particulars")
        debit_col = lower_fields.get("debit") or lower_fields.get("withdrawal")
        credit_col = lower_fields.get("credit") or lower_fields.get("deposit")
        bal_col = lower_fields.get("balance") or lower_fields.get("closing balance")
        if date_col and desc_col:
            for idx, row in enumerate(reader, start=1):
                norm_date = _normalize_date(row.get(date_col, ""))
                desc = (row.get(desc_col) or "").strip()
                debit = _to_paise(row.get(debit_col, "0") or "0")
                credit = _to_paise(row.get(credit_col, "0") or "0")
                bal = _to_paise(row.get(bal_col, "") or "") if bal_col else None
                needs_rev = norm_date is None or debit is None or credit is None
                txns.append(
                    ExtractedTransaction(
                        page_number=1,
                        row_index=idx,
                        txn_date=norm_date,
                        description_raw=desc or "Row",
                        description_masked=mask_sensitive_text(desc or "Row"),
                        debit_paise=debit or 0,
                        credit_paise=credit or 0,
                        balance_paise=bal,
                        confidence=0.70 if needs_rev else 0.97,
                        needs_review=needs_rev,
                        review_reason="Missing or invalid date/amount" if needs_rev else None,
                    )
                )
    return text, txns


def extract_statement(
    file_bytes: bytes,
    filename: str,
    pdf_password: Optional[str] = None,
) -> ExtractionResponse:
    """
    Sandboxed statement extractor.
    - Digital PDFs: PyMuPDF word-coordinate extraction.
    - Scanned PDFs & Images: RapidOCR (PaddleOCR ONNX) -> word boxes -> positioned table extraction.
    - CSV / TXT statements: deterministic parser for digital exports.
    """
    tamper_signals: list[str] = []
    transactions: list[ExtractedTransaction] = []
    full_text_pages: list[str] = []
    structured_pages: list[list[tuple]] = []
    ocr_engine = "pymupdf"
    used_ocr = False
    page_count = 1

    lower_name = filename.lower()
    if lower_name.endswith(".csv"):
        ocr_engine = "csv_parser"
        text, transactions = _parse_csv_bytes(file_bytes)
        full_text_pages = [text]
    elif lower_name.endswith(".txt"):
        ocr_engine = "text_parser"
        text = file_bytes.decode("utf-8", errors="replace")
        full_text_pages = [text]
    elif file_bytes[:4] == b"%PDF" or lower_name.endswith(".pdf"):
        try:
            doc = fitz.open(stream=file_bytes, filetype="pdf")
        except Exception as exc:
            raise ValueError(f"Corrupt or unreadable PDF file: {exc}") from exc

        if doc.is_encrypted:
            if not pdf_password:
                raise PermissionError("PDF_PASSWORD_REQUIRED")
            if not doc.authenticate(pdf_password):
                raise PermissionError("PDF_PASSWORD_INVALID")

        page_count = len(doc)
        if page_count > 500:
            raise ValueError("PDF exceeds sandbox page-count limit (500 pages)")

        meta = doc.metadata or {}
        creator = (meta.get("creator") or "").lower()
        producer = (meta.get("producer") or "").lower()
        if any(tool in creator or tool in producer for tool in ("photoshop", "gimp", "ilovepdf", "smallpdf", "canva")):
            tamper_signals.append(f"PDF metadata anomaly: edited with consumer tool ({meta.get('producer') or meta.get('creator')})")

        for idx, page in enumerate(doc, start=1):
            page_text = page.get_text("text") or ""
            if page_text.strip():
                full_text_pages.append(page_text)
                structured_pages.append(page.get_text("words"))
            else:
                # Scanned page with no text layer: render at ~200 DPI (clamped so wide pages stay sharp) and run RapidOCR
                used_ocr = True
                ocr_engine = "rapidocr_onnx"
                max_dim = max(page.rect.width, page.rect.height, 1.0)
                target_dpi = min(200, max(96, int(2400.0 * 72.0 / max_dim)))
                pix = page.get_pixmap(dpi=target_dpi, colorspace=fitz.csRGB)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                scale_x = page.rect.width / max(1, pix.width)
                scale_y = page.rect.height / max(1, pix.height)
                ocr_txt, ocr_words, avg_conf = _ocr_image_to_words(img, scale_x, scale_y)
                full_text_pages.append(ocr_txt)
                structured_pages.append(ocr_words)
                if not ocr_txt.strip() or avg_conf < 0.80:
                    tamper_signals.append(
                        f"Page {idx} processed via OCR (avg confidence {avg_conf:.2f}); manual verification recommended"
                    )
        doc.close()
    elif lower_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif")):
        used_ocr = True
        ocr_engine = "rapidocr_onnx"
        pil_img = Image.open(io.BytesIO(file_bytes)).convert("RGB")
        # Normalize width to ~600pt virtual coordinate space for positioned parser
        img_arr = np.array(pil_img)
        scale = 600.0 / max(1, pil_img.width)
        ocr_txt, ocr_words, avg_conf = _ocr_image_to_words(img_arr, scale, scale)
        full_text_pages = [ocr_txt]
        structured_pages = [ocr_words]
        if avg_conf < 0.85:
            tamper_signals.append(f"Image OCR confidence ({avg_conf:.2f}); verify extracted rows")
    else:
        ocr_engine = "rapidocr_onnx"
        tamper_signals.append("Unsupported file type; please upload PDF, CSV, TXT, PNG, or JPG")
        full_text_pages = [""]

    joined_text = "\n".join(full_text_pages)
    profile, profile_conf = detect_bank_profile(joined_text)
    metadata = _extract_bank_metadata(joined_text, profile.bank_name)
    known_names = [metadata.account_holder] if metadata.account_holder else []

    if profile.profile_id == "TMB_V1" and structured_pages:
        transactions = _parse_tmb_word_pages(structured_pages, known_names)
        seen_tmb_rows: set[tuple] = set()
        unique_transactions: list[ExtractedTransaction] = []
        for txn in transactions:
            row_key = (
                txn.txn_date,
                txn.description_raw.strip().lower(),
                txn.debit_paise,
                txn.credit_paise,
                txn.balance_paise,
            )
            if row_key in seen_tmb_rows:
                continue
            seen_tmb_rows.add(row_key)
            unique_transactions.append(txn)
        transactions = unique_transactions
        observed_dates = [t.txn_date for t in transactions if t.txn_date]
        if observed_dates:
            first_date, last_date = min(observed_dates), max(observed_dates)
            metadata.statement_period = f"{first_date} to {last_date}"
            metadata.source_references = [ref for ref in metadata.source_references if ref.get("field") != "statement_period"]
            metadata.source_references.append({"field": "statement_period", "page": transactions[0].page_number, "confidence": 0.9})
    elif profile.profile_id == "HDFC_V1" and structured_pages:
        transactions = _parse_hdfc_word_pages(structured_pages, known_names)
    elif profile.profile_id == "CANARA_V1" and structured_pages:
        transactions = _parse_canara_word_pages(structured_pages, known_names)

    # Try universal positioned table parser for SBI, ICICI, Axis, Kotak, Indian Bank, IOB, BOB, OCR'd pages, or if specialized parser yielded 0 rows
    if not transactions and structured_pages:
        transactions = _parse_generic_positioned_pages(structured_pages, known_names, ocr_mode=used_ocr)

    # Smart fallback across other positioned parsers if layout differed from header IFSC
    if not transactions and structured_pages:
        for parser_fn in (_parse_hdfc_word_pages, _parse_canara_word_pages, _parse_tmb_word_pages):
            candidate = parser_fn(structured_pages, known_names)
            if candidate:
                transactions = candidate
                break

    if not transactions:
        for p_idx, p_text in enumerate(full_text_pages, start=1):
            transactions.extend(_parse_pipe_or_csv_lines(p_text.splitlines(), p_idx, known_names))

    # Infer/align opening balance first if omitted, then validate running balance continuity and enrich classification
    if metadata.opening_balance_paise is None and transactions:
        first = transactions[0]
        if first.balance_paise is not None:
            metadata.opening_balance_paise = first.balance_paise - first.credit_paise + first.debit_paise

    if transactions:
        _validate_and_reconcile_continuity(transactions, metadata.opening_balance_paise)
        extraction_method = ocr_engine if used_ocr or ocr_engine != "pymupdf" else f"pymupdf_{profile.profile_id.lower()}"
        _enrich_extracted_transactions(transactions, extraction_method)

    if metadata.closing_balance_paise is None and transactions:
        last = transactions[-1]
        if last.balance_paise is not None:
            metadata.closing_balance_paise = last.balance_paise

    if structured_pages and transactions:
        first, last = transactions[0], transactions[-1]
        if first.balance_paise is not None:
            metadata.opening_balance_paise = first.balance_paise - first.credit_paise + first.debit_paise
        if last.balance_paise is not None:
            metadata.closing_balance_paise = last.balance_paise
        metadata.source_references = [
            ref for ref in metadata.source_references
            if ref.get("field") not in {"opening_balance", "closing_balance"}
        ]
        if first.balance_paise is not None:
            metadata.source_references.append({"field": "opening_balance", "page": first.page_number, "confidence": first.confidence})
        if last.balance_paise is not None:
            metadata.source_references.append({"field": "closing_balance", "page": last.page_number, "confidence": last.confidence})

    if profile_conf < profile.confidence_threshold:
        tamper_signals.append(
            f"Low bank-format match confidence ({profile_conf:.2f}); used {profile.profile_id} and flagged for review"
        )

    needs_review_count = sum(1 for t in transactions if t.needs_review)
    return ExtractionResponse(
        bank_profile_id=profile.profile_id,
        statement_period=metadata.statement_period,
        page_count=page_count,
        ocr_engine=ocr_engine,
        tamper_signals=tamper_signals,
        bank_metadata=metadata,
        transactions=transactions,
        needs_review_count=needs_review_count,
    )
