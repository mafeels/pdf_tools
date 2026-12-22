# `mcp-pdf-kindle` (`pdf-kindle-adapter`)

Servidor MCP em Python (WSL/Ubuntu) para análise estatística de PDFs heterogêneos (nativos digitais, matemática vetorial e livros digitalizados/escaneados) e adaptação otimizada para leitura no Kindle (`.epub` ou `.pdf` recortado/dividido), **sem carregar o texto integral no contexto do LLM**.

## Ferramentas Expostas

1. `inspect_pdf_profile(file_path, sample_size=15)` — Amostragem estratificada (início, intervalos regulares e fim) com diagnóstico de tipo (`native_digital`, `scanned_image`, `hybrid_broken_ocr`), layout (`single_column`, `two_column_spread`, `multi_column_academic`), métricas de qualidade/densidade matemática e estratégia recomendada.
2. `sample_pdf_content(file_path, start_page, end_page, max_chars=2000, run_ocr_if_scanned=False)` — Inspeção pontual de páginas com limite rígido de caracteres.
3. `extract_toc_and_chapters(file_path)` — Extrai capítulos via bookmarks nativos ou inferência por frequência tipográfica de títulos.
4. `convert_for_kindle(file_path, output_path, strategy, page_range=None, kindle_profile="paperwhite_6_8", options=None)` — Executa localmente a conversão (`epub_reflow_structured`, `kindle_reflow_pdf`, `scan_split_and_crop_pdf`, `ocr_to_epub`).

## Instalação no WSL (Ubuntu)

```bash
uv venv /home/<USER>/.local/share/mcp-pdf-kindle/.venv --python 3.11
uv pip install --python /home/<USER>/.local/share/mcp-pdf-kindle/.venv/bin/python -e /path/to/kindle-calibre-mcps/mcp-pdf-kindle
```

Para usar a estratégia `ocr_to_epub` ou `run_ocr_if_scanned=True`, instale o Tesseract no Ubuntu:

```bash
sudo apt update && sudo apt install -y tesseract-ocr tesseract-ocr-por
```

## Registro no `mcp_config.json`

```json
"pdf-kindle-adapter": {
  "command": "wsl.exe",
  "args": [
    "-d",
    "Ubuntu",
    "-e",
    "/home/<USER>/.local/share/mcp-pdf-kindle/.venv/bin/python",
    "-m",
    "mcp_pdf_kindle.server"
  ]
}
```
