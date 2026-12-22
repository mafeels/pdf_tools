"""MCP server entrypoint for pdf-kindle-adapter."""

from __future__ import annotations

import json
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from .analyzer import (
    extract_toc_and_chapters as _extract_toc_and_chapters,
    inspect_pdf_profile as _inspect_pdf_profile,
    sample_pdf_content as _sample_pdf_content,
)
from .builders.epub_builder import build_ocr_epub, build_structured_epub
from .builders.epub_cleaner import (
    audit_epub_quality as _audit_epub_quality,
    clean_epub_for_kindle as _clean_epub_for_kindle,
)
from .builders.epub_extractor import (
    extract_epub_chapters as _extract_epub_chapters,
    inspect_epub_toc as _inspect_epub_toc,
)
from .builders.math_renderer import (
    render_latex_math_in_epub as _render_latex_math_in_epub,
)
from .builders.pdf_builder import (
    build_kindle_graphic_reflow_pdf,
    build_kindle_reflow_pdf,
    build_kindle_vector_split_pdf,
    build_scan_split_and_crop_pdf,
)
from .models import ConvertOptions, KindleProfile, StrategyType

mcp = MCPServer("pdf-kindle-adapter")


def _json_result(payload: Any) -> CallToolResult:
    if hasattr(payload, "model_dump"):
        data = payload.model_dump()
    else:
        data = payload
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))]
    )


def _error_result(exc: Exception) -> CallToolResult:
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=f"{type(exc).__name__}: {exc}")],
    )


@mcp.tool()
def inspect_pdf_profile(file_path: str, sample_size: int = 15) -> CallToolResult:
    """Run stratified frequency-based PDF analysis and return a compact structural profile."""
    try:
        profile = _inspect_pdf_profile(file_path=file_path, sample_size=sample_size)
        return _json_result(profile)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def sample_pdf_content(
    file_path: str,
    start_page: int,
    end_page: int,
    max_chars: int = 2000,
    run_ocr_if_scanned: bool = False,
) -> CallToolResult:
    """Inspect a short page range with a strict character cap (optional OCR for scans)."""
    try:
        sample = _sample_pdf_content(
            file_path=file_path,
            start_page=start_page,
            end_page=end_page,
            max_chars=max_chars,
            run_ocr_if_scanned=run_ocr_if_scanned,
        )
        return _json_result(sample)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def extract_toc_and_chapters(file_path: str) -> CallToolResult:
    """Extract chapter boundaries from native bookmarks or typographic heading frequency."""
    try:
        toc = _extract_toc_and_chapters(file_path=file_path)
        return _json_result(toc)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def convert_for_kindle(
    file_path: str,
    output_path: str,
    strategy: StrategyType,
    page_range: str | None = None,
    kindle_profile: KindleProfile = "paperwhite_6_8",
    options: dict[str, bool] | None = None,
) -> CallToolResult:
    """Convert a PDF locally into a Kindle-ready EPUB or cropped/split PDF."""
    try:
        opts = ConvertOptions(**(options or {}))
        if strategy == "epub_reflow_structured":
            res = build_structured_epub(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
                options=opts,
            )
        elif strategy == "kindle_reflow_pdf":
            res = build_kindle_reflow_pdf(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
            )
        elif strategy == "kindle_vector_split_pdf":
            res = build_kindle_vector_split_pdf(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
            )
        elif strategy == "kindle_graphic_reflow_pdf":
            res = build_kindle_graphic_reflow_pdf(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
            )
        elif strategy == "scan_split_and_crop_pdf":
            res = build_scan_split_and_crop_pdf(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
                options=opts,
            )
        elif strategy == "ocr_to_epub":
            res = build_ocr_epub(
                file_path=file_path,
                output_path=output_path,
                page_range=page_range,
                kindle_profile=kindle_profile,
                options=opts,
            )
        else:
            raise ValueError(f"Unsupported strategy: {strategy}")
        return _json_result(res)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def audit_epub_quality(epub_path: str, sample_step_pct: int = 5) -> CallToolResult:
    """Audit any EPUB via stratified sampling (default every 5%) without loading full text into context."""
    try:
        report = _audit_epub_quality(epub_path=epub_path, sample_step_pct=sample_step_pct)
        return _json_result(report)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def clean_epub_for_kindle(
    epub_path: str,
    output_path: str | None = None,
) -> CallToolResult:
    """Clean any existing EPUB for Kindle (strip leaked headers/page numbers, merge split paragraphs, fix bullets/hyphens, inject Kindle CSS)."""
    try:
        res = _clean_epub_for_kindle(epub_path=epub_path, output_path=output_path)
        return _json_result(res)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def inspect_epub_toc(epub_path: str) -> CallToolResult:
    """Inspect an EPUB's metadata, hierarchical TOC, and spine structure without loading full text into context."""
    try:
        res = _inspect_epub_toc(epub_path=epub_path)
        return _json_result(res)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def extract_epub_chapters(
    epub_path: str,
    output_path: str,
    chapter_queries: list[str] | None = None,
    spine_indices: list[int] | None = None,
    title: str | None = None,
    author: str | None = None,
    clean_for_kindle: bool = True,
) -> CallToolResult:
    """Extract specific chapters from an existing EPUB into a standalone Kindle-ready EPUB, preserving images, sub-TOC anchors, and footnotes."""
    try:
        res = _extract_epub_chapters(
            epub_path=epub_path,
            output_path=output_path,
            chapter_queries=chapter_queries,
            spine_indices=spine_indices,
            title=title,
            author=author,
            clean_for_kindle=clean_for_kindle,
        )
        return _json_result(res)
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def render_latex_math_in_epub(
    epub_path: str,
    output_epub_path: str | None = None,
    dpi: int = 260,
    fontsize: int = 15,
) -> CallToolResult:
    """Compile all $$...$$ LaTeX display equations inside an EPUB into crisp Computer Modern PNG images for Kindle compatibility (preserving original LaTeX in alt text and supporting \\tag{N} equation numbering)."""
    try:
        res = _render_latex_math_in_epub(
            epub_path=epub_path,
            output_epub_path=output_epub_path,
            dpi=dpi,
            fontsize=fontsize,
        )
        return _json_result(res)
    except Exception as exc:
        return _error_result(exc)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
