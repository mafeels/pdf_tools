"""Kindle USB version-control diff and non-DRM sync engine for mcp-calibre."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

from . import calibre_core as core

STUDY_SYSTEM_TAG = "kindle-sync"
NON_DRM_EXTS = {".azw3", ".epub", ".mobi", ".pdf"}
FORMAT_PRIORITY = ("AZW3", "EPUB", "MOBI", "PDF")
SKIP_DIR_NAMES = {"dictionaries", "system", ".active_content_sandbox", "audible", "downloads"}


def _to_wsl_path(path_str: str) -> Path:
    s = path_str.strip()
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", s)
    if m:
        rest = m.group(2).replace("\\", "/")
        return Path(f"/mnt/{m.group(1).lower()}/{rest}")
    return Path(s)


def _norm_key(text: str) -> str:
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"\([^)]*\)", " ", s)  # drop parenthetical IDs/suffixes
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_kindle_documents_dir(kindle_root: str | None = None) -> Path:
    """Resolve Kindle USB documents folder (explicit path or auto-scan /mnt/[d-z]/documents)."""
    if kindle_root:
        p = _to_wsl_path(kindle_root)
        if (p / "documents").is_dir():
            return p / "documents"
        if p.is_dir():
            return p
        raise FileNotFoundError(f"Diretório do Kindle não encontrado: {kindle_root}")

    for letter in "defghijklmnopqrstuvwxyz":
        cand = Path(f"/mnt/{letter}/documents")
        if cand.is_dir() and (Path(f"/mnt/{letter}/system").is_dir() or any(cand.iterdir())):
            return cand
    raise FileNotFoundError(
        "Kindle USB não detectado automaticamente em /mnt/[d-z]/documents. "
        "Conecte o Kindle via USB ou passe kindle_root explicitamente (ex.: 'E:\\\\documents')."
    )


def _scan_kindle_nondrm_files(docs_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for root, dirs, files in os.walk(docs_dir):
        # Prune system/dictionaries/.sdr folders
        dirs[:] = [
            d for d in dirs
            if d.lower() not in SKIP_DIR_NAMES and not d.lower().endswith(".sdr")
        ]
        for fname in files:
            p = Path(root) / fname
            ext = p.suffix.lower()
            if ext not in NON_DRM_EXTS:
                continue
            stat = p.stat()
            items.append({
                "path": str(p),
                "rel_path": str(p.relative_to(docs_dir)),
                "stem": p.stem,
                "norm_stem": _norm_key(p.stem),
                "ext": ext.lstrip(".").upper(),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "sha256": _sha256_file(p),
            })
    return items


def _pick_best_calibre_file(book: dict[str, Any]) -> tuple[str, Path] | None:
    files = book.get("files") or {}
    for fmt in FORMAT_PRIORITY:
        if fmt in files:
            p = _to_wsl_path(files[fmt])
            if p.exists():
                return fmt, p
    return None


def _tokens_match(calibre_title: str, calibre_stem: str, kindle_norm_stem: str) -> bool:
    if not kindle_norm_stem:
        return False
    c_stem_norm = _norm_key(calibre_stem)
    if c_stem_norm and (c_stem_norm == kindle_norm_stem or c_stem_norm in kindle_norm_stem or kindle_norm_stem in c_stem_norm):
        return True
    c_title_tokens = [w for w in _norm_key(calibre_title).split() if len(w) >= 3]
    if len(c_title_tokens) >= 2:
        k_tokens = set(kindle_norm_stem.split())
        overlap = sum(1 for w in c_title_tokens if w in k_tokens)
        if overlap / len(c_title_tokens) >= 0.7:
            return True
    return False


def kindle_sync_diff(
    kindle_root: str | None = None,
    tag: str | None = STUDY_SYSTEM_TAG,
    library_path: str | None = None,
) -> dict[str, Any]:
    """Compare Calibre library books (default tag='kindle-sync') against non-DRM files on Kindle by SHA-256 hash."""
    docs_dir = detect_kindle_documents_dir(kindle_root)
    kindle_files = _scan_kindle_nondrm_files(docs_dir)

    calibre_resp = core.list_books(limit=1000, offset=0, tag=tag, library_path=library_path)
    calibre_books = calibre_resp.get("books", [])

    # Also load all Calibre titles (unfiltered) so we don't falsely flag valid non-tagged Calibre books as orphans
    all_calibre_books = (
        calibre_books
        if tag is None
        else core.list_books(limit=2000, offset=0, tag=None, library_path=library_path).get("books", [])
    )

    matched_kindle_paths: set[str] = set()
    up_to_date: list[dict[str, Any]] = []
    outdated_on_kindle: list[dict[str, Any]] = []
    missing_on_kindle: list[dict[str, Any]] = []

    for book in calibre_books:
        picked = _pick_best_calibre_file(book)
        if not picked:
            continue
        fmt, c_path = picked
        c_hash = _sha256_file(c_path)
        c_size = c_path.stat().st_size

        # 1. Exact SHA-256 match
        exact = next((kf for kf in kindle_files if kf["sha256"] == c_hash), None)
        if exact:
            matched_kindle_paths.add(exact["path"])
            up_to_date.append({
                "book_id": book["id"],
                "title": book["title"],
                "format": fmt,
                "kindle_rel_path": exact["rel_path"],
                "sha256_prefix": c_hash[:12],
            })
            continue

        # 2. Same book by normalized filename/title, but different hash -> OUTDATED on Kindle!
        same_book = next(
            (kf for kf in kindle_files if _tokens_match(book["title"], c_path.stem, kf["norm_stem"])),
            None,
        )
        if same_book:
            matched_kindle_paths.add(same_book["path"])
            outdated_on_kindle.append({
                "book_id": book["id"],
                "title": book["title"],
                "format": fmt,
                "calibre_path": str(c_path),
                "calibre_size": c_size,
                "calibre_sha256_prefix": c_hash[:12],
                "kindle_path": same_book["path"],
                "kindle_rel_path": same_book["rel_path"],
                "kindle_size": same_book["size"],
                "kindle_sha256_prefix": same_book["sha256"][:12],
            })
            continue

        missing_on_kindle.append({
            "book_id": book["id"],
            "title": book["title"],
            "format": fmt,
            "calibre_path": str(c_path),
            "calibre_size": c_size,
        })

    # Identify true orphans on Kindle (not matching ANY book in the Calibre library)
    orphans_on_kindle: list[dict[str, Any]] = []
    for kf in kindle_files:
        if kf["path"] in matched_kindle_paths:
            continue
        belongs_to_other_calibre = False
        for ab in all_calibre_books:
            picked = _pick_best_calibre_file(ab)
            c_stem = picked[1].stem if picked else ""
            if _tokens_match(ab.get("title") or "", c_stem, kf["norm_stem"]):
                belongs_to_other_calibre = True
                break
        if not belongs_to_other_calibre:
            orphans_on_kindle.append({
                "kindle_path": kf["path"],
                "kindle_rel_path": kf["rel_path"],
                "format": kf["ext"],
                "size": kf["size"],
            })

    return {
        "kindle_documents_dir": str(docs_dir),
        "filter_tag": tag,
        "summary": {
            "calibre_books_checked": len(calibre_books),
            "kindle_nondrm_files_scanned": len(kindle_files),
            "up_to_date": len(up_to_date),
            "outdated_on_kindle": len(outdated_on_kindle),
            "missing_on_kindle": len(missing_on_kindle),
            "orphans_on_kindle": len(orphans_on_kindle),
        },
        "up_to_date": up_to_date,
        "outdated_on_kindle": outdated_on_kindle,
        "missing_on_kindle": missing_on_kindle,
        "orphans_on_kindle": orphans_on_kindle,
    }


def kindle_sync_apply(
    kindle_root: str | None = None,
    tag: str | None = STUDY_SYSTEM_TAG,
    update_outdated: bool = True,
    send_missing: bool = True,
    delete_orphans: bool = False,
    dry_run: bool = True,
    library_path: str | None = None,
) -> dict[str, Any]:
    """Apply versioned sync from Calibre to Kindle (dry_run=True by default for safety)."""
    diff = kindle_sync_diff(kindle_root=kindle_root, tag=tag, library_path=library_path)
    docs_dir = Path(diff["kindle_documents_dir"])
    actions: list[dict[str, Any]] = []

    if update_outdated:
        for item in diff["outdated_on_kindle"]:
            src = Path(item["calibre_path"])
            dst = Path(item["kindle_path"])
            # If format changed (e.g. MOBI -> AZW3), write sibling with new ext and remove old
            target = dst.with_suffix(src.suffix) if dst.suffix.lower() != src.suffix.lower() else dst
            actions.append({
                "action": "update_outdated",
                "book_id": item["book_id"],
                "title": item["title"],
                "src": str(src),
                "dst": str(target),
                "applied": not dry_run,
            })
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
                if target != dst and dst.exists():
                    dst.unlink()

    if send_missing:
        dest_folder = docs_dir / "Estudos_Calibre"
        for item in diff["missing_on_kindle"]:
            src = Path(item["calibre_path"])
            target = dest_folder / src.name
            actions.append({
                "action": "send_missing",
                "book_id": item["book_id"],
                "title": item["title"],
                "src": str(src),
                "dst": str(target),
                "applied": not dry_run,
            })
            if not dry_run:
                dest_folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)

    if delete_orphans:
        for item in diff["orphans_on_kindle"]:
            p = Path(item["kindle_path"])
            actions.append({
                "action": "delete_orphan",
                "kindle_rel_path": item["kindle_rel_path"],
                "applied": not dry_run,
            })
            if not dry_run and p.exists():
                p.unlink()

    return {
        "dry_run": dry_run,
        "filter_tag": tag,
        "kindle_documents_dir": str(docs_dir),
        "actions_count": len(actions),
        "actions": actions,
    }
