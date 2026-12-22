"""Token-efficient MCP server for inspecting, searching, extracting, and editing PDFs."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

# Ensure local imports work regardless of working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pdf_core  # noqa: E402

mcp = MCPServer(
    name="pdf-toolbox",
    instructions=(
        "Servidor MCP econômico em tokens para PDFs longos. "
        "Sempre consulte metadados (pdf_info), sumário (pdf_toc) ou busque termos (pdf_search) "
        "antes de ler intervalos curtos com pdf_read_pages ou recortar páginas visuais com pdf_extract."
    ),
)


@mcp.tool()
def pdf_info(path: str) -> dict[str, Any]:
    """Return page count, file size, metadata, TOC count, and scan check without reading page content."""
    return pdf_core.get_pdf_info(path)


@mcp.tool()
def pdf_toc(path: str, max_depth: int = 3, max_entries: int = 200) -> dict[str, Any]:
    """Return embedded PDF bookmarks/table of contents (title and 1-based page number)."""
    return pdf_core.get_pdf_toc(path, max_depth=max_depth, max_entries=max_entries)


@mcp.tool()
def pdf_search(
    path: str,
    query: str,
    case_sensitive: bool = False,
    regex: bool = False,
    start_page: int = 1,
    end_page: int | None = None,
    max_results: int = 30,
    context_chars: int = 100,
) -> dict[str, Any]:
    """Search for text or regex in a PDF and return matching page numbers and short snippets."""
    return pdf_core.search_pdf(
        path,
        query,
        case_sensitive=case_sensitive,
        regex=regex,
        start_page=start_page,
        end_page=end_page,
        max_results=max_results,
        context_chars=context_chars,
    )


@mcp.tool()
def pdf_read_pages(
    path: str,
    pages: str = "1-5",
    max_pages: int = 15,
    max_chars: int = 18000,
) -> dict[str, Any]:
    """Extract text from specific 1-based page ranges (e.g. '1-3,10,12-14') with token caps."""
    return pdf_core.read_pdf_pages(path, pages=pages, max_pages=max_pages, max_chars=max_chars)


@mcp.tool()
def pdf_extract(
    source_path: str,
    pages: str,
    output_path: str | None = None,
    format: str = "pdf",
    dpi: int = 150,
) -> dict[str, Any]:
    """Extract specific pages into a mini-PDF ('pdf') or page images ('png') for visual/math inspection."""
    return pdf_core.extract_pdf_pages(
        source_path,
        pages,
        output_path=output_path,
        fmt=format,
        dpi=dpi,
    )


@mcp.tool()
def pdf_edit_pages(
    operation: str,
    paths: list[str],
    output_path: str | None = None,
    pages: str | None = None,
    angle: int = 90,
) -> dict[str, Any]:
    """Edit PDF page structure. operation: 'merge' (paths supports 'file.pdf::1-3'), 'delete', 'reorder', or 'rotate'."""
    return pdf_core.edit_pdf_pages(
        operation,
        paths,
        output_path=output_path,
        pages=pages,
        angle=angle,
    )


@mcp.tool()
def pdf_edit_content(
    path: str,
    action: str,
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
    """Edit PDF content: action='add_text' | 'highlight' | 'replace_text' | 'set_metadata' | 'set_toc'."""
    return pdf_core.edit_pdf_content(
        path,
        action,
        output_path=output_path,
        pages=pages,
        text=text,
        old_text=old_text,
        new_text=new_text,
        x=x,
        y=y,
        font_size=font_size,
        color=color,
        metadata=metadata,
        toc=toc,
    )


@mcp.tool()
def pdf_locate_exercises(
    path: str,
    exercise_ids: list[str] | None = None,
    section_query: str | None = None,
    extract_png_dir: str | None = None,
    dpi: int = 180,
    max_pages: int = 20,
) -> dict[str, Any]:
    """Deterministically locate textbook exercise pages by TOC section or exercise IDs (normalizing LaTeX DVI accents) and optionally render matched pages to PNG."""
    return pdf_core.locate_book_exercises(
        path,
        exercise_ids=exercise_ids,
        section_query=section_query,
        extract_png_dir=extract_png_dir,
        dpi=dpi,
        max_pages=max_pages,
    )


@mcp.tool()
def pdf_layout_audit(
    path: str,
    reference_path: str | None = None,
) -> dict[str, Any]:
    """Deterministically audit PDF layout defects (footer overlaps, blank left columns, double-hyphen wraps, raw markup artifacts) and typography metrics, optionally comparing against a reference PDF."""
    return pdf_core.audit_pdf_layout(path, reference_path=reference_path)


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
