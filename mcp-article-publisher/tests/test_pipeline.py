"""End-to-end offline test for mcp-article-publisher."""

from __future__ import annotations

from pathlib import Path

from mcp_article_publisher.extractor import extract_web_article
from mcp_article_publisher.publisher import render_editorial_pdf, render_kindle_epub


SAMPLE_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head><title>Artigo Teste</title></head>
<body>
<article>
<h1>Política Fiscal e Dívida Pública</h1>
<div class="field--name-body">
  <p>Resumo inicial destacando a sustentabilidade da dívida pública brasileira.</p>
  <p><strong>1. Dinâmica da dívida</strong></p>
  <p>A trajetória da dívida depende dos juros reais e do resultado primário[ 1 ].</p>
  <p>Um superávit estrutural consistente estabiliza a razão dívida/PIB no médio prazo.</p>
  <p>[ 1 ] Nota explicativa de teste sobre a equação da dívida pública.</p>
</div>
</article>
</body>
</html>
"""


def test_extract_pdf_epub_pipeline(tmp_path: Path) -> None:
    json_path = tmp_path / "artigo.json"
    pdf_path = tmp_path / "artigo.pdf"
    epub_path = tmp_path / "artigo.epub"

    s1 = extract_web_article(
        url="https://example.org/artigo-teste",
        output_json_path=str(json_path),
        authors="Autor Teste",
        source_label="Blog Teste",
        sample_step_pct=25,
        raw_html_override=SAMPLE_HTML,
    )
    assert s1["status"] == "success"
    assert s1["footnotes_count"] == 1
    assert s1["stage1_audit"]["total_blocks"] >= 4

    s2 = render_editorial_pdf(str(json_path), str(pdf_path), sample_step_pct=25)
    assert s2["status"] == "success"
    assert pdf_path.exists() and pdf_path.stat().st_size > 1000
    assert s2["stage2_pdf_audit"]["page_count"] >= 1

    s3 = render_kindle_epub(str(json_path), str(epub_path), sample_step_pct=25)
    assert s3["status"] == "success"
    assert epub_path.exists() and epub_path.stat().st_size > 1000
    assert s3["stage3_epub_audit"]["footnotes_count"] == 1
    assert s3["stage3_epub_audit"]["issue_counts"]["starts_lowercase"] == 0


if __name__ == "__main__":
    import tempfile
    from mcp_article_publisher import server

    test_extract_pdf_epub_pipeline(Path(tempfile.mkdtemp()))
    tools = list(server.mcp._tool_manager._tools.keys()) if hasattr(server.mcp, "_tool_manager") else ["loaded OK"]
    print("ALL TESTS PASSED! MCP tools:", tools)

