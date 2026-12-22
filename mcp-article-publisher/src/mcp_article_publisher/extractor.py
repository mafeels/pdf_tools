"""Structured web article extractor with formula/chart detection and 5% random audit."""

from __future__ import annotations

import html
import json
import os
import random
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag


def resolve_path(path_str: str) -> Path:
    """Resolve Windows (C:\\...) or WSL (/mnt/c/...) paths seamlessly inside WSL."""
    s = path_str.strip()
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
    if m and os.name != "nt":
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/")
        return Path(f"/mnt/{drive}/{rest}")
    return Path(s).expanduser().resolve()


def display_path(p: Path) -> str:
    s = str(p)
    m = re.match(r"^/mnt/([a-z])/(.*)$", s)
    if m:
        drive = m.group(1).upper()
        rest = m.group(2).replace("/", "\\")
        return f"{drive}:\\{rest}"
    return s


def _fetch_url(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _select_article_container(soup: BeautifulSoup) -> Tag:
    candidates = [
        ".field--name-body",
        "article .entry-content",
        ".entry-content",
        ".post-content",
        ".article-content",
        "article",
        "main",
    ]
    best: Tag | None = None
    best_len = 0
    for sel in candidates:
        el = soup.select_one(sel)
        if el is not None:
            tlen = len(el.get_text(" ", strip=True))
            if tlen > 400:
                return el
            if tlen > best_len:
                best = el
                best_len = tlen
    return best or soup.body or soup


def _extract_meta(soup: BeautifulSoup, url: str) -> dict[str, str]:
    title_el = soup.find("h1")
    title = title_el.get_text(" ", strip=True) if title_el else ""
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True)

    author = ""
    for sel in ('meta[name="author"]', 'meta[property="article:author"]', ".author", ".byline"):
        el = soup.select_one(sel)
        if el:
            author = (el.get("content") if el.name == "meta" else el.get_text(" ", strip=True)) or ""
            if author.strip():
                break

    date = ""
    for sel in ('meta[property="article:published_time"]', "time", ".post-date", ".date"):
        el = soup.select_one(sel)
        if el:
            date = (el.get("content") or el.get("datetime") or el.get_text(" ", strip=True)) or ""
            if date.strip():
                date = date.strip()[:32]
                break

    site_name = ""
    og_site = soup.select_one('meta[property="og:site_name"]')
    if og_site and og_site.get("content"):
        site_name = str(og_site["content"]).strip()
    if not site_name:
        site_name = urllib.parse.urlparse(url).netloc

    return {
        "title": title.strip() or "Artigo",
        "authors": author.strip(),
        "date": date.strip(),
        "source": site_name,
        "url": url,
    }


def _serialize_inline(tag: Tag) -> str:
    """Serialize inline HTML preserving <em>, <strong>, <sub>, <sup> and normalizing footnote markers."""
    parts: list[str] = []
    for child in tag.children:
        if isinstance(child, NavigableString):
            parts.append(html.escape(str(child)))
        elif isinstance(child, Tag):
            name = child.name.lower()
            if name in ("em", "i"):
                parts.append(f"<em>{_serialize_inline(child)}</em>")
            elif name in ("strong", "b"):
                parts.append(f"<strong>{_serialize_inline(child)}</strong>")
            elif name in ("sub", "sup"):
                parts.append(f"<{name}>{_serialize_inline(child)}</{name}>")
            elif name == "br":
                parts.append(" ")
            elif name == "img":
                continue
            else:
                parts.append(_serialize_inline(child))
    res = "".join(parts).replace("\xa0", " ")
    res = re.sub(r"\s+", " ", res).strip()
    res = re.sub(r"\s+([.,;:!?])", r"\1", res)
    return res


def _is_likely_formula_img(img_tag: Tag, img_bytes: bytes) -> bool:
    style = str(img_tag.get("style") or "")
    m_h = re.search(r"height\s*:\s*(\d+)px", style, re.I)
    m_w = re.search(r"width\s*:\s*(\d+)px", style, re.I)
    if m_h and int(m_h.group(1)) <= 110 and (not m_w or int(m_w.group(1)) <= 450):
        return True
    src = str(img_tag.get("src") or "").lower()
    if any(k in src for k in ("formula", "equation", "eq_", "math", "latex")):
        return True
    return len(img_bytes) < 9000


def _random_5pct_audit(items: list[dict[str, Any]], sample_step_pct: int = 5, seed: int = 42) -> dict[str, Any]:
    total = len(items)
    if total == 0:
        return {"total_blocks": 0, "samples": [], "issue_counts": {}}

    step = max(1, min(50, int(sample_step_pct)))
    rng = random.Random(seed)
    samples = []
    for bucket in range(0, 100, step):
        lo = int(total * bucket / 100)
        hi = max(lo + 1, int(total * min(100, bucket + step) / 100))
        if lo >= total:
            break
        idx = rng.randrange(lo, min(hi, total))
        it = items[idx]
        txt = it.get("text") or it.get("caption") or it.get("html") or ""
        plain = re.sub(r"<[^>]+>", "", str(txt)).strip()
        samples.append(
            {
                "bucket": f"{bucket}-{min(100, bucket + step)}%",
                "idx": idx,
                "type": it.get("type"),
                "snippet": plain[:150] + ("..." if len(plain) > 150 else ""),
            }
        )

    formula_imgs = sum(1 for it in items if it.get("type") == "formula_image")
    charts = sum(1 for it in items if it.get("type") == "chart")
    equations = sum(1 for it in items if it.get("type") == "equation")
    spaced_brackets = sum(
        1 for it in items if re.search(r"\[\s+\d+\s+\]", str(it.get("html", "")))
    )

    return {
        "total_blocks": total,
        "sample_step_pct": step,
        "counts": {
            "charts": charts,
            "formula_images": formula_imgs,
            "vector_equations": equations,
            "spaced_footnote_brackets": spaced_brackets,
        },
        "samples": samples,
    }


def extract_web_article(
    url: str,
    output_json_path: str | None = None,
    authors: str | None = None,
    source_label: str | None = None,
    sample_step_pct: int = 5,
    raw_html_override: str | None = None,
) -> dict[str, Any]:
    """
    Fetch and parse a web article into clean structured JSON + local downloaded images,
    returning a 5% random stratified audit report (never dumping full text to context).
    """
    raw_html = raw_html_override if raw_html_override is not None else _fetch_url(url).decode("utf-8", errors="replace")
    soup = BeautifulSoup(raw_html, "html.parser")
    meta = _extract_meta(soup, url)
    if authors:
        meta["authors"] = authors.strip()
    if source_label:
        meta["source"] = source_label.strip()

    if output_json_path:
        json_dst = resolve_path(output_json_path)
    else:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", urllib.parse.urlparse(url).path.strip("/").split("/")[-1] or "article")
        json_dst = Path("/tmp/mcp_article_publisher") / f"{slug}.json"
    json_dst.parent.mkdir(parents=True, exist_ok=True)
    assets_dir = json_dst.parent / f"{json_dst.stem}_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    container = _select_article_container(soup)
    # Remove script/style/nav/share noise
    for noisy in container.select("script, style, nav, .share, .social, .related, footer, form"):
        noisy.decompose()

    items: list[dict[str, Any]] = []
    footnotes: list[dict[str, str]] = []
    in_footnotes = False
    pending_chart_title: str | None = None
    img_counter = 0

    for el in container.find_all(["h2", "h3", "h4", "p", "ul", "ol", "blockquote"]):
        # Only treat small blockquotes (no headings, <= 3 paragraphs) as atomic quotes;
        # large structural blockquotes (e.g. marxists.org) should be descended into.
        parent_bq = el.find_parent("blockquote")
        if parent_bq is not None:
            is_small_bq = (
                len(parent_bq.find_all(["h2", "h3", "h4"])) == 0
                and len(parent_bq.find_all("p")) <= 3
            )
            if is_small_bq:
                continue
        if el.name == "blockquote":
            if len(el.find_all(["h2", "h3", "h4"])) > 0 or len(el.find_all("p")) > 3:
                continue
        if el.find_parent(["ul", "ol"]) is not None and el.name not in ("ul", "ol"):
            continue

        if el.name in ("ul", "ol"):
            li_htmls = [_serialize_inline(li) for li in el.find_all("li", recursive=False)]
            li_htmls = [x for x in li_htmls if x]
            if li_htmls:
                items.append({"type": el.name, "items_html": li_htmls, "text": " ; ".join(li_htmls)[:160]})
            continue

        imgs = el.find_all("img")
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).replace("\xa0", " ").strip()

        if imgs:
            for img in imgs:
                src = str(img.get("src") or "").strip()
                if not src or src.startswith("data:"):
                    continue
                full_url = urllib.parse.urljoin(url, src)
                img_counter += 1
                ext = Path(urllib.parse.urlparse(full_url).path).suffix.lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
                    ext = ".png"
                local_img = assets_dir / f"img_{img_counter:02d}{ext}"
                img_bytes = b""
                try:
                    img_bytes = _fetch_url(full_url, timeout=20)
                    local_img.write_bytes(img_bytes)
                except Exception:
                    continue

                if _is_likely_formula_img(img, img_bytes):
                    items.append(
                        {
                            "type": "formula_image",
                            "path": str(local_img),
                            "alt": str(img.get("alt") or f"Fórmula {img_counter}"),
                            "text": f"[FORMULA IMG: {local_img.name}]",
                        }
                    )
                else:
                    items.append(
                        {
                            "type": "chart",
                            "path": str(local_img),
                            "caption": pending_chart_title or str(img.get("alt") or f"Figura {img_counter}"),
                            "source": None,
                            "text": f"[CHART: {pending_chart_title or local_img.name}]",
                        }
                    )
                    pending_chart_title = None
            if not txt:
                continue

        if not txt:
            continue

        # Footnote section detection: "[ 1 ] ..." or "[1] ..."
        m_fn = re.match(r"^\[\s*(\d{1,2})\s*\]\s*(.+)$", txt)
        if m_fn:
            in_footnotes = True
            footnotes.append({"num": m_fn.group(1), "text": m_fn.group(2).strip()})
            continue
        if in_footnotes:
            if txt.lower().startswith(("as opiniões expressas", "this article expresses")):
                items.append({"type": "disclaimer", "text": txt})
                continue
            if footnotes:
                footnotes[-1]["text"] = footnotes[-1]["text"] + " " + txt
            continue

        # Chart/Table caption right before an image
        if re.match(r"^(GR[ÁA]FICO|TABELA|QUADRO|FIGURA|CHART|TABLE|FIGURE)\s+\d+", txt, re.I) and len(txt) < 160:
            pending_chart_title = txt
            continue

        # Source line right after a chart
        if re.match(r"^(Fonte|Elabora[çc][ãa]o|Source)\s*:", txt, re.I) and items and items[-1]["type"] == "chart" and not items[-1].get("source"):
            items[-1]["source"] = txt
            continue

        if el.name == "blockquote":
            items.append({"type": "blockquote", "html": _serialize_inline(el), "text": txt})
            continue

        strong = el.find(["strong", "b"])
        is_heading = (
            el.name in ("h2", "h3", "h4")
            or (
                strong is not None
                and len(txt) < 115
                and len(strong.get_text(" ", strip=True)) >= len(txt) * 0.85
                and not txt.endswith(".")
            )
        )
        if is_heading:
            tag_level = el.name if el.name in ("h2", "h3", "h4") else "h2"
            items.append({"type": tag_level, "text": txt})
            continue

        inline_html = _serialize_inline(el)
        if not items and el.name == "p":
            items.append({"type": "lead", "html": inline_html, "text": txt})
        else:
            items.append({"type": "p", "html": inline_html, "text": txt})

    payload = {
        "meta": meta,
        "items": items,
        "footnotes": footnotes,
        "assets_dir": str(assets_dir),
    }
    json_dst.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    audit = _random_5pct_audit(items, sample_step_pct=sample_step_pct)
    return {
        "status": "success",
        "json_path": display_path(json_dst),
        "meta": meta,
        "footnotes_count": len(footnotes),
        "images_downloaded": img_counter,
        "stage1_audit": audit,
    }
