"""Publication-grade editorial PDF & Kindle EPUB renderers with 5% random stratified audits."""

from __future__ import annotations

import html
import json
import os
import random
import re
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
import weasyprint
from bs4 import BeautifulSoup
from ebooklib import epub

from .extractor import display_path, extract_web_article, resolve_path

PDF_CSS_TEMPLATE = """
@page {{
    size: A4;
    margin: 2.3cm 2.2cm 2.3cm 2.2cm;
    @top-left {{
        content: "{running_title}";
        font-family: Georgia, "Liberation Serif", "DejaVu Serif", serif;
        font-size: 8.5pt;
        color: #666;
    }}
    @top-right {{
        content: "{running_source}";
        font-family: Georgia, "Liberation Serif", "DejaVu Serif", serif;
        font-size: 8.5pt;
        color: #666;
    }}
    @bottom-center {{
        content: counter(page) " / " counter(pages);
        font-family: Georgia, "Liberation Serif", "DejaVu Serif", serif;
        font-size: 9pt;
        color: #555;
    }}
}}
@page :first {{
    @top-left {{ content: none; }}
    @top-right {{ content: none; }}
}}
body {{
    font-family: Georgia, "Liberation Serif", "DejaVu Serif", serif;
    font-size: 10.8pt;
    line-height: 1.58;
    color: #1a1a1a;
    margin: 0;
}}
header.article-header {{
    border-bottom: 1.5pt solid #1f3a5f;
    padding-bottom: 0.9em;
    margin-bottom: 1.4em;
}}
.kicker {{
    font-family: "DejaVu Sans", Arial, sans-serif;
    font-size: 8.5pt;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #1f3a5f;
    font-weight: bold;
    margin-bottom: 0.35em;
}}
h1.article-title {{
    font-size: 19pt;
    line-height: 1.2;
    color: #111;
    margin: 0 0 0.4em 0;
}}
.article-meta {{
    font-size: 9.8pt;
    color: #444;
    margin: 0 0 0.35em 0;
}}
.article-url {{
    font-size: 8.2pt;
    color: #555;
    margin: 0;
    word-break: break-all;
}}
p.lead {{
    font-size: 11.1pt;
    font-style: italic;
    color: #2b2b2b;
    background: #f5f7fa;
    border-left: 3pt solid #1f3a5f;
    padding: 0.7em 1em;
    margin: 0 0 1.3em 0;
    text-indent: 0;
    text-align: left;
}}
h2 {{
    font-family: "DejaVu Sans", Arial, sans-serif;
    font-size: 12.2pt;
    color: #1f3a5f;
    margin-top: 1.5em;
    margin-bottom: 0.55em;
    page-break-after: avoid;
}}
h3, h4 {{
    font-family: "DejaVu Sans", Arial, sans-serif;
    font-size: 10.8pt;
    color: #2c4c76;
    margin-top: 1.2em;
    margin-bottom: 0.45em;
    page-break-after: avoid;
}}
p {{
    text-align: justify;
    text-indent: 1.4em;
    margin: 0 0 0.65em 0;
    orphans: 3;
    widows: 3;
}}
p.no-indent {{
    text-indent: 0;
}}
ul, ol {{
    margin: 0.5em 0 0.8em 1.5em;
    padding: 0;
}}
li {{
    text-align: justify;
    margin-bottom: 0.35em;
}}
blockquote {{
    margin: 0.9em 1.2em;
    padding: 0.4em 0.9em;
    border-left: 2.5pt solid #8aa1bf;
    color: #333;
    font-style: italic;
}}
div.equation {{
    margin: 1em auto;
    padding: 0.7em 1.2em;
    background: #fafafa;
    border: 0.6pt solid #dcdcdc;
    border-radius: 3pt;
    text-align: center;
    font-family: "DejaVu Serif", Georgia, serif;
    font-size: 11.4pt;
    line-height: 1.65;
    page-break-inside: avoid;
}}
div.equation img {{
    max-width: 80%;
    height: auto;
    display: inline-block;
}}
figure.chart {{
    margin: 1.2em 0;
    padding: 0.6em;
    border: 0.6pt solid #e0e0e0;
    background: #fff;
    text-align: center;
    page-break-inside: avoid;
}}
figure.chart figcaption {{
    font-family: "DejaVu Sans", Arial, sans-serif;
    font-size: 9.2pt;
    font-weight: bold;
    color: #222;
    margin-bottom: 0.5em;
    text-align: left;
}}
figure.chart img {{
    max-width: 100%;
    height: auto;
    display: block;
    margin: 0 auto;
}}
figure.chart .chart-source {{
    font-size: 8.2pt;
    color: #555;
    margin-top: 0.45em;
    text-align: left;
    text-indent: 0;
}}
a.noteref, sup.fn-num {{
    font-size: 7.5pt;
    vertical-align: super;
    line-height: 0;
    color: #1f3a5f;
    text-decoration: none;
    padding: 0 0.08em;
}}
section.footnotes {{
    margin-top: 1.8em;
    padding-top: 0.8em;
    border-top: 1pt solid #bbb;
    font-size: 9pt;
    line-height: 1.45;
}}
section.footnotes h2 {{
    font-size: 10.5pt;
    margin-top: 0;
}}
aside.footnote p {{
    text-indent: 0;
    text-align: left;
    margin-bottom: 0.45em;
    word-break: break-word;
}}
"""

EPUB_CSS = """
@charset "UTF-8";
body {
    line-height: 1.48;
    margin: 0;
    padding: 0 0.4em;
}
header.article-header {
    border-bottom: 1px solid #888;
    padding-bottom: 0.6em;
    margin-bottom: 1.2em;
}
.kicker {
    font-size: 0.82em;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    margin-bottom: 0.25em;
}
h1.article-title {
    font-size: 1.45em;
    line-height: 1.22;
    margin: 0 0 0.35em 0;
    text-align: left;
}
.article-meta {
    font-style: italic;
    font-size: 0.92em;
    margin: 0 0 0.25em 0;
    text-indent: 0;
    text-align: left;
}
p.lead {
    font-style: italic;
    border-left: 3px solid #666;
    padding-left: 0.8em;
    margin: 0 0 1.1em 0;
    text-indent: 0;
    text-align: left;
}
h2, h3, h4 {
    line-height: 1.3;
    text-align: left;
    page-break-after: avoid;
}
h2 { font-size: 1.15em; margin-top: 1.4em; margin-bottom: 0.5em; }
h3 { font-size: 1.05em; margin-top: 1.1em; margin-bottom: 0.4em; }
p {
    text-align: justify;
    text-indent: 1.25em;
    margin: 0 0 0.55em 0;
    orphans: 2;
    widows: 2;
}
p.no-indent { text-indent: 0; }
ul, ol { margin: 0.5em 0 0.8em 1.4em; padding: 0; }
li { text-align: justify; margin-bottom: 0.35em; }
blockquote {
    margin: 0.8em 1em;
    padding-left: 0.8em;
    border-left: 2px solid #888;
    font-style: italic;
}
div.equation {
    margin: 0.9em 0;
    padding: 0.55em 0.8em;
    border-top: 1px solid #bbb;
    border-bottom: 1px solid #bbb;
    text-align: center;
    font-size: 1.05em;
    line-height: 1.6;
    page-break-inside: avoid;
}
div.equation img, figure.chart img {
    max-width: 100%;
    height: auto;
    display: block;
    margin: 0 auto;
}
figure.chart {
    margin: 1em 0;
    text-align: center;
    page-break-inside: avoid;
}
figure.chart figcaption {
    font-weight: bold;
    font-size: 0.9em;
    margin-bottom: 0.4em;
    text-align: left;
}
figure.chart .chart-source {
    font-size: 0.82em;
    margin-top: 0.35em;
    text-align: left;
    text-indent: 0;
}
a.noteref {
    font-size: 0.75em;
    vertical-align: super;
    line-height: 0;
    text-decoration: none;
    padding: 0 0.1em;
}
section.footnotes {
    margin-top: 1.8em;
    padding-top: 0.7em;
    border-top: 1px solid #999;
    font-size: 0.88em;
    line-height: 1.4;
}
aside.footnote p {
    text-indent: 0;
    text-align: left;
    margin-bottom: 0.45em;
}
a.fn-back {
    font-weight: bold;
    text-decoration: none;
    margin-right: 0.3em;
}
"""


def _link_footnotes(inline_html: str, valid_nums: set[str], is_epub: bool) -> str:
    def _repl(m: re.Match[str]) -> str:
        num = m.group(1)
        if num in valid_nums:
            if is_epub:
                return f'<a class="noteref" epub:type="noteref" href="#fn-{num}" id="ref-{num}">{num}</a>'
            return f'<a class="noteref" href="#fn-{num}" id="ref-{num}">{num}</a>'
        return f'<sup class="fn-num">{num}</sup>'

    out = re.sub(r"\s*\[\s*(\d{1,2})\s*\]", _repl, inline_html)
    out = re.sub(r"\s+([.,;:!?])", r"\1", out)
    return out


def _build_body_html(
    payload: dict[str, Any],
    is_epub: bool,
    epub_images_map: dict[str, str] | None = None,
) -> str:
    meta = payload["meta"]
    items = payload["items"]
    footnotes = payload.get("footnotes", [])
    valid_fn_nums = {str(f["num"]) for f in footnotes}

    meta_line_parts = []
    if meta.get("authors"):
        meta_line_parts.append(f"<strong>{html.escape(meta['authors'])}</strong>")
    if meta.get("source"):
        meta_line_parts.append(html.escape(meta["source"]))
    if meta.get("date"):
        meta_line_parts.append(html.escape(meta["date"]))

    parts = [
        '<header class="article-header">',
        f'<div class="kicker">{html.escape(meta.get("source") or "Artigo")}</div>',
        f'<h1 class="article-title">{html.escape(meta.get("title") or "Artigo")}</h1>',
        f'<p class="article-meta">{" · ".join(meta_line_parts)}</p>',
    ]
    if not is_epub and meta.get("url"):
        parts.append(f'<p class="article-url">Fonte original: {html.escape(meta["url"])}</p>')
    parts.append("</header>")

    after_heading = True
    for it in items:
        t = it.get("type")
        if t == "lead":
            parts.append(f'<p class="lead">{_link_footnotes(it.get("html", ""), valid_fn_nums, is_epub)}</p>')
            after_heading = True
        elif t in ("h2", "h3", "h4"):
            parts.append(f'<{t}>{html.escape(it.get("text", ""))}</{t}>')
            after_heading = True
        elif t == "equation":
            parts.append(f'<div class="equation">{it.get("html", "")}</div>')
            after_heading = True
        elif t == "formula_image":
            raw_path = it.get("path", "")
            src = (epub_images_map or {}).get(raw_path, f"file://{raw_path}") if is_epub else f"file://{raw_path}"
            alt = html.escape(it.get("alt") or "Fórmula")
            parts.append(f'<div class="equation"><img src="{src}" alt="{alt}"/></div>')
            after_heading = True
        elif t == "chart":
            raw_path = it.get("path", "")
            src = (epub_images_map or {}).get(raw_path, f"file://{raw_path}") if is_epub else f"file://{raw_path}"
            cap = html.escape(it.get("caption") or "Figura")
            src_html = f'<p class="chart-source">{html.escape(it["source"])}</p>' if it.get("source") else ""
            parts.append(
                f'<figure class="chart">'
                f"<figcaption>{cap}</figcaption>"
                f'<img src="{src}" alt="{cap}"/>'
                f"{src_html}"
                f"</figure>"
            )
            after_heading = False
        elif t in ("ul", "ol"):
            lis = "".join(
                f"<li>{_link_footnotes(li, valid_fn_nums, is_epub)}</li>"
                for li in it.get("items_html", [])
            )
            parts.append(f"<{t}>{lis}</{t}>")
            after_heading = False
        elif t == "blockquote":
            parts.append(f'<blockquote><p class="no-indent">{_link_footnotes(it.get("html", ""), valid_fn_nums, is_epub)}</p></blockquote>')
            after_heading = False
        elif t == "disclaimer":
            parts.append(f'<p class="no-indent"><em>{html.escape(it.get("text", ""))}</em></p>')
        elif t == "p":
            cls = ' class="no-indent"' if after_heading else ""
            parts.append(f'<p{cls}>{_link_footnotes(it.get("html", ""), valid_fn_nums, is_epub)}</p>')
            after_heading = False

    if footnotes:
        ep_attr = ' epub:type="footnotes"' if is_epub else ""
        parts.append(f'<section class="footnotes"{ep_attr}>')
        parts.append("<h2>Notas</h2>")
        for fn in footnotes:
            num = html.escape(str(fn["num"]))
            ftxt = html.escape(str(fn["text"]))
            aside_attr = ' epub:type="footnote"' if is_epub else ""
            parts.append(
                f'<aside class="footnote" id="fn-{num}"{aside_attr}>'
                f'<p><a class="fn-back" href="#ref-{num}">{num}.</a> {ftxt}</p>'
                f"</aside>"
            )
        parts.append("</section>")

    return "\n".join(parts)


def _audit_pdf_5pct(pdf_path: Path, sample_step_pct: int = 5, seed: int = 101) -> dict[str, Any]:
    doc = pymupdf.open(str(pdf_path))
    blocks: list[tuple[int, str]] = []
    img_count = 0
    for pno, page in enumerate(doc, 1):
        img_count += len(page.get_images())
        raw_blocks = [b for b in page.get_text("dict")["blocks"] if b.get("type") == 0]
        for b in sorted(raw_blocks, key=lambda x: (round(x["bbox"][1], 1), round(x["bbox"][0], 1))):
            txt = " ".join(s["text"].strip() for l in b["lines"] for s in l["spans"] if s["text"].strip())
            if txt:
                blocks.append((pno, txt))
    page_count = len(doc)
    doc.close()

    total = len(blocks)
    step = max(1, min(50, int(sample_step_pct)))
    rng = random.Random(seed)
    samples = []
    for bucket in range(0, 100, step):
        lo = int(total * bucket / 100)
        hi = max(lo + 1, int(total * min(100, bucket + step) / 100))
        if lo >= total:
            break
        idx = rng.randrange(lo, min(hi, total))
        pno, txt = blocks[idx]
        samples.append(
            {
                "bucket": f"{bucket}-{min(100, bucket + step)}%",
                "page": pno,
                "idx": idx,
                "snippet": txt[:140] + ("..." if len(txt) > 140 else ""),
            }
        )
    return {
        "page_count": page_count,
        "total_text_blocks": total,
        "images_count": img_count,
        "sample_step_pct": step,
        "samples": samples,
    }


def _audit_epub_5pct(epub_path: Path, sample_step_pct: int = 5, seed: int = 202) -> dict[str, Any]:
    elements: list[tuple[str, str]] = []
    img_count = 0
    fn_count = 0
    with zipfile.ZipFile(epub_path, "r") as zf:
        img_count = sum(1 for n in zf.namelist() if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".svg")))
        for name in sorted(zf.namelist()):
            if name.endswith(".xhtml") and "nav" not in name.lower():
                soup = BeautifulSoup(zf.read(name).decode("utf-8", errors="replace"), "html.parser")
                body = soup.body or soup
                for sec in body.find_all("section", class_="footnotes"):
                    fn_count += len(sec.find_all("aside"))
                    sec.decompose()
                for el in body.find_all(["h1", "h2", "h3", "p", "li", "div", "figure"]):
                    if el.name == "div" and "equation" not in (el.get("class") or []):
                        continue
                    if el.name == "p" and el.find_parent("figure") is not None:
                        continue
                    txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
                    if el.name == "figure":
                        img = el.find("img")
                        txt = f"[IMG: {img.get('alt', '') if img else ''}]"
                    if txt:
                        elements.append((el.name, txt))

    total = len(elements)
    step = max(1, min(50, int(sample_step_pct)))
    rng = random.Random(seed)
    samples = []
    for bucket in range(0, 100, step):
        lo = int(total * bucket / 100)
        hi = max(lo + 1, int(total * min(100, bucket + step) / 100))
        if lo >= total:
            break
        idx = rng.randrange(lo, min(hi, total))
        tag, txt = elements[idx]
        samples.append(
            {
                "bucket": f"{bucket}-{min(100, bucket + step)}%",
                "idx": idx,
                "tag": tag,
                "snippet": txt[:140] + ("..." if len(txt) > 140 else ""),
            }
        )

    starts_lower = sum(1 for tag, txt in elements if tag == "p" and re.match(r"^[a-záàâãéêíóôõúç]", txt))
    broken_hyphens = sum(1 for tag, txt in elements if tag == "p" and re.search(r"[a-z]-\s+[a-z]", txt))
    return {
        "total_elements": total,
        "images_count": img_count,
        "footnotes_count": fn_count,
        "issue_counts": {
            "starts_lowercase": starts_lower,
            "broken_hyphens": broken_hyphens,
        },
        "sample_step_pct": step,
        "samples": samples,
    }


def render_editorial_pdf(
    article_json_path: str,
    output_pdf_path: str,
    sample_step_pct: int = 5,
) -> dict[str, Any]:
    """Render a clean, publication-grade editorial A4 PDF from structured article JSON + run 5% random audit."""
    src_json = resolve_path(article_json_path)
    dst_pdf = resolve_path(output_pdf_path)
    if not src_json.exists():
        raise FileNotFoundError(f"Article JSON not found: {article_json_path}")
    dst_pdf.parent.mkdir(parents=True, exist_ok=True)

    payload = json.loads(src_json.read_text(encoding="utf-8"))
    meta = payload["meta"]
    running_title = (meta.get("title") or "Artigo").replace('"', '\\"')[:70]
    running_source = (meta.get("source") or "").replace('"', '\\"')[:40]
    css = PDF_CSS_TEMPLATE.format(running_title=running_title, running_source=running_source)
    body_html = _build_body_html(payload, is_epub=False)

    full_html = (
        '<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"/>'
        f"<title>{html.escape(meta.get('title') or 'Artigo')}</title>"
        f"<style>{css}</style></head><body>{body_html}</body></html>"
    )
    weasyprint.HTML(string=full_html, base_url=payload.get("assets_dir") or str(src_json.parent)).write_pdf(str(dst_pdf))

    audit = _audit_pdf_5pct(dst_pdf, sample_step_pct=sample_step_pct)
    return {
        "status": "success",
        "output_pdf_path": display_path(dst_pdf),
        "file_size_kb": round(dst_pdf.stat().st_size / 1024, 1),
        "stage2_pdf_audit": audit,
    }


def render_kindle_epub(
    article_json_path: str,
    output_epub_path: str,
    sample_step_pct: int = 5,
) -> dict[str, Any]:
    """Render a Kindle-optimized EPUB 3 from structured article JSON + run 5% random audit."""
    src_json = resolve_path(article_json_path)
    dst_epub = resolve_path(output_epub_path)
    if not src_json.exists():
        raise FileNotFoundError(f"Article JSON not found: {article_json_path}")
    dst_epub.parent.mkdir(parents=True, exist_ok=True)

    payload = json.loads(src_json.read_text(encoding="utf-8"))
    meta = payload["meta"]
    title = meta.get("title") or dst_epub.stem

    book = epub.EpubBook()
    book.set_identifier(f"article-publisher-{dst_epub.stem}")
    book.set_title(title)
    book.set_language("pt-BR")
    if meta.get("authors"):
        book.add_author(meta["authors"])

    style_item = epub.EpubItem(
        uid="style_kindle",
        file_name="style/kindle.css",
        media_type="text/css",
        content=EPUB_CSS.encode("utf-8"),
    )
    book.add_item(style_item)

    epub_images_map: dict[str, str] = {}
    img_idx = 0
    for it in payload.get("items", []):
        if it.get("type") in ("chart", "formula_image") and it.get("path"):
            p = Path(it["path"])
            if p.exists() and str(p) not in epub_images_map:
                img_idx += 1
                ext = p.suffix.lower() or ".png"
                mime = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".gif": "image/gif",
                    ".svg": "image/svg+xml",
                }.get(ext, "image/png")
                rel_name = f"images/fig_{img_idx:02d}{ext}"
                epub_images_map[str(p)] = rel_name
                book.add_item(
                    epub.EpubItem(
                        uid=f"fig_{img_idx:02d}",
                        file_name=rel_name,
                        media_type=mime,
                        content=p.read_bytes(),
                    )
                )

    body_html = _build_body_html(payload, is_epub=True, epub_images_map=epub_images_map)
    chap = epub.EpubHtml(title=title, file_name="artigo.xhtml", lang="pt-BR")
    chap.content = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="pt-BR" lang="pt-BR">\n'
        f"<head><title>{html.escape(title)}</title>"
        '<link rel="stylesheet" type="text/css" href="style/kindle.css"/></head>\n'
        f"<body>\n{body_html}\n</body>\n</html>"
    ).encode("utf-8")
    chap.add_item(style_item)
    book.add_item(chap)

    book.toc = (epub.Link("artigo.xhtml", title, "artigo"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chap]

    epub.write_epub(str(dst_epub), book, {})
    audit = _audit_epub_5pct(dst_epub, sample_step_pct=sample_step_pct)
    return {
        "status": "success",
        "output_epub_path": display_path(dst_epub),
        "file_size_kb": round(dst_epub.stat().st_size / 1024, 1),
        "stage3_epub_audit": audit,
    }


def url_to_editorial_bundle(
    url: str,
    output_dir: str,
    base_name: str,
    authors: str | None = None,
    source_label: str | None = None,
    generate_epub: bool = True,
    sample_step_pct: int = 5,
) -> dict[str, Any]:
    """
    End-to-end pipeline: extract web article -> render clean editorial PDF -> render Kindle EPUB,
    running random 5% stratified audits at each stage.
    """
    out_dir = resolve_path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_base = re.sub(r"[^a-zA-Z0-9_-]+", "_", base_name).strip("_") or "artigo"
    json_path = Path("/tmp/mcp_article_publisher") / f"{safe_base}.json"

    s1 = extract_web_article(
        url=url,
        output_json_path=str(json_path),
        authors=authors,
        source_label=source_label,
        sample_step_pct=sample_step_pct,
    )
    pdf_path = out_dir / f"{safe_base}.pdf"
    s2 = render_editorial_pdf(str(json_path), str(pdf_path), sample_step_pct=sample_step_pct)

    result: dict[str, Any] = {
        "status": "success",
        "url": url,
        "meta": s1["meta"],
        "pdf_path": s2["output_pdf_path"],
        "pdf_pages": s2["stage2_pdf_audit"]["page_count"],
        "stage1_extract_audit": s1["stage1_audit"],
        "stage2_pdf_audit": s2["stage2_pdf_audit"],
    }
    if generate_epub:
        epub_path = out_dir / f"{safe_base}.epub"
        s3 = render_kindle_epub(str(json_path), str(epub_path), sample_step_pct=sample_step_pct)
        result["epub_path"] = s3["output_epub_path"]
        result["stage3_epub_audit"] = s3["stage3_epub_audit"]

    return result
