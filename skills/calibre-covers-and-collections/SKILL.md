---
name: calibre-covers-and-collections
description: >-
  Fluxo padrão para unificar recortes EPUB de uma mesma matéria em uma coletânea
  única para Kindle/Calibre com sumário digital clicável e para gerar capas estilo
  Routledge (cor por matéria, editora interna, autor e tradutor) comparando com
  capas oficiais da internet via MCP book-cover.
---

# Coletâneas EPUB, Sumário Digital e Capas Estilo Routledge no Calibre

Use esta skill quando o usuário pedir para juntar EPUBs de estudo, adaptar livros extensos de Matemática para Kindle, organizar o Calibre ou criar/trocar capas de livros.

## Fluxo 1 — Consolidar EPUBs e Garantir Sumário Digital no Kindle

1. **Propor ordem antes de executar:** liste todos os EPUBs existentes da matéria e sugira uma ordem didática por Partes. **Aguarde aprovação do usuário.**
2. **Unificar preservando recursos e sumário digital:** mantenha os arquivos de cada obra em subpastas prefixadas dentro do EPUB3 (evitando colisão de imagens/CSS), gere divisórias de Parte e **sumário digital hierárquico completo** (`nav.xhtml` + `toc.ncx` referenciado em `<spine toc="ncx">`) para funcionar no menu *"Ir para → Sumário"* do Kindle. Salve em uma pasta de saída separada dos originais.
3. **Livros de Matemática em PDF 6" ou EPUB:** ao adaptar livros extensos de Matemática com `convert_for_kindle`, garanta que os *bookmarks* (outline) originais sejam preservados e remapeados para as páginas fatiadas (`digital TOC entries > 0`) e, em EPUBs, que `nav.xhtml` + `toc.ncx` estejam preenchidos.
4. **Auditar (5% em 5%):** execute `audit_epub_quality(epub_path, sample_step_pct=5)` via `pdf-kindle-adapter` e confirme `digital_toc.kindle_toc_ready == true` (`missing_digital_toc == 0`).
5. **Atualizar Calibre:** adicione o EPUB único (`auto_enrich=False`), converta/anexe `AZW3` para Kindle, garanta a tag **`kindle-sync`** em todos os livros pertencentes ao acervo de leitura e remova os recortes individuais antigos (mantendo os livros completos).

## Fluxo 3 — Controle de Versão e Sincronização Calibre ↔ Kindle (`calibre-library` MCP)

- **Dispositivo:** Kindle (exemplo: Paperwhite 6", perfil `kindle_pw3`), monta via USB tradicional como unidade (ex.: `X:\`, pasta `documents`).
- **Tag padrão do acervo de leitura:** `kindle-sync` (permite separar os livros ativos do acervo do restante do acervo pessoal vindo do Kindle).
- **Auditoria por hash SHA-256 (com o Kindle conectado via USB):**
  1. Chame `calibre_kindle_sync_diff(tag="kindle-sync")` para comparar o hash real dos arquivos no Calibre contra os arquivos sem DRM no Kindle (`documents/`), identificando:
     - `up_to_date` (idênticos por SHA-256);
     - `outdated_on_kindle` (mesmo livro, mas versão antiga no Kindle — ex.: sem sumário digital ou capa antiga);
     - `missing_on_kindle` (novos no Calibre);
     - `orphans_on_kindle` (arquivos sem DRM no Kindle que já foram removidos do Calibre).
  2. Mostre o diff ao usuário e só execute `calibre_kindle_sync_apply(..., dry_run=False)` após confirmação (especialmente se `delete_orphans=True`).

## Fluxo 2 — Capas Estilo Routledge vs. Capa Original (`book-cover` MCP)

1. **Extrair metadados reais do livro:** chame `cover_extract_metadata(file_path)` para obter título, autor(es), **tradutor(es)**, **editora interna**, ISBN e cor da matéria:
   - Economia / Política Fiscal: `#DC1E35`
   - Matemática / Cálculo / Álgebra Linear: `#1B5E8A`
   - Ciência de Dados / Dataviz: `#1E6B52`
   - História / Filosofia / Ciências Sociais: `#B86B11`
   - Negócios / Estratégia: `#4A3F7A`
   - Midialogia / Comunicação / Artes: `#9E2A5B`
2. **Buscar opções visuais em paralelo:**
   - `cover_search_internet(title, author, isbn)` — baixa capas oficiais da internet para comparação.
   - `cover_search_open_art(query)` — busca arte em domínio público / CC0 (Openverse, Cleveland Museum of Art, Wikimedia Commons) compatível com o tema.
3. **Renderizar capa Routledge (1600×2400):** chame `cover_render_routledge(...)` com:
   - `publisher` = editora interna do livro (nunca "Routledge")
   - `authors` + `translator` (quando houver)
   - `subject` (define a cor do bloco superior esquerdo)
   - `disclaimer="Capa gerada por IA para acervo pessoal"`
4. **Apresentar ao usuário para escolha:** mostre a capa gerada e a(s) capa(s) da internet lado a lado. Só chame `cover_apply_to_calibre(book_id, cover_path)` após o usuário escolher qual prefere (mantendo a capa original quando o usuário preferir, como em *Dívida Pública*).
