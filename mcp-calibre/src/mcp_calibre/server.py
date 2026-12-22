"""MCP server entrypoint for calibre-library."""

from __future__ import annotations

import json
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from . import calibre_core as core
from . import kindle_sync as ksync

mcp = MCPServer("calibre-library")


def _json_result(payload: Any) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=2))]
    )


def _error_result(exc: Exception) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))],
        isError=True,
    )


@mcp.tool()
def calibre_library_info(library_path: str | None = None) -> CallToolResult:
    """Inspect local Calibre installation, library path, total books, formats, top tags, and whether Calibre GUI is running."""
    try:
        return _json_result(core.library_info(library_path=library_path))
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_list_books(
    limit: int = 30,
    offset: int = 0,
    tag: str | None = None,
    author: str | None = None,
    library_path: str | None = None,
) -> CallToolResult:
    """List books in the local Calibre library with optional tag/author filtering (safe read-only even while Calibre GUI is open)."""
    try:
        return _json_result(
            core.list_books(limit=limit, offset=offset, tag=tag, author=author, library_path=library_path)
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_search_books(
    query: str,
    limit: int = 25,
    library_path: str | None = None,
) -> CallToolResult:
    """Search books in the Calibre library across title, authors, tags, series, and comments."""
    try:
        return _json_result(core.search_books(query=query, limit=limit, library_path=library_path))
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_get_book(book_id: int, library_path: str | None = None) -> CallToolResult:
    """Get full metadata, formats, and disk file paths for a specific Calibre book ID."""
    try:
        return _json_result(core.get_book(book_id=book_id, library_path=library_path))
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_add_book(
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
) -> CallToolResult:
    """Add an EPUB, PDF, AZW3, or MOBI file to the local Calibre library. When auto_enrich=True (default), checks Calibre's DB and automatically fetches missing metadata/cover from Google Books + Open Library."""
    try:
        return _json_result(
            core.add_book(
                file_path=file_path,
                title=title,
                authors=authors,
                tags=tags,
                series=series,
                languages=languages,
                duplicates=duplicates,
                auto_enrich=auto_enrich,
                library_path=library_path,
                content_server_url=content_server_url,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_inspect_frontmatter(file_path: str, max_pdf_pages: int = 4) -> CallToolResult:
    """Deterministically inspect the first pages/OPF of a PDF or EPUB to extract title, authors, ISBN, year, publisher, doc_kind ('article' vs 'book'), and a suggested snake_case book tag."""
    try:
        fm = core.extract_frontmatter_metadata(file_path=file_path, max_pdf_pages=max_pdf_pages)
        if fm.get("title"):
            fm["suggested_book_tag"] = core.make_book_tag(fm["title"])
        return _json_result(fm)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_enrich_metadata(
    book_id: int | None = None,
    overwrite: bool = False,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> CallToolResult:
    """Check Calibre DB for missing metadata (publisher, pubdate, synopsis/comments, cover) on a specific book_id or the entire library (when book_id is omitted), and automatically fetch missing fields from Google Books + Open Library."""
    try:
        if book_id is not None:
            return _json_result(
                core.enrich_book_metadata(
                    book_id=book_id,
                    overwrite=overwrite,
                    library_path=library_path,
                    content_server_url=content_server_url,
                )
            )
        return _json_result(
            core.enrich_library_metadata(
                overwrite=overwrite,
                library_path=library_path,
                content_server_url=content_server_url,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_set_metadata(
    book_id: int,
    title: str | None = None,
    authors: str | None = None,
    tags: list[str] | None = None,
    series: str | None = None,
    series_index: float | None = None,
    languages: str | None = None,
    publisher: str | None = None,
    comments: str | None = None,
    cover_path: str | None = None,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> CallToolResult:
    """Update metadata fields (title, authors, tags, series, languages, publisher, comments, cover_path) for an existing Calibre book ID."""
    try:
        return _json_result(
            core.set_metadata(
                book_id=book_id,
                title=title,
                authors=authors,
                tags=tags,
                series=series,
                series_index=series_index,
                languages=languages,
                publisher=publisher,
                comments=comments,
                cover_path=cover_path,
                library_path=library_path,
                content_server_url=content_server_url,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_export_book(
    book_ids: list[int],
    output_dir: str,
    formats: list[str] | None = None,
    single_dir: bool = True,
    library_path: str | None = None,
    content_server_url: str | None = None,
) -> CallToolResult:
    """Export books from the Calibre library to a destination directory (e.g., a USB-connected Kindle documents folder)."""
    try:
        return _json_result(
            core.export_book(
                book_ids=book_ids,
                output_dir=output_dir,
                formats=formats,
                single_dir=single_dir,
                library_path=library_path,
                content_server_url=content_server_url,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_convert_ebook(
    input_path: str,
    output_path: str,
    output_profile: str = "kindle_pw3",
    extra_args: list[str] | None = None,
) -> CallToolResult:
    """Convert an ebook file (EPUB, AZW3, MOBI, PDF, etc.) using Calibre's ebook-convert CLI."""
    try:
        return _json_result(
            core.convert_ebook(
                input_path=input_path,
                output_path=output_path,
                output_profile=output_profile,
                extra_args=extra_args,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_polish_epub(
    input_epub: str,
    output_epub: str | None = None,
    smarten_punctuation: bool = True,
    subset_fonts: bool = False,
    compress_images: bool = True,
) -> CallToolResult:
    """Polish an EPUB file using Calibre's ebook-polish CLI (smarten punctuation, compress images, optionally subset fonts)."""
    try:
        return _json_result(
            core.polish_epub(
                input_epub=input_epub,
                output_epub=output_epub,
                smarten_punctuation=smarten_punctuation,
                subset_fonts=subset_fonts,
                compress_images=compress_images,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_kindle_sync_diff(
    kindle_root: str | None = None,
    tag: str | None = ksync.STUDY_SYSTEM_TAG,
    library_path: str | None = None,
) -> CallToolResult:
    """Version-control diff between Calibre books (default tag='kindle-sync') and non-DRM files on a connected Kindle USB drive by SHA-256 hash."""
    try:
        return _json_result(
            ksync.kindle_sync_diff(kindle_root=kindle_root, tag=tag, library_path=library_path)
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def calibre_kindle_sync_apply(
    kindle_root: str | None = None,
    tag: str | None = ksync.STUDY_SYSTEM_TAG,
    update_outdated: bool = True,
    send_missing: bool = True,
    delete_orphans: bool = False,
    dry_run: bool = True,
    library_path: str | None = None,
) -> CallToolResult:
    """Apply versioned sync from Calibre to Kindle (update outdated hashes, send missing books, optionally remove non-DRM orphans). Defaults to dry_run=True."""
    try:
        return _json_result(
            ksync.kindle_sync_apply(
                kindle_root=kindle_root,
                tag=tag,
                update_outdated=update_outdated,
                send_missing=send_missing,
                delete_orphans=delete_orphans,
                dry_run=dry_run,
                library_path=library_path,
            )
        )
    except Exception as exc:
        return _error_result(exc)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
