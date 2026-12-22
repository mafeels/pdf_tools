# Kindle / Calibre / PDF MCPs

🇧🇷 Português | [🇬🇧 English](#english)

Servidores MCP para converter PDF → EPUB/Kindle, auditar e limpar EPUBs, gerenciar a biblioteca Calibre e a sincronização USB com o Kindle, gerar capas, publicar artigos da web e manipular PDFs.

| Pasta | Nome do servidor | Dependências do sistema |
|---|---|---|
| `mcp-pdf-kindle` | `pdf-kindle-adapter` | tesseract |
| `mcp-calibre` | `calibre-library` | Calibre CLI |
| `mcp-book-cover` | `book-cover` | Libs do WeasyPrint (Cairo/Pango) |
| `mcp-article-publisher` | `article-publisher` | Libs do WeasyPrint |
| `mcp-pdf-toolbox` | `pdf-toolbox` | nenhuma (Python ≥ 3.11) |

`skills/` contém skills opcionais para agentes (fluxos de trabalho).

## Instalação (cada MCP)
```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ./mcp-calibre                    # repita para cada pasta
```
(`mcp-pdf-toolbox`: `pip install mcp pymupdf`.)

## Configuração
Copie `examples/mcp_config.linux-macos.json` (ou `windows-wsl`) para a configuração MCP do seu cliente e ajuste os caminhos.

Variáveis de ambiente: `CALIBRE_LIBRARY_PATH`, `CALIBRE_CONFIG_JSON`, `CALIBRE_BIN_DIR`.
Tag padrão de sincronização com o Kindle: `kindle-sync`.

## Testes
`pytest` dentro de cada pasta (`python -m unittest` para `mcp-pdf-toolbox`).

---

<a name="english"></a>
# Kindle / Calibre / PDF MCPs (English)

MCP servers for PDF → EPUB/Kindle conversion, EPUB audit/cleanup, Calibre library & Kindle USB sync, book covers, web-article publishing and PDF utilities.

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
