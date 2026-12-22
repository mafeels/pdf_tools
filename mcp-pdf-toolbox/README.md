# `pdf-toolbox` MCP Server

Servidor MCP (Model Context Protocol) em Python (`mcp` + `pymupdf`) projetado para **economizar tokens** ao consultar, recortar, editar e reeditar PDFs longos no Antigravity.

Aceita tanto caminhos do **Windows** (`C:\Users\...`) quanto do **WSL/Linux** (`/mnt/c/...`).

---

## Ferramentas Disponíveis

1. **`pdf_info(path)`**: Retorna contagem de páginas, tamanho em MB, metadados, número de entradas no sumário e se o PDF parece escaneado (sem carregar o texto do livro).
2. **`pdf_toc(path, max_depth=3, max_entries=200)`**: Lista os marcadores/sumário embutido do PDF com os números de página.
3. **`pdf_search(path, query, case_sensitive=False, regex=False, start_page=1, end_page=None, max_results=30, context_chars=100)`**: Busca texto ou expressão regular e devolve apenas as páginas encontradas com trechos curtos ao redor.
4. **`pdf_read_pages(path, pages="1-5", max_pages=15, max_chars=18000)`**: Extrai texto apenas do intervalo de páginas solicitado (com limite de segurança de páginas e caracteres).
5. **`pdf_extract(source_path, pages, output_path=None, format="pdf", dpi=150)`**: Recorta páginas específicas para um **mini-PDF** ou imagens **PNG** (ideal para páginas com fórmulas matemáticas ou gráficos antes de inspecionar visualmente com `read_file`).
6. **`pdf_edit_pages(operation, paths, output_path=None, pages=None, angle=90)`**: Edição estrutural de páginas:
   - `merge`: junta múltiplos PDFs (suporta seleção por arquivo com `arquivo.pdf::1-3`).
   - `delete`: remove páginas específicas.
   - `reorder`: reordena/duplica páginas (ex.: `"3,1,2,4-10"`).
   - `rotate`: rotaciona páginas em múltiplos de 90°.
7. **`pdf_edit_content(path, action, ...)`**: Edição de conteúdo e metadados:
   - `add_text`: insere texto em coordenadas `(x, y)`.
   - `highlight`: destaca ocorrências de um termo no PDF.
   - `replace_text`: substitui texto via redação + reinserção.
   - `set_metadata`: altera `title`, `author`, `subject`, `keywords`.
   - `set_toc`: cria ou substitui o sumário (bookmarks) do PDF.

---

## Como Ativar Globalmente no Antigravity

Adicione a configuração abaixo no arquivo global `mcp_config.json` (ou via menu **... > MCP Servers** no Antigravity):

```json
{
  "mcpServers": {
    "pdf-toolbox": {
      "command": "wsl.exe",
      "args": [
        "-d",
        "Ubuntu",
        "-e",
        "/home/<USER>/.local/share/pdf-toolbox-mcp/.venv/bin/python",
        "/path/to/kindle-calibre-mcps/mcp-pdf-toolbox/server.py"
      ]
    }
  }
}
```

> **Dica:** Se no futuro você mover a pasta `mcp_pdf_toolbox` para outro local fora deste repositório, basta atualizar o último argumento em `"args"`.

---

## Testes

No terminal Ubuntu (WSL):

```bash
/home/<USER>/.local/share/pdf-toolbox-mcp/.venv/bin/python -m unittest discover -s /path/to/kindle-calibre-mcps/mcp-pdf-toolbox -p "test_*.py" -v
```
