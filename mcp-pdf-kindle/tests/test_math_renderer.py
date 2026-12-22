"""Unit tests for offline LaTeX-to-PNG Kindle math renderer."""

from pathlib import Path
import zipfile
from ebooklib import epub

from mcp_pdf_kindle.builders.math_renderer import (
    render_latex_math_in_epub,
    render_latex_to_png,
    replace_latex_blocks_in_html,
)


def test_render_latex_to_png_basic():
    png = render_latex_to_png(r"(1 - p)\frac{\epsilon'}{\epsilon}(1 + r^{\$}) = (1 + r) + \theta p")
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png) > 500


def test_replace_latex_blocks_with_tag():
    src = r'<p>Given by:</p><p>$$(1 + r) \equiv \frac{1 + i}{1 + \pi} \tag{1}$$</p>'
    updated, imgs, next_idx = replace_latex_blocks_in_html(src)
    assert next_idx == 2
    assert "images/eq_001.png" in imgs
    assert 'class="eq-num">(1)</span>' in updated
    assert "$$" not in updated


def test_render_latex_math_in_epub_end_to_end(tmp_path: Path):
    book = epub.EpubBook()
    book.set_identifier("test-math")
    book.set_title("Math Test")
    book.set_language("en")
    css = epub.EpubItem(uid="css", file_name="style/main.css", media_type="text/css", content=b"body{}")
    book.add_item(css)
    ch = epub.EpubHtml(title="Ch1", file_name="ch1.xhtml", lang="en")
    ch.content = r'<html><head><link rel="stylesheet" href="style/main.css" type="text/css"/></head><body><p>Eq:</p><p>$$p = \psi(D^\prime) \tag{5}$$</p></body></html>'
    ch.add_item(css)
    book.add_item(ch)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]
    in_path = tmp_path / "in.epub"
    out_path = tmp_path / "out.epub"
    epub.write_epub(str(in_path), book)

    res = render_latex_math_in_epub(str(in_path), str(out_path))
    assert res["status"] == "success"
    assert res["equations_rendered"] == 1
    assert res["files_modified"] == 1
    with zipfile.ZipFile(out_path) as z:
        names = z.namelist()
        assert any(n.endswith("images/eq_001.png") for n in names)
        ch_xml = z.read("EPUB/ch1.xhtml").decode("utf-8")
        assert "$$" not in ch_xml
        assert "(5)" in ch_xml
