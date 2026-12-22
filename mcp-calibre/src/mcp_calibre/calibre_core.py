"""Core Calibre integration (WSL <-> Windows Calibre CLI + read-only SQLite access)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_CALIBRE_DIRS_WSL = [
    Path("/mnt/c/Program Files/Calibre2"),
    Path("/mnt/c/Program Files (x86)/Calibre2"),
]

def _default_config_json() -> Path:
    env = os.environ.get("CALIBRE_CONFIG_JSON")
    if env:
        return Path(env)
    matches = sorted(Path("/mnt/c/Users").glob("*/AppData/Roaming/calibre/global.py.json"))
    return matches[0] if matches else Path.home() / ".config" / "calibre" / "global.py.json"


DEFAULT_CONFIG_JSON_WSL = _default_config_json()
FALLBACK_LIBRARY_WIN = os.environ.get("CALIBRE_LIBRARY_PATH") or str(Path.home() / "Calibre Library")


def to_win_path(path_str: str) -> str:
    """Convert a WSL `/mnt/<drive>/...` path to a Windows `<DRIVE>:\...` path (or keep Windows path)."""
    p = path_str.strip()
    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", p)
    if m:
        drive = m.group(1).upper()
        rest = m.group(2).replace("/", "\\")
        return f"{drive}:\\{rest}"
    return p.replace("/", "\\") if re.match(r"^[a-zA-Z]:/", p) else p


def to_wsl_path(path_str: str) -> str:
    """Convert a Windows `<DRIVE>:\...` path to a WSL `/mnt/<drive>/...` path (or keep WSL path)."""
    p = path_str.strip()
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", p)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}"
    return p


def find_calibre_bin(exe_name: str) -> str:
    """Locate a Windows Calibre executable from WSL."""
    override = os.environ.get("CALIBRE_BIN_DIR")
    search_dirs = [Path(to_wsl_path(override))] if override else DEFAULT_CALIBRE_DIRS_WSL
    for d in search_dirs:
        candidate = d / exe_name
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(f"Calibre executable '{exe_name}' not found in {search_dirs}")


def detect_library_path_win(library_path: str | None = None) -> str:
    """Detect the Calibre library Windows path from argument, env, or Calibre's global.py.json."""
    if library_path:
        return to_win_path(library_path)
    env_lib = os.environ.get("CALIBRE_LIBRARY_PATH")
    if env_lib:
        return to_win_path(env_lib)
    if DEFAULT_CONFIG_JSON_WSL.exists():
        try:
            raw = DEFAULT_CONFIG_JSON_WSL.read_text(encoding="utf-8", errors="replace")
            # Calibre global.py.json starts with a comment header line before JSON
            json_start = raw.find("{")
            if json_start != -1:
                data = json.loads(raw[json_start:])
                lp = data.get("library_path")
                if lp:
                    return to_win_path(lp)
        except Exception:
            pass
    return FALLBACK_LIBRARY_WIN


def is_calibre_gui_running() -> bool:
    """Check if calibre.exe is currently running on Windows."""
    try:
        res = subprocess.run(
            ["/mnt/c/Windows/System32/tasklist.exe", "/FI", "IMAGENAME eq calibre.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return "calibre.exe" in (res.stdout or "").lower()
    except Exception:
        return False


def _open_metadata_db_ro(library_path: str | None = None) -> tuple[sqlite3.Connection, str]:
    lib_win = detect_library_path_win(library_path)
    db_wsl = Path(to_wsl_path(lib_win)) / "metadata.db"
    if not db_wsl.exists():
        raise FileNotFoundError(f"Calibre metadata.db not found at {db_wsl} (library: {lib_win})")
    try:
        conn = sqlite3.connect(f"file:{db_wsl}?mode=ro", uri=True, timeout=3.0)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(f"file:{db_wsl}?mode=ro&immutable=1", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn, lib_win


def _run_calibre_cli(exe_name: str, args: list[str], timeout: int = 120) -> dict[str, Any]:
    exe_path = find_calibre_bin(exe_name)
    proc = subprocess.run(
        [exe_path, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return {
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip(),
        "stderr": (proc.stderr or "").strip(),
    }


def _check_write_access(content_server_url: str | None = None) -> None:
    if not content_server_url and is_calibre_gui_running():
        raise RuntimeError(
            "Calibre GUI (calibre.exe) is currently running and holds an exclusive lock on the library database. "
            "Close Calibre GUI before writing, OR start Calibre's Content Server and pass `content_server_url` "
            "(e.g., 'http://127.0.0.1:8080/#Biblioteca_do_calibre')."
        )


def _with_library_arg(library_path: str | None = None, content_server_url: str | None = None) -> str:
    if content_server_url:
        return content_server_url
    return detect_library_path_win(library_path)


def _hydrate_book_row(conn: sqlite3.Connection, row: sqlite3.Row, lib_win: str) -> dict[str, Any]:
    book_id = row["id"]
    authors = [
        r[0]
        for r in conn.execute(
            "SELECT a.name FROM authors a JOIN books_authors_link l ON a.id = l.author WHERE l.book = ? ORDER BY l.id",
            (book_id,),
        )
    ]
    tags = [
        r[0]
        for r in conn.execute(
            "SELECT t.name FROM tags t JOIN books_tags_link l ON t.id = l.tag WHERE l.book = ? ORDER BY t.name",
            (book_id,),
        )
    ]
    formats_rows = conn.execute(
        "SELECT format, uncompressed_size, name FROM data WHERE book = ? ORDER BY format",
        (book_id,),
    ).fetchall()
    book_rel = row["path"].replace("/", "\\")
    formats = []
    files = {}
    for fr in formats_rows:
        fmt = fr["format"].upper()
        formats.append(fmt)
        files[fmt] = f"{lib_win}\\{book_rel}\\{fr['name']}.{fmt.lower()}"

    series_row = conn.execute(
        "SELECT s.name FROM series s JOIN books_series_link l ON s.id = l.series WHERE l.book = ?",
        (book_id,),
    ).fetchone()
    lang_rows = conn.execute(
        "SELECT lg.lang_code FROM languages lg JOIN books_languages_link l ON lg.id = l.lang_code WHERE l.book = ?",
        (book_id,),
    ).fetchall()

    return {
        "id": book_id,
        "title": row["title"],
        "authors": authors,
        "tags": tags,
        "series": series_row[0] if series_row else None,
        "series_index": row["series_index"] if series_row else None,
        "languages": [r[0] for r in lang_rows],
        "formats": formats,
        "files": files,
        "pubdate": row["pubdate"],
        "timestamp": row["timestamp"],
    }


def library_info(library_path: str | None = None) -> dict[str, Any]:
    ver = _run_calibre_cli("calibredb.exe", ["--version"], timeout=15)
    conn, lib_win = _open_metadata_db_ro(library_path)
    try:
        total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        top_tags = [
            {"tag": r[0], "count": r[1]}
            for r in conn.execute(
                "SELECT t.name, COUNT(*) as c FROM tags t JOIN books_tags_link l ON t.id = l.tag "
                "GROUP BY t.name ORDER BY c DESC LIMIT 20"
            )
        ]
        format_counts = {
            r[0].upper(): r[1]
            for r in conn.execute("SELECT format, COUNT(*) FROM data GROUP BY format ORDER BY COUNT(*) DESC")
        }
    finally:
        conn.close()

    return {
        "calibre_version": ver["stdout"] or ver["stderr"],
        "library_path_win": lib_win,
        "library_path_wsl": to_wsl_path(lib_win),
        "calibre_gui_running": is_calibre_gui_running(),
        "total_books": total_books,
        "formats_summary": format_counts,
        "top_tags": top_tags,
    }


def list_books(
    limit: int = 30,
    offset: int = 0,
    tag: str | None = None,
    author: str | None = None,
    library_path: str | None = None,
) -> dict[str, Any]:
    conn, lib_win = _open_metadata_db_ro(library_path)
    try:
        where = []
        params: list[Any] = []
        if tag:
            where.append(
                "b.id IN (SELECT l.book FROM books_tags_link l JOIN tags t ON t.id = l.tag WHERE LOWER(t.name) = LOWER(?))"
            )
            params.append(tag.strip())
        if author:
            where.append(
                "b.id IN (SELECT l.book FROM books_authors_link l JOIN authors a ON a.id = l.author WHERE LOWER(a.name) LIKE LOWER(?))"
            )
            params.append(f"%{author.strip()}%")

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        total = conn.execute(f"SELECT COUNT(*) FROM books b {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT b.id, b.title, b.path, b.series_index, b.pubdate, b.timestamp "
            f"FROM books b {where_sql} ORDER BY b.id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        books = [_hydrate_book_row(conn, r, lib_win) for r in rows]
    finally:
        conn.close()

    return {"total_matching": total, "returned": len(books), "offset": offset, "books": books}


def search_books(query: str, limit: int = 25, library_path: str | None = None) -> dict[str, Any]:
    q = f"%{query.strip()}%"
    conn, lib_win = _open_metadata_db_ro(library_path)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT b.id, b.title, b.path, b.series_index, b.pubdate, b.timestamp
            FROM books b
            LEFT JOIN books_authors_link bal ON bal.book = b.id
            LEFT JOIN authors a ON a.id = bal.author
            LEFT JOIN books_tags_link btl ON btl.book = b.id
            LEFT JOIN tags t ON t.id = btl.tag
            LEFT JOIN books_series_link bsl ON bsl.book = b.id
            LEFT JOIN series s ON s.id = bsl.series
            LEFT JOIN comments c ON c.book = b.id
            WHERE LOWER(b.title) LIKE LOWER(?)
               OR LOWER(COALESCE(a.name, '')) LIKE LOWER(?)
               OR LOWER(COALESCE(t.name, '')) LIKE LOWER(?)
               OR LOWER(COALESCE(s.name, '')) LIKE LOWER(?)
               OR LOWER(COALESCE(c.text, '')) LIKE LOWER(?)
            ORDER BY b.id DESC
            LIMIT ?
            """,
            (q, q, q, q, q, limit),
        ).fetchall()
        books = [_hydrate_book_row(conn, r, lib_win) for r in rows]
    finally:
        conn.close()
    return {"query": query, "returned": len(books), "books": books}


def get_book(book_id: int, library_path: str | None = None) -> dict[str, Any]:
    conn, lib_win = _open_metadata_db_ro(library_path)
    try:
        row = conn.execute(
            "SELECT id, title, path, series_index, pubdate, timestamp FROM books WHERE id = ?",
            (book_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"Book ID {book_id} not found in Calibre library.")
        data = _hydrate_book_row(conn, row, lib_win)
        c_row = conn.execute("SELECT text FROM comments WHERE book = ?", (book_id,)).fetchone()
        data["comments"] = c_row[0] if c_row else None
        p_row = conn.execute(
            "SELECT p.name FROM publishers p JOIN books_publishers_link l ON p.id = l.publisher WHERE l.book = ?",
            (book_id,),
        ).fetchone()
        data["publisher"] = p_row[0] if p_row else None
        book_dir = Path(to_wsl_path(lib_win)) / row["path"]
        data["has_cover"] = (book_dir / "cover.jpg").exists()
    finally:
        conn.close()
    return data


def _http_get_json(url: str, timeout: int = 10) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "AntigravityCalibreMCP/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _download_cover_image(url: str, dest: Path, timeout: int = 12) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AntigravityCalibreMCP/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        if len(data) > 2500:
            dest.write_bytes(data)
            return True
    except Exception:
        pass
    return False


def _clean_search_title(title: str) -> str:
    """Strip bracketed/parenthetical suffixes like '(Completo)' or '(Caps. 1 e 13 — Kindle)' for cleaner API search."""
    cleaned = re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", title).strip()
    return cleaned or title.strip()


def make_book_tag(title: str) -> str:
    """Generate a deterministic snake_case tag from a book title (e.g. 'Stabilizing an Unstable Economy' -> 'stabilizing_an_unstable_economy')."""
    base = _clean_search_title(title)
    nfkd = unicodedata.normalize("NFKD", base)
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_str).strip("_").lower()
    return slug


def _norm_tokens(text: str) -> set[str]:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
    stop = {"the", "of", "and", "in", "on", "to", "a", "an", "for", "de", "da", "do", "dos", "das", "e", "em", "o", "as", "os", "um", "uma"}
    return {t for t in re.findall(r"[a-z0-9]{2,}", ascii_str) if t not in stop}


def _extract_isbn(text: str) -> str | None:
    for m in re.finditer(r"\b(?:ISBN(?:-1[03])?:?\s*)?((?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dXx])\b", text):
        digits = re.sub(r"[^0-9Xx]", "", m.group(1)).upper()
        if len(digits) in (10, 13):
            return digits
    return None


def _extract_year(text: str) -> str | None:
    m = re.search(r"\b(1[789]\d{2}|20[0-2]\d)\b", text or "")
    return m.group(1) if m else None


def extract_frontmatter_metadata(file_path: str, max_pdf_pages: int = 4) -> dict[str, Any]:
    """Deterministically inspect the first pages/OPF of a PDF or EPUB to extract local metadata and classify article vs book."""
    wsl_path = Path(to_wsl_path(file_path))
    if not wsl_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    ext = wsl_path.suffix.lower()
    meta: dict[str, Any] = {
        "file_path": to_win_path(str(wsl_path)),
        "format": ext.lstrip(".").upper(),
        "title": None,
        "authors": [],
        "publisher": None,
        "year": None,
        "isbn": None,
        "page_count": None,
        "doc_kind": "book",
        "frontmatter_snippet": "",
    }

    front_chunks: list[str] = []

    if ext == ".pdf":
        import pymupdf

        doc = pymupdf.open(str(wsl_path))
        try:
            meta["page_count"] = len(doc)
            pmeta = doc.metadata or {}
            if pmeta.get("title"):
                meta["title"] = pmeta["title"].strip()
            if pmeta.get("author"):
                meta["authors"] = [a.strip() for a in re.split(r"[;,&]", pmeta["author"]) if a.strip()]
            for i in range(min(max_pdf_pages, len(doc))):
                front_chunks.append(doc[i].get_text("text") or "")
        finally:
            doc.close()
    elif ext == ".epub":
        with zipfile.ZipFile(wsl_path, "r") as z:
            names = z.namelist()
            opf_name = next((n for n in names if n.lower().endswith(".opf")), None)
            if opf_name:
                try:
                    root = ET.fromstring(z.read(opf_name))
                    ns = {"dc": "http://purl.org/dc/elements/1.1/"}
                    t_el = root.find(".//dc:title", ns)
                    if t_el is not None and t_el.text:
                        meta["title"] = t_el.text.strip()
                    creators = [c.text.strip() for c in root.findall(".//dc:creator", ns) if c.text and c.text.strip()]
                    if creators:
                        meta["authors"] = creators
                    pub_el = root.find(".//dc:publisher", ns)
                    if pub_el is not None and pub_el.text:
                        meta["publisher"] = pub_el.text.strip()
                    date_el = root.find(".//dc:date", ns)
                    if date_el is not None and date_el.text:
                        meta["year"] = _extract_year(date_el.text)
                    for id_el in root.findall(".//dc:identifier", ns):
                        if id_el.text:
                            isbn = _extract_isbn(id_el.text)
                            if isbn:
                                meta["isbn"] = isbn
                                break
                except Exception:
                    pass
            xhtmls = [n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")) and "nav" not in n.lower()]
            meta["page_count"] = len(xhtmls)
            for xh in xhtmls[:2]:
                raw = z.read(xh).decode("utf-8", errors="replace")
                plain = re.sub(r"<[^>]+>", " ", raw)
                front_chunks.append(re.sub(r"\s+", " ", plain).strip()[:2500])

    front_text = "\n".join(front_chunks).strip()
    meta["frontmatter_snippet"] = front_text[:2000]
    if not meta["isbn"]:
        meta["isbn"] = _extract_isbn(front_text)
    if not meta["year"]:
        meta["year"] = _extract_year(front_text[:1200])

    # Deterministic article vs book heuristic
    low = front_text[:2500].lower()
    article_signals = sum(
        1
        for kw in (
            "abstract", "working paper", "jstor", "vol.", "journal", "quarterly",
            "review", "blog do ibre", "fgv", "nber", "ssrn", "artigo", "entrevista",
            "folha de s.paulo", "mimeo", "http://", "https://",
        )
        if kw in low
    )
    is_short_pdf = (ext == ".pdf" and (meta["page_count"] or 0) <= 65)
    is_short_epub = (ext == ".epub" and (meta["page_count"] or 0) <= 3 and not meta["isbn"])
    if article_signals >= 2 or (article_signals >= 1 and (is_short_pdf or is_short_epub)):
        meta["doc_kind"] = "article"
    else:
        meta["doc_kind"] = "book"

    return meta


def score_candidate_deterministic(
    frontmatter: dict[str, Any],
    candidate: dict[str, Any],
    fallback_title: str = "",
    fallback_authors: str = "",
) -> dict[str, Any]:
    """Deterministically score an online metadata candidate against frontmatter + local metadata.

    Returns score in [0.0, 1.0] and decision:
      - 'accepted_deterministic' (>= 0.65 for books, >= 0.75 for articles)
      - 'needs_ai_review' (0.35 .. threshold) -> escalate to AI only when ambiguous
      - 'rejected_deterministic' (< 0.35)
    """
    local_isbn = frontmatter.get("isbn")
    cand_isbns = set(candidate.get("isbns") or [])
    if local_isbn and local_isbn in cand_isbns:
        return {"score": 1.0, "reason": "isbn_exact", "decision": "accepted_deterministic"}

    local_title = _clean_search_title(frontmatter.get("title") or fallback_title)
    cand_title = _clean_search_title(candidate.get("title") or "")
    lt = _norm_tokens(local_title)
    ct = _norm_tokens(cand_title)
    title_sim = (len(lt & ct) / max(1, min(len(lt), len(ct)))) if (lt and ct) else 0.0

    # Check author surname overlap against local authors + frontmatter text
    local_authors_str = " ".join(frontmatter.get("authors") or []) or fallback_authors
    local_surnames = {
        part.strip().lower()
        for a in re.split(r"[;,&]", local_authors_str)
        for part in [a.strip().split()[-1]] if a.strip()
    }
    cand_authors_str = " ".join(candidate.get("authors") or [])
    cand_surnames = {
        part.strip().lower()
        for a in re.split(r"[;,&]", cand_authors_str)
        for part in [a.strip().split()[-1]] if a.strip()
    }
    front_low = (frontmatter.get("frontmatter_snippet") or "").lower()
    if local_surnames and cand_surnames:
        author_sim = 1.0 if (local_surnames & cand_surnames) else (0.5 if any(s in front_low for s in cand_surnames if len(s) >= 4) else 0.0)
    elif cand_surnames and any(s in front_low for s in cand_surnames if len(s) >= 4):
        author_sim = 0.8
    else:
        author_sim = 0.0

    # Year agreement bonus
    local_year = frontmatter.get("year")
    cand_year = _extract_year(candidate.get("pubdate") or "")
    year_bonus = 0.0
    if local_year and cand_year:
        if abs(int(local_year) - int(cand_year)) <= 2:
            year_bonus = 1.0
        elif cand_year in front_low:
            year_bonus = 0.7

    score = round(0.55 * title_sim + 0.35 * author_sim + 0.10 * year_bonus, 3)
    threshold = 0.75 if frontmatter.get("doc_kind") == "article" else 0.65
    if score >= threshold:
        decision = "accepted_deterministic"
    elif score >= 0.35:
        decision = "needs_ai_review"
    else:
        decision = "rejected_deterministic"
    return {
        "score": score,
        "title_sim": round(title_sim, 3),
        "author_sim": round(author_sim, 3),
        "year_bonus": round(year_bonus, 3),
        "threshold": threshold,
        "decision": decision,
    }


def fetch_online_metadata(
    title: str,
    authors: str | None = None,
    cover_dest_wsl: Path | None = None,
    frontmatter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch book metadata & cover from Google Books + Open Library and deterministically verify against frontmatter."""
    query_title = _clean_search_title(title)
    query_author = (authors or "").split("&")[0].split(",")[0].strip()
    fm = frontmatter or {"title": query_title, "authors": [query_author] if query_author else [], "doc_kind": "book", "frontmatter_snippet": ""}

    candidates: list[dict[str, Any]] = []

    # 1. Google Books API
    try:
        if fm.get("isbn"):
            q = urllib.parse.quote(f"isbn:{fm['isbn']}")
        else:
            q_parts = [f"intitle:{query_title}"]
            if query_author and query_author.lower() != "unknown":
                q_parts.append(f"inauthor:{query_author}")
            q = urllib.parse.quote(" ".join(q_parts))
        gb = _http_get_json(f"https://www.googleapis.com/books/v1/volumes?q={q}&maxResults=4", timeout=10)
        for item in gb.get("items", []):
            vi = item.get("volumeInfo", {})
            pd = str(vi.get("publishedDate") or "").strip()
            if len(pd) == 4 and pd.isdigit():
                pd += "-01-01"
            isbns = [
                re.sub(r"[^0-9Xx]", "", ident.get("identifier", "")).upper()
                for ident in vi.get("industryIdentifiers", [])
                if ident.get("identifier")
            ]
            img_links = vi.get("imageLinks", {})
            thumb = img_links.get("large") or img_links.get("medium") or img_links.get("thumbnail")
            if thumb:
                thumb = thumb.replace("http://", "https://").replace("&edge=curl", "").replace("zoom=1", "zoom=2")
            candidates.append({
                "source": "google_books",
                "title": vi.get("title"),
                "authors": vi.get("authors") or [],
                "publisher": vi.get("publisher"),
                "pubdate": pd or None,
                "comments": vi.get("description"),
                "isbns": isbns,
                "cover_url": thumb,
            })
    except Exception:
        pass

    # 2. Open Library API
    try:
        if fm.get("isbn"):
            params = f"isbn={urllib.parse.quote(fm['isbn'])}&limit=3"
        else:
            params = f"title={urllib.parse.quote(query_title)}&limit=4"
            if query_author and query_author.lower() != "unknown":
                params += f"&author={urllib.parse.quote(query_author)}"
        ol = _http_get_json(f"https://openlibrary.org/search.json?{params}", timeout=10)
        for doc in ol.get("docs", []):
            cid = doc.get("cover_i")
            candidates.append({
                "source": "open_library",
                "title": doc.get("title"),
                "authors": doc.get("author_name") or [],
                "publisher": (doc.get("publisher") or [None])[0],
                "pubdate": f"{doc['first_publish_year']}-01-01" if doc.get("first_publish_year") else None,
                "comments": None,
                "isbns": [re.sub(r"[^0-9Xx]", "", x).upper() for x in (doc.get("isbn") or [])[:10]],
                "cover_url": f"https://covers.openlibrary.org/b/id/{cid}-L.jpg" if cid else None,
            })
    except Exception:
        pass

    # Deterministically score every candidate against the file's frontmatter
    scored = []
    for c in candidates:
        verdict = score_candidate_deterministic(fm, c, fallback_title=query_title, fallback_authors=authors or "")
        scored.append((verdict["score"], verdict, c))
    scored.sort(key=lambda x: x[0], reverse=True)

    info: dict[str, Any] = {
        "sources": [],
        "cover_path_win": None,
        "verification": "rejected_deterministic",
        "best_score": scored[0][0] if scored else 0.0,
        "needs_ai_review": False,
        "review_candidate": None,
    }

    accepted = [(v, c) for _, v, c in scored if v["decision"] == "accepted_deterministic"]
    if accepted:
        info["verification"] = "accepted_deterministic"
        for _, c in accepted:
            src = c["source"]
            if src not in info["sources"]:
                info["sources"].append(src)
            if not info.get("publisher") and c.get("publisher"):
                info["publisher"] = str(c["publisher"]).strip()
            if not info.get("pubdate") and c.get("pubdate"):
                info["pubdate"] = str(c["pubdate"]).strip()
            if not info.get("comments") and c.get("comments"):
                info["comments"] = str(c["comments"]).strip()
            if cover_dest_wsl and not info["cover_path_win"] and c.get("cover_url"):
                if _download_cover_image(c["cover_url"], cover_dest_wsl):
                    info["cover_path_win"] = to_win_path(str(cover_dest_wsl))
    elif scored and scored[0][1]["decision"] == "needs_ai_review":
        info["verification"] = "needs_ai_review"
        info["needs_ai_review"] = True
        best_c = scored[0][2]
        info["review_candidate"] = {
            "source": best_c["source"],
            "title": best_c.get("title"),
            "authors": best_c.get("authors"),
            "publisher": best_c.get("publisher"),
            "pubdate": best_c.get("pubdate"),
            "score_details": scored[0][1],
        }

    return info


def _missing_metadata_fields(book_data: dict[str, Any]) -> list[str]:
    missing = []
    if not book_data.get("publisher"):
        missing.append("publisher")
    pubdate = str(book_data.get("pubdate") or "")
    if not pubdate or pubdate.startswith("0101-"):
        missing.append("pubdate")
    if not (book_data.get("comments") or "").strip():
        missing.append("comments")
    if not book_data.get("has_cover"):
        missing.append("cover")
    return missing


def enrich_book_metadata(
    book_id: int,
    overwrite: bool = False,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> dict[str, Any]:
    """Check Calibre DB first; inspect file frontmatter deterministically (preferring local text for articles,
    comparing opening pages vs Google Books + Open Library for books), and flag needs_ai_review only when ambiguous."""
    book_data = get_book(book_id=book_id, library_path=library_path)
    missing = ["publisher", "pubdate", "comments", "cover"] if overwrite else _missing_metadata_fields(book_data)
    if not missing:
        return {
            "status": "already_complete",
            "book_id": book_id,
            "title": book_data["title"],
            "missing_before": [],
            "updated_fields": [],
            "needs_ai_review": False,
        }

    _check_write_access(content_server_url)

    # Step 1: Deterministic inspection of the file's own opening pages / OPF
    files = book_data.get("files") or {}
    preferred_file = files.get("EPUB") or files.get("PDF") or (next(iter(files.values())) if files else None)
    frontmatter: dict[str, Any] = {"doc_kind": "book", "frontmatter_snippet": ""}
    if preferred_file:
        try:
            frontmatter = extract_frontmatter_metadata(preferred_file)
        except Exception:
            pass

    updates: dict[str, Any] = {}
    # For articles, prefer metadata extracted directly from the text itself first
    if frontmatter.get("doc_kind") == "article":
        if "publisher" in missing and frontmatter.get("publisher"):
            updates["publisher"] = frontmatter["publisher"]
        if "pubdate" in missing and frontmatter.get("year"):
            updates["pubdate"] = f"{frontmatter['year']}-01-01"

    still_missing = [f for f in missing if f not in updates]
    online: dict[str, Any] = {"sources": [], "verification": "local_only", "best_score": 1.0, "needs_ai_review": False}

    # Step 2: Query Google Books + Open Library and compare deterministically against frontmatter
    if still_missing:
        authors_str = " & ".join(frontmatter.get("authors") or book_data.get("authors") or [])
        with tempfile.TemporaryDirectory(prefix="calibre_meta_") as tmpdir:
            cover_dest = Path(tmpdir) / f"cover_{book_id}.jpg" if "cover" in still_missing else None
            online = fetch_online_metadata(
                book_data["title"],
                authors_str,
                cover_dest_wsl=cover_dest,
                frontmatter=frontmatter,
            )
            if online.get("verification") == "accepted_deterministic":
                if "publisher" in still_missing and online.get("publisher"):
                    updates["publisher"] = online["publisher"]
                if "pubdate" in still_missing and online.get("pubdate"):
                    updates["pubdate"] = online["pubdate"]
                if "comments" in still_missing and online.get("comments"):
                    updates["comments"] = online["comments"]
                if "cover" in still_missing and online.get("cover_path_win"):
                    updates["cover_path"] = online["cover_path_win"]

            if updates:
                set_metadata(
                    book_id=book_id,
                    publisher=updates.get("publisher"),
                    pubdate=updates.get("pubdate"),
                    comments=updates.get("comments"),
                    cover_path=updates.get("cover_path"),
                    library_path=library_path,
                    content_server_url=content_server_url,
                )
    elif updates:
        set_metadata(
            book_id=book_id,
            publisher=updates.get("publisher"),
            pubdate=updates.get("pubdate"),
            library_path=library_path,
            content_server_url=content_server_url,
        )

    status = "enriched" if updates else ("needs_ai_review" if online.get("needs_ai_review") else "no_deterministic_match")
    result: dict[str, Any] = {
        "status": status,
        "book_id": book_id,
        "title": book_data["title"],
        "doc_kind": frontmatter.get("doc_kind"),
        "verification": online.get("verification"),
        "best_score": online.get("best_score"),
        "sources": online.get("sources", []),
        "missing_before": missing,
        "updated_fields": list(updates.keys()),
        "needs_ai_review": bool(online.get("needs_ai_review")),
    }
    if online.get("needs_ai_review"):
        result["frontmatter_snippet"] = frontmatter.get("frontmatter_snippet", "")[:800]
        result["review_candidate"] = online.get("review_candidate")
    return result


def enrich_library_metadata(
    overwrite: bool = False,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> dict[str, Any]:
    """Scan all books in Calibre; skip complete entries and enrich missing metadata/covers via Google Books + Open Library."""
    all_books = list_books(limit=500, library_path=library_path)["books"]
    results = []
    enriched_count = 0
    skipped_count = 0
    for b in all_books:
        r = enrich_book_metadata(
            book_id=b["id"],
            overwrite=overwrite,
            library_path=library_path,
            content_server_url=content_server_url,
        )
        results.append(r)
        if r["status"] == "enriched":
            enriched_count += 1
        elif r["status"] == "already_complete":
            skipped_count += 1
    return {
        "status": "success",
        "total_scanned": len(all_books),
        "enriched": enriched_count,
        "already_complete": skipped_count,
        "results": results,
    }


def add_book(
    file_path: str,
    title: str | None = None,
    authors: str | None = None,
    tags: list[str] | None = None,
    series: str | None = None,
    languages: str | None = None,
    duplicates: bool = False,
    auto_enrich: bool = True,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> dict[str, Any]:
    _check_write_access(content_server_url)
    wsl_file = Path(to_wsl_path(file_path))
    if not wsl_file.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    args = ["add", "--with-library", _with_library_arg(library_path, content_server_url)]
    if duplicates:
        args.append("--duplicates")
    if title:
        args.extend(["--title", title])
    if authors:
        args.extend(["--authors", authors])
    if tags:
        args.extend(["--tags", ",".join(tags)])
    if series:
        args.extend(["--series", series])
    if languages:
        args.extend(["--languages", languages])
    args.append(to_win_path(file_path))

    res = _run_calibre_cli("calibredb.exe", args)
    if res["returncode"] != 0:
        raise RuntimeError(f"calibredb add failed: {res['stderr'] or res['stdout']}")

    # Match English ("Added book ids: 7") and localized outputs (e.g. PT-BR "IDs de livros adicionados: 7")
    m = re.search(r"(?:Added book ids|IDs de livros adicionados|IDs?[^:\n]*):\s*([\d,\s]+)", res["stdout"], re.IGNORECASE)
    added_ids = [int(x.strip()) for x in m.group(1).split(",") if x.strip().isdigit()] if m else []
    if not added_ids:
        # Fallback: check highest book ID in metadata.db
        try:
            conn, _ = _open_metadata_db_ro(library_path)
            try:
                row = conn.execute("SELECT MAX(id) FROM books").fetchone()
                if row and row[0]:
                    added_ids = [int(row[0])]
            finally:
                conn.close()
        except Exception:
            pass

    enrichment = []
    if auto_enrich and added_ids:
        for bid in added_ids:
            try:
                enrichment.append(
                    enrich_book_metadata(
                        book_id=bid,
                        overwrite=False,
                        library_path=library_path,
                        content_server_url=content_server_url,
                    )
                )
            except Exception as exc:
                enrichment.append({"status": "enrich_error", "book_id": bid, "message": str(exc)})

    return {
        "status": "success",
        "added_ids": added_ids,
        "enrichment": enrichment,
        "output": res["stdout"],
    }


def set_metadata(
    book_id: int,
    title: str | None = None,
    authors: str | None = None,
    tags: list[str] | None = None,
    series: str | None = None,
    series_index: float | None = None,
    languages: str | None = None,
    publisher: str | None = None,
    pubdate: str | None = None,
    comments: str | None = None,
    cover_path: str | None = None,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> dict[str, Any]:
    _check_write_access(content_server_url)
    args = ["set_metadata", "--with-library", _with_library_arg(library_path, content_server_url)]
    fields = {
        "title": title,
        "authors": authors,
        "tags": ",".join(tags) if tags is not None else None,
        "series": series,
        "series_index": str(series_index) if series_index is not None else None,
        "languages": languages,
        "publisher": publisher,
        "pubdate": pubdate,
        "comments": comments,
        "cover": to_win_path(cover_path) if cover_path else None,
    }
    applied = {}
    for k, v in fields.items():
        if v is not None:
            args.extend(["--field", f"{k}:{v}"])
            applied[k] = v
    if not applied:
        raise ValueError("Provide at least one metadata field to update.")
    args.append(str(book_id))

    res = _run_calibre_cli("calibredb.exe", args)
    if res["returncode"] != 0:
        raise RuntimeError(f"calibredb set_metadata failed: {res['stderr'] or res['stdout']}")
    return {"status": "success", "book_id": book_id, "updated_fields": applied, "output": res["stdout"]}


def export_book(
    book_ids: list[int],
    output_dir: str,
    formats: list[str] | None = None,
    single_dir: bool = True,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> dict[str, Any]:
    out_wsl = Path(to_wsl_path(output_dir))
    out_wsl.mkdir(parents=True, exist_ok=True)
    args = [
        "export",
        "--with-library",
        _with_library_arg(library_path, content_server_url),
        "--to-dir",
        to_win_path(output_dir),
        "--dont-save-cover",
        "--dont-write-opf",
    ]
    if single_dir:
        args.append("--single-dir")
    if formats:
        args.extend(["--formats", ",".join(f.lower() for f in formats)])
    args.append(",".join(str(i) for i in book_ids))

    res = _run_calibre_cli("calibredb.exe", args)
    if res["returncode"] != 0:
        raise RuntimeError(f"calibredb export failed: {res['stderr'] or res['stdout']}")
    return {"status": "success", "book_ids": book_ids, "output_dir": to_win_path(output_dir), "output": res["stdout"]}


def convert_ebook(
    input_path: str,
    output_path: str,
    output_profile: str = "kindle_pw3",
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    if not Path(to_wsl_path(input_path)).exists():
        raise FileNotFoundError(f"Input ebook not found: {input_path}")
    args = [to_win_path(input_path), to_win_path(output_path), "--output-profile", output_profile]
    if extra_args:
        args.extend(extra_args)
    res = _run_calibre_cli("ebook-convert.exe", args, timeout=300)
    if res["returncode"] != 0:
        raise RuntimeError(f"ebook-convert failed: {res['stderr'] or res['stdout']}")
    return {
        "status": "success",
        "output_path": to_win_path(output_path),
        "tail_log": "\n".join(res["stdout"].splitlines()[-12:]),
    }


def polish_epub(
    input_epub: str,
    output_epub: str | None = None,
    smarten_punctuation: bool = True,
    subset_fonts: bool = False,
    compress_images: bool = True,
) -> dict[str, Any]:
    if not Path(to_wsl_path(input_epub)).exists():
        raise FileNotFoundError(f"Input EPUB not found: {input_epub}")
    target = output_epub or input_epub
    args = []
    if smarten_punctuation:
        args.append("--smarten-punctuation")
    if subset_fonts:
        args.append("--subset-fonts")
    if compress_images:
        args.append("--compress-images")
    args.extend([to_win_path(input_epub), to_win_path(target)])
    res = _run_calibre_cli("ebook-polish.exe", args, timeout=180)
    if res["returncode"] != 0:
        raise RuntimeError(f"ebook-polish failed: {res['stderr'] or res['stdout']}")
    return {"status": "success", "output_path": to_win_path(target), "output": res["stdout"]}
