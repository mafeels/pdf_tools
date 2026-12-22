"""EPUB generation for structured native PDFs and OCR-processed scans."""

from __future__ import annotations

import html
import re
import shutil
from collections import defaultdict
from pathlib import Path

import numpy as np
import pymupdf
import pytesseract
from bs4 import BeautifulSoup
from ebooklib import epub
from PIL import Image

from ..analyzer import inspect_pdf_profile
from ..layout_vision import deskew_image, enhance_contrast, remove_dark_borders
from ..models import (
    ConversionResult,
    ConvertOptions,
    KindleProfile,
    display_path,
    parse_page_range,
    resolve_path,
)
from .epub_cleaner import KINDLE_CLEAN_CSS, join_portuguese_hyphen

EPUB_CSS = KINDLE_CLEAN_CSS

_VISUAL_TITLE_RE = re.compile(r"^(Gr[áa]fico|Tabela|Quadro|Figura|Chart|Table|Figure)\s+\d+", re.I)
_SOURCE_RE = re.compile(r"^(Fonte|Elabora[çc][ãa]o|Nota|Source|Note)\s*:", re.I)


def _is_symbol_font(font_name: str) -> bool:
    fl = (font_name or "").lower()
    return any(k in fl for k in ("wingding", "dingbat", "symbol", "webding"))


def _detect_running_header_bands(doc: pymupdf.Document, page_indices: list[int]) -> set[tuple[int, int]]:
    sample = page_indices[: min(20, len(page_indices))]
    if len(sample) < 3:
        return set()
    band_pages: defaultdict[tuple[int, int], set[int]] = defaultdict(set)
    for idx in sample:
        for block in doc[idx].get_text("blocks"):
            if block[6] != 0:
                continue
            txt = (block[4] or "").strip()
            if not txt or len(txt) > 120:
                continue
            y_key = (int(round(block[1] / 10.0) * 10), int(round(block[3] / 10.0) * 10))
            band_pages[y_key].add(idx)

    threshold = max(2, int(len(sample) * 0.6))
    return {k for k, pages in band_pages.items() if len(pages) >= threshold}


def _sort_blocks_reading_order(
    raw_blocks: list[dict[str, Any]],
    page_w: float,
    page_h: float,
) -> list[dict[str, Any]]:
    """Sort PDF text blocks in natural reading order, detecting 2-column layouts automatically."""
    if len(raw_blocks) < 4 or page_w <= 0:
        return sorted(raw_blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    mid_x = page_w * 0.5
    tol = page_w * 0.025

    left_blocks: list[dict[str, Any]] = []
    right_blocks: list[dict[str, Any]] = []
    spanning_blocks: list[dict[str, Any]] = []

    for b in raw_blocks:
        x0, y0, x1, y1 = b["bbox"]
        # Ignore tiny page numbers near top/bottom margins when classifying columns
        if x1 <= mid_x + tol:
            left_blocks.append(b)
        elif x0 >= mid_x - tol:
            right_blocks.append(b)
        else:
            spanning_blocks.append(b)

    # Confirm 2-column layout: substantial blocks on both sides and few spanning blocks
    non_margin_left = [b for b in left_blocks if page_h * 0.06 <= b["bbox"][1] <= page_h * 0.92]
    non_margin_right = [b for b in right_blocks if page_h * 0.06 <= b["bbox"][1] <= page_h * 0.92]
    is_two_col = (
        len(non_margin_left) >= 2
        and len(non_margin_right) >= 2
        and len(spanning_blocks) <= max(2, int(0.25 * (len(non_margin_left) + len(non_margin_right))))
    )

    if not is_two_col:
        return sorted(raw_blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    left_blocks.sort(key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))
    right_blocks.sort(key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))
    spanning_blocks.sort(key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    min_col_y = min(b["bbox"][1] for b in (left_blocks + right_blocks))
    top_spanning = [b for b in spanning_blocks if b["bbox"][1] < min_col_y]
    bottom_spanning = [b for b in spanning_blocks if b["bbox"][1] >= min_col_y]

    return top_spanning + left_blocks + right_blocks + bottom_spanning


def _write_epub_chapters(
    title: str,
    author: str,
    sections: list[tuple[str, list[str]]],
    output_file: Path,
) -> int:
    book = epub.EpubBook()
    book.set_identifier(f"mcp-pdf-kindle-{output_file.stem}")
    book.set_title(title)
    book.set_language("pt")
    if author:
        book.add_author(author)

    style_item = epub.EpubItem(
        uid="style_nav",
        file_name="style/nav.css",
        media_type="text/css",
        content=EPUB_CSS,
    )
    book.add_item(style_item)

    epub_chapters: list[epub.EpubHtml] = []
    toc_links: list[epub.Link] = []

    for idx, (sec_title, html_blocks) in enumerate(sections, start=1):
        chap_file = f"chap_{idx:03d}.xhtml"
        raw_html = (
            "<html><head><title>"
            + html.escape(sec_title)
            + '</title><link rel="stylesheet" href="style/nav.css" type="text/css"/></head><body>'
            + "\n".join(html_blocks)
            + "</body></html>"
        )
        # Normalize XHTML cleanly via BeautifulSoup
        soup = BeautifulSoup(raw_html, "html.parser")
        chap = epub.EpubHtml(title=sec_title, file_name=chap_file, lang="pt")
        chap.content = str(soup)
        chap.add_item(style_item)
        book.add_item(chap)
        epub_chapters.append(chap)
        toc_links.append(epub.Link(chap_file, sec_title, f"sec_{idx}"))

    book.toc = tuple(toc_links)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", *epub_chapters]

    output_file.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(output_file), book)
    return len(epub_chapters)


def build_structured_epub(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
    options: ConvertOptions | None = None,
) -> ConversionResult:
    """Convert a structured native PDF into a clean reflowable EPUB.

    Automatically delegates to the hybrid math EPUB builder when ``options.hybrid_math_epub``
    is enabled or when mapped proprietary math fonts (e.g. Cengage ``WWDOC*``) are detected.
    """
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    opts = options or ConvertOptions()
    if opts.hybrid_math_epub:
        from .hybrid_math_epub import build_hybrid_math_epub

        return build_hybrid_math_epub(
            file_path=file_path,
            output_path=output_path,
            page_range=page_range,
            kindle_profile=kindle_profile,
        )

    from .math_font_decoder import is_custom_math_font, load_glyph_maps

    glyph_maps = load_glyph_maps()
    if glyph_maps:
        with pymupdf.open(src) as _probe:
            probe_pages = parse_page_range(page_range, len(_probe))
            step = max(1, len(probe_pages) // 10) if probe_pages else 1
            for _pno in probe_pages[::step][:10]:
                for _f in _probe[_pno].get_fonts():
                    if is_custom_math_font(_f[3]):
                        from .hybrid_math_epub import build_hybrid_math_epub

                        return build_hybrid_math_epub(
                            file_path=file_path,
                            output_path=output_path,
                            page_range=page_range,
                            kindle_profile=kindle_profile,
                        )

    profile = inspect_pdf_profile(file_path, sample_size=15)
    body_size = profile.body_style.font_size if profile.body_style else 11.0
    heading_sizes = sorted(
        {h.font_size for h in profile.heading_styles if h.font_size > body_size + 0.4},
        reverse=True,
    )
    h1_min = heading_sizes[0] - 0.3 if heading_sizes else body_size + 3.0
    h2_min = (heading_sizes[1] - 0.3) if len(heading_sizes) > 1 else body_size + 1.2

    with pymupdf.open(src) as doc:
        page_indices = parse_page_range(page_range, len(doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        running_bands = _detect_running_header_bands(doc, page_indices)
        meta = doc.metadata or {}
        book_title = (meta.get("title") or "").strip() or src.stem
        book_author = (meta.get("author") or "").strip()

        sections: list[tuple[str, list[str]]] = []
        current_title = "Início"
        current_blocks: list[str] = []
        collected_footnotes: list[str] = []
        in_ul = False
        last_para_plain = ""

        def _close_ul() -> None:
            nonlocal in_ul
            if in_ul:
                current_blocks.append("</ul>")
                in_ul = False

        def _flush_footnotes() -> None:
            nonlocal collected_footnotes
            if collected_footnotes:
                current_blocks.append('<section class="footnotes"><h2>Footnotes</h2>')
                for fn in collected_footnotes:
                    current_blocks.append(f"<p>{fn}</p>")
                current_blocks.append("</section>")
                collected_footnotes = []

        for idx in page_indices:
            page = doc[idx]
            page_w = page.rect.width
            page_h = page.rect.height
            page_dict = page.get_text("dict")
            raw_blocks = [b for b in page_dict.get("blocks", []) if b.get("type") == 0]
            # Sort in natural reading order (column-first on 2-column pages, top-to-bottom on 1-column)
            sorted_blocks = _sort_blocks_reading_order(raw_blocks, page_w, page_h)

            for block in sorted_blocks:
                bbox = block.get("bbox", (0, 0, 0, 0))
                y_key = (int(round(bbox[1] / 10.0) * 10), int(round(bbox[3] / 10.0) * 10))
                if y_key in running_bands:
                    continue

                has_bullet = False
                lines_text: list[str] = []
                span_sizes: list[float] = []
                for line in block.get("lines", []):
                    line_parts: list[str] = []
                    for span in line.get("spans", []):
                        st = span.get("text", "")
                        if not st.strip():
                            continue
                        if _is_symbol_font(span.get("font", "")):
                            has_bullet = True
                            continue
                        sz = float(span.get("size", body_size))
                        if sz <= body_size * 0.68 and st.strip().isdigit():
                            line_parts.append(f"<sup>{html.escape(st.strip())}</sup>")
                        else:
                            line_parts.append(html.escape(st.strip()))
                            span_sizes.append(sz)
                    if line_parts:
                        joined_line = " ".join(line_parts).strip()
                        if lines_text and lines_text[-1].endswith("-"):
                            lines_text[-1] = join_portuguese_hyphen(lines_text[-1], joined_line)
                        else:
                            lines_text.append(joined_line)

                text_html = " ".join(lines_text).strip()
                text_plain = re.sub(r"<[^>]+>", "", text_html).strip()
                if not text_plain:
                    continue

                # Skip orphan page numbers near top/bottom margins
                if re.match(r"^\d{1,4}$", text_plain) and (bbox[1] < page_h * 0.1 or bbox[1] > page_h * 0.88):
                    continue

                avg_size = sum(span_sizes) / len(span_sizes) if span_sizes else body_size

                # Separate bottom-of-page footnotes (smaller font in bottom 30% of page) so they never break body sentences
                if bbox[1] >= page_h * 0.70 and avg_size <= body_size * 0.88 and not has_bullet:
                    if collected_footnotes and re.match(r"^[a-záàâãéêíóôõúç,;:\)]", text_plain):
                        prev_fn = collected_footnotes[-1]
                        collected_footnotes[-1] = (
                            join_portuguese_hyphen(prev_fn, text_html)
                            if prev_fn.endswith("-")
                            else prev_fn + " " + text_html
                        )
                    else:
                        collected_footnotes.append(text_html)
                    continue

                if len(text_plain) <= 120 and avg_size >= h1_min and not has_bullet:
                    _close_ul()
                    if current_blocks and len(current_blocks) == 1 and current_blocks[0].startswith("<h1>") and current_blocks[0].endswith("</h1>"):
                        prev_h1 = current_blocks[0][4:-5]
                        current_blocks[0] = f"<h1>{prev_h1} {text_html}</h1>"
                        current_title = f"{current_title} {text_plain}"
                        last_para_plain = ""
                        continue
                    _flush_footnotes()
                    if current_blocks:
                        sections.append((current_title, current_blocks))
                        current_blocks = []
                    current_title = text_plain
                    current_blocks.append(f"<h1>{text_html}</h1>")
                    last_para_plain = ""
                elif len(text_plain) <= 120 and avg_size >= h2_min and not has_bullet:
                    _close_ul()
                    current_blocks.append(f"<h2>{text_html}</h2>")
                    last_para_plain = ""
                elif has_bullet:
                    if not in_ul:
                        current_blocks.append("<ul>")
                        in_ul = True
                    current_blocks.append(f"<li>{text_html}</li>")
                    last_para_plain = text_plain
                else:
                    # Merge mid-sentence continuations across blocks/pages
                    ends_sent = bool(re.search(r'[.!?:"”»]\d*$', last_para_plain))
                    starts_lower = bool(re.match(r"^[a-záàâãéêíóôõúç,;:\)]", text_plain))
                    if current_blocks and ((not ends_sent and len(last_para_plain) > 25) or starts_lower):
                        prev_tag = current_blocks[-1]
                        if prev_tag.startswith("<p>") and prev_tag.endswith("</p>"):
                            inner = prev_tag[3:-4]
                            if inner.endswith("-"):
                                merged = join_portuguese_hyphen(inner, text_html)
                            else:
                                merged = inner + " " + text_html
                            current_blocks[-1] = f"<p>{merged}</p>"
                            last_para_plain = last_para_plain + " " + text_plain
                            continue
                        if in_ul and prev_tag.startswith("<li>") and prev_tag.endswith("</li>"):
                            inner = prev_tag[4:-5]
                            merged = join_portuguese_hyphen(inner, text_html) if inner.endswith("-") else inner + " " + text_html
                            current_blocks[-1] = f"<li>{merged}</li>"
                            last_para_plain = last_para_plain + " " + text_plain
                            continue
                    _close_ul()
                    current_blocks.append(f"<p>{text_html}</p>")
                    last_para_plain = text_plain

        _close_ul()
        _flush_footnotes()

        if current_blocks:
            sections.append((current_title, current_blocks))
        if not sections:
            sections.append((book_title, ["<p>[No extractable text found in selected pages]</p>"]))

    num_chapters = _write_epub_chapters(book_title, book_author, sections, dst)
    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)

    return ConversionResult(
        status="success",
        strategy="epub_reflow_structured",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=num_chapters,
        notes=f"Generated clean EPUB with {num_chapters} chapter(s) and {len(running_bands)} running header/footer band(s) filtered.",
    )


def build_ocr_epub(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
    options: ConvertOptions | None = None,
) -> ConversionResult:
    """Preprocess scanned pages, run Tesseract OCR, and build a reflowable EPUB."""
    if shutil.which("tesseract") is None:
        raise RuntimeError(
            "The 'tesseract' binary is not installed in WSL/Ubuntu. "
            "Install it with: sudo apt update && sudo apt install -y tesseract-ocr tesseract-ocr-por"
        )

    opts = options or ConvertOptions()
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    sections: list[tuple[str, list[str]]] = []
    with pymupdf.open(src) as doc:
        page_indices = parse_page_range(page_range, len(doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        meta = doc.metadata or {}
        book_title = (meta.get("title") or "").strip() or src.stem
        book_author = (meta.get("author") or "").strip()

        current_blocks: list[str] = []
        chunk_start = page_indices[0] + 1

        for pos, idx in enumerate(page_indices, start=1):
            pix = doc[idx].get_pixmap(dpi=220, colorspace=pymupdf.csRGB)
            bgr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)[
                :, :, ::-1
            ].copy()

            if opts.remove_dark_borders:
                bgr = remove_dark_borders(bgr)
            if opts.deskew:
                bgr, _ = deskew_image(bgr)
            if opts.enhance_contrast:
                proc = enhance_contrast(bgr)
                pil_img = Image.fromarray(proc)
            else:
                pil_img = Image.fromarray(bgr[:, :, ::-1])

            raw_text = pytesseract.image_to_string(pil_img)
            for para in raw_text.split("\n\n"):
                cleaned = " ".join(para.split()).strip()
                if cleaned:
                    current_blocks.append(f"<p>{html.escape(cleaned)}</p>")

            if pos % 20 == 0 or pos == len(page_indices):
                sec_label = f"Pages {chunk_start}-{idx + 1}"
                if current_blocks:
                    sections.append((sec_label, current_blocks))
                    current_blocks = []
                chunk_start = idx + 2

        if not sections:
            sections.append((book_title, ["<p>[OCR produced no text]</p>"]))

    num_chapters = _write_epub_chapters(book_title, book_author, sections, dst)
    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)

    return ConversionResult(
        status="success",
        strategy="ocr_to_epub",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=num_chapters,
        notes=f"OCR completed across {len(page_indices)} pages into {num_chapters} EPUB section(s).",
    )
