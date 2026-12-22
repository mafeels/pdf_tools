"""Tests for mandatory digital TOC preservation in Kindle PDFs and EPUB audits."""

import zipfile
from pathlib import Path

import pymupdf

from mcp_pdf_kindle.builders.epub_cleaner import audit_epub_quality
from mcp_pdf_kindle.builders.pdf_builder import build_kindle_vector_split_pdf


def test_vector_split_pdf_preserves_and_remaps_digital_toc(tmp_path: Path):
    src_pdf = tmp_path / "math_sample.pdf"
    out_pdf = tmp_path / "math_kindle_6in.pdf"

    doc = pymupdf.open()
    for p in range(1, 4):
        page = doc.new_page(width=595, height=842)
        # Fill top and bottom halves so vector split slices into 2 screens per page
        page.insert_text((72, 100), f"Chapter {p}: Header and Intro", fontsize=16)
        page.insert_text((72, 740), f"Bottom content of page {p}", fontsize=14)
    doc.set_toc([
        [1, "Capítulo 1 — Limites", 1],
        [1, "Capítulo 2 — Derivadas", 2],
        [2, "2.1 Regra da Cadeia", 3],
    ])
    doc.save(src_pdf)
    doc.close()

    res = build_kindle_vector_split_pdf(str(src_pdf), str(out_pdf), kindle_profile="basic_6")
    assert res.status == "success"
    assert "digital TOC entries=3" in res.notes

    with pymupdf.open(out_pdf) as out_doc:
        toc = out_doc.get_toc(simple=True)
        assert len(toc) == 3
        assert toc[0][1] == "Capítulo 1 — Limites"
        assert toc[0][2] == 1
        # Chapter 2 should be remapped beyond page 2 since page 1 was split
        assert toc[1][2] >= 2
        assert toc[2][2] > toc[1][2]


def test_audit_epub_quality_checks_digital_toc(tmp_path: Path):
    good_epub = tmp_path / "good.epub"
    with zipfile.ZipFile(good_epub, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "EPUB/nav.xhtml",
            '<html><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Cap 1</a></li></ol></nav></body></html>',
        )
        zf.writestr(
            "EPUB/toc.ncx",
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap><navPoint id="n1"><navLabel><text>Cap 1</text></navLabel><content src="ch1.xhtml"/></navPoint></navMap></ncx>',
        )
        zf.writestr("EPUB/ch1.xhtml", "<html><body><h1>Cap 1</h1><p>Texto normal.</p></body></html>")

    audit_good = audit_epub_quality(str(good_epub))
    assert audit_good["digital_toc"]["kindle_toc_ready"] is True
    assert audit_good["issue_counts"]["missing_digital_toc"] == 0

    bad_epub = tmp_path / "bad.epub"
    with zipfile.ZipFile(bad_epub, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("EPUB/ch1.xhtml", "<html><body><h1>Cap 1</h1><p>Sem sumário.</p></body></html>")

    audit_bad = audit_epub_quality(str(bad_epub))
    assert audit_bad["digital_toc"]["kindle_toc_ready"] is False
    assert audit_bad["issue_counts"]["missing_digital_toc"] == 1
