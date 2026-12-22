"""Unit and MCP stdio integration tests for mcp-pdf-kindle."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
import pymupdf

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from mcp_pdf_kindle.analyzer import (  # noqa: E402
    extract_toc_and_chapters,
    inspect_pdf_profile,
    sample_pdf_content,
)
from mcp_pdf_kindle.builders.epub_builder import build_structured_epub  # noqa: E402
from mcp_pdf_kindle.builders.pdf_builder import (  # noqa: E402
    build_kindle_reflow_pdf,
    build_scan_split_and_crop_pdf,
)


def _create_structured_native_pdf(path: Path) -> None:
    doc = pymupdf.open()
    body_text = (
        "Este é um parágrafo longo de texto corrido sobre economia e política fiscal. " * 12
    )
    for idx in range(1, 6):
        page = doc.new_page(width=595, height=842)
        # Running header at consistent Y
        page.insert_text((72, 40), "Livro de Teste - Cabeçalho Repetitivo", fontsize=9)
        if idx in (1, 3):
            page.insert_text((72, 100), f"Capítulo {1 if idx == 1 else 2}: Introdução", fontsize=20)
            y_start = 150
        else:
            y_start = 100
        page.insert_textbox(pymupdf.Rect(72, y_start, 520, 760), body_text, fontsize=11)
    doc.save(path)
    doc.close()


def _create_math_vector_pdf(path: Path) -> None:
    doc = pymupdf.open()
    for idx in range(1, 5):
        page = doc.new_page(width=595, height=842)
        page.insert_text(
            (80, 100),
            f"Teorema {idx}: ∫ f(x) dx = ∑ a_n, ∀ x ∈ ℝ, ∂u/∂t ≤ ∞, √(x^2 + y^2) ≠ 0",
            fontsize=11,
        )
        # Add dense vector drawings (grid / diagram)
        shape = page.new_shape()
        for k in range(30):
            y = 160 + k * 12
            shape.draw_line(pymupdf.Point(100, y), pymupdf.Point(480, y))
        shape.finish(width=0.5)
        shape.commit()
    doc.save(path)
    doc.close()


def _create_scanned_spread_pdf(path: Path) -> None:
    doc = pymupdf.open()
    for _ in range(2):
        # Create a wide landscape image (1600x1000) with dark borders and two text columns
        img = np.full((1000, 1600, 3), 255, dtype=np.uint8)
        # Dark scanner borders
        img[:40, :] = 15
        img[-40:, :] = 15
        img[:, :40] = 15
        img[:, -40:] = 15

        # Left page content (x: 120..700)
        for y in range(140, 860, 45):
            cv2.putText(
                img,
                "Matriz A = [a_ij] x + y = 0",
                (130, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (10, 10, 10),
                2,
            )
        # Right page content (x: 900..1480)
        for y in range(140, 860, 45):
            cv2.putText(
                img,
                "Teorema de Algebra Linear",
                (910, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (10, 10, 10),
                2,
            )

        ok, png_bytes = cv2.imencode(".png", img)
        assert ok
        page = doc.new_page(width=800, height=500)
        page.insert_image(page.rect, stream=png_bytes.tobytes())

    doc.save(path)
    doc.close()


class TestMcpPdfKindle(unittest.TestCase):
    def test_structured_native_profile_toc_and_epub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "native_book.pdf"
            epub_path = tmp_dir / "out.epub"
            _create_structured_native_pdf(pdf_path)

            profile = inspect_pdf_profile(str(pdf_path), sample_size=5)
            self.assertEqual(profile.document_type, "native_digital")
            self.assertEqual(profile.recommended_strategy, "epub_reflow_structured")
            self.assertGreaterEqual(profile.running_header_count, 1)

            toc = extract_toc_and_chapters(str(pdf_path))
            self.assertEqual(toc.source, "heading_frequency")
            self.assertGreaterEqual(len(toc.chapters), 2)

            res = build_structured_epub(str(pdf_path), str(epub_path))
            self.assertEqual(res.status, "success")
            self.assertTrue(epub_path.exists())
            self.assertGreater(epub_path.stat().st_size, 1000)

    def test_math_vector_pdf_profile_and_reflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "math_book.pdf"
            out_pdf = tmp_dir / "math_kindle.pdf"
            _create_math_vector_pdf(pdf_path)

            profile = inspect_pdf_profile(str(pdf_path), sample_size=4)
            self.assertEqual(profile.document_type, "native_digital")
            self.assertEqual(profile.recommended_strategy, "kindle_reflow_pdf")

            res = build_kindle_reflow_pdf(
                str(pdf_path), str(out_pdf), page_range="1-2", kindle_profile="paperwhite_6_8"
            )
            self.assertEqual(res.pages_processed, 2)
            self.assertEqual(res.output_pages_or_chapters, 2)
            self.assertTrue(out_pdf.exists())

    def test_scanned_spread_profile_and_split_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "scanned_spread.pdf"
            out_pdf = tmp_dir / "scanned_kindle.pdf"
            _create_scanned_spread_pdf(pdf_path)

            profile = inspect_pdf_profile(str(pdf_path), sample_size=2)
            self.assertEqual(profile.document_type, "scanned_image")
            self.assertEqual(profile.layout_type, "two_column_spread")
            self.assertTrue(profile.quality_metrics.has_dark_borders)
            self.assertEqual(profile.recommended_strategy, "scan_split_and_crop_pdf")

            res = build_scan_split_and_crop_pdf(str(pdf_path), str(out_pdf))
            self.assertEqual(res.pages_processed, 2)
            self.assertEqual(res.output_pages_or_chapters, 4)
            self.assertTrue(out_pdf.exists())

    def test_sample_pdf_content_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "sample.pdf"
            _create_structured_native_pdf(pdf_path)
            sample = sample_pdf_content(str(pdf_path), start_page=1, end_page=3, max_chars=200)
            self.assertTrue(sample.truncated)
            self.assertLessEqual(sample.total_chars_returned, 220)

    def test_mcp_stdio_initialize_and_tools_list(self) -> None:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "0.1.0"},
            },
        }
        init_notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        stdin_payload = "\n".join(json.dumps(m) for m in (init_req, init_notif, list_req)) + "\n"

        proc = subprocess.run(
            [sys.executable, "-m", "mcp_pdf_kindle.server"],
            input=stdin_payload,
            text=True,
            capture_output=True,
            cwd=str(ROOT_DIR),
            env={"PYTHONPATH": str(SRC_DIR), "PATH": ""},
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
        tools_resp = next(item for item in lines if item.get("id") == 2)
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        self.assertTrue(
            {
                "inspect_pdf_profile",
                "sample_pdf_content",
                "extract_toc_and_chapters",
                "convert_for_kindle",
                "audit_epub_quality",
                "clean_epub_for_kindle",
                "inspect_epub_toc",
                "extract_epub_chapters",
                "render_latex_math_in_epub",
            }.issubset(tool_names)
        )


if __name__ == "__main__":
    unittest.main()
