"""Decoder and glyph-sheet generator for proprietary PDF math fonts without ToUnicode CMaps.

Supports Cengage/Wooldridge fonts (``WWDOC01``–``WWDOC17``, ``MathematicalPi*``) and
provides a reusable sprite-sheet workflow so a single visual audit decodes an entire book.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageDraw, ImageFont

CUSTOM_MATH_FONT_PREFIXES = ("wwdoc", "mathematicalpi")
DEFAULT_MAP_PATH = Path(__file__).with_name("math_font_maps.json")

_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")

# Characters that represent combining accents (e.g. hat/bar/tilde) placed over the preceding glyph.
COMBINING_CHARS = {
    "\u0302",  # combining circumflex (hat)
    "\u0304",  # combining macron (bar/overline)
    "\u0303",  # combining tilde
    "\u0307",  # combining dot above
    "\u0308",  # combining diaeresis
    "\u0300",  # combining grave
    "\u0301",  # combining acute
}


def normalize_font_name(font_name: str) -> str:
    """Strip PDF subset prefix (e.g., ``MWMPSX+MathematicalPiOTF1`` -> ``MathematicalPiOTF1``)."""
    name = (font_name or "").strip()
    return _SUBSET_PREFIX_RE.sub("", name)


def is_custom_math_font(font_name: str) -> bool:
    """Return True if ``font_name`` is a known proprietary math font lacking ToUnicode."""
    clean = normalize_font_name(font_name).lower()
    return any(clean.startswith(prefix) for prefix in CUSTOM_MATH_FONT_PREFIXES)


def load_glyph_maps(map_path: Path | None = None) -> dict[str, dict[str, str]]:
    """Load the JSON mapping ``{clean_font_name: {raw_char: unicode_str}}``."""
    target = Path(map_path) if map_path else DEFAULT_MAP_PATH
    if not target.exists():
        return {}
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "fonts" in data and isinstance(data["fonts"], dict):
        return data["fonts"]
    return data


def decode_math_span(
    font_name: str,
    text: str,
    glyph_maps: dict[str, dict[str, str]],
) -> tuple[str, list[tuple[str, str]]]:
    """Decode a span from a proprietary math font.

    Returns ``(decoded_text, unmapped_pairs)`` where ``unmapped_pairs`` lists
    any ``(clean_font, raw_char)`` not found in ``glyph_maps``.
    """
    clean = normalize_font_name(font_name)
    font_map = glyph_maps.get(clean, {})
    out: list[str] = []
    unmapped: list[tuple[str, str]] = []
    for ch in text:
        if ch.isspace():
            out.append(ch)
            continue
        if ch in font_map:
            out.append(font_map[ch])
        else:
            out.append(ch)
            unmapped.append((clean, ch))
    return "".join(out), unmapped


def _load_label_font(size: int = 13) -> ImageFont.ImageFont:
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                pass
    return ImageFont.load_default()


def generate_glyph_spritesheet(
    pdf_path: str,
    output_png: str,
    max_pages: int | None = None,
    cells_per_sheet: int = 60,
    cols: int = 4,
    dpi: int = 280,
) -> dict[str, Any]:
    """Scan a PDF and render one or more numbered glyph sprite sheets for visual auditing.

    For each unique ``(clean_font, char)`` pair from custom math fonts, captures both:
    - a zoomed crop centered on the glyph origin, and
    - a short inline context crop (±28 pt horizontally) to disambiguate lookalikes.
    """
    src = Path(pdf_path)
    out_base = Path(output_png)
    out_base.parent.mkdir(parents=True, exist_ok=True)

    found: dict[tuple[str, str], dict[str, Any]] = {}
    with pymupdf.open(src) as doc:
        page_limit = len(doc) if max_pages is None else min(len(doc), max_pages)
        for pno in range(page_limit):
            page = doc[pno]
            raw = page.get_text("rawdict")
            for block in raw.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        fname = span.get("font", "")
                        if not is_custom_math_font(fname):
                            continue
                        clean = normalize_font_name(fname)
                        sz = max(6.0, float(span.get("size", 10.0)))
                        for ch_info in span.get("chars", []):
                            ch = ch_info.get("c", "")
                            if not ch or ch.isspace():
                                continue
                            key = (clean, ch)
                            if key in found:
                                continue
                            cb = ch_info.get("bbox", span.get("bbox"))
                            ox, oy = ch_info.get("origin", (cb[0], cb[3]))
                            # Prefer a tight origin-based clip so WWDOC14 huge bboxes don't explode.
                            x0, _, x1, _ = cb
                            pad_x = max(2.5, sz * 0.25)
                            if clean in ("WWDOC07", "WWDOC08", "WWDOC14", "WWDOC15"):
                                y0 = min(oy - sz * 1.4, cb[1])
                                y1 = max(oy + sz * 0.6, cb[3])
                                # Cap absurd WWDOC14 bboxes (>3.5x font size)
                                if (y1 - y0) > sz * 3.8:
                                    y0 = oy - sz * 1.4
                                    y1 = oy + sz * 0.6
                            else:
                                y0 = oy - sz * 1.15
                                y1 = oy + sz * 0.45

                            glyph_rect = pymupdf.Rect(x0 - pad_x, y0, x1 + pad_x, y1) & page.rect
                            ctx_rect = pymupdf.Rect(x0 - 28.0, oy - sz * 1.45, x1 + 28.0, oy + sz * 0.75) & page.rect
                            if glyph_rect.width < 1 or glyph_rect.height < 1:
                                continue

                            g_pix = page.get_pixmap(clip=glyph_rect, dpi=dpi, colorspace=pymupdf.csRGB)
                            c_pix = page.get_pixmap(clip=ctx_rect, dpi=180, colorspace=pymupdf.csRGB)
                            g_img = Image.frombytes("RGB", [g_pix.width, g_pix.height], g_pix.samples)
                            c_img = Image.frombytes("RGB", [c_pix.width, c_pix.height], c_pix.samples)

                            found[key] = {
                                "font": clean,
                                "raw_char": ch,
                                "ord": ord(ch),
                                "page": pno + 1,
                                "size": round(sz, 1),
                                "glyph_img": g_img,
                                "ctx_img": c_img,
                            }

    ordered_keys = sorted(found.keys(), key=lambda k: (k[0], ord(k[1])))
    label_font = _load_label_font(13)

    cell_w = 340
    cell_h = 104
    sheet_paths: list[str] = []
    manifest: list[dict[str, Any]] = []

    chunks = [
        ordered_keys[i : i + cells_per_sheet]
        for i in range(0, len(ordered_keys), cells_per_sheet)
    ] or [[]]

    for s_idx, keys_chunk in enumerate(chunks, start=1):
        rows = max(1, (len(keys_chunk) + cols - 1) // cols)
        canvas = Image.new("RGB", (cols * cell_w + 16, rows * cell_h + 16), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)

        for pos, key in enumerate(keys_chunk):
            item = found[key]
            global_idx = (s_idx - 1) * cells_per_sheet + pos + 1
            r = pos // cols
            c = pos % cols
            cx = 8 + c * cell_w
            cy = 8 + r * cell_h

            draw.rectangle([cx + 2, cy + 2, cx + cell_w - 4, cy + cell_h - 4], outline=(190, 190, 190), width=1)
            raw_disp = item["raw_char"]
            label = f"#{global_idx:03d} {item['font']} '{raw_disp}' (U+{item['ord']:04X}) p.{item['page']}"
            draw.text((cx + 8, cy + 6), label, fill=(20, 20, 20), font=label_font)

            # Left box: zoomed glyph
            g_img = item["glyph_img"].copy()
            g_img.thumbnail((84, 62), Image.Resampling.LANCZOS)
            draw.rectangle([cx + 8, cy + 28, cx + 96, cy + 94], outline=(220, 80, 80), width=1, fill=(252, 252, 252))
            gx = cx + 8 + (88 - g_img.width) // 2
            gy = cy + 28 + (66 - g_img.height) // 2
            canvas.paste(g_img, (gx, gy))

            # Right box: inline context
            c_img = item["ctx_img"].copy()
            c_img.thumbnail((224, 62), Image.Resampling.LANCZOS)
            draw.rectangle([cx + 104, cy + 28, cx + 330, cy + 94], outline=(200, 200, 200), width=1, fill=(250, 250, 250))
            kx = cx + 104 + (226 - c_img.width) // 2
            ky = cy + 28 + (66 - c_img.height) // 2
            canvas.paste(c_img, (kx, ky))

            manifest.append(
                {
                    "index": global_idx,
                    "font": item["font"],
                    "raw_char": item["raw_char"],
                    "codepoint": f"U+{item['ord']:04X}",
                    "page": item["page"],
                    "size": item["size"],
                    "sheet": s_idx,
                }
            )

        if len(chunks) == 1:
            sp = out_base
        else:
            sp = out_base.with_name(f"{out_base.stem}_part{s_idx}{out_base.suffix}")
        canvas.save(sp)
        sheet_paths.append(str(sp))

    manifest_path = out_base.with_suffix(".json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "total_unique_pairs": len(ordered_keys),
        "sheets": sheet_paths,
        "manifest": str(manifest_path),
    }
