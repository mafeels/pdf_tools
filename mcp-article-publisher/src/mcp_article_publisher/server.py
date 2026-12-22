"""MCP server entrypoint for article-publisher."""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

logging.getLogger("weasyprint").setLevel(logging.ERROR)
logging.getLogger("fontTools").setLevel(logging.ERROR)

from .extractor import extract_web_article as _extract_web_article
from .publisher import (
    render_editorial_pdf as _render_editorial_pdf,
    render_kindle_epub as _render_kindle_epub,
    url_to_editorial_bundle as _url_to_editorial_bundle,
)

mcp = MCPServer("article-publisher")


def _json_result(payload: Any) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=2))]
    )


def _error_result(exc: Exception) -> CallToolResult:
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=f"{type(exc).__name__}: {exc}")],
    )


@mcp.tool()
def extract_web_article(
    url: str,
    output_json_path: str | None = None,
    authors: str | None = None,
    source_label: str | None = None,
    sample_step_pct: int = 5,
) -> CallToolResult:
    """Fetch and extract a web article into structured JSON (headings, paragraphs, formulas, charts, footnotes) with a 5% random stratified audit."""
    try:
        return _json_result(
            _extract_web_article(
                url=url,
                output_json_path=output_json_path,
                authors=authors,
                source_label=source_label,
                sample_step_pct=sample_step_pct,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def render_editorial_pdf(
    article_json_path: str,
    output_pdf_path: str,
    sample_step_pct: int = 5,
) -> CallToolResult:
    """Render a publication-grade editorial A4 PDF (not a browser print) from structured article JSON and run a 5% random audit."""
    try:
        return _json_result(
            _render_editorial_pdf(
                article_json_path=article_json_path,
                output_pdf_path=output_pdf_path,
                sample_step_pct=sample_step_pct,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def render_kindle_epub(
    article_json_path: str,
    output_epub_path: str,
    sample_step_pct: int = 5,
) -> CallToolResult:
    """Render a Kindle-optimized EPUB 3 (with pop-up footnotes and crisp figures) from structured article JSON and run a 5% random audit."""
    try:
        return _json_result(
            _render_kindle_epub(
                article_json_path=article_json_path,
                output_epub_path=output_epub_path,
                sample_step_pct=sample_step_pct,
            )
        )
    except Exception as exc:
        return _error_result(exc)


@mcp.tool()
def url_to_editorial_bundle(
    url: str,
    output_dir: str,
    base_name: str,
    authors: str | None = None,
    source_label: str | None = None,
    generate_epub: bool = True,
    sample_step_pct: int = 5,
) -> CallToolResult:
    """One-shot pipeline: extract web article -> editorial PDF -> Kindle EPUB, auditing 5% randomly at every stage."""
    try:
        return _json_result(
            _url_to_editorial_bundle(
                url=url,
                output_dir=output_dir,
                base_name=base_name,
                authors=authors,
                source_label=source_label,
                generate_epub=generate_epub,
                sample_step_pct=sample_step_pct,
            )
        )
    except Exception as exc:
        return _error_result(exc)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
