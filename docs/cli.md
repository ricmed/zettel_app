# Referência de comandos (CLI)

[← Voltar ao README](../README.md)

Todos os comandos do `zettel`, com as flags reais do pacote [`zettel/cli/`](../zettel/cli/) e o que cada uma faz. A CLI é construída com Typer + Rich ([ADR-026](adrs/generated/CLI/ADR-026-typer-rich-cli-framework.md)) e está organizada em módulos por fase do pipeline ([ADR-032](adrs/generated/CLI/ADR-032-cli-as-python-package.md)).

Os exemplos usam `python -m zettel ...`; prefixe com `uv run --no-sync` se o ambiente não estiver ativado.

Um comando que altera dados (harvest, extract, review, connect, garden, sync-manual, reindex, backup, restore e afins) toma a trava `data/zettel.lock`, a mesma da interface web. Se outro comando ou um job da web estiver rodando, ele sai com código 1 e diz quem está com a trava. Os comandos de leitura (`status`, `doctor`, `ask`, `catalog`, `article`, `skill`, `manuscript`, os dumps) não precisam dela.

---

## Fluxo básico

```bash
# 1. Coloque arquivos PDF ou Markdown em data/inbox/
cp meu_artigo.pdf data/inbox/

# 2. Execute o pipeline completo
python -m zettel run-all

# 3. Abra o vault no Obsidian
#    Aponte para a pasta ./vault
```

O `run-all` encadeia `harvest → extract → review → summarize → connect → garden`. Em uso diário é comum rodar fase a fase, porque o `review` é um portão humano.

---

## Índice

| Comando | O que faz |
|---|---|
| [`init`](#init) | Cria a estrutura do vault e das bases; sem `--reset`, recria do banco os `.md` que faltam |
| [`harvest`](#harvest) | Escaneia o inbox, extrai texto, cria SRC + índice LIT + chunks |
| [`set-paging`](#set-paging) | Corrige a paginação de uma fonte já harvestada |
| [`rechunk`](#rechunk) | Re-chunka a partir do texto já extraído |
| [`extract`](#extract) | Prompt 1: gera drafts de LIT granular |
| [`review`](#review) | Aprova/rejeita os drafts (portão humano) |
| [`summarize`](#summarize) | Resume cada capítulo e o material como um todo |
| [`purge-rejected`](#purge-rejected) | Apaga definitivamente os chunks rejeitados |
| [`connect`](#connect) | Prompt 2: gera notas permanentes (ZTL) |
| [`reconnect`](#reconnect) | Refaz as arestas de LLM de notas ja escritas |
| [`garden`](#garden) | Clusteriza notas e gera/atualiza MOCs |
| [`ask`](#ask) | QA sobre o vault com recuperação híbrida |
| [`catalog`](#catalog) | Quais fontes tratam de um assunto, e em que capítulos |
| [`article`](#article) | Artigo longo a partir do vault (LangGraph) |
| [`skill`](#skill) | Exporta um recorte aprovado como Agent Skill plana |
| [`manuscript`](#manuscript) | Exporta uma Mesa como manuscrito (DOCX, Markdown com figuras, canvas) |
| [`new-note`](#new-note) | Scaffold de notas manuais |
| [`sync-manual`](#sync-manual) | Adota notas escritas à mão no Obsidian |
| [`suggest-links`](#suggest-links) | Sugere conexões numa ZTL sem reescrever o texto |
| [`obsidian-templates`](#obsidian-templates) | Gera os templates do Obsidian (Templater) em `99_Templates/` |
| [`obsidian-setup`](#obsidian-setup) | Templates + plugin Templater + configuração do `.obsidian/` (o que o `init` faz) |
| [`delete-source`](#delete-source) | Remove uma fonte por completo (irreversível) |
| [`dump-chunks`](#dump-chunks) | Exporta os chunks persistidos como markdown |
| [`dump-extraction`](#dump-extraction) | Exporta o Markdown extraído |
| [`reindex`](#reindex) | Reconstrói o ChromaDB a partir do SQLite |
| [`rebuild`](#rebuild) | Reconstrói o vault (`.md`) e/ou o Chroma |
| [`backup`](#backup) | Grava um `.zettelbak` cifrado do acervo |
| [`restore`](#restore) | Restaura um `.zettelbak` neste acervo |
| [`retry-failed`](#retry-failed) | Reprocessa chunks/imagens com falha, ou chunks `rejected` do extract (`--rejected`) |
| [`status`](#status) | Estatísticas do pipeline |
| [`doctor`](#doctor) | Diagnóstico de configuração e dependências |
| [`db-report`](#db-report) | Tamanho e conteúdo de `state.db` e Chroma |
| [`db-sync`](#db-sync) | Época do banco e adoção de um snapshot (`--seed-from`) |
| [`run-all`](#run-all) | Pipeline completo |

Todos aceitam `--config` / `-c` para apontar um YAML alternativo.

---

## `init`

```bash
# Cria as pastas do vault que faltam e prepara o Obsidian (templates + Templater,
# obsidian.setup_on_init). Nunca apaga notas nem .obsidian/
python -m zettel init

# Apaga State DB, ChromaDB, cache e as notas origin: pipeline do vault (pede confirmacao).
# Notas manuais, .obsidian/ e 90_Assets/ ficam; depois rode sync-manual
python -m zettel init --reset

# Overrides de caminho sem editar o YAML
python -m zettel init --vault /outro/vault --inbox /outro/inbox
```

| Flag | Efeito |
|---|---|
| `--reset` | Apaga **e** recria State DB, ChromaDB e cache, e remove do vault só as notas `origin: pipeline`/`hub_pipeline`. Pede confirmação. |
| `--vault` | Override do `vault_path` desta execução. |
| `--inbox` | Override do `inbox_path` desta execução. |

Sem `--reset`, o `init` recria os `.md` que o banco tem e o disco não tem (notas, fichas, Mesas). Se gravar algum, imprime `{n} arquivo(s) recriado(s) a partir do banco.`

`--reset` apaga o banco. A confirmação e o painel dizem: `As linhas das notas manuais somem com o banco. 'zettel backup' e o que as traz de volta.` Os arquivos manuais ficam; `zettel sync-manual` os readota. As notas `origin: pipeline` e `hub_pipeline` saem do vault.

---

## `harvest`

Escaneia `data/inbox/`, extrai o texto (Docling para PDF, parser nativo para Markdown), infere metadados bibliográficos ABNT, resolve a paginação, cria a **SRC** e o **índice LIT**, e grava os chunks. Detalhes em [pipeline.md](pipeline.md#fase-1--harvest-coleta).

```bash
python -m zettel harvest
python -m zettel harvest --yes --skip-biblio
# --yes aplica a heuristica de paginacao (sem prompt): cap. 1, cabecalho/rodape, ou pages: 200-210
python -m zettel harvest --yes --skip-biblio --skip-paging
# --skip-paging forca arquivo p.1 = impressa p.1 (nao detecta miolo/revista)
python -m zettel harvest --content-start-file 35 --content-start-book 10
# livro: arquivo p.35 = impressa p.10; paginas anteriores nao geram chunks
python -m zettel harvest --content-start-file 1 --content-start-book 200
# artigo de revista: PDF comeca em p.1, numero impresso na revista e 200
python -m zettel harvest --skip-duplicates          # nunca reprocessa suspeitos
python -m zettel harvest --force                    # sempre trata suspeito como fonte nova
python -m zettel harvest --dump-chunks
python -m zettel harvest --dump-chunks --dump-dir ./tmp/chunks
python -m zettel harvest --dump-extraction
python -m zettel harvest --dump-extraction --dump-extraction-dir ./tmp/extraction
```

| Flag | Efeito |
|---|---|
| `--yes` / `-y` | Não-interativo: usa `harvest.non_interactive_duplicate_action` da config para duplicatas, aplica a heurística de paginação em silêncio e confirma reprocessamento se o embedding mudou. |
| `--skip-duplicates` | Não-interativo: **sempre pula** arquivos com suspeita de duplicidade. |
| `--force` | Não-interativo: **sempre trata** o arquivo suspeito como fonte nova. Mutuamente exclusivo com `--skip-duplicates`. |
| `--skip-biblio` | Segue com metadados bibliográficos incompletos (com aviso) em vez de pular o arquivo. |
| `--content-start-file N` | Página do **arquivo PDF** (1-based) onde o conteúdo começa. Ganha de qualquer heurística. |
| `--content-start-book M` | Número **impresso** nessa primeira página de conteúdo (default 1). |
| `--skip-paging` | Não detecta paginação: arquivo p.1 = impressa p.1. |
| `--dump-chunks` | Grava um markdown por fonte com os chunks persistidos (texto + paginação + `section_path` + overlap). |
| `--dump-dir DIR` | Diretório do dump de chunks (implica `--dump-chunks`; default `data/cache/chunk-dumps/`). |
| `--dump-extraction` | Grava o Markdown extraído assim que ele é persistido (antes dos embeddings). |
| `--dump-extraction-dir DIR` | Diretório do dump de extração (implica `--dump-extraction`; default `data/cache/extraction-dumps/`). |

---

## `set-paging`

Corrige a paginação de uma fonte **já harvestada** sem re-chamar o LLM e sem regravar o embedding. Renomeia as LIT granulares quando o token `pNNN` muda e reescreve, nas ZTL, o wikilink, a linha de página e o bloco `auto-evidence`. Só vale para PDF: uma fonte em Markdown não tem páginas (o localizador é o caminho de seções) e o comando recusa com código de saída 1.

```bash
python -m zettel set-paging --source-id @Citekey --from-pdf
python -m zettel set-paging --source-id @Citekey --content-start-file 35 --content-start-book 10
python -m zettel set-paging --source-id @Citekey --content-start-file 1 --content-start-book 200 --drop-before-start
```

| Flag | Efeito |
|---|---|
| `--source-id` (obrigatória) | Fonte a corrigir (ex.: `@Citekey`). |
| `--from-pdf` | Lê a página impressa na camada de texto do PDF e grava o mapa. Mantém o início de conteúdo já confirmado. |
| `--content-start-file` | Página do arquivo onde o conteúdo começa. Obrigatória sem `--from-pdf`. |
| `--content-start-book` | Número impresso nessa página (default `1` no modo linear). |
| `--drop-before-start` | Também remove chunks `awaiting_review`/aprovados anteriores ao início (por padrão só os `pending` são descartados). |
| `--yes` / `-y` | Confirma reprocessamento de embedding, se necessário. |

Sem `--from-pdf`, o par arquivo/impressa recalcula o deslocamento linear e apaga um mapa já gravado.

---

## `rechunk`

Re-aplica a configuração de chunking atual a partir do **texto extraído persistido**, sem reprocessar o arquivo original. Também completa harvest interrompido e re-resolve o `chapter_id` das imagens.

```bash
python -m zettel rechunk --all
python -m zettel rechunk --source-id @AutorAnoTitulo
python -m zettel rechunk --source-id @AutorAnoTitulo --dump-chunks
python -m zettel rechunk --all --dump-chunks --dump-dir ./tmp/chunks
```

Exige `--source-id` **ou** `--all`. Fontes sem texto extraído persistido são puladas (com aviso) — nesse caso é preciso reprocessar o arquivo original via `harvest`.

---

## `extract`

Processa cada chunk `pending` com o **Prompt 1** e escreve um draft de LIT granular em `00_Inbox/Review/{Citekey}/`. Também descreve as imagens pendentes com o modelo de visão.

```bash
python -m zettel extract
python -m zettel extract --auto-approve   # aprova drafts com confianca >= limiar
```

| Flag | Efeito |
|---|---|
| `--auto-approve` | Promove automaticamente drafts com `review_confidence >= literature_review.auto_approve_min_confidence`. |
| `--yes` / `-y` | Confirma o pré-voo de custo e o reprocessamento se o embedding mudou. |

> **Pré-voo de custo.** Antes de gastar LLM, o comando mostra um painel (modelo da fase, itens, tokens estimados, custo USD) e pede confirmação. `--yes` ou stdin sem TTY seguem direto; recusar aborta com código 1 **antes** de qualquer chamada. A entrada usa o prompt preenchido (few-shots inclusos). A saída usa a média das execuções anteriores da fase, quando houver. Cache SQLite, cache do provedor e thinking não entram, então o número não é um teto ([ADR-037](adrs/generated/CLI/ADR-037-llm-cost-preflight-estimate.md)).

---

## `review`

Portão humano de aprovação seletiva. Obrigatório antes do `connect`, salvo auto-approve.

```bash
python -m zettel review
# Interativo: relatorio por faixa de confianca; toda acao volta ao menu.
# Enter no menu e `r` (um a um); Enter no cartao e `p` (pular). `a` pede
# confirmacao com a contagem. d=reprovar (t=todos / b=baixissima / m=media /
# h=alta, com confirmacao), r=um a um (atalhos a/r/p/q), x=rejeitados pelo
# extract (re-extrair), q=sair. A tabela mostra os de menor confianca (e os
# com defeito) primeiro. Possiveis duplicatas: m=manter/d=descartar/p=pular
# Limiar = literature_review.auto_approve_min_confidence (heuristica, ADR-017)
python -m zettel review --yes                      # aprova todos >= limiar (nao-interativo)
python -m zettel review --auto-approve             # idem, mantendo o restante pendente
python -m zettel review --low-confidence-only      # lista so os drafts abaixo do limiar
python -m zettel review --source-id @Citekey       # revisa apenas uma fonte
```

| Flag | Efeito |
|---|---|
| `--source-id` | Filtra os drafts por fonte. |
| `--yes` / `-y` | Não-interativo: aprova todos com confiança ≥ limiar. |
| `--auto-approve` | Aprova automaticamente os drafts ≥ limiar (também desliga o modo interativo). |
| `--low-confidence-only` | Lista apenas os drafts abaixo do limiar. Recusado junto com `--yes` ou `--auto-approve`. |

Fluxo detalhado em [pipeline.md](pipeline.md#fase-2b--review-aprovacao-seletiva).

---

## `purge-rejected`

```bash
python -m zettel purge-rejected                # apaga rejected + VACUUM state.db/chroma.sqlite3
python -m zettel purge-rejected --yes          # sem confirmacao
python -m zettel purge-rejected --no-compact   # so apaga, sem compactar disco
python -m zettel purge-rejected --source-id @Citekey
```

Remove permanentemente os chunks `rejected` (SQLite `chunks`/`concepts`/FTS e Chroma `chunks`). Não afeta notas permanentes nem LITs aprovadas. Veja [operacao.md](operacao.md#purge-rejected).

---

## `connect`

Gera as notas permanentes (ZTL) a partir dos conceitos aprovados no review.

```bash
python -m zettel connect
python -m zettel connect --topk 10               # top-k de notas similares no RAG
```

Se não houver candidato aprovado, o comando falha pedindo `extract` + `review` primeiro. Um conceito que o Prompt 2 recusa sai da fila (`connect_rejected`), com motivo gravado, e aparece no `zettel status`. `--requeue-rejected` devolve esses conceitos para `approved`. `--force-rejected` faz o mesmo e pede a nota mesmo assim. Uma resposta que não parseia fica em `llm_failures` e sai do cache. Uma conexão com tipo inválido, alvo repetido, alvo fora do contexto ou além de 4 não derruba a nota. O resumo lista arestas por tipo, intra × entre fontes, `corroborates`, sugestões, recusas e custo. A fila é por fonte, capítulo e `chunk_index`. A dedupe não tem flag aqui: ela roda no `review`.

## `links`

Fila das arestas que o LLM propôs e que ainda não entram no grafo. `derived` e `manual` não passam por aqui.

```bash
python -m zettel links
python -m zettel links --accept SRC:ALVO:supports
python -m zettel links --reject SRC:ALVO:contradicts
python -m zettel links --retype SRC:ALVO:supports:extends
python -m zettel links --mark-proposed
```

Aceitar grava a aresta como percorrível e atualiza `auto-backlinks`. Trocar o tipo grava `origin=review`. A mesma fila está em `/review?queue=links`. `linking.llm_edges: propose` é o padrão; `accept` volta a escrever direto.

O RAG do `connect` tem três grupos: similares por embedding, vizinhas no grafo e **analogias distantes** (notas fora do bucket taxonômico, piso local `linking.distant_analogy_min_similarity`). Essas analogias vão para o bloco `auto-connections`, não para `note_connections` — só viram aresta quando o autor move o wikilink para a prosa.

> **Pré-voo de custo.** Igual ao `extract`: painel com modelo, conceitos, tokens e USD antes de qualquer chamada. O contexto RAG entra na conta como `linking.topk + graph_expansion.max_neighbors` notas ([ADR-037](adrs/generated/CLI/ADR-037-llm-cost-preflight-estimate.md)).

Se o embedding cair, o comando para com código 1. O conceito fica `connecting` e o mesmo comando retoma a nota no mesmo arquivo. O `ask` segue podendo responder só com o índice lexical.

Arestas `corroborates` já gravadas não acompanham um corte novo sozinhas. `scripts/rebuild_corroborates.py` lista o diff (padrão) e `--apply` grava: uma consulta de embedding por nota permanente com tese ou definição, sem chamada de LLM.

```bash
.venv/Scripts/python.exe scripts/rebuild_corroborates.py
.venv/Scripts/python.exe scripts/rebuild_corroborates.py --apply
```

## `reconnect`

Refaz as arestas `origin='llm'` de notas permanentes que ja existem. Nao reescreve tese, definicao nem o resto do corpo. Arestas `manual` e `derived` ficam. Cada aresta nova guarda o hash do prompt, o modelo e o `run_id`.

A busca ve o acervo inteiro, em ordem de `note_id`, entao uma nota antiga pode apontar para uma nota mais nova. O menu de relacoes continua o do Prompt 2 atual (#231); a direcao e da nota religada para a outra, e o inverso aparece no `auto-backlinks`.

```bash
python -m zettel reconnect --dry-run
python -m zettel reconnect --note-id 01ARZ3NDEKTSV4RRFFQ69G5FAV --yes
python -m zettel reconnect --source-id @Kahneman2011 --relations-only --yes
```

`--dry-run` chama o modelo e nao grava. O pre-voo de custo e o mesmo do `connect`. Com `linking.prompt2_mode: combined` (o padrao) o reconnect usa o Prompt 2 atual. `split` usaria so o prompt de ligacao, e essa troca espera `evals/preregistration/288-escrita-ligacao.md`. Mudanca de esquema: `zettel init --reset`.

---

## `garden`

```bash
# Clusterizar notas e gerar MOCs (pipeline taxonomico)
python -m zettel garden

# MOCs hub (porta de entrada tematica; complementar ao pipeline taxonomico)
python -m zettel garden --hubs

# Apagar os MOCs do pipeline taxonomico (no vault, no banco e no indice) e regenerar
# Obrigatorio apos mudar category_label_template ou a taxonomia (moc_topics.yaml)
python -m zettel garden --recreate

# Idem, apenas para os MOCs hub
python -m zettel garden --hubs --recreate -y

# Sem prompt de confirmacao (util em scripts)
python -m zettel garden --recreate -y

# Ajustar o tamanho minimo de cluster nesta execucao
python -m zettel garden --min-cluster-size 3

# Oferecer de novo as notas que o LLM ja deixou de fora dos MOCs
python -m zettel garden --reoffer-discarded

# Ver o que seria feito, sem LLM e sem gravar (custa so o embedding dos rotulos)
python -m zettel garden --plan
python -m zettel garden --hubs --plan
```

Ao terminar, o comando mostra o relatório da execução (também gravado no SQLite e exibido no `zettel status` e no detalhe do job na web): backend de clusterização, notas em ruído, ações por cluster (criados, sub-MOCs, MOCs de MOCs, incrementais, reaproveitados, rejeitados, falhas), notas que o LLM deixou de fora e as que não foram reenviadas por já terem sido descartadas, **notas de entrada** e **alcançabilidade** a 1 e 2 saltos, arestas percorríveis e **assuntos sem porta de entrada**. MOCs e hubs são portas de entrada: notas fora deles são esperadas; o que indica problema é um assunto sem porta ou uma alcançabilidade baixa. Com menos da metade das arestas percorrível, o relatório sugere revisar a fila `zettel links`.

| Flag | Efeito |
|---|---|
| `--hubs` | Executa o pipeline de MOCs ancorados em notas-hub em vez do taxonômico. |
| `--recreate` | Apaga os MOCs **gerados pelo pipeline** (vault + banco + índice) e regenera do zero. MOCs manuais são preservados; `--hubs --recreate` afeta só `origin='hub_pipeline'`. |
| `--min-cluster-size N` | Override de `gardener.min_cluster_size` nesta execução. |
| `--refit` | Reajusta o modelo de cluster de cada categoria (guardado em `data/cache/garden/`); notas que mudarem de cluster saem do MOC antigo. Sem ele, notas novas entram nos clusters existentes. |
| `--reoffer-discarded` | Esquece os descartes gravados (`moc_discards`): as notas que o LLM respondeu `ignorar` voltam a ser candidatas. Sem a flag, uma nota descartada só volta quando muda. |
| `--plan` | Mostra atribuição, clusters, ação prevista por cluster, alcançabilidade prevista, assuntos sem porta e a estimativa de custo, **sem** chamar o LLM e **sem** gravar. Não pede confirmação. |
| `--yes` / `-y` | Confirma o `--recreate` e o reprocessamento de embedding. |

---

## `adopt-moc`

```bash
python -m zettel adopt-moc 01J...
```

Transforma um MOC gerado (`pipeline` ou `hub_pipeline`) em MOC manual: `origin: manual` no arquivo e no SQLite, sem `cluster_signature`; corpo, backrefs e índice de tópicos ficam. Depois disso o `garden` (inclusive `--recreate`) não o reescreve nem apaga, e `zettel sync-manual` o sincroniza como qualquer MOC editado à mão ([ADR-061](adrs/generated/GARDEN/ADR-061-stable-mocs-persisted-bucket-models.md)).

---

## `ask`

```bash
python -m zettel ask "O que e RAG?"
python -m zettel ask "O que e RAG?" --show-context        # mostra as notas recuperadas
python -m zettel ask "O que e RAG?" --no-graph            # so busca hibrida, sem grafo
python -m zettel ask "O que e RAG?" --mode vector         # so busca vetorial (legado)
python -m zettel ask "O que e RAG?" --topk 20             # mais notas semente
python -m zettel ask "O que e RAG?" --save                # salva a resposta em .md (00_Inbox)
python -m zettel ask "O que e RAG?" --save-to nota.md     # salva em caminho especifico
python -m zettel ask "O que e RAG?" --no-save-prompt      # nao pergunta se deve salvar
```

| Flag | Efeito |
|---|---|
| `--topk N` | Número de notas semente (override de `retrieval.ask.topk`). |
| `--no-graph` | Desliga a expansão por grafo. |
| `--mode vector\|hybrid` | Override de `retrieval.mode`. |
| `--show-context` | Mostra a tabela de notas recuperadas **e** os parâmetros de recuperação usados. |
| `--save` / `--save-to PATH` | Salva a resposta como `.md` (padrão: `00_Inbox/`). |
| `--no-save-prompt` | Não pergunta se deve salvar (scripts). |

Detalhes da recuperação e do relatório em [recuperacao.md](recuperacao.md#perguntar-ao-acervo-zettel-ask).

---

## `summarize`

Resume cada **capítulo** a partir do texto real da fonte e reduz os resumos de
capítulo num **resumo geral** do material. Os dois viram blocos gerenciados na
nota índice de literatura (`## Resumo geral` e `## Mapa de capítulos`).

```bash
python -m zettel summarize                              # todas as fontes pendentes
python -m zettel summarize --source-id @Latorre2005AnaliseDe
python -m zettel summarize --yes                        # sem confirmar o pre-voo
```

| Flag | Efeito |
|---|---|
| `--source-id @Citekey` | Resume apenas essa fonte. |
| `--yes` | Passa direto pelo pré-voo de custo. |

**Só regenera o que mudou.** Cada capítulo guarda o `chapter_checksum` que gerou
o resumo; enquanto ele bater, o capítulo é pulado sem nenhuma chamada de LLM —
rodar de novo num vault estável custa zero. Um `rechunk` ou re-harvest muda o
checksum e o resumo passa a ser marcado como **defasado** (nunca apagado).

O mapa de capítulos mostra, por capítulo: faixa de páginas, **quantidade de notas
permanentes**, o resumo, e os wikilinks para as LIT granulares e as ZTL daquele
capítulo — é a porta de entrada para as notas do capítulo. As contagens são
atualizadas de graça a cada `connect`, sem regerar texto.

---

## `catalog`

Responde "quais livros/artigos falam sobre X?" — devolve a fonte, os capítulos
relevantes e quantas notas permanentes cada capítulo gerou.

```bash
python -m zettel catalog "series temporais"
python -m zettel catalog "series temporais" --show-context   # pool bruto + parametros
```

| Flag | Efeito |
|---|---|
| `--show-context` | Mostra os capítulos avaliados (inclusive os barrados, com o motivo) e os parâmetros de recuperação. |

**Não chama LLM nenhum.** A resposta é uma tabela ranqueada mais um agregado SQL;
`ask` continua sendo o lugar das respostas em prosa.

Um capítulo pode aparecer por dois caminhos, e a coluna "Achado por" diz qual:

- **notas** — o capítulo produziu notas permanentes que casaram com a pergunta.
  É o sinal mais forte, porque a nota já passou pelo portão humano.
- **resumo** — o capítulo casou pelo resumo. É o que encontra o capítulo que
  **não** virou nota nenhuma (extração de baixo rendimento, ou fonte ainda não
  passada pelo `connect`).

Requer `zettel summarize` antes para o segundo sinal existir.

---

## `article`

```bash
python -m zettel article "Tecnicas de Prompt Engineering" --style blog
python -m zettel article "Grafos de conhecimento" --style academic --personality serious_academic --save
python -m zettel article "RAG" --outline-only             # so o outline, sem redigir
python -m zettel article "RAG" --skip-context-review --skip-judge --no-save-prompt
```

| Flag | Efeito |
|---|---|
| `--style` / `-s` | `blog` (menções leves) ou `academic` (ABNT autor-data). |
| `--personality` / `-p` | Perfil de reescrita em `config/personalities.yaml` (`neutral` = sem reescrita). |
| `--style-notes` | Override textual de estilo. |
| `--topk`, `--no-graph`, `--mode`, `--show-context` | Mesmos controles de recuperação do `ask`. |
| `--outline-only` | Gera só o outline e encerra. |
| `--skip-context-review` | Pula o HITL de aprovação do pool de contexto. |
| `--skip-judge` | Pula o juiz automático de qualidade. |
| `--max-judge-iterations N` | Teto de ciclos draft ↔ judge. |
| `--save` / `--save-to` / `--no-save-prompt` | Persistência do artigo (`00_Inbox/ART - ....md`). |

Fluxo completo em [recuperacao.md](recuperacao.md#gerar-artigo-a-partir-do-vault-zettel-article).

> **Pré-voo de custo.** O painel do `article` reporta um **piso**: enrich + outline + um draft por seção + assemble + o teto de ciclos do juiz. Revisões no HITL e a reescrita de personalidade só aumentam ([ADR-037](adrs/generated/CLI/ADR-037-llm-cost-preflight-estimate.md)).

---

## `skill`

Projeta um recorte **já aprovado** do vault no formato [Agent Skills](https://code.claude.com/docs/en/skills): um `SKILL.md` pequeno, sempre carregado, mais arquivos que o agente abre sob demanda. Determinístico — **não** chama LLM, não grava nada no SQLite/Chroma.

```bash
python -m zettel skill --source-id @Kahneman2011ThinkingFast
python -m zettel skill --moc-id 01HXYZ... --out ./packs
python -m zettel skill --topic "Redes Neurais" --overwrite
```

| Flag | Efeito |
|---|---|
| `--source-id` / `--moc-id` / `--topic` | Seletor do recorte. Exatamente **um**. |
| `--out` | Diretório que guarda os packs; o pack vai para `<out>/<slug>`. Default: `<vault>/.claude/skills`. |
| `--slug` | Nome do pack (default: derivado do seletor). |
| `--overwrite` | Regenera por cima; **limpa** o diretório antes. |
| `--include-excerpts` | Copia o trecho da fonte para os arquivos do pack (default: não copia). |

Layout gerado (plano, um nível — sem child skills):

```
<out>/<slug>/
  SKILL.md        # frontmatter + How to Use + Core + Topic Index + Note Index
  notes/*.md      # uma nota por arquivo, abertas sob demanda
  cheatsheet.md   # regras de decisão, anti-padrões, limites, tensões (contradicts)
  glossary.md     # termos -> nota que define
```

Detalhes que importam:

- **Só entra o que passou pelo portão humano.** ZTL aprovadas; LIT granular aprovada é o fallback quando a fonte ainda não tem nota permanente (só para `--source-id`).
- **Trecho da fonte fica de fora por padrão** — o pack é publicável. Citekey, localizador, tese e wikilinks permanecem.
- **Orçamento de contexto**: só a seção Core é limitada (~4000 tokens). Os dois índices são a tabela de roteamento e nunca são truncados; a CLI mostra a estimativa do `SKILL.md` para você perceber quando o recorte está grande demais.
- **`--overwrite` apaga o diretório do pack.** É saída gerada, não nota do vault: edite o vault e regenere.
- `--topic` que casa com mais de um tópico de MOC é **erro**, listando os candidatos.

Decisão e alternativas: [ADR-035](adrs/generated/CLI/ADR-035-flat-agent-skill-export.md).

---

## `manuscript`

Exporta uma Mesa (ADR-067) como manuscrito. A Mesa é a nota `50_Projetos/PRJ - ULID - slug.md`, montada na web (`/projetos`) ou escrita à mão. Não chama LLM e não grava no SQLite nem no Chroma.

```bash
python -m zettel manuscript 01JABC... --format docx --out ./saida
python -m zettel manuscript "vault/50_Projetos/PRJ - 01JABC... - ml-em-credito.md" --format md
python -m zettel manuscript 01JABC... --format canvas          # .canvas ao lado da mesa, no vault
```

| Flag | Efeito |
|---|---|
| `--format` | `docx` (Pandoc embutido), `md` (pasta com `manuscrito.md`, `figuras/` e `referencias.bib`), `zip` (a mesma pasta compactada) ou `canvas` (JSON Canvas para o Obsidian). |
| `--out` | Diretório de saída. Default: o atual; para `canvas`, ao lado da mesa no vault. |
| `--style` | `academic` (citação ABNT com página) ou `blog` (menção à fonte). Default: o estilo da mesa. |
| `--placeholders/--no-placeholders` | Marca o que falta escrever com `[Complementar: …]` (introdução, abertura de seção, transição entre cartões, conclusão). |
| `--quotes`, `--limits`, `--appendix` | Acrescentam o trecho literal de cada nota, os limites como "Ressalva" e um apêndice com as notas completas. |

- Os defaults dos interruptores vêm de `manuscript.*` no `config.yaml`.
- O manuscrito sempre termina em `## Referências`: a fonte de cada ZTL exportada, uma vez por obra, em ordem alfabética (sem acento e sem caixa).
- Os avisos (nota ausente, ZTL sem fonte, referência sem dados ABNT) aparecem no terminal.
- O estilo do `.docx` vem de `manuscript.docx_reference_path` ou, sem ele, do documento embutido, que define o estilo "Complementar".

---

## `new-note`

Cria o esqueleto de uma nota manual no vault (`origin: manual`) — **não** indexa. Rode `sync-manual` depois.

```bash
python -m zettel new-note ztl "Minha tese sobre RAG"
python -m zettel new-note src "Artigo sobre grafos" -a "Silva, João" -y 2024
python -m zettel new-note lit "Resumo do capitulo 3" -k Autor2024 -a Autor --granular -p 42
python -m zettel new-note moc "Mapa de recuperacao hibrida"
python -m zettel new-note ztl "Titulo" --force   # sobrescreve arquivo existente

# Da LIT para uma nota permanente:
python -m zettel new-note ztl --from-lit "vault/20_Literature/Kahneman2011.../LIT - ... .md"
python -m zettel new-note ztl --from-lit "@Kahneman2011ThinkingFast::manual::0001" --llm
```

Atenção: aqui `-y` é `--year`, **não** `--yes`.

A tabela completa de tipos, flags e do caminho `--from-lit` está em [notas-manuais.md](notas-manuais.md#scaffold-com-zettel-new-note).

---

## `sync-manual`

```bash
# Sincronizar notas manuais do vault com o índice (SRC, LIT, ZTL e MOCs)
python -m zettel sync-manual

# Re-derivar arestas do grafo a partir dos wikilinks no corpo das notas
python -m zettel sync-manual --rebuild-graph
```

| Flag | Efeito |
|---|---|
| `--rebuild-graph` | Antes do sync, re-deriva as arestas `related` com `origin=manual` a partir dos wikilinks no corpo de **todas** as notas já persistidas no SQLite. Remove as arestas manuais cujo link saiu do corpo. |
| `--prune` | Não decide mais. Apagar o arquivo já remove a nota ou o MOC no próximo `sync-manual`, seja manual ou do pipeline. A flag fica para quem já a passa. |
| `--undelete` | Regrava, dentro de `sync.undelete_hours` (24 h), o texto das notas apagadas nesse prazo e segue o sync. |
| `--yes` / `-y` | Confirma reprocessamento se o embedding mudou. |

Veja [notas-manuais.md](notas-manuais.md).

---

## `suggest-links`

Escreve sugestões de conexão (RAG + analogias distantes) no bloco `auto-connections` de uma ZTL **já indexada**. Não chama o Prompt 2 e não reescreve o texto.

```bash
python -m zettel suggest-links "vault/30_Permanent/ZTL - 01HABC... - minha-tese.md"
python -m zettel suggest-links 01HABC00000000000000000000
```

A nota precisa ter passado por `sync-manual` (ter `note_id` no SQLite). Flags: `--yes` / `-y` confirma se o embedding mudou.

---

## `obsidian-templates`

Grava em `99_Templates/` os templates do Templater (ZTL, SRC, LIT índice, LIT granular, MOC) e o script `scripts/zettel.js`, gerados a partir dos mesmos scaffolds do `new-note`. Funciona sem rede e sem banco.

```bash
python -m zettel obsidian-templates
python -m zettel obsidian-templates --force   # regrava templates e script existentes
```

Sem `--force`, um arquivo que já existe é mantido. Veja [notas-manuais.md](notas-manuais.md#criar-notas-direto-no-obsidian-templates).

---

## `obsidian-setup`

Faz num vault que já existe o que o `init` faz num vault novo. Grava os templates, habilita o Templater em `.obsidian/community-plugins.json`, mescla a configuração dele em `.obsidian/plugins/templater-obsidian/data.json` e instala os arquivos do plugin na versão fixada em `obsidian.templater_version`, conferindo `obsidian.templater_sha256`. Sai com código 1 se o plugin não pôde ser instalado.

```bash
python -m zettel obsidian-setup
python -m zettel obsidian-setup --templater-from ./templater   # pasta com main.js, manifest.json, styles.css
python -m zettel obsidian-setup --force                        # regrava templates e reinstala o plugin
```

Veja [notas-manuais.md](notas-manuais.md#o-vault-já-sai-pronto-para-o-obsidian).

---

## `delete-source`

```bash
# Apagar uma fonte por completo (vault + SQLite + Chroma; irreversivel)
python -m zettel delete-source '@Citekey'
python -m zettel delete-source '@Citekey' --yes              # sem confirmacao
python -m zettel delete-source '@Citekey' --delete-permanent # apaga ZTL ligadas
python -m zettel delete-source '@Citekey' --no-compact       # sem VACUUM
```

Escopo exato do que é removido e do que é mantido: [operacao.md](operacao.md#remover-fonte-com-zettel-delete-source).

---

## `dump-chunks`

```bash
# Exportar chunks ja persistidos como markdown (inspecao, sem reprocessar)
python -m zettel dump-chunks --source-id @AutorAnoTitulo
python -m zettel dump-chunks --all --dump-dir ./tmp/chunks
```

Exige `--source-id` ou `--all`. Default: `data/cache/chunk-dumps/`.

---

## `dump-extraction`

```bash
# Exportar o Markdown extraido (Docling/MD, headings H1-H6;
# PDF pode ter <!-- zettel:page N -->)
python -m zettel dump-extraction --source-id @AutorAnoTitulo
python -m zettel dump-extraction --all --dump-dir ./tmp/extraction
```

Exige `--source-id` ou `--all`. Default: `data/cache/extraction-dumps/`.

---

## `reindex`

```bash
# Reconstruir o ChromaDB a partir do SQLite (sem chamadas de LLM).
# Apos troca de embedding, use --force (obrigatorio para regenerar sources/chunks).
python -m zettel reindex
python -m zettel reindex --force
python -m zettel reindex --collection chunks --force
python -m zettel reindex --force --yes
```

| Flag | Efeito |
|---|---|
| `--collection` | Reindexa apenas `sources`, `chunks`, `permanent_notes` ou `chapter_summaries`. |
| `--force` | Reseta a coleção antes de repovoar. Necessário após troca de embedding. |
| `--yes` / `-y` | Confirma sem prompt. |

A coleção `chunks` é **ignorada** enquanto `harvest.semantic_duplicate_enabled` for `false` — nem repovoada, nem resetada por `--force`. Ela só serve à camada 5 de dedupe; repovoá-la ali pagaria de volta, silenciosamente, todo o custo de embedding que o flag existe para evitar. Depois de ligar o flag, `zettel reindex --collection chunks` é justamente o que popula o índice com o acervo já existente.

Um `reindex` completo também reconstrói o índice lexical FTS5. Veja [operacao.md](operacao.md#retencao-e-reconstrucao).

---

## `rebuild`

```bash
# Reconstruir o vault (.md) e/ou o Chroma a partir do SQLite, sem reprocessar LLM
python -m zettel rebuild --what vault          # recria os .md
python -m zettel rebuild --what chroma
python -m zettel rebuild --what all --dry-run  # simula vault + chroma
python -m zettel rebuild --what vault --force  # sobrescreve (nunca notas manuais)
```

| Flag | Efeito |
|---|---|
| `--what vault\|chroma\|all` | O que reconstruir (default `vault`). |
| `--force` | Sobrescreve arquivos existentes — **nunca** notas `origin: manual`. |
| `--dry-run` | Simula sem escrever. |

`--force` nunca sobrescreve uma nota `origin: manual`. Um arquivo que falta, e cuja retenção existe, é recriado mesmo sem `--force`.

---

## `backup`

Grava um `.zettelbak` cifrado no caminho do argumento obrigatório `PATH`. Sem ele o comando pede o argumento e sai com código 2. `PATH` é o arquivo de saída: relativo ao diretório em que o comando roda, ou absoluto (`acervo.zettelbak`, `../backups/acervo.zettelbak`). A pasta desse arquivo é criada se faltar. Um arquivo que já existe nesse caminho é substituído. O destino não pode ser um diretório (`O destino do backup e um diretorio.`) nem o `state.db` ao vivo (`O destino nao pode ser o banco ao vivo.`); os dois saem com código 1. A extensão `.zettelbak` é a convenção do formato; o comando grava no caminho que você passou.

O zip só existe dentro do blob. A senha vem do terminal (`Senha do backup:`) ou de `--passphrase-file`. Não existe `--passphrase`. Sem terminal e sem o arquivo, sai com código 2: `Sem terminal para ler a senha. Use --passphrase-file.` Senha vazia sai com código 1. A senha não é gravada no arquivo.

```bash
python -m zettel backup acervo.zettelbak
python -m zettel backup ../backups/acervo.zettelbak
python -m zettel backup acervo.zettelbak --passphrase-file segredo.txt
python -m zettel backup acervo.zettelbak --no-chroma
python -m zettel backup acervo.zettelbak --with-inbox
```

| Argumento ou flag | Efeito |
|---|---|
| `PATH` | Obrigatório. Arquivo `.zettelbak` de saída, relativo ao diretório atual ou absoluto. |
| `--passphrase-file` | Lê a senha desse arquivo (UTF-8; um newline final é removido). No POSIX o arquivo precisa estar em modo 0600. |
| `--no-chroma` | Não inclui o diretório Chroma. |
| `--with-inbox` | Inclui o inbox. Sem a flag, os originais ficam de fora. |

Antes de gravar, copia o Markdown atual para o SQLite. O `state.db` do pacote é um snapshot pela API de backup do SQLite, não uma cópia do arquivo ao vivo.

Entram: `manifest.json` (versão 1, `created_at` em UTC, sha256 de cada membro, `include_chroma`, `include_inbox`), `state.db`, `.env` se existir, `chroma/` salvo `--no-chroma`, `inbox/` só com `--with-inbox`, e do vault `10_Sources`, `20_Literature`, `30_Permanent`, `40_MOCs`, `50_Projetos`, `90_Assets`, `99_Templates` e `.obsidian`. O `.obsidian` deixa de fora pastas `cache` e, em `plugins/`, `main.js` e `styles.css`. Não entram `data/cache`, `zettel.lock` nem `.venv`.

O arquivo sai em modo 0600 quando o sistema permite. Formato, tetos do restore e a chave de sessão: [operacao.md](operacao.md#backup).

---

## `restore`

Restaura o arquivo do argumento obrigatório `PATH` neste acervo: o vault, o `state.db`, o Chroma, o inbox e o `.env` do projeto em que o comando roda. Não há um segundo caminho de destino. `PATH` é o `.zettelbak` a ler, relativo ao diretório atual ou absoluto. Sem ele o comando pede o argumento e sai com código 2. Arquivo ausente sai com código 1: `Arquivo de backup nao encontrado.` A senha segue a mesma regra do `backup`.

```bash
python -m zettel restore acervo.zettelbak
python -m zettel restore ../backups/acervo.zettelbak --passphrase-file segredo.txt
python -m zettel restore acervo.zettelbak --force-env
python -m zettel restore acervo.zettelbak --rotate-session
```

| Argumento ou flag | Efeito |
|---|---|
| `PATH` | Obrigatório. Arquivo `.zettelbak` a ler, relativo ao diretório atual ou absoluto. O conteúdo volta para este projeto. |
| `--passphrase-file` | Igual ao `backup`. |
| `--force-env` | Substitui o `.env` existente pelo do arquivo. Sem a flag, o `.env` atual fica e o comando avisa. |
| `--rotate-session` | Troca `web_auth.session_key` depois de restaurar o banco e não imprime a chave nova. Sem a flag, a chave antiga volta com o `state.db`. |

Senha errada ou blob danificado: código 1, mensagem `senha incorreta ou arquivo danificado`, sem imprimir segredo.

O comando recusa o pacote (caminho absoluto, `..`, mais de 100.000 membros ou mais de 10 GiB descompactados) antes de escrever qualquer arquivo. O `.env` restaurado fica em modo 0600 quando o sistema permite.

Os membros são gravados por cima dos caminhos correspondentes. Em seguida, os `.md` que o banco tem e o disco não tem são recriados. Essa etapa não sobrescreve arquivo que já existe, inclusive nota manual.

Se o backup não trouxe o Chroma, o comando avisa para rodar `zettel reindex --force` (ou apagar o diretório Chroma antes de um `zettel reindex`) e não roda o reindex. Sem `--force`, um Chroma que já estava no disco continua devolvendo vetores que o SQLite restaurado não tem.

O restore troca `sync_epoch`. Quem restaurou passa a ser a fonte da verdade: a outra instância adota esse banco com `zettel db-sync --seed-from` e não faz rebase.

---

## `db-sync`

```bash
python -m zettel db-sync
python -m zettel db-sync --export snap.db
python -m zettel db-sync --seed-from snap.db
python -m zettel db-sync --seed-from https://exemplo/snap.db
```

Sem flag, imprime `device_id` e `sync_epoch`. `--export` grava um snapshot consistente (`conn.backup`), com a tabela `embeddings`. `--seed-from` substitui o `state.db` local por esse snapshot, conserva a época de quem exportou e reconstrói o Chroma a partir dos vetores já gravados, sem chamar o provedor. Não há rebase: o que só existia do lado que adotou se perde.

`init --reset` e `restore` geram uma época nova. Um `seed-from` não gera outra.

---

## `retry-failed`

```bash
python -m zettel retry-failed                        # chunks com falha -> pending
python -m zettel retry-failed --source-id @Citekey   # apenas de uma fonte
python -m zettel retry-failed --assets               # imagens com falha de descricao -> pending
python -m zettel retry-failed --rejected --source-id @Citekey
# chunks que o extract marcou rejected (sem draft) voltam para pending;
# o cache LLM desses chunks e apagado, senao a mesma rejeicao se repetiria
```

`--rejected` exige `--source-id`: rejeicao e o estado terminal do extract (sumario, codigo, irrelevante), nao uma falha de rede. Sem o filtro, o comando reescreveria o vault inteiro.

Depois de resetar, rode `extract` novamente para reprocessar. Para escolher chunk a chunk, use o comando `x` do `review` interativo: ele lista os rejeitados pelo extract com o motivo e reenfileira so os que voce marcar.

---

## `status`

```bash
# Ver estatisticas do pipeline (alerta se houver chunking incompleto)
python -m zettel status
```

Mostra o funil (fontes, chunks por status, notas, MOCs), duplicatas detectadas por camada e a tabela de custos do último run.

---

## `doctor`

```bash
# Verificar configuracao, dependencias, cobertura de capitulos e espaco de embedding
python -m zettel doctor
```

Checa Docling, bibliotecas de clustering, disponibilidade de FTS5, integridade dos caminhos, cobertura de capítulos, drift do espaço de embedding, a taxonomia de MOCs e o arquivo de few-shots (`domain.examples_path`).

---

## `db-report`

```bash
# Relatorio de tamanho e conteudo de state.db e Chroma
python -m zettel db-report
```

Somente leitura: nao chama LLM, nao instancia o modelo de embedding e nao escreve nas bases. Mostra o disco de `state.db` (arquivo + WAL/SHM, PRAGMA, tabelas, colunas pesadas) e de `data/chroma/` (coleções, `chroma.sqlite3`, segmentos HNSW).

---

## `run-all`

```bash
python -m zettel run-all
python -m zettel run-all --config ./minha_config.yaml
python -m zettel run-all --yes --skip-biblio   # flags de harvest valem aqui
python -m zettel run-all --dry-run             # simula sem escrever notas
```

Aceita as mesmas flags de duplicidade/bibliografia do `harvest` (`--yes`, `--skip-duplicates`, `--force`, `--skip-biblio`) e um `--dry-run`. `--yes` não aprova drafts: isso exige `--auto-approve`, que avisa que o limiar não foi validado e só promove drafts das fontes que o harvest desta execução escreveu. O resumo separa o total aprovado da contagem por limiar. Sem a flag, os drafts ficam em `awaiting_review`. O connect desta execução usa as mesmas fontes e pergunta o pré-voo ( `--yes` e stdin sem TTY passam). Conceitos aprovados de outras fontes ficam para `zettel connect`. A paginação é resolvida pela heurística (não há `--content-start-*` aqui).

---

## Opções comuns

```bash
# Usar arquivo de configuração alternativo
python -m zettel run-all --config ./minha_config.yaml

# Flags de harvest tambem valem em run-all (--yes aplica heuristica de paginacao)
python -m zettel run-all --yes --skip-biblio

# Ajustar top-k de notas similares
python -m zettel connect --topk 10

# Ajustar tamanho mínimo de cluster para MOCs
python -m zettel garden --min-cluster-size 3

# Dry run (simula sem escrever notas)
python -m zettel run-all --dry-run
```

> **Windows**: o console em cp1252 não renderiza setas Unicode e afins — por isso as strings de ajuda da CLI evitam esses caracteres.

---

## Ver também

- [Pipeline](pipeline.md) — o que cada fase faz por dentro
- [Operação](operacao.md) — reconstrução, purga e remoção de dados
- [Notas manuais](notas-manuais.md) — `new-note`, `sync-manual` e `suggest-links` em detalhe
- [Interface web](interface-web.md) — o que está exposto na web e o que é exclusivo da CLI
