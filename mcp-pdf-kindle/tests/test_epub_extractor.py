"""Unit tests for EPUB TOC inspection and chapter extraction."""

from __future__ import annotations

from pathlib import Path
from ebooklib import epub

from mcp_pdf_kindle.builders.epub_builder import _sort_blocks_reading_order
from mcp_pdf_kindle.builders.epub_extractor import extract_epub_chapters, inspect_epub_toc


def _make_multichapter_epub(path: Path) -> None:
    book = epub.EpubBook()
    book.set_identifier("multi-chap-test")
    book.set_title("Livro Completo")
    book.set_language("pt")
    book.add_author("Autor Teste")

    c1 = epub.EpubHtml(title="1. Introdução", file_name="OEBPS/Text/cap-01.xhtml", lang="pt")
    c1.content = (
        "<html><head><title>Cap 1</title></head><body>"
        "<h1>1. Introdução</h1><p>Texto do capítulo 1.</p>"
        "</body></html>"
    )
    c2 = epub.EpubHtml(title="4. Elementos de uma teoria", file_name="OEBPS/Text/cap-04.xhtml", lang="pt")
    c2.content = (
        "<html><head><title>Cap 4</title></head><body>"
        "<h1>4. Elementos de uma teoria</h1>"
        "<h2 id='sec_a'>Seção A</h2>"
        "<p>Primeiro parágrafo completo do capítulo quatro.</p>"
        "<h2 id='sec_b'>Seção B</h2>"
        "<p>Segundo parágrafo completo do capítulo quatro.</p>"
        "</body></html>"
    )
    book.add_item(c1)
    book.add_item(c2)
    book.toc = (
        epub.Link("OEBPS/Text/cap-01.xhtml", "1. Introdução", "c1"),
        (
            epub.Section("4. Elementos de uma teoria", href="OEBPS/Text/cap-04.xhtml"),
            (
                epub.Link("OEBPS/Text/cap-04.xhtml#sec_a", "Seção A", "s_a"),
                epub.Link("OEBPS/Text/cap-04.xhtml#sec_b", "Seção B", "s_b"),
            ),
        ),
    )
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1, c2]
    epub.write_epub(str(path), book)


def test_inspect_and_extract_epub_chapter(tmp_path: Path) -> None:
    src = tmp_path / "full.epub"
    out = tmp_path / "cap4.epub"
    _make_multichapter_epub(src)

    toc_info = inspect_epub_toc(str(src))
    assert toc_info["title"] == "Livro Completo"
    assert any("Elementos de uma teoria" in e["title"] for e in toc_info["toc"])

    res = extract_epub_chapters(
        epub_path=str(src),
        output_path=str(out),
        chapter_queries=["Elementos de uma teoria"],
        title="Livro Completo — Cap. 4",
        clean_for_kindle=True,
    )
    assert res["status"] == "success"
    assert out.exists()
    assert len(res["chapters_extracted"]) == 1
    assert "Elementos de uma teoria" in res["chapters_extracted"][0]["title"]

    out_toc = inspect_epub_toc(str(out))
    assert out_toc["title"] == "Livro Completo — Cap. 4"
    titles = [e["title"] for e in out_toc["toc"]]
    assert "Seção A" in titles
    assert "Seção B" in titles


def test_two_column_block_sorting() -> None:
    blocks = [
        {"id": "R1", "bbox": (450, 100, 800, 180)},
        {"id": "L2", "bbox": (40, 220, 390, 300)},
        {"id": "L1", "bbox": (40, 100, 390, 180)},
        {"id": "R2", "bbox": (450, 220, 800, 300)},
        {"id": "TOP", "bbox": (100, 20, 740, 60)},
    ]
    ordered = _sort_blocks_reading_order(blocks, page_w=842.0, page_h=595.0)
    assert [b["id"] for b in ordered] == ["TOP", "L1", "L2", "R1", "R2"]
