"""Offline LaTeX-to-PNG math renderer for Kindle-compatible EPUBs.

Kindle devices (and Amazon Send-to-Kindle / KFX) strip JavaScript (no MathJax/KaTeX)
and have inconsistent MathML support. The most reliable way to preserve complex LaTeX
equations in Kindle EPUBs is rendering them offline with Computer Modern (`cm`) math
fonts into tightly cropped, high-DPI PNG images while keeping the original LaTeX source
in the image `alt` attribute.
"""

from __future__ import annotations

import html
import io
import re
import zipfile
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from PIL import Image, ImageChops


def _normalize_latex_for_mathtext(latex: str) -> str:
    """Normalize common LaTeX macros to matplotlib mathtext-compatible syntax."""
    expr = html.unescape(latex).strip()
    # Strip outer $$ or $
    expr = re.sub(r"^\$\$|\$\$$", "", expr).strip()
    expr = re.sub(r"^\$|\$$", "", expr).strip()
    # Extract \tag{...} handled externally
    expr = re.sub(r"\\tag\{[^}]*\}", "", expr).strip()
    # Map \text{...} -> \mathrm{...} with explicit spaces
    def _repl_text(m: re.Match[str]) -> str:
        inner = m.group(1).replace(" ", r"\ ")
        return r"\mathrm{" + inner + "}"
    expr = re.sub(r"\\text\{([^}]*)\}", _repl_text, expr)
    # Map \operatorname{...} -> \mathrm{...}
    expr = re.sub(r"\\operatorname\{([^}]*)\}", r"\\mathrm{\1}", expr)
    # Map \displaystyle (unsupported in mathtext; mathtext already uses display fractions)
    expr = expr.replace(r"\displaystyle", "")
    # Map \left and \right sizing (supported in matplotlib, but normalize \big/\Big)
    expr = re.sub(r"\\[bB]ig[glr]?\b", "", expr)
    # Map \qquad -> \quad\quad
    expr = expr.replace(r"\qquad", r"\quad\quad")
    # Matplotlib mathtext doesn't support \$ inside $...$ cleanly; use \mathrm{\$} -> unicode or \$
    # Note: in matplotlib mathtext, `\$` renders a dollar sign!
    return expr.strip()


def render_latex_to_png(
    latex: str,
    dpi: int = 260,
    fontsize: int = 15,
    pad_px: int = 10,
) -> bytes:
    """Render a LaTeX math expression to a tightly cropped, high-DPI Kindle-ready PNG."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    expr = _normalize_latex_for_mathtext(latex)

    fig = plt.figure(figsize=(8.0, 1.4), dpi=dpi)
    fig.patch.set_facecolor("white")
    try:
        with plt.rc_context({"mathtext.fontset": "cm", "font.family": "serif"}):
            fig.text(
                0.5,
                0.5,
                f"${expr}$",
                fontsize=fontsize,
                ha="center",
                va="center",
                color="black",
            )
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=dpi, facecolor="white", edgecolor="none")
    finally:
        plt.close(fig)

    buf.seek(0)
    img = Image.open(buf).convert("L")
    bg = Image.new("L", img.size, 255)
    diff = ImageChops.difference(img, bg)
    bbox = diff.getbbox()
    if bbox:
        x0 = max(0, bbox[0] - pad_px)
        y0 = max(0, bbox[1] - pad_px)
        x1 = min(img.width, bbox[2] + pad_px)
        y1 = min(img.height, bbox[3] + pad_px)
        img = img.crop((x0, y0, x1, y1))

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


_DISPLAY_MATH_RE = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_TAG_RE = re.compile(r"\\tag\{([^}]+)\}")


def replace_latex_blocks_in_html(
    html_str: str,
    image_prefix: str = "images/eq",
    start_index: int = 1,
    dpi: int = 260,
    fontsize: int = 15,
) -> tuple[str, dict[str, bytes], int]:
    """Replace `$$...$$` blocks in HTML with rendered PNG figures for Kindle.

    Supports optional `\\tag{N}` inside `$$...$$` for right-aligned equation numbers.
    Returns `(updated_html, {img_rel_path: png_bytes}, next_index)`.
    """
    images: dict[str, bytes] = {}
    idx = start_index

    def _repl(match: re.Match[str]) -> str:
        nonlocal idx
        raw = match.group(1).strip()
        tag_m = _TAG_RE.search(raw)
        eq_num = tag_m.group(1).strip() if tag_m else None
        png_bytes = render_latex_to_png(raw, dpi=dpi, fontsize=fontsize)
        rel_path = f"{image_prefix}_{idx:03d}.png"
        images[rel_path] = png_bytes
        idx += 1

        alt_latex = html.escape(_TAG_RE.sub("", raw).strip())
        if eq_num:
            return (
                f'<div class="math-row">'
                f'<span class="math-img-wrap"><img class="math-eq" src="{rel_path}" alt="{alt_latex}"/></span>'
                f'<span class="eq-num">({html.escape(eq_num)})</span>'
                f'</div>'
            )
        return (
            f'<div class="math-block">'
            f'<img class="math-eq" src="{rel_path}" alt="{alt_latex}"/>'
            f'</div>'
        )

    updated = _DISPLAY_MATH_RE.sub(_repl, html_str)
    return updated, images, idx


MATH_KINDLE_CSS = """
.math-block { margin: 0.9em 0; text-align: center; page-break-inside: avoid; }
.math-row { display: table; width: 100%; margin: 0.9em 0; page-break-inside: avoid; }
.math-img-wrap { display: table-cell; text-align: center; vertical-align: middle; }
.eq-num { display: table-cell; width: 2.8em; text-align: right; vertical-align: middle; font-size: 0.92em; }
img.math-eq { max-width: 96%; max-height: 5.5em; width: auto; height: auto; vertical-align: middle; }
"""


def render_latex_math_in_epub(
    epub_path: str,
    output_epub_path: str | None = None,
    dpi: int = 260,
    fontsize: int = 15,
) -> dict[str, Any]:
    """Compile all `$$...$$` LaTeX math blocks inside an EPUB into Kindle-ready PNGs."""
    src = Path(epub_path)
    dst = Path(output_epub_path) if output_epub_path else src

    with zipfile.ZipFile(src, "r") as zin:
        items = {name: zin.read(name) for name in zin.namelist()}

    # Locate OPF path
    opf_path = next((n for n in items if n.endswith(".opf")), None)
    if not opf_path:
        raise ValueError("Invalid EPUB: missing .opf package document.")
    opf_dir = str(Path(opf_path).parent).replace("\\", "/")
    if opf_dir == ".":
        opf_dir = ""

    next_idx = 1
    new_images: dict[str, bytes] = {}
    files_modified = 0

    for name in list(items.keys()):
        if not name.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        raw_text = items[name].decode("utf-8", errors="replace")
        if "$$" not in raw_text:
            continue

        # Compute relative path prefix from this xhtml to opf_dir/images/eq
        rel_dir = str(Path(name).parent).replace("\\", "/")
        if rel_dir == ".":
            rel_dir = ""
        if rel_dir == opf_dir:
            img_prefix = "images/eq"
        else:
            img_prefix = "../images/eq"

        updated_html, imgs, next_idx = replace_latex_blocks_in_html(
            raw_text, image_prefix=img_prefix, start_index=next_idx, dpi=dpi, fontsize=fontsize
        )
        if imgs:
            items[name] = updated_html.encode("utf-8")
            files_modified += 1
            for rel_p, png_bytes in imgs.items():
                clean_rel = rel_p.lstrip("./")
                full_zip_path = f"{opf_dir}/{clean_rel}" if opf_dir else clean_rel
                new_images[full_zip_path] = png_bytes

    if new_images:
        # Inject math CSS into existing stylesheet(s)
        for name in list(items.keys()):
            if name.lower().endswith(".css"):
                css_text = items[name].decode("utf-8", errors="replace")
                if ".math-block" not in css_text:
                    items[name] = (css_text + "\n" + MATH_KINDLE_CSS).encode("utf-8")

        # Register new PNG images in OPF manifest
        opf_soup = BeautifulSoup(items[opf_path].decode("utf-8", errors="replace"), "xml")
        manifest = opf_soup.find("manifest")
        if manifest:
            for full_zip_path, png_bytes in new_images.items():
                items[full_zip_path] = png_bytes
                href = full_zip_path[len(opf_dir) + 1 :] if opf_dir and full_zip_path.startswith(opf_dir + "/") else full_zip_path
                item_id = "math_" + Path(href).stem
                if not manifest.find("item", {"id": item_id}):
                    tag = opf_soup.new_tag("item", id=item_id, href=href, **{"media-type": "image/png"})
                    manifest.append(tag)
            items[opf_path] = str(opf_soup).encode("utf-8")

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        if "mimetype" in items:
            zout.writestr("mimetype", items["mimetype"], compress_type=zipfile.ZIP_STORED)
        for name, data in items.items():
            if name == "mimetype":
                continue
            zout.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)

    return {
        "status": "success",
        "output_path": str(dst),
        "equations_rendered": len(new_images),
        "files_modified": files_modified,
    }
