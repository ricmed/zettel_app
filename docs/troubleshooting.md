# Solução de problemas

[← Voltar ao README](../README.md)

Sintomas comuns e como sair deles. Antes de qualquer coisa, rode o diagnóstico:

```bash
python -m zettel doctor
python -m zettel status
```

O `doctor` valida configuração, dependências, disponibilidade de FTS5, cobertura de capítulos e drift do espaço de embedding. O `status` mostra o funil do pipeline e alerta sobre chunking incompleto.

---

## "Docling não instalado"

Docling é obrigatório para harvest de PDF — não há extrator alternativo ([ADR-012](adrs/generated/HARVEST/ADR-012-docling-pdf-extraction-pymupdf-fallback.md); o PyMuPDF foi removido por licenciamento AGPL-3.0). A falha é intencionalmente ruidosa (`harvester.extract.PdfExtractionError`), sem degradação silenciosa para texto puro.

```bash
uv sync --extra cpu      # ou --extra cu126 com GPU NVIDIA
```

---

## "Sem API key para embeddings Gemini" / `init` sem índice vetorial

O embedding padrão é Gemini (`embedding.provider: gemini`) e precisa de `GOOGLE_API_KEY` (ou `GEMINI_API_KEY`) no `.env`. Sem a chave, o `init` cria o vault e o SQLite, avisa e pula o Chroma, e os comandos que buscam ou indexam param com essa mensagem. Preencha a chave e rode `python -m zettel init` de novo. Para não depender do Google, troque o `embedding` no `config.yaml` (Ollama local não pede chave) e rode `zettel reindex --force`. Veja [configuração](configuracao.md).

---

## `doctor` marca `LLM <fase>` como FALHA

A linha nomeia a variável que falta (`anthropic / claude-haiku-5-5: falta ANTHROPIC_API_KEY no .env`). O `config.yaml` padrão usa quatro provedores; a tabela de fases e chaves está em [instalação](instalacao.md#chaves-de-api). Você pode preencher a chave ou trocar `llm.<fase>.provider` para um provedor cuja chave já existe.

---

## Hash mismatch ao instalar `torch` ou `torchvision`

O índice CUDA às vezes publica a roda sem o sha256 do arquivo, ou troca o arquivo sem mudar a versão. Rode de novo o script de setup: ele atualiza o lock só desses pacotes, grava o hash da roda que o `uv` baixou e tenta o sync outra vez. No passo a passo manual, o equivalente é `uv lock --refresh-package torch --refresh-package torchvision` e, se o `uv.lock` ainda não tiver o hash dessa roda, gravar o sha256 que a mensagem `Computed` mostrou.

## O torch virou CPU (ou baixou CUDA) depois de um `uv run`

O torch é instalado por um extra (`uv sync --extra cpu` ou `--extra cu126`). Um `uv run` **sem** `--no-sync` ressincroniza o ambiente sem o extra e põe no lugar o torch do PyPI: só CPU no Windows, com as bibliotecas CUDA 13 no Linux. Para voltar:

```bash
uv sync --extra cu126    # ou --extra cpu
```

Depois use `uv run --no-sync ...`, ative o `.venv` ou exporte `UV_NO_SYNC=1`. O `doctor` mostra a versão do torch (`+cu126` ou `+cpu`) e se a GPU foi vista.

## Instalei o torch CUDA numa máquina sem GPU

Não quebra nada (`device: auto` cai para CPU), mas ocupa cerca de 2,5 GB. Troque com `uv sync --extra cpu`.

---

## "Nenhum cluster encontrado" no garden

- Você precisa de pelo menos `gardener.min_cluster_size` notas permanentes (padrão: 5)
- Ajuste na execução: `python -m zettel garden --min-cluster-size 3`
- Um cluster ainda precisa de `gardener.min_notes_for_moc` notas para virar MOC

---

## Chunks ficam "pending" após o extract

- Verifique os logs para erros de LLM
- Execute `python -m zettel doctor` para validar dependências
- Verifique se a API key está configurada no `.env`
- Chunks marcados como `failed` voltam para a fila com `python -m zettel retry-failed`

---

## Fonte com pouco conteúdo / conceitos "sumiram" após o harvest

- Harvest interrompido no meio pode deixar só os primeiros capítulos no SQLite, enquanto o texto completo já está em `extracted_text`
- Sintoma: `doctor`/`status` reportam **chunking incompleto**; imagens apontam para `chapter_id` sem chunks
- Recuperação: `python -m zettel rechunk --source-id @Citekey` e depois `extract` + `connect`
- O próximo `harvest` do mesmo arquivo também tenta completar automaticamente

---

## Páginas erradas nas notas (p.NNN não bate com o livro)

- Confira o início do conteúdo com `python -m zettel set-paging --source-id @Citekey --content-start-file N --content-start-book M` (recalcula sem chamar o LLM e renomeia as LIT quando o token `pNNN` muda)
- Se `page_in_file` estiver **vazio** ou deslocado (fonte harvestada com o marcador antigo `<!-- zettel:page-break -->`), o conserto é reprocessar: `zettel harvest` no arquivo original. `zettel rechunk` só reconstrói o mapa se o `extracted_text` já tiver `<!-- zettel:page N -->` para cada página do arquivo.
- Markdown nativo **não tem páginas** — o localizador é o `section_path`. Dígitos soltos no texto não viram página
- Detalhes do modelo de paginação: [pipeline.md](pipeline.md#paginacao-arquivo-vs-impressa)

---

## ZTL sem seção Figuras

- Figuras dependem de `relevant_image_ids` no candidato (Prompt 1) ou do **fallback** (path `90_Assets/...` presente no texto do chunk). Descrição que termina em `Conteudo: nenhum` não entra, nem pelo fallback nem por id citado; sem essa linha, ou com `Conteudo: conceitual`, a figura segue. A legenda visível omite a linha `Conteudo:`
- Se a imagem está em outro capítulo/chunk, o fallback não a anexa — o LLM precisa marcá-la via `{images_context}` do mesmo capítulo
- Na LIT, a explicação fica na primeira ocorrência do embed no trecho (`auto-image-caption`); `## Imagens Relacionadas` não repete esse path. Imagem do capítulo que não está no trecho continua só na seção
- Confira o bloco `## Imagens` da LIT e se o asset tem `status: described`
- Imagens com falha de descrição voltam para a fila com `python -m zettel retry-failed --assets`

---

## Poucos candidatos aprovados após o extract

- O sistema filtra candidatos por qualidade. Verifique os logs por mensagens de "candidatos rejeitados"
- Ajuste os thresholds em `config/config.yaml` na seção `extraction:`:
  - `min_relevance_score: 2` para ser mais permissivo (padrão: 3)
  - `min_thesis_words: 3` para aceitar teses mais curtas
  - `min_definition_words: 5` para aceitar definições mais curtas
  - `require_anchor_quote: false` para não exigir citação-âncora

---

## Muitos (ou poucos) drafts na fila do review

Os cortes de confiança são **heurísticas iniciais** ([ADR-017](adrs/generated/REVIEW/ADR-017-confidence-band-hitl-approval-gate.md)), não calibração empírica:

- `literature_review.auto_approve_min_confidence` no YAML define a faixa alta
- O corte "baixíssima" (`0.4`) vive em `review.py`

Monitore o volume por faixa após harvest/extract. Se a carga do operador ficar desbalanceada, proponha ajuste via issue (ver [RUNBOOK](adrs/RUNBOOK.md)) em vez de mudar o número em silêncio.

---

## MOCs sendo rejeitados

- Se `strict_topics: true`, MOCs cujo `topic` não casa com uma **categoria** de `config/moc_topics.yaml` serão rejeitados
- Verifique os logs por "MOC rejeitado: topico ... fora da lista"
- Opções:
  - Adicione/ajuste a categoria em `config/moc_topics.yaml`
  - Use `strict_topics: false` para aprovar todos os tópicos (com aviso no log)
  - Confirme que `gardener.topics_path` aponta para o YAML correto
- Depois de mudar `category_label_template` ou a taxonomia, os MOCs existentes ficam desalinhados: `zettel garden --recreate`

---

## MOCs duplicados

- O sistema detecta MOCs existentes com o mesmo tópico e atualiza incrementalmente em vez de criar duplicados
- Se ainda houver duplicatas de execuções anteriores, remova manualmente os MOCs duplicados do vault e do StateDB
- Verifique os logs por "MOC existente para topico" para confirmar que o update incremental está funcionando

---

## `garden --hubs` não gera nada

- O pipeline hub depende do **grafo populado**: rode `connect` e, se você escreve notas à mão, `sync-manual --rebuild-graph`
- Arestas de LLM nascem **propostas** e só viram caminho depois de aceitas em `zettel links` (ou `/review?queue=links`). Com `gardener.proposed_edge_factor: 0`, um grafo não revisado tem só `corroborates` e arestas manuais, e quase nenhum hub passa de `min_neighbors`; o relatório e o `zettel doctor` avisam. Com o fator padrão (0,5), as propostas contam pela metade; abaixo de `min_neighbor_weight / peso da relação` (0,3 / 0,8 para `supports`), um vizinho só por aresta proposta é descartado
- `hub_mocs.min_neighbors` (padrão 8) descarta hubs com vizinhança pequena
- No modo `percentile`, `hub_percentile: 0.90` só considera o top 10% por grau ponderado — em vaults pequenos, o modo `absolute` com `min_weighted_degree` menor tende a funcionar melhor

---

## `ask` responde "não encontrei evidência"

Isso é comportamento **projetado**: se nenhuma nota passa do piso de relevância, o LLM nem é chamado. Para entender o porquê:

```bash
python -m zettel ask "sua pergunta" --show-context
```

A tabela mostra similaridade, rank BM25, salto no grafo e o **motivo exato** da decisão de cada candidato, junto com os parâmetros de recuperação usados. Se o piso estiver alto demais para o seu corpus, ajuste `retrieval.relevance_floor.min_vector_similarity` — veja [recuperacao.md](recuperacao.md#piso-de-relevancia-absoluto).

---

## Busca híbrida degradada para vetorial

O sistema avisa e cai para busca vetorial pura quando o SQLite não tem FTS5. Confirme com `zettel doctor`. Depois de resolver, rode `zettel reindex` para reconstruir `fts_notes`/`fts_chunks`.

---

## Erros de Unicode no console (Windows)

O console em cp1252 quebra com setas e caracteres especiais. Por isso as strings de ajuda da CLI evitam esses caracteres — se você editar prompts ou textos da CLI, mantenha a mesma disciplina.

---

## Depois de trocar o modelo de embedding a busca piorou

Espaço vetorial novo exige recalibração:

- `retrieval.relevance_floor.min_vector_similarity`
- `linking.dedupe_threshold` e `harvest.duplicate_chunk_threshold`

E confirme que o `reindex --force` de fato rodou (o CLI aplica automaticamente ao detectar drift). Detalhes em [configuracao.md](configuracao.md#trocar-o-modelo-de-embedding).

---

## MCP no Grok Bot: "Invalid OAuth error response" ou "não ofereceu um link de login"

O Zettel autentica em `/mcp` apenas com Bearer token estático (`ZETTEL_MCP_TOKEN`) e **não implementa OAuth** (`/.well-known/oauth-*`). Clientes cuja opção **HTTPS remoto** espera OAuth (como o Grok Bot) recebem HTML `404` nas rotas `/.well-known/oauth-*` ou reclamam da falta de link de login mesmo quando `POST /mcp` responde `200 OK`.

- No servidor (ex.: variáveis do Coolify ou `.env`), `ZETTEL_MCP_TOKEN` deve conter **apenas o token puro**, sem a palavra `Bearer`.
- No Grok Bot, cadastre o conector com **Transporte: Comando** usando `mcp-remote`:

```bash
bash -c 'exec npx -y mcp-remote https://<domínio>/mcp --transport http-only --header "Authorization:Bearer <ZETTEL_MCP_TOKEN>"'
```

Mais detalhes sobre endpoints, cabeçalhos e interruptores do bot em [interface-web.md](interface-web.md#mcp).

---

## Ver também

- [Operação](operacao.md) — reconstrução e remoção de dados
- [Comandos](cli.md) — flags de cada comando citado aqui
- [RUNBOOK dos ADRs](adrs/RUNBOOK.md) — procedimentos operacionais e critérios de ajuste
