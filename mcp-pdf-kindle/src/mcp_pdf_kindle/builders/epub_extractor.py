"""EPUB TOC inspector and chapter extractor for Kindle-ready standalone chapter EPUBs."""

from __future__ import annotations

import posixpath
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, ITEM_STYLE, epub

from ..models import display_path, resolve_path
from .epub_cleaner import KINDLE_CLEAN_CSS, audit_epub_quality, clean_epub_for_kindle


def _normalize_href(href: str) -> tuple[str, str]:
    """Split an EPUB href into (normalized_path, fragment)."""
    if not href:
        return ("", "")
    parts = href.split("#", 1)
    path_part = unquote(parts[0]).lstrip("/")
    frag = parts[1] if len(parts) > 1 else ""
    return (posixpath.normpath(path_part) if path_part else "", frag)


def _resolve_relative(base_file: str, rel_href: str) -> tuple[str, str]:
    """Resolve a relative href from a document inside the EPUB zip."""
    if not rel_href or rel_href.startswith(("http://", "https://", "mailto:", "data:")):
        return ("", "")
    path_part, frag = _normalize_href(rel_href)
    if not path_part:
        return (posixpath.normpath(base_file), frag)
    base_dir = posixpath.dirname(base_file)
    joined = posixpath.normpath(posixpath.join(base_dir, path_part))
    return (joined, frag)


def _flatten_toc(
    items: Any,
    spine_map: dict[str, int],
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Flatten ebooklib TOC tuples/Links/Sections into a compact JSON-friendly list."""
    out: list[dict[str, Any]] = []
    if not items:
        return out
    for entry in items:
        if isinstance(entry, tuple):
            sec, children = entry
            title = getattr(sec, "title", None) or str(sec)
            href = getattr(sec, "href", "") or ""
            base_href, frag = _normalize_href(href)
            out.append(
                {
                    "depth": depth,
                    "title": title.strip(),
                    "href": href,
                    "base_href": base_href,
                    "fragment": frag,
                    "spine_index": spine_map.get(base_href),
                }
            )
            out.extend(_flatten_toc(children, spine_map, depth + 1))
        else:
            title = getattr(entry, "title", None) or str(entry)
            href = getattr(entry, "href", "") or ""
            base_href, frag = _normalize_href(href)
            out.append(
                {
                    "depth": depth,
                    "title": title.strip(),
                    "href": href,
                    "base_href": base_href,
                    "fragment": frag,
                    "spine_index": spine_map.get(base_href),
                }
            )
    return out


def _build_spine_info(book: epub.EpubBook) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return ordered spine item summaries and a map from normalized href -> spine index."""
    spine_items: list[dict[str, Any]] = []
    href_to_idx: dict[str, int] = {}

    for idx, (idref, _linear) in enumerate(book.spine):
        item = book.get_item_with_id(idref)
        if item is None:
            continue
        name = posixpath.normpath(item.get_name())
        raw = item.get_content() or b""
        soup = BeautifulSoup(raw.decode("utf-8", errors="replace"), "html.parser")
        text = soup.get_text(" ", strip=True)
        words = len(text.split())
        heading_tag = soup.find(["h1", "h2", "h3"])
        first_heading = (
            re.sub(r"\s+", " ", heading_tag.get_text(" ", strip=True)).strip()[:120]
            if heading_tag
            else ""
        )
        spine_items.append(
            {
                "spine_index": idx,
                "id": idref,
                "href": name,
                "size_bytes": len(raw),
                "word_count": words,
                "first_heading": first_heading,
            }
        )
        href_to_idx[name] = idx
        # Also index by basename if unique-ish fallback is needed for TOC hrefs without OEBPS/
        base = posixpath.basename(name)
        href_to_idx.setdefault(base, idx)

    return spine_items, href_to_idx


def _resolve_toc_to_spine(
    toc_entries: list[dict[str, Any]],
    spine_items: list[dict[str, Any]],
) -> None:
    """Ensure TOC entries resolve to spine_index even if OEBPS/ prefix differs."""
    full_map = {s["href"]: s["spine_index"] for s in spine_items}
    suffix_map: dict[str, int] = {}
    for s in spine_items:
        parts = s["href"].split("/")
        for i in range(len(parts)):
            suffix_map.setdefault("/".join(parts[i:]), s["spine_index"])

    for entry in toc_entries:
        if entry["spine_index"] is not None:
            continue
        bh = entry["base_href"]
        if bh in full_map:
            entry["spine_index"] = full_map[bh]
        elif bh in suffix_map:
            entry["spine_index"] = suffix_map[bh]


def inspect_epub_toc(epub_path: str) -> dict[str, Any]:
    """
    Inspect an EPUB's metadata, hierarchical TOC, and spine structure
    without dumping full book text into context.
    """
    src = resolve_path(epub_path)
    if not src.exists():
        raise FileNotFoundError(f"EPUB not found: {epub_path}")

    book = epub.read_epub(str(src))
    titles = [t[0] for t in book.get_metadata("DC", "title")]
    creators = [c[0] for c in book.get_metadata("DC", "creator")]
    langs = [l[0] for l in book.get_metadata("DC", "language")]

    spine_items, href_to_idx = _build_spine_info(book)
    toc_entries = _flatten_toc(book.toc, href_to_idx)
    _resolve_toc_to_spine(toc_entries, spine_items)

    return {
        "file_path": display_path(src),
        "title": titles[0] if titles else src.stem,
        "authors": creators,
        "language": langs[0] if langs else "und",
        "spine_count": len(spine_items),
        "toc_count": len(toc_entries),
        "toc": toc_entries,
        "spine": spine_items,
    }


def _rewrite_relative_hrefs(
    soup: BeautifulSoup,
    src_doc_path: str,
    path_remap: dict[str, str],
) -> None:
    """Rewrite img src, link href, and internal a href paths to match the new EPUB layout."""
    for tag, attr in (("img", "src"), ("image", "xlink:href"), ("link", "href"), ("a", "href")):
        for el in soup.find_all(tag):
            val = el.get(attr)
            if not val or val.startswith(("#", "http://", "https://", "mailto:", "data:")):
                continue
            resolved, frag = _resolve_relative(src_doc_path, val)
            if resolved in path_remap:
                new_target = path_remap[resolved]
                el[attr] = f"{new_target}#{frag}" if frag else new_target


def extract_epub_chapters(
    epub_path: str,
    output_path: str,
    chapter_queries: list[str] | None = None,
    spine_indices: list[int] | None = None,
    title: str | None = None,
    author: str | None = None,
    clean_for_kindle: bool = True,
) -> dict[str, Any]:
    """
    Extract selected chapters from an existing EPUB into a clean standalone Kindle EPUB.

    Chapters can be selected by:
      - `spine_indices`: explicit 0-based indices from `inspect_epub_toc`
      - `chapter_queries`: case-insensitive substring matches against TOC titles or spine hrefs
    """
    src = resolve_path(epub_path)
    if not src.exists():
        raise FileNotFoundError(f"EPUB not found: {epub_path}")
    if not chapter_queries and not spine_indices:
        raise ValueError("Provide at least one of `chapter_queries` or `spine_indices`.")

    dst = resolve_path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    book = epub.read_epub(str(src))
    spine_items, href_to_idx = _build_spine_info(book)
    toc_entries = _flatten_toc(book.toc, href_to_idx)
    _resolve_toc_to_spine(toc_entries, spine_items)

    selected_indices: list[int] = []
    if spine_indices:
        for idx in spine_indices:
            if 0 <= idx < len(spine_items) and idx not in selected_indices:
                selected_indices.append(idx)

    if chapter_queries:
        for q in chapter_queries:
            q_low = q.strip().lower()
            if not q_low:
                continue
            matched_here: list[int] = []
            for entry in toc_entries:
                if entry["spine_index"] is None:
                    continue
                if q_low in entry["title"].lower() or q_low in entry["base_href"].lower():
                    if entry["spine_index"] not in matched_here:
                        matched_here.append(entry["spine_index"])
            if not matched_here:
                for s in spine_items:
                    if q_low in s["href"].lower() or q_low in s["first_heading"].lower():
                        matched_here.append(s["spine_index"])
            for idx in matched_here:
                if idx not in selected_indices:
                    selected_indices.append(idx)

    if not selected_indices:
        raise ValueError(
            f"No chapters matched chapter_queries={chapter_queries} / spine_indices={spine_indices}."
        )

    selected_indices.sort()

    # Map all items in source book by normalized name
    all_items_by_name: dict[str, epub.EpubItem] = {}
    for item in book.get_items():
        all_items_by_name[posixpath.normpath(item.get_name())] = item

    # Identify selected document items and any linked external footnote/endnote docs + assets
    selected_doc_names: list[str] = []
    for idx in selected_indices:
        href = spine_items[idx]["href"]
        if href in all_items_by_name and href not in selected_doc_names:
            selected_doc_names.append(href)

    referenced_assets: set[str] = set()
    extra_note_docs: list[str] = []

    for doc_name in list(selected_doc_names):
        raw = all_items_by_name[doc_name].get_content().decode("utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        for tag, attr in (("img", "src"), ("image", "xlink:href"), ("link", "href")):
            for el in soup.find_all(tag):
                val = el.get(attr)
                if not val:
                    continue
                resolved, _ = _resolve_relative(doc_name, val)
                if resolved in all_items_by_name and resolved not in selected_doc_names:
                    referenced_assets.add(resolved)
        # Check for links to separate footnote/endnote documents
        for a in soup.find_all("a", href=True):
            resolved, frag = _resolve_relative(doc_name, a["href"])
            if resolved in all_items_by_name and resolved not in selected_doc_names:
                target_item = all_items_by_name[resolved]
                if target_item.get_type() == ITEM_DOCUMENT:
                    low = resolved.lower()
                    if any(k in low for k in ("nota", "note", "foot", "endnote", "biblio")):
                        if resolved not in extra_note_docs:
                            extra_note_docs.append(resolved)

    ordered_docs = selected_doc_names + extra_note_docs

    # Build clean output EPUB
    out_book = epub.EpubBook()
    src_titles = [t[0] for t in book.get_metadata("DC", "title")]
    src_creators = [c[0] for c in book.get_metadata("DC", "creator")]
    src_langs = [l[0] for l in book.get_metadata("DC", "language")]

    final_title = title or (src_titles[0] if src_titles else dst.stem)
    final_author = author or (", ".join(src_creators) if src_creators else "Unknown")
    final_lang = src_langs[0] if src_langs else "pt"

    out_book.set_identifier(f"extract-{uuid.uuid4().hex[:12]}")
    out_book.set_title(final_title)
    out_book.set_language(final_lang)
    out_book.add_author(final_author)

    # Path remap: keep chapters at root (chap_01.xhtml, ...) and assets under assets/
    path_remap: dict[str, str] = {}
    for i, doc_name in enumerate(ordered_docs, start=1):
        path_remap[doc_name] = f"chap_{i:02d}.xhtml"

    asset_counter = 0
    for asset_name in sorted(referenced_assets):
        asset_item = all_items_by_name[asset_name]
        base = posixpath.basename(asset_name)
        if asset_item.get_type() == ITEM_STYLE or asset_name.lower().endswith(".css"):
            new_name = f"styles/{base}"
        else:
            asset_counter += 1
            new_name = f"assets/{asset_counter:03d}_{base}"
        path_remap[asset_name] = new_name

    # Add Kindle CSS
    kindle_css_item = epub.EpubItem(
        uid="kindle_clean_css",
        file_name="styles/kindle_clean.css",
        media_type="text/css",
        content=KINDLE_CLEAN_CSS.encode("utf-8"),
    )
    out_book.add_item(kindle_css_item)

    # Add referenced assets
    added_assets = 0
    for asset_name in sorted(referenced_assets):
        src_item = all_items_by_name[asset_name]
        new_name = path_remap[asset_name]
        new_item = epub.EpubItem(
            uid=f"asset_{added_assets}_{posixpath.basename(new_name)}",
            file_name=new_name,
            media_type=src_item.media_type,
            content=src_item.get_content(),
        )
        out_book.add_item(new_item)
        added_assets += 1

    # Add extracted chapter documents
    out_chapters: list[epub.EpubHtml] = []
    extracted_summary: list[dict[str, Any]] = []
    doc_to_toc_title: dict[str, str] = {}
    for entry in toc_entries:
        if entry["spine_index"] is not None:
            bh = spine_items[entry["spine_index"]]["href"]
            if bh not in doc_to_toc_title and not entry["fragment"]:
                doc_to_toc_title[bh] = entry["title"]

    for i, doc_name in enumerate(ordered_docs, start=1):
        src_item = all_items_by_name[doc_name]
        raw = src_item.get_content().decode("utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        _rewrite_relative_hrefs(soup, doc_name, path_remap)

        # Ensure body content is extracted cleanly
        body = soup.body
        body_inner = "".join(str(c) for c in body.contents) if body is not None else str(soup)

        chap_title = doc_to_toc_title.get(doc_name) or f"Capítulo {i}"
        new_file = path_remap[doc_name]
        chap = epub.EpubHtml(
            title=chap_title,
            file_name=new_file,
            lang=final_lang,
        )
        chap.content = (
            f"<html><head><title>{chap_title}</title></head>"
            f"<body>{body_inner}</body></html>"
        )
        chap.add_item(kindle_css_item)
        out_book.add_item(chap)
        out_chapters.append(chap)
        extracted_summary.append(
            {
                "source_href": doc_name,
                "output_href": new_file,
                "title": chap_title,
                "is_extra_notes": doc_name in extra_note_docs,
            }
        )

    # Rebuild TOC preserving chapter + sub-section anchors
    toc_links: list[Any] = []
    for doc_name, chap in zip(ordered_docs, out_chapters):
        new_file = path_remap[doc_name]
        matching_entries = [
            e
            for e in toc_entries
            if e["spine_index"] is not None and spine_items[e["spine_index"]]["href"] == doc_name
        ]
        sub_links = [
            epub.Link(
                f"{new_file}#{e['fragment']}",
                e["title"],
                f"sub_{len(toc_links)}_{j}",
            )
            for j, e in enumerate(matching_entries)
            if e["fragment"]
        ]
        if sub_links:
            toc_links.append((epub.Section(chap.title, href=new_file), tuple(sub_links)))
        else:
            toc_links.append(epub.Link(new_file, chap.title, f"chap_{len(toc_links)}"))

    out_book.toc = tuple(toc_links)
    out_book.add_item(epub.EpubNcx())
    out_book.add_item(epub.EpubNav())
    out_book.spine = ["nav", *out_chapters]

    epub.write_epub(str(dst), out_book)

    clean_result: dict[str, Any] | None = None
    if clean_for_kindle:
        clean_result = clean_epub_for_kindle(str(dst), str(dst))

    audit = audit_epub_quality(str(dst), sample_step_pct=5)

    return {
        "status": "success",
        "source_path": display_path(src),
        "output_path": display_path(dst),
        "title": final_title,
        "author": final_author,
        "language": final_lang,
        "chapters_extracted": extracted_summary,
        "assets_preserved": added_assets,
        "file_size_kb": round(dst.stat().st_size / 1024, 1),
        "clean_applied": bool(clean_for_kindle),
        "fixes_applied": clean_result.get("fixes_applied", {}) if clean_result else {},
        "audit_issue_counts": audit.get("issue_counts", {}),
        "audit_samples_checked": len(audit.get("stratified_samples", [])),
    }
