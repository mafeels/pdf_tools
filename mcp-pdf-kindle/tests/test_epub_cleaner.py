"""Unit tests for generic EPUB 5% sampling auditor and Kindle cleaner."""

from __future__ import annotations

from pathlib import Path
from ebooklib import epub

from mcp_pdf_kindle.builders.epub_cleaner import audit_epub_quality, clean_epub_for_kindle


def _make_dirty_epub(path: Path) -> None:
    book = epub.EpubBook()
    book.set_identifier("dirty-test-epub")
    book.set_title("Livro Teste")
    book.set_language("pt")

    chap = epub.EpubHtml(title="Cap 1", file_name="chap_01.xhtml", lang="pt")
    chap.content = (
        "<html><head><title>Cap 1</title></head><body>"
        "<h1>Capítulo 1</h1>"
        "<p>O governo passou a adotar diversas práticas visando ao</p>"
        "<p>68 Livro Teste</p>"
        "<p>desenvolvimento do mercado de títulos públicos.</p>"
        "<p>69</p>"
        "<p>69 Livro Teste</p>"
        "<p>70 Livro Teste</p>"
        "<p>l primeiro item da lista;</p>"
        "<p>l segundo item da lista com pala- vra quebrada.</p>"
        "</body></html>"
    )
    book.add_item(chap)
    book.toc = (epub.Link("chap_01.xhtml", "Cap 1", "c1"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chap]
    epub.write_epub(str(path), book)


def test_audit_and_clean_epub_for_kindle(tmp_path: Path) -> None:
    dirty = tmp_path / "dirty.epub"
    cleaned = tmp_path / "cleaned.epub"
    _make_dirty_epub(dirty)

    before = audit_epub_quality(str(dirty), sample_step_pct=20)
    assert before["issue_counts"]["leaked_page_numbers"] == 1
    assert before["issue_counts"]["leaked_running_headers"] == 3
    assert before["issue_counts"]["starts_lowercase"] >= 1
    assert before["issue_counts"]["broken_bullets"] == 2
    assert before["issue_counts"]["broken_hyphens"] == 1

    res = clean_epub_for_kindle(str(dirty), str(cleaned))
    assert res["status"] == "success"
    assert cleaned.exists()
    assert res["fixes_applied"]["removed_page_numbers"] == 1
    assert res["fixes_applied"]["removed_running_headers"] == 3
    assert res["fixes_applied"]["merged_paragraphs"] >= 1
    assert res["fixes_applied"]["converted_bullets"] == 2
    assert res["fixes_applied"]["fixed_hyphens"] >= 1

    after = audit_epub_quality(str(cleaned), sample_step_pct=20)
    assert after["issue_counts"]["leaked_page_numbers"] == 0
    assert after["issue_counts"]["leaked_running_headers"] == 0
    assert after["issue_counts"]["starts_lowercase"] == 0
    assert after["issue_counts"]["broken_bullets"] == 0
    assert after["issue_counts"]["broken_hyphens"] == 0
