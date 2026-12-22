"""MCP server entrypoint for book-cover (Routledge-style covers + internet cover comparison)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from . import cover_core as core

mcp = MCPServer("book-cover")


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
def cover_list_subject_colors() -> CallToolResult:
    """List the Routledge-style accent color palette mapped by study subject/matéria."""
    return _json_result(core.list_subject_colors())


@mcp.tool()
def cover_extract_metadata(file_path: str, max_pdf_pages: int = 10) -> CallToolResult:
    """Extract title, authors, translator, publisher, ISBN, year, and subject accent color from a PDF or EPUB."""
    try:
        return _json_result(core.extract_cover_metadata(file_path=file_path, max_pdf_pages=max_pdf_pages))
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def cover_search_open_art(
    query: str,
    sources: list[str] | None = None,
    limit: int = 6,
    download_dir: str | None = None,
) -> CallToolResult:
    """Search CC0/public-domain artwork from Art Institute of Chicago, Wikimedia Commons, and Met Museum for book covers."""
    try:
        return _json_result(
            core.search_open_art(query=query, sources=sources, limit=limit, download_dir=download_dir)
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def cover_search_internet(
    title: str,
    author: str = "",
    isbn: str = "",
    limit: int = 5,
    download_dir: str | None = None,
) -> CallToolResult:
    """Search and download official/internet book covers (Open Library & Google Books) so the user can compare with generated covers."""
    try:
        return _json_result(
            core.search_internet_covers(
                title=title,
                author=author,
                isbn=isbn,
                limit=limit,
                download_dir=download_dir,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def cover_render_routledge(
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
) -> CallToolResult:
    """Render a 1600x2400 Routledge-style academic book cover with subject color, book publisher, author, translator, and AI personal-library caption."""
    try:
        return _json_result(
            core.render_routledge_cover(
                title=title,
                authors=authors,
                publisher=publisher,
                image_path_or_url=image_path_or_url,
                output_path=output_path,
                subtitle=subtitle,
                translator=translator,
                subject=subject,
                accent_color=accent_color,
                artwork_credit=artwork_credit,
                disclaimer=disclaimer,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def cover_apply_to_calibre(
    book_id: int,
    cover_path: str,
    library_path: str | None = None,
    polish_ebook: bool = False,
) -> CallToolResult:
    """Apply a generated or downloaded cover image to a book in the local Calibre library."""
    try:
        return _json_result(
            core.apply_cover_to_calibre(
                book_id=book_id,
                cover_path=cover_path,
                library_path=library_path,
                polish_ebook=polish_ebook,
            )
        )
    except Exception as exc:
        return _error_result(exc)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
