# Kindle / Calibre / PDF MCPs

MCP servers for PDF → EPUB/Kindle conversion, EPUB audit/cleanup, Calibre library & Kindle USB sync, book covers, web-article publishing and PDF utilities.
Servidores MCP para converter PDF → EPUB/Kindle, auditar EPUBs, gerenciar Calibre/Kindle, gerar capas, publicar artigos e manipular PDFs.

| Folder | Server name | System deps |
|---|---|---|
| `mcp-pdf-kindle` | `pdf-kindle-adapter` | tesseract |
| `mcp-calibre` | `calibre-library` | Calibre CLI |
| `mcp-book-cover` | `book-cover` | WeasyPrint libs (Cairo/Pango) |
| `mcp-article-publisher` | `article-publisher` | WeasyPrint libs |
| `mcp-pdf-toolbox` | `pdf-toolbox` | none (Python ≥ 3.11) |

`skills/` holds optional agent skills (workflows).

## Install (each MCP)
```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ./mcp-calibre                    # repeat per folder
```
(`mcp-pdf-toolbox`: `pip install mcp pymupdf`.)

## Configure
Copy `examples/mcp_config.linux-macos.json` (or `windows-wsl`) into your MCP client config and fix the paths.

Env vars: `CALIBRE_LIBRARY_PATH`, `CALIBRE_CONFIG_JSON`, `CALIBRE_BIN_DIR`.
Default Kindle-sync tag: `kindle-sync`.

## Tests
`pytest` inside each folder (`python -m unittest` for `mcp-pdf-toolbox`).
