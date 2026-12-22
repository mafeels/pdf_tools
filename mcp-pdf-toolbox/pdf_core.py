"""Core PDF operations for token-efficient inspection, extraction, and editing.

Designed to run inside WSL/Linux or Windows while seamlessly accepting both
Windows paths (e.g. ``C:\\Users\\...``) and POSIX/WSL paths (``/mnt/c/...``).
"""

from __future__ import annotations

import html as html_lib
import os
import re
import statistics
import tempfile
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any

import pymupdf

_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_WSL_UNC_RE = re.compile(r"^\\\\(?:wsl\.localhost|wsl\$)\\[^\\]+\\(.*)$", re.IGNORECASE)
_MNT_PATH_RE = re.compile(r"^/mnt/([a-z])/(.*)$")

_NAMED_COLORS: dict[str, tuple[float, float, float]] = {
    "black": (0.0, 0.0, 0.0),
    "red": (0.85, 0.1, 0.1),
    "blue": (0.1, 0.25, 0.85),
    "green": (0.1, 0.6, 0.2),
    "gray": (0.4, 0.4, 0.4),
    "yellow": (1.0, 0.92, 0.2),
}


def is_wsl() -> bool:
    """Return True when executing inside a WSL Linux kernel."""
    if os.name != "posix":
        return False
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def resolve_path(raw_path: str) -> Path:
    """Translate Windows or WSL paths into a local filesystem Path."""
    cleaned = raw_path.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Caminho vazio informado.")

    if os.name == "posix":
        unc_match = _WSL_UNC_RE.match(cleaned)
        if unc_match:
            return Path("/" + unc_match.group(1).replace("\\", "/")).expanduser()

        drive_match = _WINDOWS_DRIVE_RE.match(cleaned)
        if drive_match:
            drive = drive_match.group(1).lower()
            rest = drive_match.group(2).replace("\\", "/")
            return Path(f"/mnt/{drive}/{rest}")

    return Path(cleaned).expanduser()


def display_path(path: Path) -> str:
    """Return a Windows path when running in WSL and path is under /mnt/<drive>/."""
    resolved = str(path)
    if is_wsl():
        m = _MNT_PATH_RE.match(resolved)
        if m:
            drive = m.group(1).upper()
            rest = m.group(2).replace("/", "\\")
            return f"{drive}:\\{rest}"
    return resolved


def default_temp_dir() -> Path:
    """Return a temp directory accessible from Windows tools (e.g. read_file)."""
    if is_wsl():
        win_temp = Path("/mnt/c/Users")
        # Prefer the current Windows user temp if discoverable, else /tmp fallback.
        for candidate in win_temp.glob("*/AppData/Local/Temp"):
            if candidate.is_dir() and os.access(candidate, os.W_OK):
                out = candidate / "pdf_toolbox"
                out.mkdir(parents=True, exist_ok=True)
                return out
    out = Path(tempfile.gettempdir()) / "pdf_toolbox"
    out.mkdir(parents=True, exist_ok=True)
    return out


def parse_pages(spec: str, total_pages: int, *, preserve_order: bool = False) -> list[int]:
    """Parse 1-based page specifications like ``'1-3,5,last'`` into page numbers.

    When ``preserve_order`` is False, returns sorted unique page numbers.
    When ``preserve_order`` is True, preserves the exact sequence and duplicates
    (supporting reverse ranges like ``'5-3'`` for reordering).
    """
    if total_pages <= 0:
        raise ValueError("O PDF não possui páginas.")

    raw = spec.strip().lower()
    if not raw or raw == "all":
        return list(range(1, total_pages + 1))

    def _parse_token(tok: str) -> int:
        tok = tok.strip().lower()
        if tok in {"last", "end"}:
            return total_pages
        if not tok.isdigit():
            raise ValueError(f"Número de página inválido: '{tok}'")
        num = int(tok)
        if num < 1 or num > total_pages:
            raise ValueError(f"Página {num} fora do intervalo válido (1..{total_pages}).")
        return num

    pages: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            pieces = part.split("-", 1)
            start = _parse_token(pieces[0])
            end = _parse_token(pieces[1])
            if start <= end:
                pages.extend(range(start, end + 1))
            elif preserve_order:
                pages.extend(range(start, end - 1, -1))
            else:
                raise ValueError(f"Intervalo inválido '{part}': início maior que o fim.")
        else:
            pages.append(_parse_token(part))

    if not pages:
        raise ValueError(f"Nenhuma página válida em '{spec}'.")

    if preserve_order:
        return pages
    return sorted(set(pages))


def _open_pdf(raw_path: str) -> tuple[pymupdf.Document, Path]:
    path = resolve_path(raw_path)
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo PDF não encontrado: {raw_path} (resolvido: {path})")
    doc = pymupdf.open(str(path))
    return doc, path


def _save_doc_atomic(doc: pymupdf.Document, target: Path) -> Path:
    """Save a PyMuPDF document safely, supporting in-place overwrites."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_pdf_", suffix=".pdf")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path), garbage=3, deflate=True)
        doc.close()
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def _parse_color(color: str) -> tuple[float, float, float]:
    key = color.strip().lower()
    if key in _NAMED_COLORS:
        return _NAMED_COLORS[key]
    if key.startswith("#") and len(key) == 7:
        r = int(key[1:3], 16) / 255.0
        g = int(key[3:5], 16) / 255.0
        b = int(key[5:7], 16) / 255.0
        return (r, g, b)
    raise ValueError(f"Cor inválida '{color}'. Use nome (black, red, blue, green, gray) ou hex #RRGGBB.")


def get_pdf_info(path: str) -> dict[str, Any]:
    """Return lightweight metadata and scan heuristic without loading full text."""
    doc, resolved = _open_pdf(path)
    try:
        sample_pages = min(3, doc.page_count)
        sample_chars = sum(len(doc[i].get_text("text").strip()) for i in range(sample_pages))
        toc = doc.get_toc(simple=True)
        meta = doc.metadata or {}
        size_bytes = resolved.stat().st_size
        return {
            "path": display_path(resolved),
            "page_count": doc.page_count,
            "file_size_bytes": size_bytes,
            "file_size_mb": round(size_bytes / (1024 * 1024), 2),
            "is_encrypted": bool(doc.is_encrypted),
            "toc_entries": len(toc),
            "likely_scanned": doc.page_count > 0 and sample_chars < 50,
            "metadata": {
                "title": meta.get("title") or "",
                "author": meta.get("author") or "",
                "subject": meta.get("subject") or "",
                "keywords": meta.get("keywords") or "",
            },
        }
    finally:
        doc.close()


def get_pdf_toc(path: str, max_depth: int = 3, max_entries: int = 200) -> dict[str, Any]:
    """Return embedded PDF bookmarks/outline up to ``max_depth``."""
    doc, resolved = _open_pdf(path)
    try:
        raw_toc = doc.get_toc(simple=True)
        filtered = [
            {"level": lvl, "title": title.strip(), "page": page}
            for lvl, title, page in raw_toc
            if lvl <= max_depth
        ]
        truncated = len(filtered) > max_entries
        entries = filtered[:max_entries]
        note = ""
        if not raw_toc:
            note = (
                "Este PDF não possui sumário embutido (bookmarks). "
                "Use pdf_read_pages nas páginas iniciais ou pdf_search para localizar capítulos."
            )
        return {
            "path": display_path(resolved),
            "page_count": doc.page_count,
            "total_toc_entries": len(raw_toc),
            "returned_entries": len(entries),
            "truncated": truncated,
            "entries": entries,
            "note": note,
        }
    finally:
        doc.close()


def search_pdf(
    path: str,
    query: str,
    *,
    case_sensitive: bool = False,
    regex: bool = False,
    start_page: int = 1,
    end_page: int | None = None,
    max_results: int = 30,
    context_chars: int = 100,
) -> dict[str, Any]:
    """Search for text/regex and return matching page numbers + compact snippets."""
    if not query:
        raise ValueError("O termo de busca 'query' não pode ser vazio.")

    doc, resolved = _open_pdf(path)
    try:
        total = doc.page_count
        last_page = total if end_page is None else min(end_page, total)
        if start_page < 1 or start_page > last_page:
            raise ValueError(f"Intervalo inválido: {start_page}..{last_page} (total: {total}).")

        flags = 0 if case_sensitive else re.IGNORECASE
        pattern = re.compile(query if regex else re.escape(query), flags)

        matches: list[dict[str, Any]] = []
        pages_with_hits: list[int] = []
        truncated = False

        for p_idx in range(start_page - 1, last_page):
            raw_text = doc[p_idx].get_text("text")
            normalized = re.sub(r"\s+", " ", raw_text).strip()
            if not normalized:
                continue

            page_hits = list(pattern.finditer(normalized))
            if not page_hits:
                continue

            page_num = p_idx + 1
            pages_with_hits.append(page_num)

            for hit in page_hits:
                if len(matches) >= max_results:
                    truncated = True
                    break
                left = max(0, hit.start() - context_chars // 2)
                right = min(len(normalized), hit.end() + context_chars // 2)
                snippet = normalized[left:right]
                if left > 0:
                    snippet = "..." + snippet
                if right < len(normalized):
                    snippet = snippet + "..."
                matches.append({"page": page_num, "snippet": snippet})

            if truncated:
                break

        return {
            "path": display_path(resolved),
            "query": query,
            "searched_range": f"{start_page}-{last_page}",
            "pages_matched": pages_with_hits,
            "matches_returned": len(matches),
            "truncated": truncated,
            "matches": matches,
        }
    finally:
        doc.close()


def read_pdf_pages(
    path: str,
    pages: str = "1-5",
    *,
    max_pages: int = 15,
    max_chars: int = 18000,
) -> dict[str, Any]:
    """Read extracted text for a bounded list of 1-based pages."""
    doc, resolved = _open_pdf(path)
    try:
        page_nums = parse_pages(pages, doc.page_count, preserve_order=False)
        if len(page_nums) > max_pages:
            raise ValueError(
                f"Solicitadas {len(page_nums)} páginas (máximo permitido por chamada: {max_pages}). "
                "Divida em intervalos menores para economizar tokens."
            )

        chunks: list[str] = []
        total_chars = 0
        truncated = False

        for p in page_nums:
            text = doc[p - 1].get_text("text").strip()
            block = f"--- Página {p} / {doc.page_count} ---\n{text or '[sem texto extraível nesta página]'}"
            if total_chars + len(block) > max_chars:
                remaining = max(0, max_chars - total_chars)
                if remaining > 0:
                    chunks.append(block[:remaining] + "\n...[truncado por limite de caracteres]")
                truncated = True
                break
            chunks.append(block)
            total_chars += len(block) + 2

        return {
            "path": display_path(resolved),
            "page_count": doc.page_count,
            "pages_read": page_nums,
            "truncated": truncated,
            "content": "\n\n".join(chunks),
        }
    finally:
        doc.close()


def extract_pdf_pages(
    source_path: str,
    pages: str,
    *,
    output_path: str | None = None,
    fmt: str = "pdf",
    dpi: int = 150,
    max_pages: int = 30,
) -> dict[str, Any]:
    """Extract specific pages into a smaller PDF or PNG images."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm not in {"pdf", "png"}:
        raise ValueError("Formato inválido. Use 'pdf' ou 'png'.")

    doc, resolved = _open_pdf(source_path)
    try:
        page_nums = parse_pages(pages, doc.page_count, preserve_order=True)
        if len(page_nums) > max_pages:
            raise ValueError(
                f"Extração limitada a {max_pages} páginas por chamada (solicitadas: {len(page_nums)})."
            )

        safe_spec = re.sub(r"[^0-9A-Za-z_-]+", "_", pages.strip())[:40] or "pages"

        if fmt_norm == "pdf":
            if output_path:
                out_file = resolve_path(output_path)
            else:
                out_file = default_temp_dir() / f"{resolved.stem}_p{safe_spec}.pdf"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_doc = pymupdf.open()
            try:
                for p in page_nums:
                    out_doc.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
                _save_doc_atomic(out_doc, out_file)
            finally:
                if not out_doc.is_closed:
                    out_doc.close()
            return {
                "source": display_path(resolved),
                "format": "pdf",
                "pages_extracted": page_nums,
                "output_path": display_path(out_file),
            }

        # PNG rendering
        clamped_dpi = max(72, min(dpi, 300))
        out_dir = resolve_path(output_path) if output_path else (default_temp_dir() / f"{resolved.stem}_p{safe_spec}")
        out_dir.mkdir(parents=True, exist_ok=True)
        zoom = clamped_dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        generated: list[str] = []
        for p in page_nums:
            pix = doc[p - 1].get_pixmap(matrix=matrix)
            img_path = out_dir / f"page_{p:04d}.png"
            pix.save(str(img_path))
            generated.append(display_path(img_path))

        return {
            "source": display_path(resolved),
            "format": "png",
            "dpi": clamped_dpi,
            "pages_extracted": page_nums,
            "output_files": generated,
        }
    finally:
        doc.close()


def edit_pdf_pages(
    operation: str,
    paths: list[str],
    *,
    output_path: str | None = None,
    pages: str | None = None,
    angle: int = 90,
) -> dict[str, Any]:
    """Perform structural edits: merge, delete, reorder, or rotate pages."""
    op = operation.strip().lower()
    if op not in {"merge", "delete", "reorder", "rotate"}:
        raise ValueError("Operação inválida. Use 'merge', 'delete', 'reorder' ou 'rotate'.")
    if not paths:
        raise ValueError("Informe ao menos um caminho em 'paths'.")

    if op == "merge":
        if len(paths) < 2:
            raise ValueError("'merge' exige pelo menos 2 arquivos em 'paths'.")
        if not output_path:
            raise ValueError("'merge' exige 'output_path' explícito.")
        out_file = resolve_path(output_path)
        merged = pymupdf.open()
        sources_used: list[dict[str, Any]] = []
        try:
            for item in paths:
                if "::" in item:
                    raw_file, sub_spec = item.rsplit("::", 1)
                else:
                    raw_file, sub_spec = item, "all"
                src_doc, src_resolved = _open_pdf(raw_file)
                try:
                    selected = parse_pages(sub_spec, src_doc.page_count, preserve_order=True)
                    for p in selected:
                        merged.insert_pdf(src_doc, from_page=p - 1, to_page=p - 1)
                    sources_used.append({"path": display_path(src_resolved), "pages": selected})
                finally:
                    src_doc.close()
            total_out = merged.page_count
            _save_doc_atomic(merged, out_file)
        finally:
            if not merged.is_closed:
                merged.close()
        return {
            "operation": "merge",
            "sources": sources_used,
            "output_path": display_path(out_file),
            "page_count": total_out,
        }

    doc, resolved = _open_pdf(paths[0])
    target = resolve_path(output_path) if output_path else resolved
    try:
        if op == "delete":
            if not pages:
                raise ValueError("'delete' exige o parâmetro 'pages' (ex.: '1,3-5').")
            to_delete = parse_pages(pages, doc.page_count, preserve_order=False)
            if len(to_delete) >= doc.page_count:
                raise ValueError("Não é possível excluir todas as páginas do PDF.")
            for p in reversed(to_delete):
                doc.delete_page(p - 1)
            new_count = doc.page_count
            _save_doc_atomic(doc, target)
            return {
                "operation": "delete",
                "deleted_pages": to_delete,
                "output_path": display_path(target),
                "page_count": new_count,
            }

        if op == "reorder":
            if not pages:
                raise ValueError("'reorder' exige 'pages' com a nova ordem (ex.: '3,1,2,4-10').")
            order = parse_pages(pages, doc.page_count, preserve_order=True)
            doc.select([p - 1 for p in order])
            new_count = doc.page_count
            _save_doc_atomic(doc, target)
            return {
                "operation": "reorder",
                "new_order": order,
                "output_path": display_path(target),
                "page_count": new_count,
            }

        # rotate
        if angle % 90 != 0:
            raise ValueError("'angle' deve ser múltiplo de 90 (ex.: 90, 180, 270, -90).")
        target_pages = parse_pages(pages or "all", doc.page_count, preserve_order=False)
        for p in target_pages:
            page_obj = doc[p - 1]
            page_obj.set_rotation((page_obj.rotation + angle) % 360)
        new_count = doc.page_count
        _save_doc_atomic(doc, target)
        return {
            "operation": "rotate",
            "angle": angle,
            "rotated_pages": target_pages,
            "output_path": display_path(target),
            "page_count": new_count,
        }
    finally:
        if not doc.is_closed:
            doc.close()


def edit_pdf_content(
    path: str,
    action: str,
    *,
    output_path: str | None = None,
    pages: str | None = None,
    text: str | None = None,
    old_text: str | None = None,
    new_text: str | None = None,
    x: float = 72.0,
    y: float = 72.0,
    font_size: float = 11.0,
    color: str = "black",
    metadata: dict[str, str] | None = None,
    toc: list[list[Any]] | None = None,
) -> dict[str, Any]:
    """Edit PDF content, highlights, text replacements, metadata, or TOC."""
    act = action.strip().lower()
    valid_actions = {"add_text", "highlight", "replace_text", "set_metadata", "set_toc"}
    if act not in valid_actions:
        raise ValueError(f"Ação inválida '{action}'. Use uma de: {sorted(valid_actions)}.")

    doc, resolved = _open_pdf(path)
    target = resolve_path(output_path) if output_path else resolved
    try:
        if act == "add_text":
            if not text:
                raise ValueError("'add_text' exige o parâmetro 'text'.")
            rgb = _parse_color(color)
            target_pages = parse_pages(pages or "1", doc.page_count, preserve_order=False)
            for p in target_pages:
                page_obj = doc[p - 1]
                rect = pymupdf.Rect(x, y, max(x + 100, page_obj.rect.width - 36), page_obj.rect.height - 36)
                page_obj.insert_textbox(rect, text, fontsize=font_size, color=rgb)
            _save_doc_atomic(doc, target)
            return {
                "action": "add_text",
                "pages": target_pages,
                "output_path": display_path(target),
            }

        if act == "highlight":
            if not text:
                raise ValueError("'highlight' exige o parâmetro 'text' a destacar.")
            target_pages = parse_pages(pages or "all", doc.page_count, preserve_order=False)
            count = 0
            for p in target_pages:
                page_obj = doc[p - 1]
                rects = page_obj.search_for(text)
                for r in rects:
                    page_obj.add_highlight_annot(r)
                    count += 1
            _save_doc_atomic(doc, target)
            return {
                "action": "highlight",
                "text": text,
                "highlights_added": count,
                "output_path": display_path(target),
            }

        if act == "replace_text":
            if not old_text or new_text is None:
                raise ValueError("'replace_text' exige 'old_text' e 'new_text'.")
            rgb = _parse_color(color)
            target_pages = parse_pages(pages or "all", doc.page_count, preserve_order=False)
            replaced = 0
            for p in target_pages:
                page_obj = doc[p - 1]
                rects = page_obj.search_for(old_text)
                if not rects:
                    continue
                for r in rects:
                    page_obj.add_redact_annot(
                        r,
                        text=new_text,
                        fontsize=font_size,
                        fill=(1, 1, 1),
                        text_color=rgb,
                    )
                    replaced += 1
                page_obj.apply_redactions()
            _save_doc_atomic(doc, target)
            return {
                "action": "replace_text",
                "old_text": old_text,
                "new_text": new_text,
                "replacements": replaced,
                "output_path": display_path(target),
            }

        if act == "set_metadata":
            if not metadata:
                raise ValueError("'set_metadata' exige o dicionário 'metadata'.")
            current = dict(doc.metadata or {})
            for key in ("title", "author", "subject", "keywords", "creator"):
                if key in metadata and metadata[key] is not None:
                    current[key] = str(metadata[key])
            doc.set_metadata(current)
            _save_doc_atomic(doc, target)
            return {
                "action": "set_metadata",
                "metadata": {k: current.get(k, "") for k in ("title", "author", "subject", "keywords")},
                "output_path": display_path(target),
            }

        # set_toc
        if toc is None:
            raise ValueError("'set_toc' exige 'toc' como lista de [nivel, titulo, pagina].")
        normalized_toc: list[list[Any]] = []
        for entry in toc:
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                raise ValueError("Cada item de 'toc' deve ser [nivel, titulo, pagina].")
            lvl, title, pg = int(entry[0]), str(entry[1]), int(entry[2])
            if lvl < 1 or pg < 1 or pg > doc.page_count:
                raise ValueError(f"Entrada de TOC inválida: {entry} (páginas: 1..{doc.page_count}).")
            normalized_toc.append([lvl, title, pg])
        doc.set_toc(normalized_toc)
        _save_doc_atomic(doc, target)
        return {
            "action": "set_toc",
            "toc_entries": len(normalized_toc),
            "output_path": display_path(target),
        }
    finally:
        if not doc.is_closed:
            doc.close()


def _normalize_book_text(text: str) -> str:
    """Normalize LaTeX DVI accent artifacts (e.g. 'Exerc´ıcio') and fold accents."""
    cleaned = (
        text.replace("´ı", "i")
        .replace("´i", "i")
        .replace("´a", "a")
        .replace("´e", "e")
        .replace("´o", "o")
        .replace("´u", "u")
        .replace("¸c", "c")
        .replace("˜a", "a")
        .replace("˜o", "o")
        .replace("ˆe", "e")
        .replace("ˆa", "a")
        .replace("ˆo", "o")
    )
    decomposed = unicodedata.normalize("NFKD", cleaned)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def locate_book_exercises(
    path: str,
    *,
    exercise_ids: list[str] | None = None,
    section_query: str | None = None,
    extract_png_dir: str | None = None,
    dpi: int = 180,
    max_pages: int = 20,
) -> dict[str, Any]:
    """Deterministically locate textbook exercise pages by TOC section or exercise IDs.

    Optionally renders matched pages to PNGs for lossless math/KaTeX transcription.
    """
    if not exercise_ids and not section_query:
        raise ValueError("Informe 'exercise_ids' e/ou 'section_query'.")

    doc, resolved = _open_pdf(path)
    try:
        toc_matches: list[dict[str, Any]] = []
        exercise_matches: dict[str, list[int]] = {}
        matched_pages: set[int] = set()

        if section_query:
            needle = _normalize_book_text(section_query).lower().strip()
            raw_toc = doc.get_toc(simple=True)
            for idx, (lvl, title, page) in enumerate(raw_toc):
                if needle in _normalize_book_text(title).lower():
                    next_page = doc.page_count
                    for nxt_lvl, _nxt_title, nxt_page in raw_toc[idx + 1 :]:
                        if nxt_lvl <= lvl and nxt_page >= page:
                            next_page = max(page, nxt_page - 1)
                            break
                    toc_matches.append(
                        {
                            "level": lvl,
                            "title": title.strip(),
                            "start_page": page,
                            "end_page": next_page,
                        }
                    )
                    for p in range(page, min(next_page, page + max_pages - 1) + 1):
                        matched_pages.add(p)

        if exercise_ids:
            patterns: list[tuple[str, re.Pattern[str], re.Pattern[str]]] = []
            for ex_id in exercise_ids:
                clean_id = str(ex_id).strip()
                if not clean_id:
                    continue
                esc = re.escape(clean_id)
                strict_pat = re.compile(
                    rf"\b(?:exercicio|ex\.?|problema|questao)\s+{esc}(?![0-9])",
                    re.IGNORECASE,
                )
                loose_pat = re.compile(rf"(?<![0-9.]){esc}(?![0-9.])")
                patterns.append((clean_id, strict_pat, loose_pat))
                exercise_matches[clean_id] = []

            loose_hits: dict[str, list[int]] = {cid: [] for cid, _, _ in patterns}
            for p_idx in range(doc.page_count):
                norm_text = _normalize_book_text(doc[p_idx].get_text("text"))
                if not norm_text:
                    continue
                p_num = p_idx + 1
                for cid, strict_pat, loose_pat in patterns:
                    if strict_pat.search(norm_text):
                        exercise_matches[cid].append(p_num)
                    elif loose_pat.search(norm_text):
                        loose_hits[cid].append(p_num)

            for cid, pages_list in exercise_matches.items():
                if not pages_list and loose_hits[cid]:
                    exercise_matches[cid] = loose_hits[cid][:5]
                matched_pages.update(exercise_matches[cid])

        sorted_pages = sorted(matched_pages)
        result: dict[str, Any] = {
            "path": display_path(resolved),
            "page_count": doc.page_count,
            "toc_matches": toc_matches,
            "exercise_matches": exercise_matches,
            "pages_matched": sorted_pages,
        }

        if extract_png_dir and sorted_pages:
            to_render = sorted_pages[:max_pages]
            out_dir = resolve_path(extract_png_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            clamped_dpi = max(72, min(dpi, 300))
            matrix = pymupdf.Matrix(clamped_dpi / 72.0, clamped_dpi / 72.0)
            rendered_files: list[str] = []
            for p in to_render:
                pix = doc[p - 1].get_pixmap(matrix=matrix)
                img_path = out_dir / f"page_{p:04d}.png"
                pix.save(str(img_path))
                rendered_files.append(display_path(img_path))
            result["dpi"] = clamped_dpi
            result["output_files"] = rendered_files
            result["truncated_render"] = len(sorted_pages) > max_pages

        return result
    finally:
        doc.close()



def _extract_layout_snapshot(doc: pymupdf.Document) -> dict[str, Any]:
    """Extract deterministic layout, typography, image, and defect metrics from a PyMuPDF document."""
    footer_overlaps: list[dict[str, Any]] = []
    blank_left_columns: list[dict[str, Any]] = []
    double_hyphen_wraps: list[dict[str, Any]] = []
    raw_markup_artifacts: list[dict[str, Any]] = []
    question_page_map: dict[str, list[int]] = {}
    images_info: list[dict[str, Any]] = []
    body_font_sizes: list[float] = []
    line_steps: list[float] = []

    for p_idx in range(doc.page_count):
        pno = p_idx + 1
        page = doc[p_idx]
        pw, ph = float(page.rect.width), float(page.rect.height)
        page_dict = page.get_text("dict")
        raw_text = page.get_text("text") or ""

        # Question / section placement markers
        for line in raw_text.splitlines():
            for m in _LAYOUT_MARKER_RE.finditer(line):
                marker = re.sub(r"\s+", " ", m.group(1)).strip()
                pages_for_m = question_page_map.setdefault(marker, [])
                if pno not in pages_for_m:
                    pages_for_m.append(pno)

        # Double-hyphen line wraps (e.g. "risk-\n-aversion")
        for m in _DOUBLE_HYPHEN_WRAP_RE.finditer(raw_text):
            double_hyphen_wraps.append({"page": pno, "snippet": m.group(0).replace("\n", "\\n")})

        # Raw markup / OCR artifacts
        for m in _DOUBLE_HYPHEN_NUM_RE.finditer(raw_text):
            raw_markup_artifacts.append({"page": pno, "kind": "double_hyphen_digits", "snippet": m.group(0)})
        if _CONTROL_CHAR_RE.search(raw_text):
            raw_markup_artifacts.append({"page": pno, "kind": "control_char", "snippet": "ASCII control char detected"})

        # Separate footer lines from body lines
        footer_y0: float | None = None
        body_lines: list[tuple[float, float, float, float, float, float, str]] = []
        # (x0, y0, x1, y1, baseline_y, median_size, text)
        for blk in page_dict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                spans = ln.get("spans", [])
                if not spans:
                    continue
                txt = "".join(s.get("text", "") for s in spans).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = (float(v) for v in ln["bbox"])
                sizes = [float(s["size"]) for s in spans if s.get("text", "").strip()]
                if not sizes:
                    continue
                med_sz = float(statistics.median(sizes))
                is_footer_line = (
                    y0 >= ph - 32.0
                    and med_sz <= 8.6
                    and bool(re.search(r"(?:p[áa]gina|page)\s+\d+|^[A-Z0-9_.\-—\s]+$", txt, re.I))
                )
                if is_footer_line:
                    if footer_y0 is None or y0 < footer_y0:
                        footer_y0 = y0
                    continue
                base_y = float(spans[0]["origin"][1])
                body_lines.append((x0, y0, x1, y1, base_y, med_sz, txt))
                if 7.5 <= med_sz <= 11.0 and len(txt) >= 25:
                    body_font_sizes.append(round(med_sz, 2))

        overlap_limit = (footer_y0 - 2.0) if footer_y0 is not None else (ph - 38.0)
        for x0, y0, x1, y1, _by, _sz, txt in body_lines:
            if y1 > overlap_limit:
                footer_overlaps.append({
                    "page": pno,
                    "kind": "text",
                    "y1": round(y1, 2),
                    "limit": round(overlap_limit, 2),
                    "snippet": txt[:60],
                })

        # Images + footer overlap check
        img_rects: list[tuple[float, float, float, float]] = []
        for img in page.get_images(full=True):
            for r in page.get_image_rects(img[0]):
                rx0, ry0, rx1, ry1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                img_rects.append((rx0, ry0, rx1, ry1))
                images_info.append({
                    "page": pno,
                    "x0": round(rx0, 1),
                    "y0": round(ry0, 1),
                    "width": round(rx1 - rx0, 1),
                    "height": round(ry1 - ry0, 1),
                })
                if ry1 > overlap_limit:
                    footer_overlaps.append({
                        "page": pno,
                        "kind": "image",
                        "y1": round(ry1, 2),
                        "limit": round(overlap_limit, 2),
                        "snippet": f"image {rx1 - rx0:.1f}x{ry1 - ry0:.1f}pt",
                    })

        # Blank left column check (only meaningful when right column has substantial body below y=120pt)
        right_items = [ln for ln in body_lines if ln[0] > pw * 0.48 and ln[1] > 120.0]
        if len(right_items) >= 3:
            left_has_text = any(ln[2] < pw * 0.48 and ln[1] > 120.0 for ln in body_lines)
            left_has_img = any(r[0] < pw * 0.48 and r[1] > 120.0 for r in img_rects)
            if not left_has_text and not left_has_img:
                blank_left_columns.append({
                    "page": pno,
                    "right_lines": len(right_items),
                    "first_right_y0": round(min(ln[1] for ln in right_items), 1),
                })

        # Collect body line steps (baseline-to-baseline within same column/paragraph)
        for i in range(len(body_lines) - 1):
            a = body_lines[i]
            b = body_lines[i + 1]
            # Same left edge (±4pt), similar font size (±0.3pt), body size 8.2..10.5pt, long prose lines
            if (
                abs(a[0] - b[0]) <= 4.0
                and abs(a[5] - b[5]) <= 0.3
                and 8.2 <= a[5] <= 10.5
                and len(a[6]) >= 25
                and len(b[6]) >= 15
            ):
                dy = b[4] - a[4]
                if a[5] * 1.15 <= dy <= a[5] * 1.85:
                    line_steps.append(round(dy, 2))

    dom_font = round(float(statistics.median(body_font_sizes)), 2) if body_font_sizes else None
    med_step = round(float(statistics.median(line_steps)), 2) if line_steps else None
    med_ratio = round(med_step / dom_font, 3) if (med_step and dom_font) else None

    return {
        "page_count": doc.page_count,
        "dominant_body_font_size": dom_font,
        "median_line_step_pt": med_step,
        "median_line_ratio": med_ratio,
        "question_page_map": question_page_map,
        "images": images_info,
        "footer_overlaps": footer_overlaps,
        "blank_left_columns": blank_left_columns,
        "double_hyphen_wraps": double_hyphen_wraps,
        "raw_markup_artifacts": raw_markup_artifacts,
    }


def audit_pdf_layout(path: str, reference_path: str | None = None) -> dict[str, Any]:
    """Deterministically audit PDF layout defects and typography metrics, optionally comparing to a reference PDF."""
    doc, resolved = _open_pdf(path)
    try:
        cand = _extract_layout_snapshot(doc)
    finally:
        doc.close()

    result: dict[str, Any] = {
        "path": display_path(resolved),
        **cand,
        "issues_count": (
            len(cand["footer_overlaps"])
            + len(cand["blank_left_columns"])
            + len(cand["double_hyphen_wraps"])
            + len(cand["raw_markup_artifacts"])
        ),
    }

    if reference_path:
        ref_doc, ref_resolved = _open_pdf(reference_path)
        try:
            ref = _extract_layout_snapshot(ref_doc)
        finally:
            ref_doc.close()

        all_markers = sorted(set(cand["question_page_map"]) | set(ref["question_page_map"]))
        matches: list[str] = []
        diffs: list[dict[str, Any]] = []
        for mk in all_markers:
            cp = cand["question_page_map"].get(mk, [])
            rp = ref["question_page_map"].get(mk, [])
            if cp == rp:
                matches.append(mk)
            else:
                diffs.append({"marker": mk, "candidate_pages": cp, "reference_pages": rp})

        page_delta = cand["page_count"] - ref["page_count"]
        font_delta = (
            round(cand["dominant_body_font_size"] - ref["dominant_body_font_size"], 2)
            if cand["dominant_body_font_size"] is not None and ref["dominant_body_font_size"] is not None
            else None
        )
        step_delta = (
            round(cand["median_line_step_pt"] - ref["median_line_step_pt"], 2)
            if cand["median_line_step_pt"] is not None and ref["median_line_step_pt"] is not None
            else None
        )
        ratio_delta = (
            round(cand["median_line_ratio"] - ref["median_line_ratio"], 3)
            if cand["median_line_ratio"] is not None and ref["median_line_ratio"] is not None
            else None
        )

        parity_ok = (
            page_delta == 0
            and len(cand["footer_overlaps"]) == 0
            and len(cand["blank_left_columns"]) == 0
            and len(cand["double_hyphen_wraps"]) == 0
            and (step_delta is None or abs(step_delta) <= 1.2)
        )
        result["comparison"] = {
            "reference_path": display_path(ref_resolved),
            "reference_page_count": ref["page_count"],
            "page_count_delta": page_delta,
            "font_size_delta_pt": font_delta,
            "line_step_delta_pt": step_delta,
            "line_ratio_delta": ratio_delta,
            "question_placement_matches": matches,
            "question_placement_diffs": diffs,
            "parity_ok": parity_ok,
        }

    return result
