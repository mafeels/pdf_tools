"""Kindle-optimized PDF builders for native vector math and scanned books."""

from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image

from ..layout_vision import (
    deskew_image,
    enhance_contrast,
    remove_dark_borders,
    smart_crop,
    split_two_page_spread,
)
from ..models import (
    KINDLE_PROFILES,
    ConversionResult,
    ConvertOptions,
    KindleProfile,
    display_path,
    parse_page_range,
    resolve_path,
)


def _compute_native_content_rect(page: pymupdf.Page) -> pymupdf.Rect:
    """Compute tight bounding box of text, drawings, and images on a native PDF page."""
    rects: list[pymupdf.Rect] = []
    for block in page.get_text("blocks"):
        if block[6] in (0, 1):
            r = pymupdf.Rect(block[:4])
            if not r.is_empty:
                rects.append(r)

    for info in page.get_image_info(xrefs=False):
        bbox = info.get("bbox")
        if bbox:
            r = pymupdf.Rect(bbox)
            if not r.is_empty:
                rects.append(r)

    for drawing in page.get_drawings():
        r = drawing.get("rect")
        if r and not r.is_empty:
            rects.append(pymupdf.Rect(r))

    if not rects:
        return page.rect

    union = rects[0]
    for r in rects[1:]:
        union |= r

    union &= page.rect
    if union.is_empty or union.width < 20 or union.height < 20:
        return page.rect

    # Add 3% uniform breathing margin
    pad_x = union.width * 0.03
    pad_y = union.height * 0.03
    padded = pymupdf.Rect(
        max(page.rect.x0, union.x0 - pad_x),
        max(page.rect.y0, union.y0 - pad_y),
        min(page.rect.x1, union.x1 + pad_x),
        min(page.rect.y1, union.y1 + pad_y),
    )
    return padded


def _remap_and_apply_toc(
    src_doc: pymupdf.Document,
    out_doc: pymupdf.Document,
    page_map: dict[int, int],
) -> int:
    """Remap source PDF bookmarks/outline to the new split/cropped page numbers for Kindle Go-To TOC."""
    if not page_map or len(out_doc) == 0:
        return 0
    src_toc = src_doc.get_toc(simple=True)
    if not src_toc:
        return 0

    remapped: list[list[int | str]] = []
    prev_level = 0
    for entry in src_toc:
        if len(entry) < 3:
            continue
        level, title, src_page = int(entry[0]), str(entry[1]).strip(), int(entry[2])
        if not title or src_page not in page_map:
            continue
        dst_page = page_map[src_page]
        if dst_page < 1 or dst_page > len(out_doc):
            continue
        # PyMuPDF requires first entry to be level 1 and no level jump > +1
        if not remapped:
            norm_level = 1
        else:
            norm_level = max(1, min(level, prev_level + 1))
        remapped.append([norm_level, title, dst_page])
        prev_level = norm_level

    if remapped:
        out_doc.set_toc(remapped)
    return len(remapped)


def build_kindle_reflow_pdf(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
) -> ConversionResult:
    """Crop margins and scale vector/math PDFs to the target Kindle viewport."""
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    spec = KINDLE_PROFILES[kindle_profile]
    target_w = float(spec["width_pt"])
    target_h = float(spec["height_pt"])

    dst.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(src) as src_doc, pymupdf.open() as out_doc:
        page_indices = parse_page_range(page_range, len(src_doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        page_map: dict[int, int] = {}
        for idx in page_indices:
            src_page = src_doc[idx]
            clip = _compute_native_content_rect(src_page)

            # Fit clip preserving aspect ratio on target Kindle page
            scale = min(target_w / clip.width, target_h / clip.height)
            drawn_w = clip.width * scale
            drawn_h = clip.height * scale
            x0 = (target_w - drawn_w) / 2.0
            y0 = (target_h - drawn_h) / 2.0
            dest_rect = pymupdf.Rect(x0, y0, x0 + drawn_w, y0 + drawn_h)

            page_map[idx + 1] = len(out_doc) + 1
            out_page = out_doc.new_page(width=target_w, height=target_h)
            out_page.show_pdf_page(dest_rect, src_doc, idx, clip=clip, keep_proportion=True)

        toc_count = _remap_and_apply_toc(src_doc, out_doc, page_map)
        out_doc.save(dst, garbage=4, deflate=True)
        out_count = len(out_doc)

    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)
    return ConversionResult(
        status="success",
        strategy="kindle_reflow_pdf",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=out_count,
        notes=f"Preserved vector graphics/equations cropped and scaled for {kindle_profile} (digital TOC entries={toc_count}).",
    )


def _encode_image_for_pdf(img: np.ndarray) -> bytes:
    """Encode processed image to compact PNG bytes."""
    if img.ndim == 2:
        pil_img = Image.fromarray(img, mode="L")
    else:
        pil_img = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_scan_split_and_crop_pdf(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
    options: ConvertOptions | None = None,
) -> ConversionResult:
    """Clean dark borders, deskew, split two-page spreads, smart-crop, and pack for Kindle."""
    opts = options or ConvertOptions()
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    spec = KINDLE_PROFILES[kindle_profile]
    target_w = float(spec["width_pt"])
    target_h = float(spec["height_pt"])
    render_dpi = int(spec["dpi"])

    dst.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(src) as src_doc, pymupdf.open() as out_doc:
        page_indices = parse_page_range(page_range, len(src_doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        page_map: dict[int, int] = {}
        for idx in page_indices:
            pix = src_doc[idx].get_pixmap(dpi=render_dpi, colorspace=pymupdf.csRGB)
            bgr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)[
                :, :, ::-1
            ].copy()

            if opts.remove_dark_borders:
                bgr = remove_dark_borders(bgr)
            if opts.deskew:
                bgr, _ = deskew_image(bgr)

            halves = split_two_page_spread(bgr) if opts.split_two_page_spread else [bgr]
            page_map[idx + 1] = len(out_doc) + 1
            for sub_img in halves:
                cropped = smart_crop(sub_img, margin_ratio=0.03)
                final_img = enhance_contrast(cropped) if opts.enhance_contrast else cropped

                ih, iw = final_img.shape[:2]
                scale = min(target_w / max(1, iw), target_h / max(1, ih))
                drawn_w = iw * scale
                drawn_h = ih * scale
                x0 = (target_w - drawn_w) / 2.0
                y0 = (target_h - drawn_h) / 2.0
                dest_rect = pymupdf.Rect(x0, y0, x0 + drawn_w, y0 + drawn_h)

                out_page = out_doc.new_page(width=target_w, height=target_h)
                out_page.insert_image(dest_rect, stream=_encode_image_for_pdf(final_img))

        toc_count = _remap_and_apply_toc(src_doc, out_doc, page_map)
        out_doc.save(dst, garbage=4, deflate=True)
        out_count = len(out_doc)

    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)
    return ConversionResult(
        status="success",
        strategy="scan_split_and_crop_pdf",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=out_count,
        notes=(
            f"Processed {len(page_indices)} input page(s) into {out_count} Kindle-ready page(s) "
            f"(profile={kindle_profile}, digital TOC entries={toc_count})."
        ),
    )


def _find_whitespace_cut_y(
    gray: np.ndarray,
    y_min: int,
    y_max: int,
    preferred_y: int,
) -> int:
    """Find the cleanest horizontal white gap near preferred_y so lines/equations are never sliced."""
    h = gray.shape[0]
    lo = max(0, min(y_min, h - 1))
    hi = max(lo + 1, min(y_max, h))
    # Row is considered white when <0.3% of pixels are dark (<235)
    dark_ratio = np.mean(gray[lo:hi, :] < 235, axis=1)
    white_mask = dark_ratio < 0.003

    # Find contiguous white runs and score by width and proximity to preferred_y
    best_y = preferred_y
    best_score = -1e9
    run_start = None
    for idx, is_w in enumerate(white_mask):
        if is_w and run_start is None:
            run_start = idx
        elif not is_w and run_start is not None:
            run_len = idx - run_start
            mid = lo + run_start + run_len // 2
            dist_penalty = abs(mid - preferred_y) / max(1.0, (hi - lo))
            score = min(run_len, 24) - 8.0 * dist_penalty
            if score > best_score:
                best_score = score
                best_y = mid
            run_start = None
    if run_start is not None:
        run_len = len(white_mask) - run_start
        mid = lo + run_start + run_len // 2
        dist_penalty = abs(mid - preferred_y) / max(1.0, (hi - lo))
        score = min(run_len, 24) - 8.0 * dist_penalty
        if score > best_score:
            best_score = score
            best_y = mid

    if best_score > -1e8:
        return best_y
    # Fallback: row with minimum ink density
    return lo + int(np.argmin(dark_ratio))


def build_kindle_vector_split_pdf(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "basic_6",
) -> ConversionResult:
    """Slice native vector/math pages horizontally at whitespace gaps into landscape Kindle screens.

    Preserves 100% vector crispness (equations, matrices, diagrams) while nearly doubling font size on 6" screens.
    """
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    spec = KINDLE_PROFILES[kindle_profile]
    # Landscape target viewport for +33% width boost on small Kindle screens
    target_w = float(spec["height_pt"])
    target_h = float(spec["width_pt"])
    margin_pt = 6.0
    usable_w = target_w - 2 * margin_pt
    usable_h = target_h - 2 * margin_pt

    dst.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(src) as src_doc, pymupdf.open() as out_doc:
        page_indices = parse_page_range(page_range, len(src_doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        probe_dpi = 96
        page_map: dict[int, int] = {}
        for idx in page_indices:
            src_page = src_doc[idx]
            clip = _compute_native_content_rect(src_page)
            if clip.width <= 1 or clip.height <= 1:
                continue
            page_map[idx + 1] = len(out_doc) + 1

            # Width-fit scale: each slice fills the full landscape width
            scale = usable_w / clip.width
            max_slice_h_pt = usable_h / scale

            # Already landscape/compact page (<= 1.18x one screen): keep as 1 clean screen without orphan footer slice
            if clip.height <= max_slice_h_pt * 1.18:
                slices_y = [(clip.y0, clip.y1)]
            else:
                pix = src_page.get_pixmap(dpi=probe_dpi, clip=clip, colorspace=pymupdf.csGRAY)
                gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
                px_per_pt = pix.height / max(1.0, clip.height)
                max_slice_px = int(max_slice_h_pt * px_per_pt)

                slices_y = []
                cur_px = 0
                while cur_px < pix.height - 6:
                    if pix.height - cur_px <= int(max_slice_px * 1.15):
                        next_px = pix.height
                    else:
                        pref = cur_px + int(max_slice_px * 0.94)
                        lo = cur_px + int(max_slice_px * 0.65)
                        hi = min(pix.height, cur_px + max_slice_px)
                        next_px = _find_whitespace_cut_y(gray, lo, hi, pref)
                        if next_px <= cur_px + 20:
                            next_px = min(pix.height, cur_px + max_slice_px)
                    y0 = clip.y0 + cur_px / px_per_pt
                    y1 = clip.y0 + next_px / px_per_pt
                    slices_y.append((y0, y1))
                    cur_px = next_px

                # Drop tiny trailing orphan slice (e.g. footer-only sliver < 10% of screen height)
                if len(slices_y) > 1:
                    last_y0, last_y1 = slices_y[-1]
                    if (last_y1 - last_y0) < max_slice_h_pt * 0.10:
                        slices_y.pop()

            for y0, y1 in slices_y:
                slice_rect = pymupdf.Rect(clip.x0, y0, clip.x1, y1)
                if slice_rect.height < 5:
                    continue
                s = min(usable_w / slice_rect.width, usable_h / slice_rect.height)
                dw = slice_rect.width * s
                dh = slice_rect.height * s
                dx0 = (target_w - dw) / 2.0
                dy0 = margin_pt
                dest_rect = pymupdf.Rect(dx0, dy0, dx0 + dw, dy0 + dh)

                out_page = out_doc.new_page(width=target_w, height=target_h)
                out_page.show_pdf_page(dest_rect, src_doc, idx, clip=slice_rect, keep_proportion=True)

        toc_count = _remap_and_apply_toc(src_doc, out_doc, page_map)
        out_doc.save(dst, garbage=4, deflate=True)
        out_count = len(out_doc)

    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)
    return ConversionResult(
        status="success",
        strategy="kindle_vector_split_pdf",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=out_count,
        notes=(
            f"100% vector landscape split: {len(page_indices)} page(s) -> {out_count} Kindle screens "
            f"(whitespace-aware cuts, profile={kindle_profile}, digital TOC entries={toc_count})."
        ),
    )


def _split_columns_if_two_col(gray: np.ndarray) -> list[np.ndarray]:
    """Detect clean two-column layout (e.g. textbook exercises) and split into Left + Right."""
    h, w = gray.shape
    if w < 400 or h < 400:
        return [gray]
    # Inspect central 20% horizontal band (40%..60% of width) for a vertical white gutter
    c_lo = int(w * 0.42)
    c_hi = int(w * 0.58)
    col_dark_ratio = np.mean(gray[:, c_lo:c_hi] < 230, axis=0)
    # Require a contiguous gutter at least 1.2% of page width with <2.5% vertical ink
    gutter_mask = col_dark_ratio < 0.025
    best_len = 0
    best_mid = -1
    run_start = None
    for idx, is_g in enumerate(gutter_mask):
        if is_g and run_start is None:
            run_start = idx
        elif not is_g and run_start is not None:
            rlen = idx - run_start
            if rlen > best_len:
                best_len = rlen
                best_mid = c_lo + run_start + rlen // 2
            run_start = None
    if run_start is not None:
        rlen = len(gutter_mask) - run_start
        if rlen > best_len:
            best_len = rlen
            best_mid = c_lo + run_start + rlen // 2

    if best_len >= max(8, int(w * 0.012)) and best_mid > 0:
        left = gray[:, :best_mid]
        right = gray[:, best_mid:]
        # Ensure both halves actually have substantial ink
        if np.mean(left < 230) > 0.01 and np.mean(right < 230) > 0.01:
            return [left, right]
    return [gray]


def _segment_horizontal_bands(gray: np.ndarray, min_gap_px: int = 5) -> list[np.ndarray]:
    """Segment a cropped column image into horizontal content bands (lines/equations/figures)."""
    row_has_ink = np.mean(gray < 235, axis=1) > 0.002
    bands: list[tuple[int, int]] = []
    start = None
    gap_count = 0
    for y, ink in enumerate(row_has_ink):
        if ink:
            if start is None:
                start = y
            gap_count = 0
        else:
            if start is not None:
                gap_count += 1
                if gap_count >= min_gap_px:
                    end = y - gap_count + 1
                    if end - start >= 6:
                        bands.append((start, end))
                    start = None
                    gap_count = 0
    if start is not None and len(row_has_ink) - start >= 6:
        bands.append((start, len(row_has_ink)))

    cropped_bands: list[np.ndarray] = []
    for y0, y1 in bands:
        sub = gray[max(0, y0 - 2) : min(gray.shape[0], y1 + 2), :]
        col_has_ink = np.mean(sub < 235, axis=0) > 0.001
        xs = np.where(col_has_ink)[0]
        if len(xs) == 0:
            continue
        x0 = max(0, int(xs[0]) - 4)
        x1 = min(sub.shape[1], int(xs[-1]) + 4)
        cropped_bands.append(sub[:, x0:x1])
    return cropped_bands


def build_kindle_graphic_reflow_pdf(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "basic_6",
) -> ConversionResult:
    """Graphic line/block reflow (k2pdfopt-style) in pure Python/OpenCV for 6" portrait Kindle screens.

    Detects 2-column pages, segments lines/equations/figures at whitespace gaps, enlarges them
    to fill the Kindle screen width, and repacks continuously with crisp e-ink contrast.
    """
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    spec = KINDLE_PROFILES[kindle_profile]
    target_w_pt = float(spec["width_pt"])
    target_h_pt = float(spec["height_pt"])
    dpi = int(spec["dpi"])

    canvas_w = int(round(target_w_pt * dpi / 72.0))
    canvas_h = int(round(target_h_pt * dpi / 72.0))
    pad_x = int(canvas_w * 0.035)
    pad_y = int(canvas_h * 0.03)
    usable_w = canvas_w - 2 * pad_x
    usable_h = canvas_h - 2 * pad_y
    band_gap = max(6, int(dpi * 0.045))

    dst.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(src) as src_doc, pymupdf.open() as out_doc:
        page_indices = parse_page_range(page_range, len(src_doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        current_canvas = np.full((canvas_h, canvas_w), 255, dtype=np.uint8)
        cursor_y = pad_y
        has_content_on_canvas = False

        def _flush_canvas() -> None:
            nonlocal current_canvas, cursor_y, has_content_on_canvas
            if not has_content_on_canvas:
                return
            out_page = out_doc.new_page(width=target_w_pt, height=target_h_pt)
            out_page.insert_image(
                pymupdf.Rect(0, 0, target_w_pt, target_h_pt),
                stream=_encode_image_for_pdf(current_canvas),
            )
            current_canvas = np.full((canvas_h, canvas_w), 255, dtype=np.uint8)
            cursor_y = pad_y
            has_content_on_canvas = False

        render_dpi = max(240, dpi)
        page_map: dict[int, int] = {}
        for idx in page_indices:
            page_map[idx + 1] = len(out_doc) + 1
            src_page = src_doc[idx]
            clip = _compute_native_content_rect(src_page)
            pix = src_page.get_pixmap(dpi=render_dpi, clip=clip, colorspace=pymupdf.csGRAY)
            gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()

            # Light e-ink contrast boost (keeps anti-aliasing crisp)
            gray = cv2.normalize(gray, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX)
            gray = np.where(gray > 240, 255, gray).astype(np.uint8)

            columns = _split_columns_if_two_col(gray)
            for col_img in columns:
                col_w = col_img.shape[1]
                # Base zoom so full-width lines of this column fill usable_w
                base_scale = usable_w / max(1.0, float(col_w))
                # Cap zoom for narrow single-column elements so short headings don't explode
                max_scale = base_scale * 1.15

                bands = _segment_horizontal_bands(col_img, min_gap_px=max(5, int(render_dpi * 0.025)))
                for band in bands:
                    bh, bw = band.shape
                    if bw < 8 or bh < 6:
                        continue
                    # Scale relative to column width so font size stays uniform across lines!
                    scale = min(base_scale, max_scale)
                    new_w = max(1, int(round(bw * scale)))
                    new_h = max(1, int(round(bh * scale)))

                    if new_w > usable_w:
                        fit = usable_w / float(new_w)
                        new_w = usable_w
                        new_h = max(1, int(round(new_h * fit)))
                    if new_h > usable_h:
                        fit = usable_h / float(new_h)
                        new_h = usable_h
                        new_w = max(1, int(round(new_w * fit)))

                    resized = cv2.resize(band, (new_w, new_h), interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC)

                    if cursor_y + new_h > canvas_h - pad_y and has_content_on_canvas:
                        _flush_canvas()

                    # Center narrow display equations/figures, left-align normal text lines
                    if new_w < int(usable_w * 0.65) and new_h > int(dpi * 0.22):
                        x_off = pad_x + (usable_w - new_w) // 2
                    else:
                        x_off = pad_x

                    current_canvas[cursor_y : cursor_y + new_h, x_off : x_off + new_w] = resized
                    cursor_y += new_h + band_gap
                    has_content_on_canvas = True

        _flush_canvas()
        toc_count = _remap_and_apply_toc(src_doc, out_doc, page_map)
        out_doc.save(dst, garbage=4, deflate=True)
        out_count = len(out_doc)

    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)
    return ConversionResult(
        status="success",
        strategy="kindle_graphic_reflow_pdf",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=out_count,
        notes=(
            f"Graphic reflow (2-col aware, e-ink contrast): {len(page_indices)} page(s) -> {out_count} "
            f"portrait Kindle screens (profile={kindle_profile}, digital TOC entries={toc_count})."
        ),
    )
