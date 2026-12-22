"""Hybrid Math EPUB builder (Option 1):

- Uses a verified Unicode glyph map (``math_font_maps.json``) to decode inline proprietary
  math fonts (``WWDOC01``–``WWDOC17``, ``MathematicalPi*``) deterministically with 0 LLM tokens
  per page.
- Crops Figures, Tables, and Display Equations (numbered equations, tall summations/integrals,
  matrices, stacked fractions) into crisp autocropped PNGs embedded in ``<figure>`` tags.
- Uses native PDF bookmarks (``doc.get_toc()``) to build a hierarchical Kindle-ready digital
  TOC (``nav.xhtml`` + ``toc.ncx``).
"""

from __future__ import annotations

import html
import re
from collections import defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
from bs4 import BeautifulSoup
from ebooklib import epub
from PIL import Image

from ..models import (
    ConversionResult,
    KindleProfile,
    display_path,
    parse_page_range,
    resolve_path,
)
from .epub_cleaner import KINDLE_CLEAN_CSS
from .math_font_decoder import (
    decode_math_span,
    is_custom_math_font,
    load_glyph_maps,
    normalize_font_name,
)

HYBRID_MATH_CSS = (
    KINDLE_CLEAN_CSS
    + """
sub {
    font-size: 0.72em;
    vertical-align: sub;
    line-height: 0;
}
sup {
    font-size: 0.72em;
    vertical-align: super;
    line-height: 0;
}
figure.eq {
    margin: 0.65em 0;
    padding: 0;
    text-align: center;
    page-break-inside: avoid;
}
figure.eq img {
    max-width: 100%;
    height: auto;
    display: inline-block;
}
figure.table-crop, figure.fig-crop {
    margin: 0.8em 0;
    padding: 0;
    text-align: center;
    page-break-inside: avoid;
}
figure.table-crop img, figure.fig-crop img {
    max-width: 100%;
    height: auto;
    display: block;
    margin: 0 auto;
}
figcaption {
    font-size: 0.88em;
    font-weight: bold;
    text-align: left;
    margin-bottom: 0.3em;
    color: #222;
}
h2.subsec {
    margin-top: 1.1em;
    margin-bottom: 0.35em;
    font-size: 1.08em;
}
h3.subsubsec {
    margin-top: 0.85em;
    margin-bottom: 0.25em;
    font-size: 0.98em;
}
p.callout-title {
    font-weight: bold;
    text-indent: 0;
    margin-top: 0.4em;
    margin-bottom: 0.25em;
}
aside.exploring-further {
    margin: 0.85em 0;
    padding: 0.45em 0.7em;
    border-left: 3px solid #666;
    font-size: 0.92em;
}
aside.exploring-further p {
    text-indent: 0;
    margin-bottom: 0.35em;
}
"""
)

# Combining overlay chars per clean font (attached to nearest base char horizontally).
_COMBINING_OVERLAYS: dict[str, set[str]] = {
    "WWDOC05": {"|"},
    "WWDOC08": {"$", "&"},
    "WWDOC11": {"^"},
}

# Tall delimiter/operator glyphs that signal a display equation (best cropped as PNG).
_TALL_MATH_GLYPHS: dict[str, set[str]] = {
    "WWDOC07": {"3", "a", "g"},
    "WWDOC14": {"Q", "R", "a", "b", "c", "d", "e", "f", "£"},
    "WWDOC15": {"B", "C", "D", "E", "G", "R", "S", "T", "U", "W"},
}

_EQ_TAG_RE = re.compile(r"\[\s*(?:\d+|[A-Z])\.\d+[a-z]?\s*\]\s*$")
_FIG_CAPTION_RE = re.compile(r"^(Figure|FIGURE)\s+[\dA-Z][\d.]*")
_TAB_CAPTION_RE = re.compile(r"^(Table|TABLE)\s+[\dA-Z][\d.]*")
_SOURCE_LINE_RE = re.compile(r"^(Source|Note|Sources)\s*:", re.I)
_HYPHEN_KEEP_PREFIXES = {
    "non", "pre", "post", "sub", "inter", "anti", "co", "re", "self", "well",
    "semi", "multi", "micro", "macro", "cross", "time", "log", "zero", "one",
    "two", "three", "first", "second", "large", "small", "short", "long",
    "high", "low", "quasi", "ex", "pseudo", "meta", "over", "under", "half",
    "full", "fixed", "random", "strictly", "serially", "statistically",
    "asymptotically", "linearly", "non-", "t", "p", "f", "r",
}


@dataclass
class _CharItem:
    c: str
    font: str
    clean_font: str
    size: float
    flags: int
    x0: float
    x1: float
    ox: float
    oy: float
    is_custom: bool = False
    is_bold: bool = False
    is_italic: bool = False
    is_combining: bool = False
    combining_marks: list[str] = field(default_factory=list)
    decoded: str = ""

    @property
    def y_top(self) -> float:
        return self.oy - self.size * 0.88

    @property
    def y_bot(self) -> float:
        return self.oy + self.size * 0.25

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) * 0.5


@dataclass
class _VisualBand:
    kind: str  # "eq", "fig", "table"
    y0: float
    y1: float
    x0: float
    x1: float
    caption: str = ""
    color: bool = False


def _autocrop_white(img: Image.Image, pad: int = 6, threshold: int = 247) -> Image.Image:
    arr = np.asarray(img)
    if arr.ndim == 3:
        mask = np.any(arr < threshold, axis=2)
    else:
        mask = arr < threshold
    coords = np.argwhere(mask)
    if coords.size == 0:
        return img
    y0, x0 = coords.min(axis=0)
    y1, x1 = coords.max(axis=0) + 1
    y0 = max(0, int(y0) - pad)
    x0 = max(0, int(x0) - pad)
    y1 = min(arr.shape[0], int(y1) + pad)
    x1 = min(arr.shape[1], int(x1) + pad)
    return img.crop((x0, y0, x1, y1))


def _render_crop_png(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    dpi: int = 230,
    grayscale: bool = True,
) -> bytes:
    clip = rect & page.rect
    if clip.width < 2 or clip.height < 2:
        return b""
    cs = pymupdf.csGRAY if grayscale else pymupdf.csRGB
    pix = page.get_pixmap(clip=clip, dpi=dpi, colorspace=cs)
    mode = "L" if grayscale else "RGB"
    img = Image.frombytes(mode, [pix.width, pix.height], pix.samples)
    img = _autocrop_white(img, pad=6)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _is_light_fill_box(d: dict[str, Any]) -> bool:
    fill = d.get("fill")
    color = d.get("color")
    r = d.get("rect")
    if r is None:
        return False
    # Large shaded background box with very light fill and no strong dark border
    if fill and len(fill) == 3 and (sum(fill) / 3.0) > 0.80:
        if r.width > 120 and r.height > 28:
            if not color or (sum(color) / 3.0) > 0.55:
                return True
    return False


def _extract_page_chars(
    page: pymupdf.Page,
    glyph_maps: dict[str, dict[str, str]],
) -> tuple[list[_CharItem], list[tuple[str, str]]]:
    chars: list[_CharItem] = []
    unmapped_all: list[tuple[str, str]] = []
    page_h = page.rect.height

    raw = page.get_text("rawdict")
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                fname = span.get("font", "")
                clean = normalize_font_name(fname)
                sz = float(span.get("size", 10.0))
                flags = int(span.get("flags", 0))
                custom = is_custom_math_font(fname)
                low = clean.lower()
                is_bold = bool(flags & 16) or "bold" in low or "bdcn" in low or "hv" in low or "blk" in low
                is_italic = bool(flags & 2) or "italic" in low or "oblique" in low or low.endswith("it")
                comb_set = _COMBINING_OVERLAYS.get(clean, set())

                for ch_info in span.get("chars", []):
                    c = ch_info.get("c", "")
                    if not c or c == "\r" or c == "\n":
                        continue
                    ox, oy = ch_info.get("origin", (0.0, 0.0))
                    # Filter running headers and footers cleanly.
                    if oy < 48.0 or oy > page_h - 32.0:
                        continue
                    # Drop standalone margin page numbers on chapter-opening pages (oy ≈ 675 pt)
                    if oy > page_h - 52.0 and c.isdigit():
                        continue
                    cb = ch_info.get("bbox", (ox, oy - sz, ox + sz * 0.5, oy))
                    x0, x1 = float(cb[0]), float(cb[2])

                    # Normal combining characters from Times/Minion etc.
                    if custom:
                        dec, unm = decode_math_span(clean, c, glyph_maps)
                        if unm:
                            unmapped_all.extend(unm)
                        is_comb = c in comb_set
                    else:
                        dec = c
                        is_comb = c in ("\u0302", "\u0303", "\u0304", "\u0308", "\u02c6", "\u02d8")
                        if dec == "\u02c6":
                            dec = "\u0302"

                    # Ignore pure empty control chars
                    if not dec:
                        continue

                    chars.append(
                        _CharItem(
                            c=c,
                            font=fname,
                            clean_font=clean,
                            size=sz,
                            flags=flags,
                            x0=x0,
                            x1=x1,
                            ox=float(ox),
                            oy=float(oy),
                            is_custom=custom,
                            is_bold=is_bold,
                            is_italic=is_italic,
                            is_combining=is_comb,
                            decoded=dec,
                        )
                    )
    return chars, unmapped_all


def _cluster_rows(chars: list[_CharItem], y_tol: float = 4.6) -> list[list[_CharItem]]:
    """Cluster characters into visual rows by baseline ``oy`` (ignoring WWDOC14 bbox inflation)."""
    if not chars:
        return []
    # Sort regular non-combining chars first to establish stable line baselines.
    bases = [ch for ch in chars if not ch.is_combining and not ch.c.isspace()]
    bases.sort(key=lambda ch: (ch.oy, ch.x0))

    # Build row baselines using median/running mean of regular-size chars (>= 8 pt).
    rows: list[list[_CharItem]] = []
    row_ys: list[float] = []
    row_counts: list[int] = []

    for ch in bases:
        placed = False
        best_idx = -1
        best_dist = y_tol + 1.0
        for i, ry in enumerate(row_ys):
            d = abs(ch.oy - ry)
            if d < best_dist:
                best_dist = d
                best_idx = i
        if best_idx >= 0 and best_dist <= y_tol:
            rows[best_idx].append(ch)
            # Only anchor baseline strongly with normal-sized prose chars
            if ch.size >= 8.2:
                cnt = row_counts[best_idx]
                row_ys[best_idx] = (row_ys[best_idx] * cnt + ch.oy) / (cnt + 1)
                row_counts[best_idx] = cnt + 1
            placed = True
        if not placed:
            rows.append([ch])
            row_ys.append(ch.oy)
            row_counts.append(1 if ch.size >= 8.2 else 0)

    # Also keep explicit whitespace chars attached? We synthesize spaces from x-gaps instead!
    # Now attach combining overlay marks to the closest base char horizontally within the same vertical band.
    combiners = [ch for ch in chars if ch.is_combining]
    for comb in combiners:
        best_char: _CharItem | None = None
        best_score = 999.0
        for r_idx, r in enumerate(rows):
            ry = row_ys[r_idx]
            if abs(comb.oy - ry) > 14.0:
                continue
            for base in r:
                if base.c.isspace():
                    continue
                dx = abs(base.cx - comb.cx)
                dy = comb.oy - base.oy  # combining accent usually sits slightly above (negative dy) or same y
                if dx <= 9.0 and -12.0 <= dy <= 6.0:
                    score = dx + 0.35 * abs(dy)
                    if score < best_score:
                        best_score = score
                        best_char = base
        if best_char is not None:
            mark = comb.decoded
            if mark not in best_char.combining_marks:
                best_char.combining_marks.append(mark)

    # Order rows top-to-bottom and split any row that accidentally merges two side-by-side columns
    # (e.g. a narrow Exploring Further callout box alongside main prose or two narrow boxes).
    order = sorted(range(len(rows)), key=lambda i: row_ys[i])
    sorted_rows: list[list[_CharItem]] = []
    for i in order:
        r = sorted(rows[i], key=lambda ch: ch.x0)
        segments: list[list[_CharItem]] = [[]]
        for ch in r:
            if segments[-1]:
                prev = segments[-1][-1]
                gap = ch.x0 - prev.x1
                prev_is_box = "helveticaneue" in prev.clean_font.lower() and "lt" in prev.clean_font.lower()
                cur_is_box = "helveticaneue" in ch.clean_font.lower() and "lt" in ch.clean_font.lower()
                if gap > 22.0 and (prev_is_box != cur_is_box):
                    segments.append([])
            segments[-1].append(ch)
        for seg in segments:
            if seg:
                sorted_rows.append(seg)
    return sorted_rows


def _row_baseline(row: list[_CharItem]) -> float:
    normals = [ch.oy for ch in row if ch.size >= 8.2 and not ch.c.isspace()]
    if normals:
        return float(np.median(normals))
    return float(np.median([ch.oy for ch in row]))


def _row_plain_text(row: list[_CharItem]) -> str:
    if not row:
        return ""
    parts: list[str] = []
    prev: _CharItem | None = None
    for ch in row:
        if ch.c.isspace():
            continue
        if prev is not None:
            gap = ch.x0 - prev.x1
            if gap > max(1.1, min(prev.size, ch.size) * 0.16):
                parts.append(" ")
        parts.append(ch.decoded)
        if ch.combining_marks:
            parts.extend(ch.combining_marks)
        prev = ch
    return "".join(parts).strip()


def _detect_visual_bands(
    page: pymupdf.Page,
    rows: list[list[_CharItem]],
    unmapped_chars: set[tuple[str, str]],
) -> list[_VisualBand]:
    """Detect Figures, Tables, and Display Equations to crop as crisp PNGs."""
    page_w = page.rect.width
    page_h = page.rect.height
    drawings = page.get_drawings()
    imgs = page.get_image_info(xrefs=True)

    # Precompute non-background vector lines/boxes
    thin_h_lines: list[tuple[float, float, float]] = []  # (y, x0, x1)
    visual_boxes: list[pymupdf.Rect] = []
    for d in drawings:
        r = d.get("rect")
        if r is None or r.is_empty:
            continue
        if r.y1 < 46.0 or r.y0 > page_h - 32.0:
            continue
        if _is_light_fill_box(d):
            continue
        w, h = r.width, r.height
        # Skip page-wide thin hairlines near header/footer
        if h <= 2.2 and w >= 8.0:
            thin_h_lines.append(((r.y0 + r.y1) * 0.5, r.x0, r.x1))
        if h > 10.0 and w > 12.0 and not (w > page_w * 0.90 and h > page_h * 0.80):
            visual_boxes.append(pymupdf.Rect(r))
        elif h <= 2.2 and w >= 120.0:
            visual_boxes.append(pymupdf.Rect(r.x0, r.y0 - 2.0, r.x1, r.y1 + 2.0))

    for info in imgs:
        bbox = info.get("bbox")
        if not bbox:
            continue
        ir = pymupdf.Rect(bbox) & page.rect
        if ir.width > 30 and ir.height > 20 and ir.y0 >= 44 and ir.y1 <= page_h - 30:
            visual_boxes.append(ir)

    row_meta: list[dict[str, Any]] = []
    for r in rows:
        txt = _row_plain_text(r)
        by = _row_baseline(r)
        x0 = min(ch.x0 for ch in r)
        x1 = max(ch.x1 for ch in r)
        y0 = min(ch.y_top for ch in r)
        y1 = max(ch.y_bot for ch in r)
        fonts = {ch.clean_font for ch in r}
        is_frutiger = any("frutiger" in f.lower() for f in fonts)
        is_times_prose = (
            any("times" in f.lower() for f in fonts)
            and (x1 - x0) >= 250.0
            and len(re.findall(r"[A-Za-z]{2,}", txt)) >= 6
            and not _EQ_TAG_RE.search(txt)
        )
        has_eq_tag = bool(_EQ_TAG_RE.search(txt)) and x1 >= page_w * 0.78
        has_tall = any(
            ch.c in _TALL_MATH_GLYPHS.get(ch.clean_font, set())
            for ch in r
        )
        has_unmapped = any((ch.clean_font, ch.c) in unmapped_chars for ch in r)
        is_fig_cap = bool(_FIG_CAPTION_RE.match(txt)) and any(
            ("helvetica" in f.lower() or "frutiger" in f.lower()) for f in fonts
        )
        is_tab_cap = bool(_TAB_CAPTION_RE.match(txt)) and any(
            ("helvetica" in f.lower() or "frutiger" in f.lower()) for f in fonts
        )
        row_meta.append(
            {
                "rows": r,
                "text": txt,
                "by": by,
                "x0": x0,
                "x1": x1,
                "y0": y0,
                "y1": y1,
                "is_frutiger": is_frutiger,
                "is_times_prose": is_times_prose,
                "has_eq_tag": has_eq_tag,
                "has_tall": has_tall,
                "has_unmapped": has_unmapped,
                "is_fig_cap": is_fig_cap,
                "is_tab_cap": is_tab_cap,
                "is_eq_trigger": False,
                "claimed": False,
            }
        )

    bands: list[_VisualBand] = []

    # 1. Figures and Tables
    for i, m in enumerate(row_meta):
        if m["claimed"]:
            continue
        if not (m["is_fig_cap"] or m["is_tab_cap"]):
            continue
        kind = "fig" if m["is_fig_cap"] else "table"
        cap_lines = [m["text"]]
        cap_end_y = m["y1"]
        j = i + 1
        while j < len(row_meta) and (row_meta[j]["by"] - row_meta[j - 1]["by"]) <= 15.5:
            nxt = row_meta[j]
            if nxt["is_times_prose"] or nxt["is_frutiger"]:
                break
            if any("helvetica" in ch.clean_font.lower() for ch in nxt["rows"]):
                if len(nxt["text"]) < 140 and not nxt["is_fig_cap"] and not nxt["is_tab_cap"]:
                    # Check if this next line is already a table header (much shorter or different x)
                    if kind == "table" and (nxt["x0"] > m["x0"] + 30 or nxt["by"] - cap_end_y > 18):
                        break
                    if (nxt["by"] - row_meta[j - 1]["by"]) <= 13.5:
                        cap_lines.append(nxt["text"])
                        cap_end_y = nxt["y1"]
                        j += 1
                        continue
            break

        # Find all visual boxes/drawings/Frutiger labels belonging to this Figure/Table below cap_end_y
        start_y = cap_end_y - 1.0
        end_y = start_y
        min_x = min(m["x0"], 80.0)
        max_x = max(m["x1"], page_w - 30.0)

        # Scan downward while we see vector drawings, images, Frutiger labels, or short non-prose cells
        # Stop as soon as we hit a normal TimesLTStd prose line (below any drawings)
        cur_y = start_y
        hit_any_visual = False
        # First check if a visual box starts within 60 pt below caption
        for vb in visual_boxes:
            if vb.y0 >= start_y - 8.0 and vb.y0 <= start_y + 70.0:
                hit_any_visual = True
                end_y = max(end_y, vb.y1)
                min_x = min(min_x, vb.x0)
                max_x = max(max_x, vb.x1)

        if kind == "table":
            # Table end: find the last horizontal rule <= 400 pt below caption before a prose block
            # Stop if we hit a Times prose line strictly after a horizontal rule
            k = j
            while k < len(row_meta):
                rm = row_meta[k]
                if rm["by"] > start_y + 480.0:
                    break
                if rm["is_times_prose"] and rm["by"] > end_y + 8.0:
                    break
                if rm["is_fig_cap"] or rm["is_tab_cap"]:
                    break
                if _SOURCE_LINE_RE.match(rm["text"]):
                    end_y = max(end_y, rm["y1"])
                    hit_any_visual = True
                    break
                if rm["is_frutiger"] or (not rm["is_times_prose"]):
                    # Check if connected by a nearby horizontal rule or within table height
                    near_rule = any(
                        (start_y - 5 <= ry <= rm["by"] + 35) and (rx1 - rx0 >= 150)
                        for ry, rx0, rx1 in thin_h_lines
                    )
                    if rm["is_frutiger"] or near_rule or rm["by"] <= end_y + 22.0:
                        end_y = max(end_y, rm["y1"])
                        min_x = min(min_x, rm["x0"])
                        max_x = max(max_x, rm["x1"])
                        hit_any_visual = True
                        k += 1
                        continue
                break
            # Extend to include any bottom table border line
            for ry, rx0, rx1 in thin_h_lines:
                if end_y - 4 <= ry <= end_y + 18 and (rx1 - rx0) >= 150:
                    end_y = max(end_y, ry + 3.0)
                    min_x = min(min_x, rx0)
                    max_x = max(max_x, rx1)
        else:
            # Figure: absorb overlapping drawings/images & Frutiger axis labels
            changed = True
            while changed:
                changed = False
                for vb in visual_boxes:
                    if vb.y0 <= end_y + 28.0 and vb.y1 > end_y + 1.0 and vb.y0 >= start_y - 10.0:
                        end_y = max(end_y, vb.y1)
                        min_x = min(min_x, vb.x0)
                        max_x = max(max_x, vb.x1)
                        hit_any_visual = True
                        changed = True
                for rm in row_meta[j:]:
                    if rm["is_times_prose"] or rm["is_fig_cap"] or rm["is_tab_cap"]:
                        continue
                    if start_y - 4.0 <= rm["by"] <= end_y + 22.0 and (rm["is_frutiger"] or _SOURCE_LINE_RE.match(rm["text"])):
                        if rm["y1"] > end_y + 0.5:
                            end_y = max(end_y, rm["y1"])
                            min_x = min(min_x, rm["x0"])
                            max_x = max(max_x, rm["x1"])
                            hit_any_visual = True
                            changed = True

        if hit_any_visual and (end_y - start_y) >= 24.0:
            # Ensure we don't accidentally swallow a normal prose line below
            for rm in row_meta[j:]:
                if rm["is_times_prose"] and rm["by"] > start_y + 10.0 and rm["y0"] < end_y:
                    end_y = min(end_y, rm["y0"] - 3.0)
                    break
            if end_y - start_y >= 20.0:
                for k in range(i, len(row_meta)):
                    if m["y0"] - 2.0 <= row_meta[k]["by"] <= end_y + 4.0:
                        row_meta[k]["claimed"] = True
                bands.append(
                    _VisualBand(
                        kind=kind,
                        y0=max(46.0, start_y - 2.0),
                        y1=min(page_h - 32.0, end_y + 6.0),
                        x0=max(20.0, min_x - 8.0),
                        x1=min(page_w - 18.0, max_x + 8.0),
                        caption=" ".join(cap_lines),
                        color=(kind == "fig"),
                    )
                )

    # 2. Identify fraction bars (short/medium horizontal rule between text above & below)
    fraction_ys: list[float] = []
    for ry, rx0, rx1 in thin_h_lines:
        w = rx1 - rx0
        if not (10.0 <= w <= 260.0):
            continue
        has_above = False
        has_below = False
        for rm in row_meta:
            if rm["claimed"] or rm["is_times_prose"]:
                continue
            if rm["x1"] < rx0 - 6 or rm["x0"] > rx1 + 6:
                continue
            if 0.5 <= (ry - rm["by"]) <= 16.0:
                has_above = True
            if 1.0 <= (rm["by"] - ry) <= 18.0:
                has_below = True
        if has_above and has_below:
            fraction_ys.append(ry)

    # 3. Mark display equation trigger rows
    for rm in row_meta:
        if rm["claimed"]:
            continue
        if rm["has_eq_tag"] or rm["has_tall"] or rm["has_unmapped"]:
            rm["is_eq_trigger"] = True
        elif any(abs(rm["by"] - fy) <= 14.0 for fy in fraction_ys) and not rm["is_times_prose"]:
            rm["is_eq_trigger"] = True

    # 4. Expand each equation trigger into a clean tight vertical band stopping at prose lines
    i = 0
    while i < len(row_meta):
        rm = row_meta[i]
        if rm["claimed"] or not rm["is_eq_trigger"]:
            i += 1
            continue
        eq_top = rm["y0"]
        eq_bot = rm["y1"]
        eq_x0 = rm["x0"]
        eq_x1 = rm["x1"]
        idxs = [i]

        # Expand upward over tightly stacked non-prose formula lines (e.g. numerator / upper limit)
        u = i - 1
        while u >= 0:
            prev = row_meta[u]
            if prev["claimed"] or prev["is_times_prose"] or prev["is_fig_cap"] or prev["is_tab_cap"]:
                break
            gap = eq_top - prev["y1"]
            if gap > 13.0:
                break
            # Stop at clear section headings
            if any("helvetica" in ch.clean_font.lower() and ch.size >= 10.5 for ch in prev["rows"]):
                break
            if prev["is_eq_trigger"] or (
                (prev["x1"] - prev["x0"]) < 260.0
                and len(re.findall(r"[A-Za-z]{4,}", prev["text"])) <= 1
                and not prev["text"].rstrip().endswith(":")
                and not re.match(r"^[a-z].*[.,:;]$", prev["text"].strip())
                and gap <= 9.0
            ):
                eq_top = min(eq_top, prev["y0"])
                eq_x0 = min(eq_x0, prev["x0"])
                eq_x1 = max(eq_x1, prev["x1"])
                idxs.append(u)
                u -= 1
                continue
            break

        # Expand downward over tightly stacked non-prose formula lines (e.g. denominator / lower limit)
        d = i + 1
        while d < len(row_meta):
            nxt = row_meta[d]
            if nxt["claimed"] or nxt["is_times_prose"] or nxt["is_fig_cap"] or nxt["is_tab_cap"]:
                break
            gap = nxt["y0"] - eq_bot
            if gap > 13.0:
                break
            if any("helvetica" in ch.clean_font.lower() and ch.size >= 10.5 for ch in nxt["rows"]):
                break
            if nxt["is_eq_trigger"] or (
                (nxt["x1"] - nxt["x0"]) < 260.0
                and len(re.findall(r"[A-Za-z]{4,}", nxt["text"])) <= 1
                and not re.match(r"^[a-z].*[.,:;]$", nxt["text"].strip())
                and gap <= 9.0
            ):
                eq_bot = max(eq_bot, nxt["y1"])
                eq_x0 = min(eq_x0, nxt["x0"])
                eq_x1 = max(eq_x1, nxt["x1"])
                idxs.append(d)
                d += 1
                continue
            break

        # Clamp strictly away from adjacent unclaimed prose lines
        for other in row_meta:
            if other["claimed"] or other["is_eq_trigger"]:
                continue
            if other["is_times_prose"]:
                if other["by"] < rm["by"] and other["y1"] > eq_top - 2.0:
                    eq_top = max(eq_top, other["y1"] + 1.2)
                if other["by"] > rm["by"] and other["y0"] < eq_bot + 2.0:
                    eq_bot = min(eq_bot, other["y0"] - 1.2)

        for k in idxs:
            row_meta[k]["claimed"] = True

        # Widen crop if numbered equation tag is present so right-aligned tag stays crisp
        if any(row_meta[k]["has_eq_tag"] for k in idxs):
            eq_x0 = min(eq_x0, 125.0)
            eq_x1 = max(eq_x1, page_w - 28.0)

        # Include tall fraction/summation overhang safely, THEN clamp strictly away from prose
        pad_top = 4.0 if any(row_meta[k]["has_tall"] for k in idxs) else 2.5
        pad_bot = 5.0 if any(row_meta[k]["has_tall"] for k in idxs) else 2.5
        crop_y0 = eq_top - pad_top
        crop_y1 = eq_bot + pad_bot
        for other in row_meta:
            if other["claimed"] or other["is_eq_trigger"]:
                continue
            if other["is_times_prose"] or other["is_fig_cap"] or other["is_tab_cap"]:
                if other["by"] < rm["by"]:
                    # Use real descender-safe bottom of upper prose line
                    crop_y0 = max(crop_y0, other["by"] + 3.2)
                elif other["by"] > rm["by"]:
                    # Use real ascender-safe top of lower prose line
                    crop_y1 = min(crop_y1, other["by"] - 8.6)
        if crop_y1 <= crop_y0 + 4.0:
            crop_y0 = eq_top - 1.0
            crop_y1 = eq_bot + 1.0
        bands.append(
            _VisualBand(
                kind="eq",
                y0=max(46.0, crop_y0),
                y1=min(page_h - 32.0, crop_y1),
                x0=max(20.0, eq_x0 - 6.0),
                x1=min(page_w - 18.0, eq_x1 + 6.0),
                caption="Equation",
                color=False,
            )
        )
        i = d

    # Sort all bands top-to-bottom and merge overlapping eq bands
    bands.sort(key=lambda b: b.y0)
    merged: list[_VisualBand] = []
    for b in bands:
        if merged and merged[-1].kind == "eq" and b.kind == "eq" and b.y0 <= merged[-1].y1 + 2.0:
            merged[-1].y1 = max(merged[-1].y1, b.y1)
            merged[-1].x0 = min(merged[-1].x0, b.x0)
            merged[-1].x1 = max(merged[-1].x1, b.x1)
        else:
            merged.append(b)
    return merged


def _format_row_html(row: list[_CharItem], base_y: float) -> str:
    """Render one prose row to clean XHTML preserving inline math, sup/sub, bold, and italic."""
    if not row:
        return ""
    tokens: list[tuple[str, str]] = []  # (script_mode, html_piece)
    prev: _CharItem | None = None

    for ch in row:
        if ch.c.isspace():
            continue
        space_before = False
        if prev is not None:
            gap = ch.x0 - prev.x1
            if gap > max(1.1, min(prev.size, ch.size) * 0.16):
                space_before = True

        # Detect superscript / subscript from baseline delta + smaller font size
        dy = ch.oy - base_y
        mode = "norm"
        if ch.size <= 8.6:
            if dy <= -1.7:
                mode = "sup"
            elif dy >= 1.7:
                mode = "sub"
        elif dy <= -3.2:
            mode = "sup"
        elif dy >= 3.2:
            mode = "sub"

        txt = ch.decoded
        if ch.combining_marks:
            txt += "".join(ch.combining_marks)
        piece = html.escape(txt)
        if ch.is_italic and not ch.is_custom:
            piece = f"<em>{piece}</em>"
        elif ch.is_bold and (not ch.is_custom or ch.clean_font in ("WWDOC04", "MathematicalPiOTF4")):
            piece = f"<strong>{piece}</strong>"

        if space_before:
            tokens.append(("norm", " "))
        tokens.append((mode, piece))
        prev = ch

    # Coalesce adjacent identical tags cleanly
    out: list[str] = []
    cur_mode = "norm"
    buf: list[str] = []

    def _flush() -> None:
        if not buf:
            return
        chunk = "".join(buf)
        if cur_mode == "sup":
            out.append(f"<sup>{chunk}</sup>")
        elif cur_mode == "sub":
            out.append(f"<sub>{chunk}</sub>")
        else:
            out.append(chunk)
        buf.clear()

    for m, p in tokens:
        if m != cur_mode:
            _flush()
            cur_mode = m
        buf.append(p)
    _flush()

    res = "".join(out)
    # Collapse redundant adjacent </em><em> and </strong><strong>
    res = res.replace("</em><em>", "").replace("</strong><strong>", "")
    res = re.sub(r"\s{2,}", " ", res).strip()
    return res


def _join_en_hyphen(left_html: str, right_html: str) -> str:
    """Join hyphenated line break in English academic prose without destroying real compounds."""
    if not left_html.endswith("-"):
        return left_html + " " + right_html
    m_l = re.search(r"([A-Za-z]+)-$", re.sub(r"<[^>]+>", "", left_html))
    m_r = re.match(r"^([A-Za-z]+)", re.sub(r"<[^>]+>", "", right_html))
    if not m_l or not m_r:
        return left_html + right_html
    lw = m_l.group(1).lower()
    if lw in _HYPHEN_KEEP_PREFIXES:
        return left_html + right_html
    return left_html[:-1] + right_html


def _attach_vector_overbars(page: pymupdf.Page, rows: list[list[_CharItem]]) -> None:
    """Convert short horizontal vector rules directly above single variables into combining macron."""
    for d in page.get_drawings():
        r = d.get("rect")
        if r is None or r.is_empty:
            continue
        w, h = r.width, r.height
        if not (2.5 <= w <= 12.0 and h <= 1.2):
            continue
        ry = (r.y0 + r.y1) * 0.5
        rcx = (r.x0 + r.x1) * 0.5
        best: _CharItem | None = None
        best_dx = 999.0
        for row in rows:
            for ch in row:
                if ch.c.isspace() or ch.is_custom:
                    continue
                if 0.3 <= (ch.y_top - ry) <= 5.5 and abs(ch.cx - rcx) <= 5.5:
                    dx = abs(ch.cx - rcx)
                    if dx < best_dx:
                        best_dx = dx
                        best = ch
        if best is not None and "\u0304" not in best.combining_marks:
            best.combining_marks.append("\u0304")


def _attach_drop_caps(rows: list[list[_CharItem]]) -> list[list[_CharItem]]:
    """Detect oversized single-letter chapter drop caps and merge them onto the opening prose row."""
    drop_caps: list[_CharItem] = []
    cleaned_rows: list[list[_CharItem]] = []
    for r in rows:
        non_space = [ch for ch in r if not ch.c.isspace()]
        if len(non_space) == 1 and non_space[0].size >= 28.0 and non_space[0].decoded.isalpha():
            drop_caps.append(non_space[0])
            continue
        # Handle rare case where a drop cap got clustered onto an adjacent line
        big_in_row = [ch for ch in non_space if ch.size >= 28.0 and ch.decoded.isalpha()]
        if big_in_row and len(non_space) > len(big_in_row):
            rest = [ch for ch in r if ch not in big_in_row]
            drop_caps.extend(big_in_row)
            if rest:
                cleaned_rows.append(rest)
            continue
        cleaned_rows.append(r)

    for dc in drop_caps:
        best_idx = -1
        best_y = 9999.0
        for idx, r in enumerate(cleaned_rows):
            if not r:
                continue
            by = _row_baseline(r)
            rx0 = min(ch.x0 for ch in r)
            if (dc.oy - 42.0) <= by <= (dc.oy - 14.0) and rx0 >= dc.x0 + 12.0:
                if by < best_y:
                    best_y = by
                    best_idx = idx
        if best_idx >= 0:
            target = cleaned_rows[best_idx]
            first = target[0]
            dc_copy = _CharItem(
                c=dc.c,
                font=first.font,
                clean_font=first.clean_font,
                size=first.size,
                flags=first.flags,
                x0=first.x0 - 0.5,
                x1=first.x0 - 0.1,
                ox=first.ox - 0.5,
                oy=first.oy,
                is_custom=False,
                is_bold=False,
                is_italic=False,
                decoded=dc.decoded.upper(),
            )
            cleaned_rows[best_idx] = [dc_copy, *target]
    return cleaned_rows


def _extract_filtered_toc(
    doc: pymupdf.Document,
    page_indices: list[int],
) -> list[tuple[int, str, int]]:
    """Return filtered native PDF TOC entries ``(level, title, 0_based_page)`` inside ``page_indices``.

    Synthesizes the parent chapter entry when a partial slice starts inside a chapter's
    subsections (e.g. Ch 3 starting at section 3-1 on p. 85 while Ch 3 opened on p. 84).
    """
    selected = set(page_indices)
    if not selected:
        return []
    entries: list[tuple[int, str, int]] = []
    last_chapter: tuple[int, str] | None = None
    emitted_chapters: set[str] = set()
    for lvl, title, pg_1 in doc.get_toc():
        if pg_1 < 1:
            continue
        clean_t = " ".join((title or "").split()).strip()
        if not clean_t or clean_t.lower().endswith(".pdf"):
            continue
        ilvl = int(lvl)
        is_chap = _is_chapter_heading_entry(clean_t, ilvl)
        if is_chap:
            last_chapter = (ilvl, clean_t)
        idx = pg_1 - 1
        if idx in selected:
            if is_chap:
                emitted_chapters.add(clean_t)
            elif last_chapter is not None and last_chapter[1] not in emitted_chapters:
                entries.append((last_chapter[0], last_chapter[1], idx))
                emitted_chapters.add(last_chapter[1])
            entries.append((ilvl, clean_t, idx))
    return entries


def _is_chapter_heading_entry(title: str, level: int) -> bool:
    t = title.strip()
    if re.match(r"^(Ch|Chapter|Appendix|Part)\s+[\dA-G]", t, re.I):
        return True
    if t in ("Brief Contents", "Contents", "Preface", "About the Author", "References", "Glossary", "Index"):
        return True
    return level <= 2 and not re.match(r"^\d+-\d+", t)


def build_hybrid_math_epub(
    file_path: str,
    output_path: str,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
    book_title: str | None = None,
    book_author: str | None = None,
    language: str = "en",
) -> ConversionResult:
    """Build a Kindle-ready hybrid EPUB preserving inline math via glyph maps and visual crops as PNG."""
    src = resolve_path(file_path)
    dst = resolve_path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {file_path}")

    glyph_maps = load_glyph_maps()
    if not glyph_maps:
        raise RuntimeError("math_font_maps.json not found or empty; generate glyph maps first.")

    stats = {"eq_png": 0, "fig_png": 0, "table_png": 0, "unmapped_glyphs": 0}
    images_to_add: list[tuple[str, bytes]] = []

    with pymupdf.open(src) as doc:
        page_indices = parse_page_range(page_range, len(doc))
        if not page_indices:
            raise ValueError("No pages selected for conversion.")

        meta = doc.metadata or {}
        final_title = (book_title or meta.get("title") or src.stem).strip()
        final_author = (book_author or meta.get("author") or "").strip()

        toc_entries = _extract_filtered_toc(doc, page_indices)
        toc_by_page: defaultdict[int, list[tuple[int, str]]] = defaultdict(list)
        for lvl, title, idx in toc_entries:
            toc_by_page[idx].append((lvl, title))

        # Split chapters whenever a chapter-level TOC entry begins on a page
        # (for single-chapter or partial slices, start with first chapter title cleanly)
        chapters: list[dict[str, Any]] = []
        current_chap: dict[str, Any] = {
            "title": "Introduction",
            "blocks": [],
            "subsecs": [],  # (anchor_id, sub_title)
        }
        anchor_seq = 0
        img_seq = 0
        last_para_plain = ""

        def _push_chapter(new_title: str) -> None:
            nonlocal current_chap, last_para_plain
            if current_chap["blocks"]:
                chapters.append(current_chap)
            current_chap = {
                "title": new_title,
                "blocks": [f"<h1>{html.escape(new_title)}</h1>"],
                "subsecs": [],
            }
            last_para_plain = ""

        # Check if first page starts with a subsection rather than a chapter entry
        first_page_toc = toc_by_page.get(page_indices[0], [])
        if first_page_toc and any(_is_chapter_heading_entry(t, l) for l, t in first_page_toc):
            first_ch_title = next(t for l, t in first_page_toc if _is_chapter_heading_entry(t, l))
            current_chap = {
                "title": first_ch_title,
                "blocks": [f"<h1>{html.escape(first_ch_title)}</h1>"],
                "subsecs": [],
            }
        elif first_page_toc:
            current_chap = {
                "title": first_page_toc[0][1],
                "blocks": [f"<h1>{html.escape(first_page_toc[0][1])}</h1>"],
                "subsecs": [],
            }
        else:
            current_chap = {
                "title": final_title,
                "blocks": [f"<h1>{html.escape(final_title)}</h1>"],
                "subsecs": [],
            }

        for p_pos, idx in enumerate(page_indices):
            page = doc[idx]
            page_toc = toc_by_page.get(idx, [])

            # Handle chapter boundary (skip re-pushing the exact initial title on p_pos == 0)
            chap_entries = [(l, t) for l, t in page_toc if _is_chapter_heading_entry(t, l)]
            sub_entries = [(l, t) for l, t in page_toc if not _is_chapter_heading_entry(t, l)]

            if chap_entries and p_pos > 0:
                _push_chapter(chap_entries[0][1])

            # Add invisible/visible anchor markers for TOC subsections starting on this page
            # (we'll match inline heading text when possible, else place a clean anchor before the page)
            pending_subsecs: list[tuple[str, str]] = []
            for _, stitle in sub_entries:
                if p_pos == 0 and stitle == current_chap["title"]:
                    continue
                anchor_seq += 1
                aid = f"sub_{anchor_seq}"
                pending_subsecs.append((aid, stitle))
                current_chap["subsecs"].append((aid, stitle))

            chars, unmapped = _extract_page_chars(page, glyph_maps)
            unmapped_set = set(unmapped)
            stats["unmapped_glyphs"] += len(unmapped)
            rows = _attach_drop_caps(_cluster_rows(chars))
            _attach_vector_overbars(page, rows)
            bands = _detect_visual_bands(page, rows, unmapped_set)

            # Estimate dominant left margin of main prose column for indentation detection
            prose_x0s = [
                min(ch.x0 for ch in r)
                for r in rows
                if any("times" in ch.clean_font.lower() for ch in r)
                and (max(ch.x1 for ch in r) - min(ch.x0 for ch in r)) >= 200.0
            ]
            col_x0 = float(np.percentile(prose_x0s, 20)) if prose_x0s else 100.0

            # Build unified vertical stream of main prose/bands, isolating side-by-side Exploring Further callout rows
            stream: list[tuple[float, str, Any]] = []
            callout_rows: list[tuple[float, list[_CharItem]]] = []
            for b in bands:
                stream.append((b.y0, "band", b))
            for r in rows:
                by = _row_baseline(r)
                # Drop rows consumed inside any visual band
                if any((b.y0 - 2.0) <= by <= (b.y1 + 2.0) for b in bands):
                    continue
                r_fonts = [ch.clean_font.lower() for ch in r if not ch.c.isspace()]
                n_box = sum(
                    1 for f in r_fonts if ("helveticaneueltstd-lt" in f or "blkcn" in f or "helveticaneueltstd-hv" in f)
                )
                r_plain = _row_plain_text(r)
                is_ef_box = (
                    (n_box >= max(2, int(len(r_fonts) * 0.55)))
                    and not re.match(r"^\d+-\d+", r_plain)
                    and not re.match(r"^(Example|Theorem|Assumption|Definition)\s+\d", r_plain)
                )
                if is_ef_box:
                    callout_rows.append((by, r))
                else:
                    stream.append((by, "row", r))
            stream.sort(key=lambda item: item[0])
            callout_rows.sort(key=lambda item: item[0])

            # Emit pending subsection anchor matching page top if no heading matched yet
            matched_pending: set[str] = set()
            prev_row_y: float | None = None
            page_start_block_idx = len(current_chap["blocks"])

            for item_y, item_kind, payload in stream:
                if item_kind == "band":
                    b: _VisualBand = payload
                    png_bytes = _render_crop_png(
                        page,
                        pymupdf.Rect(b.x0, b.y0, b.x1, b.y1),
                        dpi=240 if b.kind == "eq" else 200,
                        grayscale=(not b.color),
                    )
                    if not png_bytes:
                        continue
                    img_seq += 1
                    img_name = f"images/{b.kind}_{img_seq:04d}.png"
                    images_to_add.append((img_name, png_bytes))
                    if b.kind == "eq":
                        stats["eq_png"] += 1
                        current_chap["blocks"].append(
                            f'<figure class="eq"><img src="{img_name}" alt="Equation"/></figure>'
                        )
                    elif b.kind == "table":
                        stats["table_png"] += 1
                        cap_html = f"<figcaption>{html.escape(b.caption)}</figcaption>" if b.caption else ""
                        current_chap["blocks"].append(
                            f'<figure class="table-crop">{cap_html}<img src="{img_name}" alt="{html.escape(b.caption or "Table")}"/></figure>'
                        )
                    else:
                        stats["fig_png"] += 1
                        cap_html = f"<figcaption>{html.escape(b.caption)}</figcaption>" if b.caption else ""
                        current_chap["blocks"].append(
                            f'<figure class="fig-crop">{cap_html}<img src="{img_name}" alt="{html.escape(b.caption or "Figure")}"/></figure>'
                        )
                    last_para_plain = ""
                    prev_row_y = b.y1
                    continue

                # Prose row
                r: list[_CharItem] = payload
                plain = _row_plain_text(r)
                base_y = _row_baseline(r)
                if not plain or (re.match(r"^\d{1,4}$", plain) and (base_y < 52.0 or base_y > page.rect.height - 52.0)):
                    continue
                if re.match(r"^\d{1,4}$", plain):
                    continue
                r_html = _format_row_html(r, base_y)
                if not r_html:
                    continue

                # Skip duplicated chapter title heading line right after _push_chapter
                if prev_row_y is None and plain.lower().startswith(current_chap["title"].lower()[:18]):
                    prev_row_y = base_y
                    continue

                fonts = {ch.clean_font.lower() for ch in r}
                avg_sz = float(np.mean([ch.size for ch in r if not ch.c.isspace()]))
                is_sans_heading = (
                    any("helveticaneue" in f for f in fonts)
                    and len(plain) <= 130
                    and (avg_sz >= 10.5 or re.match(r"^\d+-\d+[a-z]?\s", plain))
                )

                # Check if this line matches one of the pending PDF TOC subheadings
                matched_aid = None
                for aid, stitle in pending_subsecs:
                    if aid in matched_pending:
                        continue
                    s_prefix = stitle[:16].lower().strip()
                    if s_prefix and plain.lower().startswith(s_prefix[: min(10, len(s_prefix))]):
                        matched_aid = aid
                        matched_pending.add(aid)
                        break

                if is_sans_heading or matched_aid:
                    aid_attr = f' id="{matched_aid}"' if matched_aid else ""
                    tag = "h2" if (re.match(r"^\d+-\d+\s", plain) or matched_aid) else "h3"
                    cls = "subsec" if tag == "h2" else "subsubsec"
                    current_chap["blocks"].append(f'<{tag} class="{cls}"{aid_attr}>{r_html}</{tag}>')
                    last_para_plain = ""
                    prev_row_y = base_y
                    continue

                # Decide whether to merge with previous <p> or start a new <p>
                # Wooldridge body leading is ~15.0 pt; detect true paragraph starts via indentation or larger gap.
                gap_y = (base_y - prev_row_y) if prev_row_y is not None else 999.0
                row_x0 = min(ch.x0 for ch in r)
                is_indented = (row_x0 - col_x0) >= 8.0
                starts_lower = bool(re.match(r"^[a-z,;:\)\]]", plain))
                prev_ends_sent = bool(re.search(r'[.!?:"”»]\d*$', last_para_plain))
                can_merge = (
                    bool(current_chap["blocks"])
                    and current_chap["blocks"][-1].startswith("<p")
                    and current_chap["blocks"][-1].endswith("</p>")
                    and (
                        (gap_y <= 17.8 and not (is_indented and prev_ends_sent))
                        or (prev_row_y is None and (starts_lower or not prev_ends_sent))
                        or starts_lower
                    )
                )

                if can_merge:
                    prev_tag = current_chap["blocks"][-1]
                    m_open = re.match(r"^(<p[^>]*>)(.*)</p>$", prev_tag, re.S)
                    if m_open:
                        open_t, inner = m_open.group(1), m_open.group(2)
                        merged = _join_en_hyphen(inner, r_html)
                        current_chap["blocks"][-1] = f"{open_t}{merged}</p>"
                        last_para_plain = (last_para_plain + " " + plain).strip()
                        prev_row_y = base_y
                        continue

                p_cls = ' class="no-indent"' if (not last_para_plain or prev_row_y is None) else ""
                current_chap["blocks"].append(f"<p{p_cls}>{r_html}</p>")
                last_para_plain = plain
                prev_row_y = base_y

            # Emit any isolated Exploring Further / sidebar callout box cleanly at end of page
            if callout_rows:
                box_parts: list[str] = []
                box_prev_y: float | None = None
                for c_y, c_row in callout_rows:
                    c_plain = _row_plain_text(c_row)
                    if not c_plain:
                        continue
                    c_html = _format_row_html(c_row, _row_baseline(c_row))
                    if re.match(r"^Exploring\s+Further", c_plain, re.I):
                        box_parts.append(f'<p class="callout-title">{c_html}</p>')
                    elif box_parts and box_parts[-1].startswith("<p>") and box_prev_y is not None and (c_y - box_prev_y) <= 16.0:
                        inner = box_parts[-1][3:-4]
                        box_parts[-1] = f"<p>{_join_en_hyphen(inner, c_html)}</p>"
                    else:
                        box_parts.append(f"<p>{c_html}</p>")
                    box_prev_y = c_y
                if box_parts:
                    current_chap["blocks"].append(
                        '<aside class="exploring-further">' + "\n".join(box_parts) + "</aside>"
                    )
                    last_para_plain = ""

            # Insert any unmatched subsection anchor right at the start of this page's content
            for offset, (aid, stitle) in enumerate((p for p in pending_subsecs if p[0] not in matched_pending)):
                current_chap["blocks"].insert(
                    min(page_start_block_idx + offset, len(current_chap["blocks"])),
                    f'<h2 class="subsec" id="{aid}">{html.escape(stitle)}</h2>',
                )

        if current_chap["blocks"]:
            chapters.append(current_chap)

    # Assemble EPUB3 with full hierarchical nav.xhtml + toc.ncx
    book = epub.EpubBook()
    book.set_identifier(f"mcp-pdf-kindle-hybrid-{dst.stem}")
    book.set_title(final_title)
    book.set_language(language)
    if final_author:
        book.add_author(final_author)

    style_item = epub.EpubItem(
        uid="style_hybrid",
        file_name="style/nav.css",
        media_type="text/css",
        content=HYBRID_MATH_CSS,
    )
    book.add_item(style_item)

    for img_name, png_bytes in images_to_add:
        uid = img_name.replace("/", "_").replace(".", "_")
        book.add_item(
            epub.EpubImage(
                uid=uid,
                file_name=img_name,
                media_type="image/png",
                content=png_bytes,
            )
        )

    epub_chapters: list[epub.EpubHtml] = []
    toc_tree: list[Any] = []

    for c_idx, chap_data in enumerate(chapters, start=1):
        chap_file = f"chap_{c_idx:03d}.xhtml"
        raw_html = (
            "<html><head><title>"
            + html.escape(chap_data["title"])
            + '</title><link rel="stylesheet" href="style/nav.css" type="text/css"/></head><body>'
            + "\n".join(chap_data["blocks"])
            + "</body></html>"
        )
        soup = BeautifulSoup(raw_html, "html.parser")
        echap = epub.EpubHtml(title=chap_data["title"], file_name=chap_file, lang=language)
        echap.content = str(soup)
        echap.add_item(style_item)
        book.add_item(echap)
        epub_chapters.append(echap)

        sub_links = [
            epub.Link(f"{chap_file}#{aid}", stitle, f"sec_{c_idx}_{aid}")
            for aid, stitle in chap_data["subsecs"]
        ]
        ch_link = epub.Link(chap_file, chap_data["title"], f"chap_{c_idx}")
        if sub_links:
            toc_tree.append((ch_link, sub_links))
        else:
            toc_tree.append(ch_link)

    book.toc = tuple(toc_tree)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", *epub_chapters]

    dst.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(dst), book)
    size_mb = round(dst.stat().st_size / (1024 * 1024), 3)

    return ConversionResult(
        status="success",
        strategy="epub_reflow_structured",
        kindle_profile=kindle_profile,
        output_path=display_path(dst),
        file_size_mb=size_mb,
        pages_processed=len(page_indices),
        output_pages_or_chapters=len(epub_chapters),
        notes=(
            f"Hybrid Math EPUB: {len(epub_chapters)} chapter(s), "
            f"{stats['eq_png']} eq PNG(s), {stats['table_png']} table PNG(s), "
            f"{stats['fig_png']} fig PNG(s), {stats['unmapped_glyphs']} unmapped glyph(s)."
        ),
    )
