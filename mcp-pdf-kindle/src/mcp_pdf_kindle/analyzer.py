"""Stratified frequency-based PDF analyzer, TOC extractor, and content sampler."""

from __future__ import annotations

import shutil
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pymupdf
import pytesseract
from PIL import Image

from .layout_vision import (
    detect_dark_borders,
    estimate_skew_angle,
    find_central_valley_x,
)
from .models import (
    ChapterEntry,
    ContentDensity,
    DocumentType,
    LayoutType,
    PDFProfile,
    QualityMetrics,
    SampleContentResult,
    StrategyType,
    StyleSummary,
    TocResult,
    resolve_path,
)

MATH_FONT_KEYWORDS = (
    "cmsy",
    "cmmi",
    "cmex",
    "symbol",
    "mt extra",
    "cambria math",
    "msam",
    "msbm",
    "euclid",
    "stix",
    "wwdoc",
    "mathematicalpi",
)

MATH_UNICODE_CHARS = set("∫∑∏∂∇√∈∉∀∃≤≥≠≈∞±×÷→⇒⇔⊂⊆∪∩∧∨∆λθπαβγ")


def select_sample_pages(total_pages: int, sample_size: int = 15) -> list[int]:
    """Select stratified 0-based page indices across start, regular intervals, and end."""
    if total_pages <= 0:
        return []
    if total_pages <= sample_size:
        return list(range(total_pages))

    indices: set[int] = {0, total_pages - 1}
    if total_pages > 2:
        indices.add(1)
    if total_pages > 3:
        indices.add(total_pages - 2)

    remaining = max(0, sample_size - len(indices))
    if remaining > 0:
        step_indices = np.linspace(0, total_pages - 1, num=sample_size, dtype=int)
        for idx in step_indices:
            indices.add(int(idx))
            if len(indices) >= sample_size:
                break

    return sorted(indices)[:sample_size]


def _render_page_bgr(page: pymupdf.Page, dpi: int = 100) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    # RGB -> BGR for OpenCV
    return arr[:, :, ::-1].copy()


def _garbage_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = sum(
        1
        for ch in text
        if ch == "\ufffd" or (ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
    )
    return bad / float(len(text))


def _page_image_coverage(page: pymupdf.Page) -> float:
    page_area = abs(page.rect.width * page.rect.height)
    if page_area <= 0:
        return 0.0
    total_img_area = 0.0
    for info in page.get_image_info(xrefs=True):
        bbox = info.get("bbox")
        if not bbox:
            continue
        rect = pymupdf.Rect(bbox) & page.rect
        if not rect.is_empty:
            total_img_area += rect.width * rect.height
    return min(1.0, total_img_area / page_area)


def _is_bold_font(font_name: str, flags: int) -> bool:
    lower = font_name.lower()
    return bool(flags & 16) or "bold" in lower or "black" in lower or "heavy" in lower


def _is_italic_font(font_name: str, flags: int) -> bool:
    lower = font_name.lower()
    return bool(flags & 2) or "italic" in lower or "oblique" in lower


def _detect_native_layout(pages: list[pymupdf.Page]) -> LayoutType:
    """Project text bounding boxes horizontally to distinguish single vs multi-column."""
    two_col_votes = 0
    spread_votes = 0
    for page in pages:
        w = page.rect.width
        h = page.rect.height
        if w <= 0 or h <= 0:
            continue
        if w / h > 1.25:
            spread_votes += 1

        left_only = 0
        right_only = 0
        crossing = 0
        page_dict = page.get_text("dict")
        for block in page_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                x0, y0, x1, y1 = line.get("bbox", (0, 0, 0, 0))
                if (y1 - y0) < 4 or (x1 - x0) < 10:
                    continue
                if x1 <= w * 0.49:
                    left_only += 1
                elif x0 >= w * 0.51:
                    right_only += 1
                elif x0 < w * 0.42 and x1 > w * 0.58:
                    crossing += 1

        total_lines = left_only + right_only + crossing
        if left_only >= 4 and right_only >= 4 and crossing <= max(2, int(total_lines * 0.15)):
            two_col_votes += 1

    if spread_votes > len(pages) * 0.5:
        return "two_column_spread"
    if two_col_votes >= max(1, int(len(pages) * 0.4)):
        return "multi_column_academic"
    return "single_column"


def inspect_pdf_profile(file_path: str, sample_size: int = 15) -> PDFProfile:
    """Run stratified frequency-based analysis and return a compact structural profile."""
    resolved = resolve_path(file_path)
    if not resolved.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    with pymupdf.open(resolved) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"PDF has 0 pages: {file_path}")

        sampled_indices = select_sample_pages(total_pages, sample_size=max(1, sample_size))
        sampled_pages = [doc[i] for i in sampled_indices]

        char_counts: list[int] = []
        img_coverages: list[float] = []
        garbage_ratios: list[float] = []
        style_counts: Counter[tuple[str, float, bool, bool]] = Counter()
        block_pos_pages: defaultdict[tuple[int, int], set[int]] = defaultdict(set)

        total_chars = 0
        math_font_chars = 0
        math_symbol_hits = 0
        drawing_counts: list[int] = []
        tables_detected = False

        for page_idx, page in zip(sampled_indices, sampled_pages):
            text = page.get_text("text") or ""
            char_counts.append(len(text.strip()))
            img_coverages.append(_page_image_coverage(page))
            garbage_ratios.append(_garbage_ratio(text))
            drawing_counts.append(
                sum(max(1, len(d.get("items", []))) for d in page.get_drawings())
            )

            # Fast table check via PyMuPDF (strict line grids to avoid prose false positives)
            if not tables_detected:
                try:
                    tabs = page.find_tables(strategy="lines_strict")
                    if tabs and len(tabs.tables) > 0:
                        tables_detected = True
                except Exception:
                    pass

            page_dict = page.get_text("dict")
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                bbox = block.get("bbox", (0, 0, 0, 0))
                y_key = (int(round(bbox[1] / 10.0) * 10), int(round(bbox[3] / 10.0) * 10))
                block_text_len = 0

                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        span_text = span.get("text", "")
                        stripped = span_text.strip()
                        if not stripped:
                            continue
                        n_chars = len(stripped)
                        block_text_len += n_chars
                        total_chars += n_chars

                        font_name = span.get("font", "unknown")
                        font_size = round(float(span.get("size", 10.0)), 1)
                        flags = int(span.get("flags", 0))
                        style_key = (
                            font_name,
                            font_size,
                            _is_bold_font(font_name, flags),
                            _is_italic_font(font_name, flags),
                        )
                        style_counts[style_key] += n_chars

                        lower_font = font_name.lower()
                        if any(k in lower_font for k in MATH_FONT_KEYWORDS):
                            math_font_chars += n_chars
                        math_symbol_hits += sum(1 for ch in span_text if ch in MATH_UNICODE_CHARS)

                if 0 < block_text_len <= 120:
                    block_pos_pages[y_key].add(page_idx)

        avg_chars = float(np.mean(char_counts))
        avg_img_cov = float(np.mean(img_coverages))
        avg_garbage = float(np.mean(garbage_ratios))
        avg_drawings = float(np.mean(drawing_counts))

        # Etapa 1: Document type classification
        if avg_chars < 60 and avg_img_cov > 0.65:
            doc_type: DocumentType = "scanned_image"
        elif avg_garbage > 0.08 or (avg_chars >= 60 and avg_img_cov > 0.75 and avg_garbage > 0.02):
            doc_type = "hybrid_broken_ocr"
        else:
            doc_type = "native_digital"

        # Vision checks on a small subset (up to 5 pages) for skew/borders/scanned spread
        vision_indices = sampled_indices[: min(5, len(sampled_indices))]
        skew_angles: list[float] = []
        dark_border_votes = 0
        spread_votes = 0
        for idx in vision_indices:
            bgr = _render_page_bgr(doc[idx], dpi=100)
            if detect_dark_borders(bgr):
                dark_border_votes += 1
            skew_angles.append(estimate_skew_angle(bgr))
            h, w = bgr.shape[:2]
            if (w / float(max(1, h))) > 1.25 and find_central_valley_x(bgr) is not None:
                spread_votes += 1

        has_dark_borders = dark_border_votes >= max(1, len(vision_indices) // 2)
        median_skew = round(float(np.median(skew_angles)), 2) if skew_angles else 0.0

        # Etapa 2: Typographic frequency analysis
        body_style: StyleSummary | None = None
        heading_styles: list[StyleSummary] = []
        if total_chars > 0 and style_counts:
            most_common_key, most_common_count = style_counts.most_common(1)[0]
            body_style = StyleSummary(
                font_name=most_common_key[0],
                font_size=most_common_key[1],
                is_bold=most_common_key[2],
                is_italic=most_common_key[3],
                char_share=round(most_common_count / total_chars, 4),
            )
            for key, count in style_counts.most_common():
                share = count / total_chars
                if key == most_common_key:
                    continue
                is_larger = key[1] > body_style.font_size + 0.4
                is_bold_heading = key[2] and key[1] >= body_style.font_size - 0.1
                if (is_larger or is_bold_heading) and 0.002 <= share <= 0.10:
                    heading_styles.append(
                        StyleSummary(
                            font_name=key[0],
                            font_size=key[1],
                            is_bold=key[2],
                            is_italic=key[3],
                            char_share=round(share, 4),
                        )
                    )

        # Running headers/footers: appear at same Y band in >60% of sampled pages
        min_header_pages = max(2, int(len(sampled_indices) * 0.6))
        running_header_count = sum(
            1 for pages_set in block_pos_pages.values() if len(pages_set) >= min_header_pages
        )

        # Etapa 3: Math and visual density
        math_font_ratio = round(math_font_chars / float(max(1, total_chars)), 4)
        math_symbol_density = round(math_symbol_hits / float(len(sampled_indices)), 2)
        vector_density = round(avg_drawings, 2)

        if math_font_ratio >= 0.05 or math_symbol_density >= 6.0 or vector_density >= 35.0:
            math_level = "high"
        elif math_font_ratio >= 0.015 or math_symbol_density >= 2.0 or vector_density >= 12.0:
            math_level = "medium"
        else:
            math_level = "low"

        diagrams_detected = vector_density >= 15.0 or avg_img_cov >= 0.20

        # Etapa 4: Spatial & column layout
        if doc_type == "scanned_image":
            layout_type: LayoutType = (
                "two_column_spread"
                if spread_votes >= max(1, len(vision_indices) // 2)
                else "single_column"
            )
        else:
            layout_type = _detect_native_layout(sampled_pages)

        # Decision matrix (Section 4)
        if doc_type in ("scanned_image", "hybrid_broken_ocr"):
            if (
                layout_type == "two_column_spread"
                or has_dark_borders
                or math_level in ("medium", "high")
                or tables_detected
            ):
                recommended: StrategyType = "scan_split_and_crop_pdf"
            else:
                recommended = "ocr_to_epub"
        else:
            if (
                math_level in ("medium", "high")
                or layout_type in ("two_column_spread", "multi_column_academic")
                or tables_detected
                or vector_density >= 20.0
            ):
                recommended = "kindle_reflow_pdf"
            else:
                recommended = "epub_reflow_structured"

        saved_pct = max(0.0, (1.0 - len(sampled_indices) / float(total_pages)) * 100.0)

        return PDFProfile(
            file_name=resolved.name,
            total_pages=total_pages,
            sampled_pages=[i + 1 for i in sampled_indices],
            document_type=doc_type,
            layout_type=layout_type,
            quality_metrics=QualityMetrics(
                avg_chars_per_page=round(avg_chars, 1),
                image_coverage_ratio=round(avg_img_cov, 3),
                garbage_char_ratio=round(avg_garbage, 4),
                skew_angle_deg=median_skew,
                has_dark_borders=has_dark_borders,
            ),
            content_density=ContentDensity(
                math_level=math_level,
                math_font_ratio=math_font_ratio,
                math_symbol_density=math_symbol_density,
                vector_drawing_density=vector_density,
                tables_detected=tables_detected,
                diagrams_detected=diagrams_detected,
            ),
            body_style=body_style,
            heading_styles=heading_styles[:8],
            running_header_count=running_header_count,
            recommended_strategy=recommended,
            estimated_tokens_saved=f"{saved_pct:.1f}%",
        )


def sample_pdf_content(
    file_path: str,
    start_page: int,
    end_page: int,
    max_chars: int = 2000,
    run_ocr_if_scanned: bool = False,
) -> SampleContentResult:
    """Inspect a short page range with a strict character limit."""
    resolved = resolve_path(file_path)
    if not resolved.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")
    if start_page < 1 or end_page < start_page:
        raise ValueError("Invalid page range: start_page must be >= 1 and <= end_page.")

    with pymupdf.open(resolved) as doc:
        total_pages = len(doc)
        s_idx = min(start_page, total_pages) - 1
        e_idx = min(end_page, total_pages) - 1

        chunks: list[str] = []
        used_ocr = False
        tesseract_available = shutil.which("tesseract") is not None

        for idx in range(s_idx, e_idx + 1):
            page = doc[idx]
            text = (page.get_text("text") or "").strip()
            if not text and run_ocr_if_scanned:
                if not tesseract_available:
                    text = "[OCR requested, but 'tesseract' binary is not installed in WSL/Ubuntu]"
                else:
                    pix = page.get_pixmap(dpi=200)
                    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    text = pytesseract.image_to_string(img).strip()
                    used_ocr = True
            chunks.append(f"--- Page {idx + 1} ---\n{text or '[No extractable text]'}")

        joined = "\n\n".join(chunks)
        truncated = len(joined) > max_chars
        if truncated:
            joined = joined[:max_chars] + "\n...[TRUNCATED]"

        return SampleContentResult(
            file_name=resolved.name,
            start_page=s_idx + 1,
            end_page=e_idx + 1,
            used_ocr=used_ocr,
            truncated=truncated,
            total_chars_returned=len(joined),
            content=joined,
        )


def extract_toc_and_chapters(file_path: str) -> TocResult:
    """Extract chapter boundaries from native bookmarks or heading-frequency heuristics."""
    resolved = resolve_path(file_path)
    if not resolved.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    with pymupdf.open(resolved) as doc:
        total_pages = len(doc)
        native_toc = doc.get_toc()
        if native_toc:
            chapters: list[ChapterEntry] = []
            for i, item in enumerate(native_toc):
                level, title, page_num = int(item[0]), str(item[1]).strip(), max(1, int(item[2]))
                next_start = total_pages
                for nxt in native_toc[i + 1 :]:
                    if int(nxt[0]) <= level and int(nxt[2]) >= page_num:
                        next_start = max(page_num, int(nxt[2]) - 1)
                        break
                chapters.append(
                    ChapterEntry(
                        title=title or f"Section {i + 1}",
                        level=level,
                        start_page=page_num,
                        end_page=min(total_pages, next_start),
                    )
                )
            return TocResult(
                file_name=resolved.name,
                total_pages=total_pages,
                source="native_bookmarks",
                chapters=chapters,
            )

    # Fallback 1: infer chapters from heading styles detected via frequency analysis
    profile = inspect_pdf_profile(file_path, sample_size=15)
    if profile.heading_styles and profile.body_style:
        heading_sizes = sorted(
            {h.font_size for h in profile.heading_styles if h.font_size > profile.body_style.font_size + 0.4},
            reverse=True,
        )
        min_heading_size = heading_sizes[-1] if heading_sizes else profile.body_style.font_size + 2.0

        detected: list[tuple[int, str, int]] = []
        with pymupdf.open(resolved) as doc:
            for p_idx in range(len(doc)):
                page_dict = doc[p_idx].get_text("dict")
                for block in page_dict.get("blocks", []):
                    if block.get("type") != 0:
                        continue
                    lines_text: list[str] = []
                    max_size = 0.0
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            txt = span.get("text", "").strip()
                            if txt:
                                lines_text.append(txt)
                                max_size = max(max_size, float(span.get("size", 0.0)))
                    candidate = " ".join(lines_text).strip()
                    if (
                        candidate
                        and 3 <= len(candidate) <= 100
                        and max_size >= min_heading_size - 0.2
                    ):
                        level = 1 if heading_sizes and max_size >= heading_sizes[0] - 0.5 else 2
                        detected.append((level, candidate, p_idx + 1))
                        break  # one primary chapter heading per page

        if detected:
            chapters = []
            for i, (lvl, title, start_p) in enumerate(detected):
                end_p = detected[i + 1][2] - 1 if i + 1 < len(detected) else total_pages
                chapters.append(
                    ChapterEntry(
                        title=title,
                        level=lvl,
                        start_page=start_p,
                        end_page=max(start_p, end_p),
                    )
                )
            return TocResult(
                file_name=resolved.name,
                total_pages=total_pages,
                source="heading_frequency",
                chapters=chapters,
            )

    # Fallback 2: chunked ranges for scanned PDFs without bookmarks
    chunk_size = 25
    chunks: list[ChapterEntry] = []
    for idx, start in enumerate(range(1, total_pages + 1, chunk_size), start=1):
        end = min(total_pages, start + chunk_size - 1)
        chunks.append(
            ChapterEntry(
                title=f"Part {idx} (Pages {start}-{end})",
                level=1,
                start_page=start,
                end_page=end,
            )
        )
    return TocResult(
        file_name=resolved.name,
        total_pages=total_pages,
        source="fallback_chunks",
        chapters=chunks,
    )
