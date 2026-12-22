"""Generic EPUB quality auditor (5% sampling) and Kindle cleaner for any EPUB."""

from __future__ import annotations

import html
import re
import shutil
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, Tag

from ..models import display_path, resolve_path

KINDLE_CLEAN_CSS = """
@charset "UTF-8";
body {
    line-height: 1.48;
    margin: 0;
    padding: 0 0.4em;
}
h1, h2, h3, h4 {
    line-height: 1.28;
    text-align: left;
    page-break-after: avoid;
}
p {
    text-align: justify;
    text-indent: 1.25em;
    margin-top: 0;
    margin-bottom: 0.55em;
    orphans: 2;
    widows: 2;
}
p.first-para, p.no-indent {
    text-indent: 0;
}
ul, ol {
    margin: 0.6em 0 0.8em 1.4em;
    padding: 0;
}
li {
    text-align: justify;
    margin-bottom: 0.4em;
}
figure, img {
    max-width: 100%;
    height: auto;
}
a.noteref, sup {
    font-size: 0.75em;
    vertical-align: super;
    line-height: 0;
}
"""

KEEP_HYPHEN_PREFIXES = {
    "ex", "pré", "pós", "pró", "sub", "inter", "super", "anti", "auto",
    "contra", "extra", "infra", "intra", "micro", "macro", "mini", "multi",
    "neo", "pan", "proto", "pseudo", "semi", "sobre", "ultra", "vice",
    "bem", "mal", "recém", "sem", "além", "aquém", "curto", "médio",
    "longo", "não", "co", "re", "hiper", "mega", "arqui", "tele",
    "ntn", "ltn", "lft", "bbc", "nbc", "btn", "otn", "ortn", "cft",
}
CLITICS = {
    "se", "lhe", "lhes", "me", "te", "nos", "vos", "o", "a", "os", "as",
    "lo", "la", "los", "las", "no", "na", "nos", "nas",
}

_PAGE_NUM_ONLY_RE = re.compile(r"^\d{1,4}$")
_WINGDINGS_BULLET_RE = re.compile(r"^[l•●▪■◦]\s+(?=[a-záàâãéêíóôõúçA-ZÁÀÂÃÉÊÍÓÔÕÚÇ])")


def join_portuguese_hyphen(prev_text: str, next_text: str) -> str:
    """Rejoin a hyphenated line break, preserving real Portuguese compound/clitic hyphens."""
    if not prev_text.endswith("-"):
        return prev_text + " " + next_text
    m_prev = re.search(r"([A-Za-zÀ-ÿ0-9]+)-$", prev_text)
    m_next = re.match(r"^([A-Za-zÀ-ÿ0-9]+)", next_text)
    if not m_prev or not m_next:
        return prev_text + " " + next_text
    left_tok = m_prev.group(1)
    right_tok = m_next.group(1)
    if left_tok.lower() in KEEP_HYPHEN_PREFIXES or right_tok.lower() in CLITICS:
        return prev_text + next_text
    if left_tok.isupper() and len(left_tok) >= 2:
        return prev_text + next_text
    return prev_text[:-1] + next_text


def _list_content_xhtml(zf: zipfile.ZipFile) -> list[str]:
    names = []
    for name in sorted(zf.namelist()):
        low = name.lower()
        if not (low.endswith(".xhtml") or low.endswith(".html") or low.endswith(".htm")):
            continue
        if any(skip in low for skip in ("nav.xhtml", "toc.xhtml", "cover.xhtml")):
            continue
        names.append(name)
    return names


def _inspect_epub_digital_toc(zf: zipfile.ZipFile) -> dict[str, Any]:
    """Verify whether the EPUB contains a Kindle-ready clickable digital TOC (nav.xhtml + toc.ncx)."""
    names = zf.namelist()
    nav_files = [n for n in names if n.lower().endswith("nav.xhtml")]
    ncx_files = [n for n in names if n.lower().endswith(".ncx")]

    nav_entries = 0
    if nav_files:
        try:
            soup = BeautifulSoup(zf.read(nav_files[0]).decode("utf-8", errors="replace"), "html.parser")
            nav_tag = soup.find("nav")
            if nav_tag:
                nav_entries = len(nav_tag.find_all("a", href=True))
        except Exception:
            nav_entries = 0

    ncx_entries = 0
    if ncx_files:
        try:
            root = ET.fromstring(zf.read(ncx_files[0]))
            ncx_entries = sum(1 for el in root.iter() if el.tag.endswith("navPoint"))
        except Exception:
            ncx_entries = 0

    kindle_toc_ready = (nav_entries > 0) and (ncx_entries > 0)
    return {
        "has_nav_xhtml": bool(nav_files),
        "nav_entries": nav_entries,
        "has_toc_ncx": bool(ncx_files),
        "ncx_entries": ncx_entries,
        "kindle_toc_ready": kindle_toc_ready,
    }


def audit_epub_quality(epub_path: str, sample_step_pct: int = 5) -> dict[str, Any]:
    """
    Audit any EPUB for Kindle readability using stratified sampling (default every 5%)
    plus lightweight automated issue counts, without dumping full text into LLM context.
    """
    src = resolve_path(epub_path)
    if not src.exists():
        raise FileNotFoundError(f"EPUB not found: {epub_path}")

    step = max(1, min(50, int(sample_step_pct)))
    elements: list[tuple[str, str, str]] = []
    img_count = 0
    footnote_count = 0

    digital_toc: dict[str, Any] = {}
    with zipfile.ZipFile(src, "r") as zf:
        digital_toc = _inspect_epub_digital_toc(zf)
        img_count = sum(
            1
            for n in zf.namelist()
            if n.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"))
        )
        for xf in _list_content_xhtml(zf):
            raw = zf.read(xf).decode("utf-8", errors="replace")
            soup = BeautifulSoup(raw, "html.parser")
            body = soup.body or soup
            for sec in body.find_all("section", class_="footnotes"):
                footnote_count += len(sec.find_all("aside"))
                sec.decompose()
            for el in body.find_all(["h1", "h2", "h3", "h4", "p", "li", "figure"]):
                if el.name == "figure":
                    img = el.find("img")
                    alt = img.get("alt", "") if img else ""
                    elements.append((xf, "figure", f"[IMG: {alt}]"))
                    continue
                if el.find_parent("figure") is not None:
                    continue
                txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
                if txt:
                    elements.append((xf, el.name, txt))

    total = len(elements)
    if total == 0:
        return {
            "epub_path": display_path(src),
            "total_elements": 0,
            "status": "empty_or_unreadable",
        }

    # Detect repeated short strings (candidate leaked running headers/footers)
    short_norm_counts: Counter[str] = Counter()
    for _, tag, txt in elements:
        if tag == "p" and len(txt) <= 90:
            norm = re.sub(r"\d+", "#", txt).strip()
            short_norm_counts[norm] += 1
    repeated_headers = {k for k, c in short_norm_counts.items() if c >= 3 and len(k) >= 4}

    issues: dict[str, list[dict[str, Any]]] = {
        "leaked_page_numbers": [],
        "leaked_running_headers": [],
        "starts_lowercase": [],
        "mid_sentence_break_end": [],
        "broken_bullets": [],
        "broken_hyphens": [],
        "orphan_short_paragraphs": [],
        "raw_table_or_chart_captions": [],
    }

    for idx, (xf, tag, txt) in enumerate(elements):
        if tag == "p":
            if _PAGE_NUM_ONLY_RE.match(txt):
                issues["leaked_page_numbers"].append({"idx": idx, "file": xf, "text": txt})
            norm = re.sub(r"\d+", "#", txt).strip()
            if norm in repeated_headers:
                issues["leaked_running_headers"].append({"idx": idx, "file": xf, "text": txt[:90]})
            if re.match(r"^[a-záàâãéêíóôõúç]", txt):
                issues["starts_lowercase"].append({"idx": idx, "file": xf, "text": txt[:90]})
            if len(txt) > 35 and not re.search(r'[.!?:"”»)\]]\d*$', txt):
                issues["mid_sentence_break_end"].append({"idx": idx, "file": xf, "text": txt[-70:]})
            if _WINGDINGS_BULLET_RE.match(txt):
                issues["broken_bullets"].append({"idx": idx, "file": xf, "text": txt[:90]})
            if re.search(r"[a-záàâãéêíóôõúç]-\s+[a-záàâãéêíóôõúç]", txt):
                issues["broken_hyphens"].append({"idx": idx, "file": xf, "text": txt[:90]})
            if len(txt) < 25 and not _PAGE_NUM_ONLY_RE.match(txt):
                issues["orphan_short_paragraphs"].append({"idx": idx, "file": xf, "text": txt})
            if re.match(r"^(Gr[áa]fico|Tabela|Quadro|Figura|Fonte:|Elabora[çc][ãa]o:)", txt, re.I):
                issues["raw_table_or_chart_captions"].append({"idx": idx, "file": xf, "text": txt[:90]})

    samples = []
    for pct in range(0, 100, step):
        idx = min(int(total * pct / 100), total - 1)
        xf, tag, txt = elements[idx]
        samples.append(
            {
                "pct": pct,
                "idx": idx,
                "file": xf,
                "tag": tag,
                "snippet": txt[:160] + ("..." if len(txt) > 160 else ""),
            }
        )

    summary_counts = {k: len(v) for k, v in issues.items()}
    summary_counts["missing_digital_toc"] = 0 if digital_toc.get("kindle_toc_ready") else 1
    sample_examples = {k: v[:3] for k, v in issues.items() if v}

    return {
        "epub_path": display_path(src),
        "total_elements": total,
        "images_count": img_count,
        "footnotes_count": footnote_count,
        "digital_toc": digital_toc,
        "sample_step_pct": step,
        "issue_counts": summary_counts,
        "issue_examples": sample_examples,
        "stratified_samples": samples,
    }


def clean_epub_for_kindle(
    epub_path: str,
    output_path: str | None = None,
) -> dict[str, Any]:
    """
    Clean any existing EPUB for comfortable Kindle reading:
    - Removes leaked orphan page numbers and repeated running headers/footers.
    - Rejoins broken mid-sentence paragraphs across page breaks.
    - Fixes soft line-break hyphens (preserving real Portuguese compound/clitic hyphens).
    - Converts corrupted Wingdings/bullet paragraphs ('l ...') into real <ul><li> lists.
    - Appends clean Kindle-friendly typography CSS.
    """
    src = resolve_path(epub_path)
    if not src.exists():
        raise FileNotFoundError(f"EPUB not found: {epub_path}")

    if output_path:
        dst = resolve_path(output_path)
    else:
        dst = src.with_name(f"{src.stem}_kindle_clean.epub")
    dst.parent.mkdir(parents=True, exist_ok=True)

    before_audit = audit_epub_quality(str(src), sample_step_pct=10)

    # Pass 1: find repeated short paragraphs (leaked running headers/footers) across the whole EPUB
    short_norm_counts: Counter[str] = Counter()
    with zipfile.ZipFile(src, "r") as zf:
        xhtml_files = _list_content_xhtml(zf)
        for xf in xhtml_files:
            soup = BeautifulSoup(zf.read(xf).decode("utf-8", errors="replace"), "html.parser")
            for p in soup.find_all("p"):
                txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                if 4 <= len(txt) <= 95:
                    norm = re.sub(r"\d+", "#", txt).strip()
                    short_norm_counts[norm] += 1

    repeated_headers = {k for k, c in short_norm_counts.items() if c >= 3}

    stats = {
        "removed_page_numbers": 0,
        "removed_running_headers": 0,
        "merged_paragraphs": 0,
        "converted_bullets": 0,
        "fixed_hyphens": 0,
    }

    tmp_dst = dst.with_suffix(".epub.tmp")
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(tmp_dst, "w") as zout:
        # Write mimetype first, uncompressed (EPUB spec requirement)
        if "mimetype" in zin.namelist():
            zout.writestr("mimetype", zin.read("mimetype"), compress_type=zipfile.ZIP_STORED)

        for item in zin.infolist():
            if item.filename == "mimetype":
                continue
            data = zin.read(item.filename)

            if item.filename in xhtml_files:
                soup = BeautifulSoup(data.decode("utf-8", errors="replace"), "html.parser")
                body = soup.body
                if body is not None:
                    # 1. Remove leaked page numbers & running headers
                    for p in list(body.find_all("p")):
                        if p.find_parent("section", class_="footnotes") is not None:
                            continue
                        txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                        if not txt:
                            p.decompose()
                            continue
                        if _PAGE_NUM_ONLY_RE.match(txt):
                            p.decompose()
                            stats["removed_page_numbers"] += 1
                            continue
                        norm = re.sub(r"\d+", "#", txt).strip()
                        if norm in repeated_headers:
                            p.decompose()
                            stats["removed_running_headers"] += 1
                            continue

                    # 2. Fix soft hyphens inside text nodes
                    for p in body.find_all(["p", "li"]):
                        for node in list(p.descendants):
                            if isinstance(node, str) and "-" in node:
                                new_s = re.sub(
                                    r"([A-Za-zÀ-ÿ]+)-\s+([a-záàâãéêíóôõúç]+)",
                                    lambda m: join_portuguese_hyphen(m.group(1) + "-", m.group(2)),
                                    str(node),
                                )
                                if new_s != str(node):
                                    node.replace_with(new_s)
                                    stats["fixed_hyphens"] += 1

                    # 3. Convert broken Wingdings/bullet <p> into <ul><li>
                    children = [c for c in list(body.children) if isinstance(c, Tag)]
                    current_ul: Tag | None = None
                    for child in children:
                        if child.name == "p":
                            txt = re.sub(r"\s+", " ", child.get_text(" ", strip=True)).strip()
                            if _WINGDINGS_BULLET_RE.match(txt):
                                cleaned_txt = _WINGDINGS_BULLET_RE.sub("", txt, count=1).strip()
                                if current_ul is None:
                                    current_ul = soup.new_tag("ul")
                                    child.insert_before(current_ul)
                                li = soup.new_tag("li")
                                li.string = cleaned_txt
                                current_ul.append(li)
                                child.decompose()
                                stats["converted_bullets"] += 1
                                continue
                        current_ul = None

                    # 4. Merge broken mid-sentence paragraphs (consecutive <p> or <li> -> <p>)
                    children = [c for c in list(body.children) if isinstance(c, Tag)]
                    prev_el: Tag | None = None
                    for child in children:
                        if child.name == "p" and prev_el is not None and prev_el.name == "p":
                            prev_txt = re.sub(r"\s+", " ", prev_el.get_text(" ", strip=True)).strip()
                            curr_txt = re.sub(r"\s+", " ", child.get_text(" ", strip=True)).strip()
                            ends_sent = bool(re.search(r'[.!?:"”»]\d*$', prev_txt))
                            starts_lower = bool(re.match(r"^[a-záàâãéêíóôõúç,;:\)]", curr_txt))
                            if (not ends_sent and len(prev_txt) > 25) or starts_lower:
                                if prev_txt.endswith("-"):
                                    merged = join_portuguese_hyphen(prev_txt, curr_txt)
                                    prev_el.string = merged
                                else:
                                    prev_el.append(" ")
                                    for sub in list(child.contents):
                                        prev_el.append(sub)
                                child.decompose()
                                stats["merged_paragraphs"] += 1
                                continue
                        if child.name in ("p", "h1", "h2", "h3", "h4", "ul", "ol", "section"):
                            prev_el = child

                # Inject Kindle CSS cleanly into <head>
                head = soup.head
                if head is not None and not head.find("style", attrs={"data-kindle-clean": "1"}):
                    st = soup.new_tag("style", attrs={"type": "text/css", "data-kindle-clean": "1"})
                    st.string = KINDLE_CLEAN_CSS
                    head.append(st)

                data = str(soup).encode("utf-8")

            zout.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)

    shutil.move(str(tmp_dst), str(dst))
    after_audit = audit_epub_quality(str(dst), sample_step_pct=10)

    return {
        "status": "success",
        "source_path": display_path(src),
        "output_path": display_path(dst),
        "file_size_mb": round(dst.stat().st_size / (1024 * 1024), 3),
        "fixes_applied": stats,
        "issues_before": before_audit.get("issue_counts", {}),
        "issues_after": after_audit.get("issue_counts", {}),
    }
