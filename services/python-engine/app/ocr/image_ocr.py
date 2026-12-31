from __future__ import annotations

from typing import TYPE_CHECKING

import pymupdf as fitz

if TYPE_CHECKING:
    import numpy as np

_OCR_INSTANCE = None


def get_ocr_engine():
    """Lazy-load RapidOCR (ONNX PaddleOCR) once per worker."""
    global _OCR_INSTANCE
    if _OCR_INSTANCE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_INSTANCE = RapidOCR()
    return _OCR_INSTANCE


def classify_page_mode(page: fitz.Page) -> str:
    """
    Stage 1: Classify a PDF page as 'digital', 'hybrid', or 'scanned'.
    Detects hybrid pages where headers/watermarks are digital text while the
    transaction table itself is an embedded scanned image.
    """
    text = (page.get_text("text") or "").strip()
    words = page.get_text("words") or []
    images = page.get_images(full=True) or []
    text_len = len(text)

    if text_len < 20:
        return "scanned"

    if images:
        page_area = max(1.0, float(page.rect.width * page.rect.height))
        large_img_area = 0.0
        for img in images:
            xref = img[0]
            try:
                rects = page.get_image_rects(xref)
                for r in rects:
                    large_img_area += float(r.width * r.height)
            except Exception:
                continue
        coverage = large_img_area / page_area
        # If an image covers >45% of the page AND vector word count is sparse (<35 words),
        # treat the page as hybrid so OCR reads the embedded table image.
        if coverage >= 0.45 and len(words) < 35:
            return "hybrid"

    return "digital"


def preprocess_scan_image(image_rgb: np.ndarray) -> tuple[np.ndarray, float]:
    """
    Stage 2a: OpenCV scan enhancement (deskew + CLAHE contrast + light denoising).
    Returns (enhanced_rgb_image, skew_angle_deg).
    """
    import cv2
    import numpy as np

    gray = cv2.cvtColor(image_rgb, cv2.COLOR_RGB2GRAY)

    # Estimate slight skew angle on inverted binary mask (bounded within +-8 deg)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, thresh = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    angle = 0.0
    if len(coords) > 200:
        # Subsample for speed on high-DPI scans
        if len(coords) > 15_000:
            step = max(1, len(coords) // 15_000)
            coords = coords[::step]
        rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
        raw_angle = float(rect[-1])
        if raw_angle < -45.0:
            raw_angle = 90.0 + raw_angle
        elif raw_angle > 45.0:
            raw_angle = raw_angle - 90.0
        if 0.35 <= abs(raw_angle) <= 8.0:
            angle = raw_angle
            h, w = gray.shape[:2]
            center = (w / 2.0, h / 2.0)
            mat = cv2.getRotationMatrix2D(center, angle, 1.0)
            gray = cv2.warpAffine(
                gray,
                mat,
                (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )

    # CLAHE contrast normalization handles uneven phone/scanner lighting without erasing thin decimals
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    # Mild bilateral filter reduces speckle noise while keeping digit edges crisp
    enhanced = cv2.bilateralFilter(enhanced, d=5, sigmaColor=35, sigmaSpace=35)
    return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB), round(angle, 2)


def _split_box_to_words(box, txt: str, conf: float, scale_x: float, scale_y: float) -> list[tuple]:
    xs = [float(pt[0]) * scale_x for pt in box]
    ys = [float(pt[1]) * scale_y for pt in box]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    parts = txt.split()
    if len(parts) == 1:
        return [(x0, y0, x1, y1, parts[0], 0, 0, conf)]
    total_chars = max(1, sum(len(p) for p in parts) + len(parts) - 1)
    cursor = x0
    span = max(1.0, x1 - x0)
    out: list[tuple] = []
    for idx, part in enumerate(parts):
        pw = span * (len(part) / total_chars)
        px0 = cursor
        px1 = cursor + pw
        out.append((px0, y0, px1, y1, part, 0, idx, conf))
        cursor = px1 + span * (1.0 / total_chars)
    return out


def _detect_grid_rows(image_rgb: np.ndarray) -> list[list[tuple[int, int, int, int]]] | None:
    """
    Stage 2b: Detect horizontal & vertical rule lines for bordered scanned tables.
    Returns rows of cell boxes (x0, y0, x1, y1) if a clean grid (>=3 cols, >=3 rows) is found.
    """
    import cv2
    import numpy as np

    gray = cv2.cvtColor(image_rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    bw = cv2.adaptiveThreshold(~gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -2)

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 35), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 45)))
    horiz = cv2.dilate(cv2.erode(bw, h_kernel, iterations=1), h_kernel, iterations=1)
    vert = cv2.dilate(cv2.erode(bw, v_kernel, iterations=1), v_kernel, iterations=1)

    grid = cv2.add(horiz, vert)
    # Require meaningful line projections rather than noise
    h_proj = (horiz > 0).sum(axis=1)
    v_proj = (vert > 0).sum(axis=0)
    y_hits = np.where(h_proj > w * 0.35)[0]
    x_hits = np.where(v_proj > h * 0.15)[0]

    def _cluster(indices: np.ndarray, gap: int = 8) -> list[int]:
        if len(indices) == 0:
            return []
        groups: list[list[int]] = [[int(indices[0])]]
        for idx in indices[1:]:
            if int(idx) - groups[-1][-1] <= gap:
                groups[-1].append(int(idx))
            else:
                groups.append([int(idx)])
        return [int(sum(g) / len(g)) for g in groups]

    y_lines = _cluster(y_hits, gap=10)
    x_lines = _cluster(x_hits, gap=10)
    if len(y_lines) < 4 or len(x_lines) < 4:
        return None
    # Guard against overly fragmented lines
    if len(y_lines) > 120 or len(x_lines) > 16:
        return None

    rows: list[list[tuple[int, int, int, int]]] = []
    for r_i in range(len(y_lines) - 1):
        y0, y1 = y_lines[r_i], y_lines[r_i + 1]
        if y1 - y0 < 14:
            continue
        cells: list[tuple[int, int, int, int]] = []
        for c_i in range(len(x_lines) - 1):
            x0, x1 = x_lines[c_i], x_lines[c_i + 1]
            if x1 - x0 < 16:
                continue
            cells.append((x0, y0, x1, y1))
        if len(cells) >= 3:
            rows.append(cells)

    del grid
    return rows if len(rows) >= 3 else None


def ocr_image_to_words_and_tables(
    image_rgb: np.ndarray,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    preprocess: bool = True,
) -> tuple[str, list[tuple], list[list[str]], float]:
    """
    Run enhanced RapidOCR on an RGB scan image.
    Returns (plain_text, word_tuples, optional_grid_rows, avg_confidence).
    """
    work_img = image_rgb
    if preprocess and image_rgb.size > 0:
        try:
            work_img, _ = preprocess_scan_image(image_rgb)
        except Exception:
            work_img = image_rgb

    ocr = get_ocr_engine()
    result, _ = ocr(work_img)
    if not result:
        return "", [], [], 0.0

    word_tuples: list[tuple] = []
    confs: list[float] = []
    for box, text, score in result:
        txt = str(text or "").strip()
        if not txt:
            continue
        conf = float(score or 0.0)
        confs.append(conf)
        word_tuples.extend(_split_box_to_words(box, txt, conf, scale_x, scale_y))

    # Build top-to-bottom plain text
    lines_map: dict[int, list[tuple]] = {}
    for w in word_tuples:
        lines_map.setdefault(round(float(w[1]) / 6), []).append(w)
    text_lines = [
        " ".join(str(item[4]) for item in sorted(lw, key=lambda x: float(x[0])))
        for _, lw in sorted(lines_map.items())
    ]

    # If a clean bordered table grid exists, bucket detected OCR tokens strictly inside grid cells
    grid_rows_text: list[list[str]] = []
    try:
        grid_cells = _detect_grid_rows(work_img)
    except Exception:
        grid_cells = None
    if grid_cells:
        raw_boxes = []
        for box, text, score in result:
            txt = str(text or "").strip()
            if not txt:
                continue
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            raw_boxes.append(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, min(xs), txt))
        for cell_row in grid_cells:
            row_vals: list[str] = []
            for cx0, cy0, cx1, cy1 in cell_row:
                hits = [
                    (py, px0, txt)
                    for px, py, px0, txt in raw_boxes
                    if cx0 - 2 <= px <= cx1 + 2 and cy0 - 2 <= py <= cy1 + 2
                ]
                hits.sort(key=lambda it: (round(it[0] / 8), it[1]))
                row_vals.append(" ".join(h[2] for h in hits).strip())
            if any(v for v in row_vals):
                grid_rows_text.append(row_vals)

    avg_conf = sum(confs) / len(confs) if confs else 0.0
    return "\n".join(text_lines), word_tuples, grid_rows_text, avg_conf
