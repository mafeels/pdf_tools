"""Tests for proprietary math font decoding and hybrid math EPUB conversion."""

from __future__ import annotations

from pathlib import Path

from mcp_pdf_kindle.analyzer import MATH_FONT_KEYWORDS
from mcp_pdf_kindle.builders.epub_cleaner import audit_epub_quality
from mcp_pdf_kindle.builders.hybrid_math_epub import build_hybrid_math_epub
from mcp_pdf_kindle.builders.math_font_decoder import (
    decode_math_span,
    is_custom_math_font,
    load_glyph_maps,
    normalize_font_name,
)

WOOLDRIDGE_PDF = Path(
    "/path/to/sample_pdfs/"
    "Introductory econometrics. A modern approach (Wooldridge J.M) (z-library.sk, 1lib.sk, z-lib.sk).pdf"
)


def test_normalize_and_detect_custom_math_fonts() -> None:
    assert normalize_font_name("MWMPSX+MathematicalPiOTF1") == "MathematicalPiOTF1"
    assert normalize_font_name("WWDOC01") == "WWDOC01"
    assert is_custom_math_font("WWDOC01")
    assert is_custom_math_font("ABCXYZ+MathematicalPiOTF4")
    assert not is_custom_math_font("TimesLTStd-Roman")
    assert "wwdoc" in MATH_FONT_KEYWORDS
    assert "mathematicalpi" in MATH_FONT_KEYWORDS


def test_decode_math_span_uses_verified_map() -> None:
    maps = load_glyph_maps()
    assert "WWDOC01" in maps
    decoded, unmapped = decode_math_span("WWDOC01", "b512", maps)
    assert decoded == "β=+−"
    assert unmapped == []


def test_hybrid_math_epub_wooldridge_sample_pages(tmp_path: Path) -> None:
    if not WOOLDRIDGE_PDF.exists():
        return
    out_epub = tmp_path / "wooldridge_sample.epub"
    res = build_hybrid_math_epub(
        file_path=str(WOOLDRIDGE_PDF),
        output_path=str(out_epub),
        page_range="60-61,401",
        book_title="Wooldridge Sample",
        book_author="Jeffrey M. Wooldridge",
    )
    assert res.status == "success"
    assert out_epub.exists()
    assert "eq PNG(s)" in res.notes
    assert "0 unmapped glyph(s)" in res.notes

    audit = audit_epub_quality(str(out_epub), sample_step_pct=10)
    assert audit["digital_toc"]["kindle_toc_ready"] is True
    assert audit["images_count"] >= 2
