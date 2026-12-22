# `mcp-book-cover`

Servidor MCP para:
1. Extrair metadados de capa (título, autor, **tradutor**, **editora**, ISBN e matéria) de PDFs e EPUBs.
2. Buscar obras em domínio público / CC0 (Cleveland Museum of Art, Wikimedia Commons, Openverse) para compor capas editoriais no **estilo Routledge Handbook** com **cor por matéria** e legenda discreta (`Capa gerada por IA para acervo pessoal`).
3. Buscar e baixar capas oficiais da internet (Open Library e Google Books) para comparação direta antes de aplicar no Calibre.
4. Aplicar a capa escolhida no Calibre (`calibredb set_metadata --cover`).

## Paleta por Matéria
- `economia` → `#DC1E35` (Vermelho Routledge)
- `matematica` → `#1B5E8A` (Azul Petróleo)
- `dataviz` → `#1E6B52` (Verde Esmeralda)
- `historia` → `#B86B11` (Ocre)
- `negocios` → `#4A3F7A` (Índigo)
- `midialogia` → `#9E2A5B` (Vinho)
