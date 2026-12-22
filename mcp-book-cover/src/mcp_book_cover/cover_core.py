"""Core logic for Routledge-style cover generation, open-art search, internet covers, and Calibre integration."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pymupdf as fitz
from PIL import Image
from weasyprint import HTML

USER_AGENT = "Mozilla/5.0 (compatible; PersonalStudyLibrary/1.0; +https://localhost)"
AIC_USER_AGENT = "PersonalStudyLibrary/1.0 (https://github.com/local; local@example.com)"
DEFAULT_CALIBRE_LIBRARY = os.environ.get("CALIBRE_LIBRARY_PATH") or str(Path.home() / "Calibre Library")
DEFAULT_CALIBREDB = "/mnt/c/Program Files/Calibre2/calibredb.exe"
DEFAULT_EBOOK_POLISH = "/mnt/c/Program Files/Calibre2/ebook-polish.exe"

SUBJECT_COLORS: dict[str, dict[str, str]] = {
    "economia": {"hex": "#DC1E35", "label": "Economia / Política Fiscal (Vermelho Routledge)"},
    "matematica": {"hex": "#1B5E8A", "label": "Matemática / Cálculo / Álgebra Linear (Azul Petróleo)"},
    "dataviz": {"hex": "#1E6B52", "label": "Ciência de Dados / Visualização (Verde Esmeralda)"},
    "historia": {"hex": "#B86B11", "label": "História / Filosofia / Ciências Sociais (Ocre)"},
    "negocios": {"hex": "#4A3F7A", "label": "Negócios / Estratégia / Gestão (Índigo)"},
    "midialogia": {"hex": "#9E2A5B", "label": "Midialogia / Comunicação / Artes (Vinho)"},
    "geral": {"hex": "#DC1E35", "label": "Padrão Routledge (Vermelho)"},
}

SUBJECT_ALIASES: dict[str, str] = {
    "divida publica": "economia",
    "dívida pública": "economia",
    "financas": "economia",
    "finanças": "economia",
    "marx": "economia",
    "politica fiscal": "economia",
    "calculo": "matematica",
    "cálculo": "matematica",
    "algebra": "matematica",
    "álgebra": "matematica",
    "algebra linear": "matematica",
    "geometria": "matematica",
    "dados": "dataviz",
    "estatistica": "dataviz",
    "estatística": "dataviz",
    "programacao": "dataviz",
    "visualizacao": "dataviz",
    "filosofia": "historia",
    "sociologia": "historia",
    "politica": "historia",
    "business": "negocios",
    "gestao": "negocios",
    "comunicacao": "midialogia",
    "artes": "midialogia",
}


def resolve_subject_color(subject: str | None = None, accent_color: str | None = None) -> tuple[str, str]:
    """Return (hex_color, normalized_subject_key)."""
    if accent_color and re.match(r"^#[0-9a-fA-F]{6}$", accent_color.strip()):
        return accent_color.strip().upper(), (subject or "custom").strip().lower()
    key = (subject or "geral").strip().lower()
    if key in SUBJECT_COLORS:
        return SUBJECT_COLORS[key]["hex"], key
    if key in SUBJECT_ALIASES:
        mapped = SUBJECT_ALIASES[key]
        return SUBJECT_COLORS[mapped]["hex"], mapped
    for alias, mapped in SUBJECT_ALIASES.items():
        if alias in key:
            return SUBJECT_COLORS[mapped]["hex"], mapped
    return SUBJECT_COLORS["geral"]["hex"], "geral"


def list_subject_colors() -> dict[str, Any]:
    return {"palette": SUBJECT_COLORS, "aliases": SUBJECT_ALIASES}


def _to_wsl_path(path_str: str) -> Path:
    s = path_str.strip()
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", s)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/")
        return Path(f"/mnt/{drive}/{rest}")
    return Path(s)


def _to_win_path(path_str: str) -> str:
    s = str(path_str).strip()
    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", s)
    if m:
        drive = m.group(1).upper()
        rest = m.group(2).replace("/", "\\")
        return f"{drive}:\\{rest}"
    return s


def _http_get_json(url: str, timeout: int = 20, user_agent: str | None = None) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent or USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _http_download(url: str, dest: Path, timeout: int = 30) -> tuple[bool, int, int]:
    """Download image URL to dest and return (ok, width, height)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if len(data) < 2048:
            return False, 0, 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        with Image.open(dest) as img:
            w, h = img.size
            if w < 120 or h < 120:
                dest.unlink(missing_ok=True)
                return False, 0, 0
            return True, w, h
    except Exception:
        dest.unlink(missing_ok=True)
        return False, 0, 0


def _extract_translator(text: str) -> str:
    patterns = [
        r"(?:Translated\s+(?:from\s+the\s+[A-Za-z]+\s+)?by|Translation\s+by|Translated\s*:)\s*([A-ZÀ-Ý][^\n\r;.(]{2,70})",
        r"(?:Tradu[çc][ãa]o(?:\s+de|\s*:)?|Traduzido\s+por)\s*([A-ZÀ-Ý][^\n\r;.(]{2,70})",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            candidate = re.sub(r"\s+", " ", m.group(1)).strip(" .,:;-")
            candidate = re.split(r",\s*edited\s+by\b", candidate, flags=re.IGNORECASE)[0].strip(" .,:;-")
            if candidate and len(candidate) >= 3:
                return candidate
    return ""


def _extract_publisher(text: str) -> str:
    known_patterns = [
        r"\b(Penguin\s+Classics|Penguin\s+Books(?:\s+Ltd)?|Yale\s+University\s+Press|Princeton\s+University\s+Press|"
        r"Oxford\s+University\s+Press|Cambridge\s+University\s+Press|MIT\s+Press|Harvard\s+University\s+Press|"
        r"O['’]Reilly\s+Media|Cengage\s+Learning|Secretaria\s+do\s+Tesouro\s+Nacional|Tesouro\s+Nacional|"
        r"Banco\s+Mundial|Boitempo(?:\s+Editorial)?|Companhia\s+das\s+Letras|Editora\s+Unicamp|"
        r"Progress\s+Publishers|Fundo\s+de\s+Cultura|Contraponto|Zahar|Routledge|Springer|Wiley|McGraw-Hill)\b",
    ]
    for pat in known_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()

    generic_patterns = [
        r"(?:Published\s+by|Publisher\s*:|Editora\s*:?|Imprint\s*:?)\s*([A-ZÀ-Ý][^\n\r;.,]{2,55})",
    ]
    for pat in generic_patterns:
        m = re.search(pat, text)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip(" .,:;-")
    return ""


def _guess_subject(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("capital", "dívida pública", "divida publica", "economia", "fiscal", "monet", "keynes", "minsky", "furtado", "marx")):
        return "economia"
    if any(k in low for k in ("cálculo", "calculo", "álgebra linear", "algebra linear", "matrizes", "vetores", "geometria analítica")):
        return "matematica"
    if any(k in low for k in ("data visualization", "dataviz", "estatística", "statistics", "machine learning")):
        return "dataviz"
    return "geral"


def extract_cover_metadata(file_path: str, max_pdf_pages: int = 10) -> dict[str, Any]:
    """Extract title, authors, translator, publisher, ISBN, year, and subject color from a PDF or EPUB."""
    p = _to_wsl_path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {file_path}")

    ext = p.suffix.lower()
    title = ""
    authors: list[str] = []
    publisher = ""
    translator = ""
    isbn = ""
    year = ""
    frontmatter_text = ""

    if ext == ".pdf":
        doc = fitz.open(str(p))
        try:
            meta = doc.metadata or {}
            title = (meta.get("title") or "").strip()
            raw_author = (meta.get("author") or "").strip()
            if raw_author:
                authors = [a.strip() for a in re.split(r"[;&]| and | e ", raw_author) if a.strip()]
            chunks = []
            for i in range(min(max_pdf_pages, len(doc))):
                chunks.append(doc[i].get_text("text"))
            frontmatter_text = "\n".join(chunks)
        finally:
            doc.close()
    elif ext == ".epub":
        with zipfile.ZipFile(p, "r") as z:
            opfs = [n for n in z.namelist() if n.endswith(".opf")]
            if opfs:
                opf_root = ET.fromstring(z.read(opfs[0]))
                dc = {"dc": "http://purl.org/dc/elements/1.1/"}
                t_el = opf_root.find(".//dc:title", dc)
                if t_el is not None and t_el.text:
                    title = t_el.text.strip()
                for c_el in opf_root.findall(".//dc:creator", dc):
                    if c_el.text and c_el.text.strip():
                        authors.append(c_el.text.strip())
                pub_el = opf_root.find(".//dc:publisher", dc)
                if pub_el is not None and pub_el.text:
                    publisher = pub_el.text.strip()
            # Also scan first few XHTML pages for translator/publisher
            xhtmls = [n for n in z.namelist() if n.endswith((".xhtml", ".html"))][:6]
            chunks = []
            for x in xhtmls:
                raw = z.read(x).decode("utf-8", errors="ignore")
                chunks.append(re.sub(r"<[^>]+>", " ", raw))
            frontmatter_text = "\n".join(chunks)
    else:
        raise ValueError(f"Formato não suportado para extração de metadados: {ext}")

    translator = _extract_translator(frontmatter_text)
    if not publisher:
        publisher = _extract_publisher(frontmatter_text)

    isbn_m = re.search(r"\b(?:97[89][-\s]?)?\d[-\s]?\d{2,5}[-\s]?\d{2,7}[-\s]?[\dX]\b", frontmatter_text)
    if isbn_m:
        digits = re.sub(r"[^0-9X]", "", isbn_m.group(0))
        if len(digits) in (10, 13):
            isbn = digits

    year_m = re.search(r"\b(18\d{2}|19\d{2}|20[0-2]\d)\b", frontmatter_text)
    if year_m:
        year = year_m.group(1)

    subject = _guess_subject(f"{title} {' '.join(authors)} {frontmatter_text[:2000]}")
    accent_hex, norm_subject = resolve_subject_color(subject=subject)

    return {
        "file_path": str(p),
        "title": title or p.stem,
        "authors": authors,
        "translator": translator,
        "publisher": publisher,
        "isbn": isbn,
        "year": year,
        "suggested_subject": norm_subject,
        "accent_color": accent_hex,
        "frontmatter_excerpt": re.sub(r"\s+", " ", frontmatter_text[:1200]).strip(),
    }


def _search_aic(query: str, limit: int) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "q": query,
        "limit": limit,
        "fields": "id,title,artist_display,date_display,image_id,is_public_domain",
    })
    url = f"https://api.artic.edu/api/v1/artworks/search?{params}&query[term][is_public_domain]=true"
    data = _http_get_json(url, user_agent=AIC_USER_AGENT)
    results = []
    for item in data.get("data", []):
        img_id = item.get("image_id")
        if not img_id:
            continue
        results.append({
            "source": "Art Institute of Chicago (CC0)",
            "title": item.get("title") or "",
            "artist": (item.get("artist_display") or "").split("\n")[0],
            "date": item.get("date_display") or "",
            "license": "CC0 Public Domain",
            "image_url": f"https://www.artic.edu/iiif/2/{img_id}/full/1200,/0/default.jpg",
            "thumb_url": f"https://www.artic.edu/iiif/2/{img_id}/full/600,/0/default.jpg",
        })
    return results


def _search_met(query: str, limit: int) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"q": query, "hasImages": "true"})
    url = f"https://collectionapi.metmuseum.org/public/collection/v1/search?{params}"
    data = _http_get_json(url)
    obj_ids = (data.get("objectIDs") or [])[: limit * 3]
    results = []
    for oid in obj_ids:
        if len(results) >= limit:
            break
        try:
            obj = _http_get_json(f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{oid}", timeout=10)
            if not obj.get("isPublicDomain"):
                continue
            img = obj.get("primaryImage") or obj.get("primaryImageSmall")
            if not img:
                continue
            results.append({
                "source": "The Metropolitan Museum of Art (CC0)",
                "title": obj.get("title") or "",
                "artist": obj.get("artistDisplayName") or "",
                "date": obj.get("objectDate") or "",
                "license": "CC0 Public Domain",
                "image_url": img,
                "thumb_url": obj.get("primaryImageSmall") or img,
            })
        except Exception:
            continue
    return results


def _search_wikimedia(query: str, limit: int) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": query,
        "gsrlimit": str(limit * 3),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1200",
    })
    url = f"https://commons.wikimedia.org/w/api.php?{params}"
    data = _http_get_json(url, user_agent=AIC_USER_AGENT)
    pages = (data.get("query") or {}).get("pages") or {}
    results = []
    for page in pages.values():
        if len(results) >= limit:
            break
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        if not (info.get("mime") or "").startswith("image/"):
            continue
        if info.get("width", 0) < 600 or info.get("height", 0) < 400:
            continue
        meta = info.get("extmetadata") or {}
        lic = re.sub(r"<[^>]+>", "", (meta.get("LicenseShortName") or {}).get("value", "")).strip()
        if lic and not any(k in lic.lower() for k in ("public domain", "cc0", "cc by", "pd")):
            continue
        artist = re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value", "")).strip()[:80]
        results.append({
            "source": "Wikimedia Commons",
            "title": (page.get("title") or "").replace("File:", ""),
            "artist": artist,
            "date": "",
            "license": lic or "Open License / Public Domain",
            "image_url": info.get("thumburl") or info.get("url"),
            "thumb_url": info.get("thumburl") or info.get("url"),
        })
    return results


def _search_cleveland(query: str, limit: int) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"q": query, "cc0": "1", "has_image": "1", "limit": str(limit)})
    url = f"https://openaccess-api.clevelandart.org/api/artworks/?{params}"
    data = _http_get_json(url, timeout=20)
    results = []
    for item in data.get("data", []):
        web_img = ((item.get("images") or {}).get("web") or {}).get("url")
        if not web_img:
            continue
        creators = item.get("creators") or []
        artist = creators[0].get("description", "") if creators else ""
        results.append({
            "source": "Cleveland Museum of Art (CC0)",
            "title": item.get("title") or "",
            "artist": artist,
            "date": item.get("creation_date") or "",
            "license": "CC0 Public Domain",
            "image_url": web_img,
            "thumb_url": web_img,
        })
    return results


def _search_openverse(query: str, limit: int) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "q": query,
        "license_type": "all-cc",
        "page_size": str(limit),
    })
    url = f"https://api.openverse.org/v1/images/?{params}"
    data = _http_get_json(url, timeout=20)
    results = []
    for item in data.get("results", []):
        img_url = item.get("url")
        if not img_url:
            continue
        results.append({
            "source": f"Openverse ({item.get('source', 'open')})",
            "title": item.get("title") or "",
            "artist": item.get("creator") or "",
            "date": "",
            "license": f"{item.get('license', '').upper()} {item.get('license_version', '')}".strip(),
            "image_url": img_url,
            "thumb_url": item.get("thumbnail") or img_url,
        })
    return results


def search_open_art(
    query: str,
    sources: list[str] | None = None,
    limit: int = 6,
    download_dir: str | None = None,
) -> dict[str, Any]:
    """Search public-domain / CC0 artworks across museum & open-license APIs."""
    chosen = [s.lower() for s in (sources or ["openverse", "cleveland", "wikimedia"])]
    per_source = max(2, (limit + len(chosen) - 1) // len(chosen))
    results: list[dict[str, Any]] = []
    errors: list[str] = []

    for src in chosen:
        try:
            if src == "cleveland":
                results.extend(_search_cleveland(query, per_source))
            elif src == "openverse":
                results.extend(_search_openverse(query, per_source))
            elif src == "aic":
                results.extend(_search_aic(query, per_source))
            elif src == "wikimedia":
                results.extend(_search_wikimedia(query, per_source))
            elif src == "met":
                results.extend(_search_met(query, per_source))
        except Exception as exc:
            errors.append(f"{src}: {exc}")

    results = results[:limit]

    if download_dir:
        out_dir = _to_wsl_path(download_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for idx, item in enumerate(results, 1):
            dest = out_dir / f"art_{idx:02d}.jpg"
            ok, w, h = _http_download(item["thumb_url"], dest)
            if ok:
                item["local_path"] = str(dest)
                item["width"] = w
                item["height"] = h

    return {
        "query": query,
        "count": len(results),
        "results": results,
        "errors": errors,
    }


def search_internet_covers(
    title: str,
    author: str = "",
    isbn: str = "",
    limit: int = 5,
    download_dir: str | None = None,
) -> dict[str, Any]:
    """Search official book covers on Open Library and Google Books for comparison with generated covers."""
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []

    # 1. Open Library direct ISBN cover
    clean_isbn = re.sub(r"[^0-9X]", "", isbn or "")
    if clean_isbn:
        candidates.append({
            "source": "Open Library (ISBN)",
            "title": title,
            "authors": [author] if author else [],
            "publisher": "",
            "image_url": f"https://covers.openlibrary.org/b/isbn/{clean_isbn}-L.jpg?default=false",
        })

    # 2. Open Library search (broad q fallback for better recall)
    try:
        q_str = f"{title} {author}".strip()
        ol_params = urllib.parse.urlencode({"q": q_str, "limit": str(limit * 3), "fields": "title,author_name,cover_i,publisher"})
        ol_data = _http_get_json(f"https://openlibrary.org/search.json?{ol_params}", timeout=10)
        for doc in (ol_data.get("docs") or []):
            cover_i = doc.get("cover_i")
            if cover_i:
                candidates.append({
                    "source": "Open Library",
                    "title": doc.get("title") or title,
                    "authors": doc.get("author_name") or [],
                    "publisher": (doc.get("publisher") or [""])[0] if doc.get("publisher") else "",
                    "image_url": f"https://covers.openlibrary.org/b/id/{cover_i}-L.jpg",
                })
    except Exception as exc:
        errors.append(f"openlibrary: {exc}")

    # 3. Google Books search
    try:
        q_parts = [f'intitle:"{title}"']
        if author:
            q_parts.append(f'inauthor:"{author}"')
        gb_params = urllib.parse.urlencode({"q": " ".join(q_parts), "maxResults": str(limit)})
        gb_data = _http_get_json(f"https://www.googleapis.com/books/v1/volumes?{gb_params}", timeout=15)
        for item in (gb_data.get("items") or []):
            vi = item.get("volumeInfo") or {}
            links = vi.get("imageLinks") or {}
            img_url = links.get("extraLarge") or links.get("large") or links.get("medium") or links.get("thumbnail")
            if not img_url:
                continue
            img_url = img_url.replace("http://", "https://").replace("&edge=curl", "")
            img_url = re.sub(r"zoom=\d", "zoom=2", img_url)
            candidates.append({
                "source": "Google Books",
                "title": vi.get("title") or title,
                "authors": vi.get("authors") or [],
                "publisher": vi.get("publisher") or "",
                "image_url": img_url,
            })
    except Exception as exc:
        errors.append(f"google_books: {exc}")

    # Deduplicate by URL
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for c in candidates:
        if c["image_url"] not in seen:
            seen.add(c["image_url"])
            unique.append(c)

    verified: list[dict[str, Any]] = []
    out_dir = _to_wsl_path(download_dir) if download_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    for idx, item in enumerate(unique, 1):
        if len(verified) >= limit:
            break
        if out_dir:
            dest = out_dir / f"internet_cover_{idx:02d}.jpg"
            ok, w, h = _http_download(item["image_url"], dest)
            if ok:
                item["local_path"] = str(dest)
                item["width"] = w
                item["height"] = h
                verified.append(item)
        else:
            verified.append(item)

    return {
        "title": title,
        "author": author,
        "count": len(verified),
        "covers": verified,
        "errors": errors,
    }


def _image_to_data_uri(image_path_or_url: str) -> str:
    if re.match(r"^https?://", image_path_or_url.strip(), re.IGNORECASE):
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            ok, _, _ = _http_download(image_path_or_url.strip(), tmp_path)
            if not ok:
                raise RuntimeError(f"Falha ao baixar imagem: {image_path_or_url}")
            raw = tmp_path.read_bytes()
        finally:
            tmp_path.unlink(missing_ok=True)
        mime = "image/jpeg"
    else:
        p = _to_wsl_path(image_path_or_url)
        if not p.exists():
            raise FileNotFoundError(f"Imagem não encontrada: {image_path_or_url}")
        raw = p.read_bytes()
        mime = mimetypes.guess_type(str(p))[0] or "image/jpeg"
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _publisher_lines(publisher: str) -> tuple[str, str]:
    clean = re.sub(r"\s+", " ", (publisher or "ACERVO PESSOAL")).strip().upper()
    words = clean.split()
    if len(words) <= 1:
        return clean, ""
    if len(clean) <= 16:
        return clean, ""
    mid = max(1, len(words) // 2)
    return " ".join(words[:mid]), " ".join(words[mid:])


def _monogram_svg(publisher: str) -> str:
    letters = "".join(w[0] for w in re.findall(r"[A-Za-zÀ-Ý]+", publisher or "AP")[:2]).upper() or "AP"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 90 120" width="94" height="124">'
        '<rect x="6" y="6" width="78" height="108" fill="none" stroke="#FFFFFF" stroke-width="5"/>'
        '<line x1="6" y1="88" x2="84" y2="88" stroke="#FFFFFF" stroke-width="3.5"/>'
        f'<text x="45" y="65" text-anchor="middle" fill="#FFFFFF" font-family="CoverSans, sans-serif" '
        f'font-size="40" font-weight="600" letter-spacing="2">{html.escape(letters)}</text>'
        '<circle cx="45" cy="101" r="4.5" fill="#FFFFFF"/>'
        "</svg>"
    )


def build_routledge_html(
    title: str,
    authors: str,
    publisher: str,
    image_data_uri: str,
    subtitle: str = "",
    translator: str = "",
    accent_color: str = "#DC1E35",
    artwork_credit: str = "",
    disclaimer: str = "Capa gerada por IA para acervo pessoal",
    title_size_px: int | None = None,
) -> str:
    """Build deterministic 1600x2400 HTML/CSS matching the Kindle-6"-optimized Routledge cover aesthetic."""
    pub_l1, pub_l2 = _publisher_lines(publisher)
    mono_svg = _monogram_svg(publisher)

    # Dynamic bold title sizing optimized for 6" Kindle e-ink lock screens
    if title_size_px is not None:
        title_px = int(title_size_px)
    else:
        t_len = len(title.strip())
        if t_len <= 24:
            title_px = 148
        elif t_len <= 38:
            title_px = 136
        elif t_len <= 56:
            title_px = 112
        else:
            title_px = 96

    font_faces = []
    win_fonts = Path("/mnt/c/Windows/Fonts")
    if (win_fonts / "segoeuil.ttf").exists():
        font_faces.append(
            "@font-face { font-family: 'CoverSans'; src: url('file:///mnt/c/Windows/Fonts/segoeuil.ttf'); font-weight: 300; }"
        )
    if (win_fonts / "segoeui.ttf").exists():
        font_faces.append(
            "@font-face { font-family: 'CoverSans'; src: url('file:///mnt/c/Windows/Fonts/segoeui.ttf'); font-weight: 400; }"
        )
    if (win_fonts / "seguisb.ttf").exists():
        font_faces.append(
            "@font-face { font-family: 'CoverSans'; src: url('file:///mnt/c/Windows/Fonts/seguisb.ttf'); font-weight: 600; }"
        )
    if (win_fonts / "segoeuib.ttf").exists():
        font_faces.append(
            "@font-face { font-family: 'CoverSans'; src: url('file:///mnt/c/Windows/Fonts/segoeuib.ttf'); font-weight: 700; }"
        )
    font_css = "\n".join(font_faces)

    subtitle_html = f'<div class="subtitle">{html.escape(subtitle)}</div>' if subtitle.strip() else ""
    translator_line = translator.strip()
    if translator_line and not re.match(r"^(tradu|translat)", translator_line, re.IGNORECASE):
        translator_line = f"Tradução de {translator_line}"
    translator_html = f'<div class="translator">{html.escape(translator_line)}</div>' if translator_line else ""

    footer_parts = [disclaimer.strip()] if disclaimer.strip() else []
    if artwork_credit.strip():
        footer_parts.append(f"Arte: {artwork_credit.strip()}")
    footer_text = " · ".join(footer_parts)

    pub_html = html.escape(pub_l1) + (f"<br/>{html.escape(pub_l2)}" if pub_l2 else "")

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8"/>
<style>
{font_css}
@page {{
  size: 1600px 2400px;
  margin: 0;
}}
* {{
  box-sizing: border-box;
  margin: 0;
  padding: 0;
}}
html, body {{
  width: 1600px;
  height: 2400px;
  background: #000000;
  color: #FFFFFF;
  font-family: 'CoverSans', 'DejaVu Sans', sans-serif;
  overflow: hidden;
}}
.canvas {{
  position: relative;
  width: 1600px;
  height: 2400px;
  background: #000000;
}}
/* Top-left Routledge-Kindle 6" accent block */
.accent-block {{
  position: absolute;
  top: 0;
  left: 0;
  width: 840px;
  height: 305px;
  background: {accent_color};
  display: flex;
  align-items: center;
  padding: 28px 44px 28px 76px;
  gap: 30px;
}}
.monogram {{
  flex: 0 0 94px;
  display: flex;
  align-items: center;
  justify-content: center;
}}
.publisher-name {{
  font-size: 46px;
  font-weight: 600;
  line-height: 1.15;
  letter-spacing: 2.2px;
  color: #FFFFFF;
  text-transform: uppercase;
}}
/* Compact artwork window (46% height) for commanding title legibility on 6" Kindle */
.artwork-frame {{
  position: absolute;
  top: 305px;
  left: 76px;
  width: 1524px;
  height: 1105px;
  overflow: hidden;
  background: #141414;
}}
.artwork-frame img {{
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}}
/* Generous lower typography band optimized for 6" e-ink */
.text-band {{
  position: absolute;
  top: 1455px;
  left: 76px;
  width: 1448px;
  height: 900px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}}
.title-block {{
  margin-top: 10px;
}}
.title {{
  font-size: {title_px}px;
  font-weight: 700;
  line-height: 1.07;
  letter-spacing: -1.5px;
  color: #FFFFFF;
}}
.subtitle {{
  margin-top: 24px;
  font-size: 50px;
  font-weight: 400;
  line-height: 1.25;
  color: #D0D0D0;
}}
.credits-block {{
  margin-bottom: 18px;
}}
.authors {{
  font-size: 58px;
  font-weight: 600;
  line-height: 1.25;
  color: #F2F2F2;
}}
.translator {{
  margin-top: 10px;
  font-size: 40px;
  font-weight: 400;
  line-height: 1.3;
  color: #C4C4C4;
}}
.disclaimer {{
  margin-top: 26px;
  font-size: 24px;
  font-weight: 400;
  letter-spacing: 0.3px;
  color: #888888;
}}
</style>
</head>
<body>
  <div class="canvas">
    <div class="accent-block">
      <div class="monogram">{mono_svg}</div>
      <div class="publisher-name">{pub_html}</div>
    </div>
    <div class="artwork-frame">
      <img src="{image_data_uri}" alt="Cover artwork"/>
    </div>
    <div class="text-band">
      <div class="title-block">
        <div class="title">{html.escape(title.strip())}</div>
        {subtitle_html}
      </div>
      <div class="credits-block">
        <div class="authors">{html.escape(authors.strip())}</div>
        {translator_html}
        <div class="disclaimer">{html.escape(footer_text)}</div>
      </div>
    </div>
  </div>
</body>
</html>
"""


def render_routledge_cover(
    title: str,
    authors: str,
    publisher: str,
    image_path_or_url: str,
    output_path: str,
    subtitle: str = "",
    translator: str = "",
    subject: str | None = None,
    accent_color: str | None = None,
    artwork_credit: str = "",
    disclaimer: str = "Capa gerada por IA para acervo pessoal",
    title_size_px: int | None = None,
) -> dict[str, Any]:
    """Render a 1600x2400 Routledge-style book cover PNG or JPEG."""
    hex_color, norm_subject = resolve_subject_color(subject=subject, accent_color=accent_color)
    data_uri = _image_to_data_uri(image_path_or_url)
    html_str = build_routledge_html(
        title=title,
        authors=authors,
        publisher=publisher,
        image_data_uri=data_uri,
        subtitle=subtitle,
        translator=translator,
        accent_color=hex_color,
        artwork_credit=artwork_credit,
        disclaimer=disclaimer,
        title_size_px=title_size_px,
    )

    out = _to_wsl_path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    pdf_bytes = HTML(string=html_str).write_pdf()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        page = doc[0]
        # Scale PDF page (points) cleanly to exact 1600x2400 pixels
        zoom_x = 1600.0 / page.rect.width
        zoom_y = 2400.0 / page.rect.height
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom_x, zoom_y), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        if out.suffix.lower() in (".jpg", ".jpeg"):
            img.save(out, format="JPEG", quality=93, optimize=True)
        else:
            img.save(out, format="PNG", optimize=True)
    finally:
        doc.close()

    return {
        "status": "success",
        "output_path": str(out),
        "width": img.width,
        "height": img.height,
        "subject": norm_subject,
        "accent_color": hex_color,
        "publisher": publisher,
        "translator": translator,
    }


def apply_cover_to_calibre(
    book_id: int,
    cover_path: str,
    library_path: str | None = None,
    polish_ebook: bool = False,
) -> dict[str, Any]:
    """Apply a generated or downloaded cover image to a Calibre book ID."""
    cov = _to_wsl_path(cover_path)
    if not cov.exists():
        raise FileNotFoundError(f"Capa não encontrada: {cover_path}")

    lib = library_path or DEFAULT_CALIBRE_LIBRARY
    cmd = [
        DEFAULT_CALIBREDB,
        "set_metadata",
        str(book_id),
        "--field",
        f"cover:{_to_win_path(str(cov))}",
        "--library-path",
        _to_win_path(lib),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"calibredb set_metadata falhou: {proc.stderr or proc.stdout}")

    return {
        "status": "success",
        "book_id": book_id,
        "cover_path": str(cov),
        "polish_requested": polish_ebook,
        "output": proc.stdout.strip(),
    }
