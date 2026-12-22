"""Tests for pdf_core and MCP stdio server."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pdf_core  # noqa: E402
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


def _make_sample_pdf(path: Path, page_texts: list[str], *, toc: list[list] | None = None) -> None:
    doc = pymupdf.open()
    for text in page_texts:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=12)
    if toc:
        doc.set_toc(toc)
    doc.save(str(path))
    doc.close()


class PdfCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sample = self.root / "sample.pdf"
        _make_sample_pdf(
            self.sample,
            [
                "Capitulo 1: Limites e Continuidade",
                "Teorema do Confronto e exemplos basicos",
                "Capitulo 2: Derivadas e Regra da Cadeia",
                "Exercicios resolvidos de integrais definidas",
            ],
            toc=[[1, "Capitulo 1", 1], [1, "Capitulo 2", 3]],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_windows_path_translation(self) -> None:
        if pdf_core.os.name == "posix":
            resolved = pdf_core.resolve_path(r"C:\Users\example\Documents\sample.pdf")
            self.assertEqual(str(resolved), "/mnt/c/Users/example/Documents/sample.pdf")

    def test_info_and_toc(self) -> None:
        info = pdf_core.get_pdf_info(str(self.sample))
        self.assertEqual(info["page_count"], 4)
        self.assertEqual(info["toc_entries"], 2)
        self.assertFalse(info["likely_scanned"])

        toc = pdf_core.get_pdf_toc(str(self.sample))
        self.assertEqual(len(toc["entries"]), 2)
        self.assertEqual(toc["entries"][1]["page"], 3)

    def test_search_and_read_pages(self) -> None:
        res = pdf_core.search_pdf(str(self.sample), "Confronto")
        self.assertEqual(res["pages_matched"], [2])
        self.assertEqual(res["matches_returned"], 1)

        read_res = pdf_core.read_pdf_pages(str(self.sample), "2-3")
        self.assertEqual(read_res["pages_read"], [2, 3])
        self.assertIn("Teorema do Confronto", read_res["content"])
        self.assertNotIn("integrais definidas", read_res["content"])

        with self.assertRaises(ValueError):
            pdf_core.read_pdf_pages(str(self.sample), "1-4", max_pages=2)

    def test_extract_pdf_and_png(self) -> None:
        mini = self.root / "mini.pdf"
        ext_pdf = pdf_core.extract_pdf_pages(str(self.sample), "2,4", output_path=str(mini), fmt="pdf")
        self.assertTrue(mini.is_file())
        self.assertEqual(ext_pdf["pages_extracted"], [2, 4])
        self.assertEqual(pdf_core.get_pdf_info(str(mini))["page_count"], 2)

        png_dir = self.root / "pngs"
        ext_png = pdf_core.extract_pdf_pages(str(self.sample), "1-2", output_path=str(png_dir), fmt="png", dpi=100)
        self.assertEqual(len(ext_png["output_files"]), 2)
        self.assertTrue((png_dir / "page_0001.png").is_file())

    def test_edit_pages_merge_delete_reorder_rotate(self) -> None:
        other = self.root / "other.pdf"
        _make_sample_pdf(other, ["Extra A", "Extra B"])

        merged = self.root / "merged.pdf"
        pdf_core.edit_pdf_pages("merge", [f"{self.sample}::1-2", str(other)], output_path=str(merged))
        self.assertEqual(pdf_core.get_pdf_info(str(merged))["page_count"], 4)

        # In-place delete
        pdf_core.edit_pdf_pages("delete", [str(merged)], pages="2")
        self.assertEqual(pdf_core.get_pdf_info(str(merged))["page_count"], 3)

        # Reorder
        pdf_core.edit_pdf_pages("reorder", [str(merged)], pages="3,1,2")
        first = pdf_core.read_pdf_pages(str(merged), "1")
        self.assertIn("Extra B", first["content"])

        # Rotate
        pdf_core.edit_pdf_pages("rotate", [str(merged)], pages="1", angle=90)
        d = pymupdf.open(str(merged))
        self.assertEqual(d[0].rotation, 90)
        d.close()

    def test_edit_content_actions(self) -> None:
        target = self.root / "editable.pdf"
        _make_sample_pdf(target, ["Texto antigo para teste", "Segunda pagina"])

        pdf_core.edit_pdf_content(str(target), "add_text", pages="2", text="Nota de rodape", x=72, y=150)
        self.assertIn("Nota de rodape", pdf_core.read_pdf_pages(str(target), "2")["content"])

        hl = pdf_core.edit_pdf_content(str(target), "highlight", pages="1", text="antigo")
        self.assertEqual(hl["highlights_added"], 1)

        rep = pdf_core.edit_pdf_content(str(target), "replace_text", pages="1", old_text="antigo", new_text="novo")
        self.assertEqual(rep["replacements"], 1)
        self.assertIn("novo", pdf_core.read_pdf_pages(str(target), "1")["content"])

        pdf_core.edit_pdf_content(str(target), "set_metadata", metadata={"title": "Test Book", "author": "Author Name"})
        self.assertEqual(pdf_core.get_pdf_info(str(target))["metadata"]["title"], "Test Book")

        pdf_core.edit_pdf_content(str(target), "set_toc", toc=[[1, "Inicio", 1], [1, "Fim", 2]])
        self.assertEqual(pdf_core.get_pdf_toc(str(target))["total_toc_entries"], 2)

    def test_locate_book_exercises(self) -> None:
        book = self.root / "algelin.pdf"
        _make_sample_pdf(
            book,
            [
                "Sumario",
                "Exerc´ıcio 2.6 Determine a e b.",
                "Exerc´ıcio 3.4 Verifique se V e espaco vetorial.",
            ],
            toc=[[1, "2.1- Exercicios", 2], [1, "3.1- Exercicios", 3]],
        )
        png_dir = self.root / "ex_pngs"
        res = pdf_core.locate_book_exercises(
            str(book),
            exercise_ids=["2.6", "3.4"],
            section_query="3.1- Exercícios",
            extract_png_dir=str(png_dir),
            dpi=100,
        )
        self.assertEqual(res["exercise_matches"]["2.6"], [2])
        self.assertEqual(res["exercise_matches"]["3.4"], [3])
        self.assertEqual(res["pages_matched"], [2, 3])
        self.assertEqual(len(res["output_files"]), 2)
        self.assertTrue((png_dir / "page_0002.png").is_file())

    def test_audit_pdf_layout_clean_and_defects(self) -> None:
        clean_pdf = self.root / "clean.pdf"
        doc = pymupdf.open()
        p = doc.new_page(width=595, height=842)
        p.insert_text((40, 60), "Bloco 1 — Ritmo Rapido", fontsize=11)
        p.insert_text((40, 90), "Questão 01", fontsize=10)
        p.insert_text((40, 110), "This is a clean paragraph line with normal spacing.", fontsize=9.4)
        p.insert_text((40, 123.5), "This is the second line of the clean paragraph.", fontsize=9.4)
        p.insert_text((40, 822), "Pagina 1 de 1", fontsize=8)
        doc.save(str(clean_pdf))
        doc.close()

        audit_clean = pdf_core.audit_pdf_layout(str(clean_pdf))
        self.assertEqual(audit_clean["page_count"], 1)
        self.assertEqual(audit_clean["footer_overlaps"], [])
        self.assertEqual(audit_clean["blank_left_columns"], [])
        self.assertEqual(audit_clean["double_hyphen_wraps"], [])
        self.assertEqual(audit_clean["raw_markup_artifacts"], [])
        self.assertEqual(audit_clean["issues_count"], 0)
        self.assertIn("Questão 01", audit_clean["question_page_map"])

        # Synthetic defective PDF: footer overlap + blank left column + double-hyphen digits
        bad_pdf = self.root / "bad.pdf"
        bdoc = pymupdf.open()
        bp = bdoc.new_page(width=595, height=842)
        bp.insert_text((320, 150), "Right col line one with enough text here.", fontsize=9.4)
        bp.insert_text((320, 164), "Right col line two with rates 30--40% here.", fontsize=9.4)
        bp.insert_text((320, 178), "Right col line three with enough text here.", fontsize=9.4)
        bp.insert_text((320, 824), "Overlapping text near the footer area.", fontsize=9.4)
        bp.insert_text((40, 824), "Pagina 1 de 1", fontsize=8)
        bdoc.save(str(bad_pdf))
        bdoc.close()

        audit_bad = pdf_core.audit_pdf_layout(str(bad_pdf), reference_path=str(clean_pdf))
        self.assertGreaterEqual(len(audit_bad["footer_overlaps"]), 1)
        self.assertEqual(len(audit_bad["blank_left_columns"]), 1)
        self.assertEqual(len(audit_bad["raw_markup_artifacts"]), 1)
        self.assertFalse(audit_bad["comparison"]["parity_ok"])

        cmp_same = pdf_core.audit_pdf_layout(str(clean_pdf), reference_path=str(clean_pdf))
        self.assertTrue(cmp_same["comparison"]["parity_ok"])
        self.assertEqual(cmp_same["comparison"]["page_count_delta"], 0)


class McpStdioIntegrationTest(unittest.TestCase):
    def test_mcp_stdio_handshake_and_real_book(self) -> None:
        server_script = str(Path(__file__).resolve().parent / "server.py")
        repo_root = Path(__file__).resolve().parent.parent
        stewart = repo_root / "sample_pdfs" / "sample_book.pdf"

        async def _run() -> None:
            params = StdioServerParameters(command=sys.executable, args=[server_script])
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools_res = await session.list_tools()
                    names = {t.name for t in tools_res.tools}
                    self.assertEqual(
                        names,
                        {
                            "pdf_info",
                            "pdf_toc",
                            "pdf_search",
                            "pdf_read_pages",
                            "pdf_extract",
                            "pdf_edit_pages",
                            "pdf_edit_content",
                            "pdf_locate_exercises",
                            "pdf_layout_audit",
                        },
                    )
                    if stewart.is_file():
                        info_res = await session.call_tool("pdf_info", {"path": str(stewart)})
                        self.assertFalse(info_res.is_error)
                        text_out = info_res.content[0].text
                        self.assertIn("page_count", text_out)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
