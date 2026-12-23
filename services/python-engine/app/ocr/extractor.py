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
from app.ocr.image_ocr import classify_page_mode, ocr_image_to_words_and_tables
from app.ocr.universal_parser import (
    _ensure_chronological,
    extract_full_document_kv,
    extract_transactions_from_table_lists,
    parse_date_flexible,
    parse_pdf_via_find_tables,
)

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
RE_HOLDER = re.compile(
    r"(?<!Branch\s)(?<!Product\s)(?<!Scheme\s)(?<!Bank\s)(?:Account\s*Holder(?:'?s)?(?:\s*\(s\))?(?:\s*Name)?|Customer\s*Name|Account\s*Title|Account\s*Name)[:\s]+([A-Za-z0-9 .,&'/-]{3,80})",
    re.IGNORECASE,
)
RE_BRANCH = re.compile(r"(?:(?:Account\s+)?Branch(?:\s*Name)?\s*[:\n]+\s*)(?!\(SOL\)|AUTOSWEEP)([A-Za-z0-9 .,'()&-]{3,60})", re.IGNORECASE)
_RE_FROM_TO_PERIOD = re.compile(
    r"From(?:\s*Date)?\s*[:\s]+\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}\s+[A-Za-z]{3}\s+\d{4})\s+To(?:\s*Date)?\s*[:\s]+\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}\s+[A-Za-z]{3}\s+\d{4})",
    re.IGNORECASE,
)
RE_PERIOD = re.compile(
    r"(?:Statement\s*Period|Period)[:\s]+([A-Za-z0-9 /.:-]{6,50})",
    re.IGNORECASE,
)
RE_ACCT_TYPE = re.compile(r"(?:Account\s*Type|Product\s*Name|Scheme)[:\s]+([A-Za-z0-9 /-]{3,40})", re.IGNORECASE)
RE_OPENING = re.compile(
    r"Opening\s*Balance(?:\s*\([^)]*\))?(?:\s*[:\-]\s+|\s+)(?:INR|Rs\.?|₹)?\s*(-?(?:[0-9]{1,3}(?:,[0-9]{2,3})*|[0-9]+)\.\d{2})",
    re.IGNORECASE,
)
RE_CLOSING = re.compile(
    r"Closing\s*Balance(?:\s*\([^)]*\))?(?:\s*[:\-]\s+|\s+)(?:INR|Rs\.?|₹)?\s*(-?(?:[0-9]{1,3}(?:,[0-9]{2,3})*|[0-9]+)\.\d{2})",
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
    pages: list[list[tuple]],
    known_names: list[str],
    opening_balance_paise: Optional[int] = None,
) -> list[ExtractedTransaction]:
    """Parse Canara Bank positioned statements (both Retail/Classic and Corporate TRANS/WITHDRAWS/DEPOSIT)."""
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?[\d,]+\.\d{2}(?:CR|DR)?$", re.IGNORECASE)
    date_re = re.compile(r"^(?:\d{2}-\d{2}-\d{4}|\d{2}-[A-Za-z]{3}-\d{2,4})$")
    template: dict[str, float] = {}
    corp_mode: bool = False
    prev_bal: Optional[int] = opening_balance_paise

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
                corp_mode = False
                template = centers.copy()
                header_line = line_key
                break
            if (
                "trans" in normalized
                and "withdraws" in normalized
                and "deposit" in normalized
                and "balance" in normalized
            ):
                def col_mid_corp(label: str) -> float:
                    tok = next(w for w in line_words if str(w[4]).lower().strip(".:/") == label)
                    return (float(tok[0]) + float(tok[2])) / 2

                centers = {
                    "txn_x": col_mid_corp("trans"),
                    "val_x": col_mid_corp("value") if "value" in normalized else 77.0,
                    "branch_x": col_mid_corp("branch") if "branch" in normalized else 131.0,
                    "chq_x": next(
                        ((float(w[0]) + float(w[2])) / 2 for w in line_words if "chq" in str(w[4]).lower()),
                        190.0,
                    ),
                    "desc_x": col_mid_corp("description") if "description" in normalized else 266.0,
                    "debit": col_mid_corp("withdraws"),
                    "credit": col_mid_corp("deposit"),
                    "balance": col_mid_corp("balance"),
                }
                corp_mode = True
                template = centers.copy()
                header_line = line_key
                break

        if header_line is None and template:
            header_line = min((k for k, _ in ordered), default=-1) - 1
        if header_line is None or not all(k in centers for k in ("debit", "credit", "balance", "branch_x")):
            continue

        if corp_mode:
            date_limit = centers["val_x"] - 10.0
            val_end = centers["branch_x"] - 10.0
            chq_start = centers["branch_x"] + 25.0
            desc_start = min(centers["desc_x"] - 15.0, 255.0)
            desc_end = centers["debit"] - 22.0
            money_min_x = desc_end
            footer_cutoff = 720.0
        else:
            date_limit = 90.0
            val_end = 155.0
            chq_start = 155.0
            desc_start = 240.0
            desc_end = centers["branch_x"] - 15.0
            money_min_x = centers["branch_x"] + 25.0
            footer_cutoff = 770.0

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
            next_y = date_rows[row_idx][2] if row_idx < len(date_rows) else footer_cutoff + 10.0
            amounts: dict[str, int] = {}
            description_words: list[tuple[int, float, str]] = []
            value_date_words: list[tuple[float, str]] = []
            cheque_col_tokens: list[tuple[float, str]] = []

            for cont_key, line_words in ordered:
                if cont_key < line_key - 1:
                    continue
                line_text_u = " ".join(str(w[4]) for w in line_words).upper()
                if any(stop in line_text_u for stop in ("UNLESS THE CONSTITUENT", "END OF STATEMENT", "COMPUTER OUTPUT")):
                    break
                for word in line_words:
                    y = float(word[1])
                    if y < row_y - 4 or y >= next_y - 4 or y >= footer_cutoff:
                        continue
                    x0 = float(word[0])
                    x_mid = (x0 + float(word[2])) / 2
                    token = str(word[4]).strip()

                    if abs(y - row_y) <= 8 and date_limit <= x0 < val_end:
                        value_date_words.append((x0, token))
                    elif abs(y - row_y) <= 8 and chq_start <= x0 < desc_start and re.fullmatch(r"[A-Za-z0-9]{4,20}", token):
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
            balance = amounts.get("balance")
            description = " ".join(tok for _, _, tok in sorted(description_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"

            if corp_mode and (description.upper().startswith("B/F") or "BROUGHT FORWARD" in description.upper()):
                if balance is not None:
                    prev_bal = balance
                continue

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

            # Running-balance delta always determines direction when non-zero ambiguity exists
            if balance is not None and prev_bal is not None and not reversed_column_entry:
                delta = balance - prev_bal
                amt = credit or debit
                if amt > 0 and debit > 0 and credit > 0:
                    if delta == credit - debit:
                        pass
                elif amt > 0:
                    if delta == amt:
                        credit, debit = amt, 0
                    elif delta == -amt:
                        debit, credit = amt, 0

            needs_review = reversed_column_entry or balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0)
            review_reason = (
                "Negative column reversal entry auto-reconciled to opposite side; verify against statement"
                if reversed_column_entry
                else ("Verify amount or closing balance extracted from Canara Bank statement" if needs_review else None)
            )
            if balance is not None:
                prev_bal = balance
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
                    confidence=0.92 if reversed_column_entry else (0.98 if not needs_review else 0.65),
                    needs_review=needs_review,
                    review_reason=review_reason,
                )
            )
    return transactions


def _parse_kvb_word_pages(
    pages: list[list[tuple]],
    known_names: list[str],
    opening_balance_paise: Optional[int] = None,
) -> list[ExtractedTransaction]:
    """Parse Karur Vysya Bank (KVB) positioned columns using running-balance delta for direction."""
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?[\d,]+\.\d{2}(?:CR|DR)?$", re.IGNORECASE)
    date_re = re.compile(r"^\d{2}-\d{2}-\d{4}$")
    template: dict[str, float] = {}
    prev_bal: Optional[int] = opening_balance_paise
    row_counter = 0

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
                "description" in normalized
                and "debit" in normalized
                and "credit" in normalized
                and "balance" in normalized
                and ("transaction" in normalized or "branch" in normalized)
            ):
                def col_mid(label: str) -> float:
                    tok = next(w for w in line_words if str(w[4]).lower().strip(".:/") == label)
                    return (float(tok[0]) + float(tok[2])) / 2

                centers = {
                    "debit": col_mid("debit"),
                    "credit": col_mid("credit"),
                    "balance": col_mid("balance"),
                    "desc_x": col_mid("description"),
                    "branch_x": col_mid("branch") if "branch" in normalized else 170.0,
                    "chq_x": col_mid("cheque") if "cheque" in normalized else 210.0,
                }
                template = centers.copy()
                header_line = line_key
                break

        if header_line is None and template:
            header_line = min((k for k, _ in ordered), default=-1) - 1
        if header_line is None or not all(k in centers for k in ("debit", "credit", "balance")):
            continue

        date_limit = 95.0
        val_start = 105.0
        val_end = centers["branch_x"] - 10.0
        desc_start = min(260.0, centers["desc_x"] - 25.0)
        desc_end = centers["debit"] - 35.0
        money_min_x = desc_end

        date_rows: list[tuple[int, str, float]] = []
        for line_key, line_words in ordered:
            if line_key <= header_line:
                continue
            sorted_lw = sorted(line_words, key=lambda w: float(w[0]))
            dw = next((w for w in sorted_lw if float(w[0]) < date_limit and date_re.fullmatch(str(w[4]))), None)
            if dw:
                nd = _normalize_date(str(dw[4]))
                if nd:
                    date_rows.append((line_key, nd, float(dw[1])))

        for idx, (line_key, txn_date, row_y) in enumerate(date_rows):
            next_y = date_rows[idx + 1][2] if idx + 1 < len(date_rows) else 790.0
            amounts: dict[str, int] = {}
            single_amt_cand: list[tuple[float, int]] = []
            desc_words: list[tuple[int, float, str]] = []
            val_words: list[tuple[float, str]] = []
            chq_words: list[tuple[float, str]] = []

            for cont_key, line_words in ordered:
                if cont_key < line_key - 1:
                    continue
                line_text_u = " ".join(str(w[4]) for w in line_words).upper()
                if "NOTE :- THIS IS A COMPUTER GENERATED" in line_text_u or line_text_u.startswith("PAGE NO."):
                    break
                for word in line_words:
                    y = float(word[1])
                    if y < row_y - 4 or y >= next_y - 4 or y >= 785:
                        continue
                    x0 = float(word[0])
                    x_mid = (x0 + float(word[2])) / 2
                    tok = str(word[4]).strip()
                    if abs(y - row_y) <= 7 and val_start <= x0 < val_end and date_re.fullmatch(tok):
                        val_words.append((x0, tok))
                    elif abs(y - row_y) <= 7 and centers["branch_x"] + 20.0 <= x0 < desc_start and re.fullmatch(r"\d{4,16}", tok):
                        chq_words.append((x0, tok))
                    elif abs(y - row_y) <= 7 and x_mid >= money_min_x and money_re.fullmatch(tok):
                        col = min(("debit", "credit", "balance"), key=lambda name: abs(x_mid - centers[name]))
                        val = _to_paise(tok)
                        if val is not None:
                            amounts[col] = val
                            if col in ("debit", "credit"):
                                single_amt_cand.append((x_mid, val))
                    elif desc_start <= x0 < desc_end:
                        desc_words.append((cont_key, x0, tok))

            balance = amounts.get("balance")
            debit = amounts.get("debit", 0)
            credit = amounts.get("credit", 0)
            amt = credit or debit

            # Ground-truth rule: Direction MUST always come from running-balance delta when available
            direction_verified = False
            if balance is not None and prev_bal is not None and amt > 0 and not (debit > 0 and credit > 0):
                delta = balance - prev_bal
                if delta == amt:
                    credit, debit = amt, 0
                    direction_verified = True
                elif delta == -amt:
                    debit, credit = amt, 0
                    direction_verified = True

            row_counter += 1
            desc = " ".join(t for _, _, t in sorted(desc_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"
            value_date = _normalize_date(" ".join(t for _, t in sorted(val_words))) if val_words else None
            cheque_no = "".join(t for _, t in sorted(chq_words)) if chq_words else None

            needs_rev = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0) or (prev_bal is not None and not direction_verified)
            reason = "Balance continuity or amount mismatch; verify against KVB statement" if needs_rev else None
            if balance is not None:
                prev_bal = balance

            transactions.append(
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
                    confidence=0.98 if not needs_rev else 0.72,
                    needs_review=needs_rev,
                    direction_verified=direction_verified,
                    review_reason=reason,
                )
            )
    return transactions


def _parse_axis_table_pages(
    file_bytes: bytes,
    known_names: list[str],
    opening_balance_paise: Optional[int] = None,
) -> list[ExtractedTransaction]:
    """Parse Axis Bank bordered table PDFs accurately via PyMuPDF find_tables()."""
    transactions: list[ExtractedTransaction] = []
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    prev_bal: Optional[int] = opening_balance_paise
    row_counter = 0

    try:
        for page_number, page in enumerate(doc, start=1):
            tabs = page.find_tables()
            if not tabs or not tabs.tables:
                continue
            for table in tabs.tables:
                rows = table.extract()
                if not rows:
                    continue
                for row in rows:
                    if not row or len(row) < 7:
                        continue
                    c_date = (row[1] or "").strip()
                    txn_date = _normalize_date(c_date)
                    if not txn_date:
                        continue
                    c_vdate = (row[2] or "").strip()
                    value_date = _normalize_date(c_vdate)
                    desc = " ".join(str(row[3] or "").split())
                    if any(m in desc.upper() for m in ("OPENING BALANCE", "CLOSING BALANCE")):
                        bal_skip = _to_paise(str(row[6] or ""))
                        if bal_skip is not None:
                            prev_bal = bal_skip
                        continue
                    amt = _to_paise(str(row[4] or ""))
                    dc = str(row[5] or "").strip().upper()
                    balance = _to_paise(str(row[6] or ""))
                    chq = str(row[7] or "").strip() if len(row) > 7 else ""
                    cheque_no = chq if chq and re.fullmatch(r"[A-Za-z0-9]{4,20}", chq) else None
                    if amt is None:
                        continue

                    debit = amt if dc == "DR" else 0
                    credit = amt if dc == "CR" else 0
                    direction_verified = False
                    if balance is not None and prev_bal is not None:
                        delta = balance - prev_bal
                        if delta == amt:
                            credit, debit = amt, 0
                            direction_verified = True
                        elif delta == -amt:
                            debit, credit = amt, 0
                            direction_verified = True

                    row_counter += 1
                    needs_rev = balance is None or (debit == 0 and credit == 0) or (debit > 0 and credit > 0) or (prev_bal is not None and not direction_verified)
                    reason = "Axis balance continuity or DR/CR mismatch; verify row" if needs_rev else None
                    if balance is not None:
                        prev_bal = balance

                    transactions.append(
                        ExtractedTransaction(
                            page_number=page_number,
                            row_index=row_counter,
                            txn_date=txn_date,
                            value_date=value_date,
                            cheque_number=cheque_no,
                            description_raw=desc or "Transaction",
                            description_masked=mask_sensitive_text(desc or "Transaction", known_names),
                            debit_paise=debit,
                            credit_paise=credit,
                            balance_paise=balance,
                            confidence=0.98 if not needs_rev else 0.72,
                            needs_review=needs_rev,
                            direction_verified=direction_verified,
                            review_reason=reason,
                        )
                    )
    finally:
        doc.close()
    return transactions


def _parse_icici_od_word_pages(
    pages: list[list[tuple]], known_names: list[str]
) -> list[ExtractedTransaction]:
    """
    Parse ICICI 'Detailed Statement' layout (82+ pages) where decimals wrap across lines
    (e.g. '14,10,000' + '.00' and '19,92,262' + '.23') and Value Date wraps years.
    Uses the non-wrapping Txn Date column (dd/Mon/yyyy) as anchor.
    """
    re_dmy = re.compile(r"^\d{2}/[A-Za-z]{3}/\d{4}$")
    transactions: list[ExtractedTransaction] = []
    # Check if document matches ICICI Detailed Statement layout first
    sample_hits = 0
    for words in pages[:3]:
        for w in words:
            if re_dmy.fullmatch(str(w[4]).strip()) and 165 <= float(w[0]) <= 200:
                sample_hits += 1
    if sample_hits < 2:
        return []

    def _join_wrapped_money(toks: list[tuple[float, float, str]]) -> Optional[int]:
        if not toks:
            return None
        joined = "".join(t for _, _, t in sorted(toks, key=lambda x: (round(x[0] / 3), x[1]))).strip()
        if not joined or joined in {"-", "--"}:
            return 0
        # Handle "14,10,000.00" or "14,10,000 .00" or "3,44,236. 00"
        joined = re.sub(r"\s+", "", joined)
        if not re.fullmatch(r"-?[\d,]+(?:\.\d{1,2})?", joined):
            return None
        return _to_paise(joined)

    row_counter = 0
    # Infer column X boundaries dynamically from header words if present
    x_dr = 396.0
    x_cr = 433.0
    x_bal = 470.0
    x_rem = 315.0

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        anchors: list[tuple[float, str]] = []
        for w in words:
            tok = str(w[4]).strip()
            x0 = float(w[0])
            if re_dmy.fullmatch(tok) and 165 <= x0 <= 200:
                parsed = parse_date_flexible(tok)
                if parsed:
                    anchors.append((float(w[1]), parsed))
        if not anchors:
            continue
        anchors.sort(key=lambda item: item[0])
        page_bottom = max((float(w[3]) for w in words), default=820.0) + 12.0

        for idx, (row_y, txn_date) in enumerate(anchors):
            next_y = anchors[idx + 1][0] if idx + 1 < len(anchors) else min(page_bottom, 810.0)
            rem_toks: list[tuple[float, float, str]] = []
            dr_toks: list[tuple[float, float, str]] = []
            cr_toks: list[tuple[float, float, str]] = []
            bal_toks: list[tuple[float, float, str]] = []

            for w in words:
                y = float(w[1])
                if y < row_y - 3 or y >= next_y - 2 or y >= 808.0:
                    continue
                x0 = float(w[0])
                tok = str(w[4]).strip()
                if x0 >= x_bal and x0 <= 525.0 and (tok == "-" or tok.startswith(".") or any(c.isdigit() for c in tok)):
                    bal_toks.append((y, x0, tok))
                elif x_cr <= x0 < x_bal and (tok.startswith(".") or any(c.isdigit() for c in tok) or tok == "-"):
                    cr_toks.append((y, x0, tok))
                elif x_dr <= x0 < x_cr and (tok.startswith(".") or any(c.isdigit() for c in tok) or tok == "-"):
                    dr_toks.append((y, x0, tok))
                elif x_rem <= x0 < x_dr:
                    rem_toks.append((y, x0, tok))

            bal = _join_wrapped_money(bal_toks)
            dr = _join_wrapped_money(dr_toks) or 0
            cr = _join_wrapped_money(cr_toks) or 0
            if bal is None or (dr == 0 and cr == 0):
                continue

            desc = " ".join(t for _, _, t in sorted(rem_toks, key=lambda item: (round(item[0] / 3), item[1]))).strip() or "Transaction"
            # Collapse line-wrapped narration tokens inside ICICI OD remarks
            row_counter += 1
            transactions.append(
                ExtractedTransaction(
                    page_number=page_number,
                    row_index=row_counter,
                    txn_date=txn_date,
                    description_raw=desc,
                    description_masked=mask_sensitive_text(desc, known_names),
                    debit_paise=abs(dr),
                    credit_paise=abs(cr),
                    balance_paise=bal,
                    confidence=0.98,
                    needs_review=False,
                    review_reason=None,
                )
            )
    return _ensure_chronological(transactions)


def _parse_generic_positioned_pages(
    pages: list[list[tuple]],
    known_names: list[str],
    ocr_mode: bool = False,
    template_hint: Optional[dict[str, float]] = None,
) -> list[ExtractedTransaction]:
    """
    Universal positioned table extractor for SBI, ICICI, Axis, Kotak, Indian Bank, IOB,
    Bank of Baroda, and OCR'd scanned statements.
    Supports arbitrary page heights (A4, Legal, h=1200..1900) and multi-word dates.
    """
    transactions: list[ExtractedTransaction] = []
    money_re = re.compile(r"^-?(?:₹|Rs\.?)?[\d,]+\.\d{2}(?:CR|DR)?$|^\([\d,]+\.\d{2}\)$", re.IGNORECASE)
    template: dict[str, float] = dict(template_hint) if template_hint else {}
    row_counter = 0

    for page_number, words in enumerate(pages, start=1):
        if not words:
            continue
        page_bottom = max((float(w[3]) for w in words), default=820.0) + 12.0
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
            left_words = [w for w in lw_sorted if float(w[0]) < date_limit]
            nd: Optional[str] = None
            row_y_val: Optional[float] = None
            # Single-token dates (e.g. 01/06/2025, 01/Jun/2025, 2025-06-01)
            for dw in left_words:
                cand = _normalize_date(str(dw[4])) or parse_date_flexible(str(dw[4]))
                if cand:
                    nd = cand
                    row_y_val = float(dw[1])
                    break
            # Multi-token dates (e.g. "05 Dec 2025", "Jan 02 2026", "01 Jun '25")
            if not nd and len(left_words) >= 2:
                joined_left = " ".join(str(w[4]) for w in left_words[:4])
                cand = parse_date_flexible(joined_left)
                if cand:
                    nd = cand
                    row_y_val = float(left_words[0][1])
            if nd and row_y_val is not None:
                date_rows.append((line_key, nd, row_y_val))

        for idx, (line_key, txn_date, row_y) in enumerate(date_rows):
            prev_row_y = date_rows[idx - 1][2] if idx > 0 else 0.0
            next_y = date_rows[idx + 1][2] if idx + 1 < len(date_rows) else page_bottom
            y_lo_pass1 = max(row_y - (8 if ocr_mode else 4), prev_row_y + 3 if idx > 0 else 0.0)
            y_lo_pass2 = max(row_y - 10, prev_row_y + 5 if idx > 0 else 0.0)
            values: dict[str, int] = {}
            desc_words: list[tuple[int, float, str]] = []
            row_confs: list[float] = []
            row_tags: list[str] = []

            for cont_key, line_words in ordered:
                line_text_u = " ".join(str(w[4]) for w in line_words).upper()
                if any(ftr in line_text_u for ftr in ("END OF STATEMENT", "UNLESS THE CONSTITUENT", "STATEMENT SUMMARY")):
                    continue
                for word in line_words:
                    y = float(word[1])
                    if y < y_lo_pass1 or y >= next_y - 4:
                        continue
                    x0 = float(word[0])
                    x_mid = (x0 + float(word[2])) / 2
                    tok = str(word[4]).strip()
                    # Only RapidOCR word tuples store OCR confidence in index 7; PyMuPDF stores integer word_no!
                    if ocr_mode and len(word) >= 8 and isinstance(word[7], (int, float)):
                        conf_v = float(word[7])
                        if 0.0 <= conf_v <= 1.0:
                            row_confs.append(conf_v)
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

            # Second pass for wrapped debit/credit/balance cells (e.g. IOB multi-line rows where
            # the amount sits 5-18pt above or below the date line, never crossing into prev row)
            if "balance" not in values or (values.get("debit", 0) == 0 and values.get("credit", 0) == 0 and values.get("amount", 0) == 0):
                for cont_key, line_words in ordered:
                    for word in line_words:
                        y = float(word[1])
                        if y < y_lo_pass2 or y >= next_y - 4:
                            continue
                        x0 = float(word[0])
                        x_mid = (x0 + float(word[2])) / 2
                        tok = str(word[4]).strip()
                        if x_mid >= desc_end and money_re.fullmatch(tok):
                            col = min(money_cols, key=lambda name: abs(x_mid - centers[name]))
                            val = _to_paise(tok)
                            if val is not None and (col not in values or values[col] == 0):
                                values[col] = val
                        elif tok.upper() in {"CR", "DR"} and x_mid >= desc_end and tok.upper() not in row_tags:
                            row_tags.append(tok.upper())

            if not values:
                continue
            desc = " ".join(t for _, _, t in sorted(desc_words, key=lambda item: (item[0], item[1]))).strip() or "Transaction"
            desc_u = desc.upper()
            no_amt = values.get("debit", 0) == 0 and values.get("credit", 0) == 0 and values.get("amount", 0) == 0
            if (
                any(m in desc_u for m in ("OPENING BALANCE", "CLOSING BALANCE", "BROUGHT FORWARD", "CARRIED FORWARD", "TOTAL"))
                or bool(re.fullmatch(r"B\s*/\s*F\.{0,3}", desc_u.strip()))
                or (no_amt and bool(re.search(r"(?<![A-Za-z])B\s*/\s*F(?![A-Za-z])", desc_u)))
            ):
                continue
            row_counter += 1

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
            if balance is not None and balance > 0 and "DR" in row_tags and "CR" not in row_tags:
                balance = -balance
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
    return _ensure_chronological(transactions)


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
                if (
                    txn.needs_review
                    and txn.review_reason
                    and txn.review_reason.startswith("Verify debit/credit/balance")
                    and (txn.debit_paise == 0 or txn.credit_paise == 0)
                    and (txn.debit_paise > 0 or txn.credit_paise > 0)
                ):
                    txn.needs_review = False
                    txn.review_reason = None
                    txn.confidence = max(txn.confidence, 0.96)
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
    from_to_match = _RE_FROM_TO_PERIOD.search(text)
    period_match = RE_PERIOD.search(text)
    type_match = RE_ACCT_TYPE.search(text)
    open_match = RE_OPENING.search(text)
    close_match = RE_CLOSING.search(text)

    acct_raw = re.sub(r"[\s-]", "", acct_match.group(1)) if acct_match else None
    holder = holder_match.group(1).strip().splitlines()[0].strip() if holder_match else None
    if holder:
        holder = re.sub(r"^(?:Messrs\.?\s+)", "", holder, flags=re.IGNORECASE).strip()
    if not holder:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines[:15]):
            if "JOINT HOLDER" in ln.upper() and idx > 0:
                cand = lines[idx - 1].strip()
                if len(cand) >= 4 and "STATEMENT" not in cand.upper():
                    holder = cand
                    break

    branch = branch_match.group(1).strip().splitlines()[0].strip() if branch_match else None
    if branch and (branch.upper() in {"NAME", "CODE", "SOL"} or "AUTOSWEEP" in branch.upper() or "LINKED" in branch.upper()):
        branch = None
    if not branch:
        m_sol = re.search(r"\b([A-Z][A-Z .,'&-]{4,40}\(\d{4}\))", text)
        if m_sol:
            branch = " ".join(m_sol.group(1).split())

    period: Optional[str] = None
    if from_to_match:
        period = f"{from_to_match.group(1).strip()} to {from_to_match.group(2).strip()}"
    elif period_match:
        period = period_match.group(1).strip().splitlines()[0].strip()

    opening_paise = _to_paise(open_match.group(1)) if open_match else None
    closing_paise = _to_paise(close_match.group(1)) if close_match else None

    acct_type = type_match.group(1).strip() if type_match else None
    upper_text = text.upper()
    if acct_type:
        if any(tok in acct_type.upper() for tok in ("OD", "OCC", "OVERDRAFT")):
            acct_type = acct_type.upper()
        else:
            acct_type = acct_type.title()
    elif (opening_paise is not None and opening_paise < 0) or (
        "DEBIT INTEREST" in upper_text or "OVERLINE" in upper_text
    ):
        acct_type = "OD/CC"
    else:
        acct_type = "Current"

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
        account_type=acct_type,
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
    ocr_pages: list[int] = []
    ocr_grid_tables: list[tuple[int, list[list[str | None]]]] = []
    ocr_engine = "pymupdf"
    used_ocr = False
    is_pdf = False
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
        is_pdf = True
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
            mode = classify_page_mode(page)
            if mode == "digital":
                full_text_pages.append(page.get_text("text") or "")
                structured_pages.append(page.get_text("words"))
            else:
                # Scanned or hybrid page (e.g. header text + embedded scanned table image)
                used_ocr = True
                ocr_engine = "rapidocr_onnx_hybrid" if any(m for m in full_text_pages if m.strip()) else "rapidocr_onnx"
                ocr_pages.append(idx)
                max_dim = max(page.rect.width, page.rect.height, 1.0)
                target_dpi = min(240, max(120, int(2400.0 * 72.0 / max_dim)))
                pix = page.get_pixmap(dpi=target_dpi, colorspace=fitz.csRGB)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                scale_x = page.rect.width / max(1, pix.width)
                scale_y = page.rect.height / max(1, pix.height)
                ocr_txt, ocr_words, grid_rows, avg_conf = ocr_image_to_words_and_tables(img, scale_x, scale_y, preprocess=True)
                full_text_pages.append(ocr_txt)
                structured_pages.append(ocr_words)
                if grid_rows:
                    ocr_grid_tables.append((idx, grid_rows))
                if not ocr_txt.strip() or avg_conf < 0.80:
                    tamper_signals.append(
                        f"Page {idx} ({mode}) processed via OCR (avg confidence {avg_conf:.2f}); manual verification recommended"
                    )
        doc.close()
    elif lower_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif")):
        used_ocr = True
        ocr_engine = "rapidocr_onnx"
        ocr_pages.append(1)
        pil_img = Image.open(io.BytesIO(file_bytes)).convert("RGB")
        img_arr = np.array(pil_img)
        scale = 600.0 / max(1, pil_img.width)
        ocr_txt, ocr_words, grid_rows, avg_conf = ocr_image_to_words_and_tables(img_arr, scale, scale, preprocess=True)
        full_text_pages = [ocr_txt]
        structured_pages = [ocr_words]
        if grid_rows:
            ocr_grid_tables.append((1, grid_rows))
        if avg_conf < 0.85:
            tamper_signals.append(f"Image OCR confidence ({avg_conf:.2f}); verify extracted rows")
    else:
        ocr_engine = "rapidocr_onnx"
        tamper_signals.append("Unsupported file type; please upload PDF, CSV, TXT, PNG, or JPG")
        full_text_pages = [""]

    joined_text = "\n".join(full_text_pages)
    profile, profile_conf = detect_bank_profile(joined_text)
    metadata = _extract_bank_metadata(joined_text, profile.bank_name)
    extra_kv = extract_full_document_kv(joined_text)
    metadata.od_limit_paise = extra_kv["od_limit_paise"]  # type: ignore[assignment]
    metadata.drawing_power_paise = extra_kv["drawing_power_paise"]  # type: ignore[assignment]
    metadata.interest_rate_pct = extra_kv["interest_rate_pct"]  # type: ignore[assignment]
    metadata.micr_code = extra_kv["micr_code"]  # type: ignore[assignment]
    metadata.customer_id = extra_kv["customer_id"]  # type: ignore[assignment]
    metadata.raw_header_kv = extra_kv["raw_header_kv"]  # type: ignore[assignment]
    known_names = [metadata.account_holder] if metadata.account_holder else []

    def _candidate_score(txns: list[ExtractedTransaction]) -> tuple[int, int, int, int]:
        if not txns:
            return (0, 0, -999999, 0)
        # Count contiguous exact running-balance matches (higher is better)
        verified = 0
        prev_b: Optional[int] = None
        for t in txns:
            if t.balance_paise is not None and prev_b is not None:
                if prev_b + t.credit_paise - t.debit_paise == t.balance_paise:
                    verified += 1
            prev_b = t.balance_paise
        rev_cnt = sum(1 for t in txns if t.needs_review)
        # Prefer high continuity ratio, fewest unverified rows, then more rows
        ratio = int(round(1000 * verified / max(1, len(txns) - 1)))
        return (1 if verified > 0 or len(txns) == 1 else 0, ratio, -rev_cnt, len(txns))

    # 1. Try specialized high-speed coordinate/table parsers for known profiles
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
        transactions = _parse_canara_word_pages(structured_pages, known_names, metadata.opening_balance_paise)
    elif profile.profile_id == "KVB_V1" and structured_pages:
        transactions = _parse_kvb_word_pages(structured_pages, known_names, metadata.opening_balance_paise)
    elif profile.profile_id == "AXIS_V1" and not used_ocr and is_pdf:
        transactions = _parse_axis_table_pages(file_bytes, known_names, metadata.opening_balance_paise)
    elif profile.profile_id == "ICICI_V1" and not used_ocr and structured_pages:
        transactions = _parse_icici_od_word_pages(structured_pages, known_names)
        if transactions:
            ocr_engine = "pymupdf_icici_detailed"

    # 1.5 If PDF is large / multi-page and has a non-specialized profile, try ultra-fast positioned
    #     word parser FIRST (takes <1s for 90+ pages vs 50-150s in find_tables). If it achieves
    #     perfect continuity (0 flagged rows), skip expensive find_tables() entirely!
    _fast_candidate: list[ExtractedTransaction] = []
    if is_pdf and not used_ocr and not transactions and structured_pages:
        pos_fast = _parse_generic_positioned_pages(structured_pages, known_names, ocr_mode=False)
        if pos_fast:
            test_open = metadata.opening_balance_paise
            if test_open is None and pos_fast[0].balance_paise is not None:
                test_open = pos_fast[0].balance_paise - pos_fast[0].credit_paise + pos_fast[0].debit_paise
            _validate_and_reconcile_continuity(pos_fast, test_open)
            pos_revs = sum(1 for t in pos_fast if t.needs_review)
            if len(pos_fast) >= 10 and pos_revs == 0:
                transactions = pos_fast
                ocr_engine = "pymupdf_positioned"
            else:
                # Keep as candidate in case find_tables() performs worse (e.g. IndusInd/IDBI)
                _fast_candidate = pos_fast

    # 2. Universal PyMuPDF find_tables() engine for all other Indian banks (BOI, CUB, ICICI, IDBI,
    #    IDFC, Indian Bank, IndusInd, IOB, Kotak, PNB, SBI, SCB, Union, Yes) OR when a specialized
    #    parser returned 0 rows / significant continuity issues (e.g. KVB current vs KVB OD layout).
    if is_pdf and (
        not transactions
        or (sum(1 for t in transactions if t.needs_review) > max(4, int(len(transactions) * 0.05)))
    ):
        uni_txns = parse_pdf_via_find_tables(
            file_bytes,
            known_names,
            opening_balance_paise=metadata.opening_balance_paise,
            skip_pages=set(ocr_pages),
            pdf_password=pdf_password,
        )
        if _candidate_score(uni_txns) > _candidate_score(transactions):
            transactions = uni_txns
            if ocr_engine == "pymupdf":
                ocr_engine = "pymupdf_universal_tables"

    if _fast_candidate and _candidate_score(_fast_candidate) > _candidate_score(transactions):
        transactions = _fast_candidate
        if ocr_engine in {"pymupdf", "pymupdf_universal_tables"}:
            ocr_engine = "pymupdf_positioned"

    # 3. Scanned / Hybrid OCR merge: extract OCR pages via OpenCV grid tables (or positioned words)
    #    and merge in page order so hybrid PDFs (e.g. CUB OD p6-9, HDFC Current p13-19) keep ALL pages!
    if ocr_pages and transactions:
        existing_pages = {t.page_number for t in transactions}
        missing_ocr_pages = [p for p in ocr_pages if p not in existing_pages]
        if missing_ocr_pages:
            ocr_extras: list[ExtractedTransaction] = []
            missing_grids = [(p, g) for p, g in ocr_grid_tables if p in missing_ocr_pages]
            if missing_grids:
                ocr_extras.extend(extract_transactions_from_table_lists(missing_grids, known_names))
            covered_by_grid = {t.page_number for t in ocr_extras}
            still_missing = [p for p in missing_ocr_pages if p not in covered_by_grid]
            if still_missing:
                # Derive column X-center template from nearest digital page so headerless scans align
                tpl_hint: Optional[dict[str, float]] = None
                for dig_idx, dig_words in enumerate(structured_pages, start=1):
                    if dig_idx in ocr_pages or not dig_words:
                        continue
                    lines_map: dict[int, list[tuple]] = {}
                    for w in dig_words:
                        lines_map.setdefault(round(float(w[1]) / 4), []).append(w)
                    for _, lw in sorted(lines_map.items()):
                        norm = [str(w[4]).lower().strip(".:/-") for w in lw]
                        if (
                            any(k in {"date", "txn", "tran", "transaction"} for k in norm)
                            and any(k in {"balance", "closing"} for k in norm)
                            and any(k in {"debit", "withdrawal", "withdrawals", "credit", "deposit", "deposits", "amount"} for k in norm)
                        ):
                            def _fx(cands: tuple[str, ...]) -> Optional[float]:
                                for w in lw:
                                    if str(w[4]).lower().strip(".:/-") in cands:
                                        return (float(w[0]) + float(w[2])) / 2
                                return None
                            cd = _fx(("date", "txn", "tran", "transaction"))
                            cb = _fx(("balance", "closing"))
                            cdr = _fx(("debit", "withdrawal", "withdrawals", "dr"))
                            ccr = _fx(("credit", "deposit", "deposits", "cr"))
                            cam = _fx(("amount", "amt"))
                            cds = _fx(("description", "narration", "particulars", "remarks", "details"))
                            if cd is not None and cb is not None and ((cdr is not None and ccr is not None) or cam is not None):
                                tpl_hint = {"date": cd, "balance": cb}
                                if cds is not None:
                                    tpl_hint["desc"] = cds
                                if cdr is not None and ccr is not None:
                                    tpl_hint["debit"] = cdr
                                    tpl_hint["credit"] = ccr
                                elif cam is not None:
                                    tpl_hint["amount"] = cam
                                break
                    if tpl_hint:
                        break
                sparse_pages = [
                    structured_pages[p - 1] if p in still_missing else []
                    for p in range(1, len(structured_pages) + 1)
                ]
                ocr_extras.extend(
                    _parse_generic_positioned_pages(sparse_pages, known_names, ocr_mode=True, template_hint=tpl_hint)
                )
            if ocr_extras:
                transactions = sorted(
                    transactions + ocr_extras,
                    key=lambda t: (t.page_number, t.row_index),
                )
                for new_idx, t in enumerate(transactions, start=1):
                    t.row_index = new_idx

    # 4. Pure-scanned OCR grid tables (if OpenCV detected bordered grid rows on OCR pages)
    if not transactions and ocr_grid_tables:
        grid_txns = extract_transactions_from_table_lists(ocr_grid_tables, known_names, metadata.opening_balance_paise)
        if grid_txns:
            transactions = grid_txns

    # 4. Universal positioned word fallback (handles borderless scans & OCR'd pages)
    if not transactions and structured_pages:
        transactions = _parse_generic_positioned_pages(structured_pages, known_names, ocr_mode=used_ocr)

    # 5. Smart fallback across specialized positioned parsers if layout differed from header
    if not transactions and structured_pages:
        for parser_fn in (_parse_hdfc_word_pages, _parse_canara_word_pages, _parse_kvb_word_pages, _parse_tmb_word_pages):
            candidate = parser_fn(structured_pages, known_names)
            if candidate:
                transactions = candidate
                break

    if not transactions:
        for p_idx, p_text in enumerate(full_text_pages, start=1):
            transactions.extend(_parse_pipe_or_csv_lines(p_text.splitlines(), p_idx, known_names))

    # Infer/align opening balance first if omitted or polarity-reversed (e.g. "Dr." OD headers)
    if transactions and transactions[0].balance_paise is not None:
        implied_open = transactions[0].balance_paise - transactions[0].credit_paise + transactions[0].debit_paise
        if metadata.opening_balance_paise is None:
            metadata.opening_balance_paise = implied_open
        elif abs(metadata.opening_balance_paise) == abs(implied_open) and metadata.opening_balance_paise != implied_open:
            metadata.opening_balance_paise = implied_open
        elif transactions[0].direction_verified and len(transactions) >= 2:
            # Verify whether implied_open differs due to reverse-chronological sorting or summary-header offset
            if metadata.opening_balance_paise != implied_open and ocr_engine == "pymupdf_universal_tables":
                metadata.opening_balance_paise = implied_open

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
        ocr_pages=ocr_pages,
        tamper_signals=tamper_signals,
        bank_metadata=metadata,
        transactions=transactions,
        needs_review_count=needs_review_count,
    )
