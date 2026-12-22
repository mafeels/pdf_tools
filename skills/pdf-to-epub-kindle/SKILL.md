---
name: pdf-to-epub-kindle
description: >-
  Fluxo padrão para converter PDFs em EPUBs otimizados para Kindle e auditar/limpar
  qualquer EPUB existente usando o MCP pdf-kindle-adapter com amostragem de 5% em 5%
  (sem carregar o livro inteiro no contexto).
---

# PDF para EPUB & Limpeza de EPUB para Kindle

Use esta skill sempre que o usuário pedir para converter um PDF (ou capítulos específicos) em EPUB para Kindle, ou para auditar e limpar qualquer arquivo `.epub` mal formatado.

## Regras Obrigatórias

1. **Destino dos arquivos:** salve todos os PDFs recortados e EPUBs gerados/limpos em uma pasta de saída separada dos originais (nunca sobrescreva o PDF/EPUB original).
2. **Economia de tokens:** **nunca** leia um EPUB inteiro nem um PDF longo inteiro no contexto. Use sempre o MCP `pdf-kindle-adapter` (e `pdf-toolbox` para recortes de páginas).
3. **Auditoria obrigatória por amostragem de 5%:** antes de entregar qualquer EPUB ao usuário, execute `audit_epub_quality(epub_path, sample_step_pct=5)` para verificar se há problemas residuais.

## Fluxo 1 — Converter PDF para EPUB (Kindle-grade)

1. **Analisar perfil do PDF:** chame `inspect_pdf_profile(file_path)` (e `extract_toc_and_chapters(file_path)` se precisar localizar capítulos).
2. **Converter para EPUB:** chame `convert_for_kindle(file_path, output_path, strategy="epub_reflow_structured", page_range=...)` (ou `strategy="ocr_to_epub"` para PDFs escaneados).
   - Para livros com múltiplos capítulos extraídos, gráficos/tabelas vetoriais complexos e notas de rodapé acadêmicas, certifique-se de que:
     - Blocos de cada página são ordenados verticalmente `(y0, x0)` antes da extração.
     - Rodapés/cabeçalhos repetidos e números de página soltos são removidos.
     - Parágrafos e itens de lista `<li>` partidos entre páginas são unidos continuamente.
     - Marcadores de fontes simbólicas (`Wingdings`, `ZapfDingbats`, `Symbol`, como `l ...`) são convertidos em `<ul><li>`.
     - Hifens de quebra de linha são removidos preservando hifens reais do português (prefixos como `pré-`, `pós-`, `inter-`, siglas `NTN-B`, e ênclises como `reduziu-se`).
     - Notas de rodapé ficam interativas no padrão EPUB 3 (`epub:type="noteref"` + `<aside epub:type="footnote">`) para pop-up nativo no Kindle.
     - Gráficos, tabelas e organogramas são recortados em PNG (200 DPI) dentro de `<figure>` em vez de virarem texto solto ilegível.
3. **Auditar por amostragem (5%):** chame `audit_epub_quality(output_path, sample_step_pct=5)`.
4. **Corrigir e revalidar:** se a auditoria detectar rodapés vazados, parágrafos iniciando em minúscula, listas quebradas ou hifens soltos, aplique `clean_epub_for_kindle` (ou corrija o edge case diretamente em `mcp-pdf-kindle/` + testes unitários) e rode `audit_epub_quality` novamente até zerar os problemas.

## Fluxo 2 — Limpar qualquer EPUB existente

1. Chame `audit_epub_quality(epub_path, sample_step_pct=5)` para diagnosticar o EPUB sem carregá-lo inteiro.
2. Chame `clean_epub_for_kindle(epub_path, output_path)` para remover números de página/rodapés vazados, unir parágrafos quebrados, converter marcadores quebrados em `<ul><li>`, corrigir hifenização e aplicar CSS confortável para Kindle.
3. Apresente ao usuário o comparativo **Antes vs. Depois** retornado pelo MCP.
