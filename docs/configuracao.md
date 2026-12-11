# Configuração

[← Voltar ao README](../README.md)

Tudo que se ajusta sem tocar em código: o catálogo completo de `config/config.yaml`, os provedores de LLM e de embedding, os dois mecanismos de cache e o procedimento para trocar o modelo de embedding.

---

## Onde mora cada coisa

| Arquivo | Papel |
|---|---|
| [`config/config.yaml`](../config/config.yaml) | **Fonte operacional.** É o arquivo que o CLI e a web carregam. |
| [`zettel/config.py`](../zettel/config.py) | Schema Pydantic (tipos, validators) + **fallback de fábrica**. Só entra em ação quando o YAML falta, quando uma chave é omitida, ou nos testes que instanciam `AppConfig()`. |
| `.env` | Segredos (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `DEEPSEEK_API_KEY`, `TYPESAFE_API_KEY`, `SESSION_SECRET`; opcional `GOOGLE_BOOKS_API_KEY`, a pesquisa de livros da Estante). **Nunca** no YAML. |
| [`config/moc_topics.yaml`](../config/moc_topics.yaml) | Taxonomia de tópicos dos MOCs (pilar > categoria > tópicos). Veja [prompts.md](prompts.md#taxonomia-de-topicos-para-mocs). |
| [`config/domain_examples.yaml`](../config/domain_examples.yaml) | Few-shots de domínio (extract/connect). Caminho: `domain.examples_path`. |
| [`config/personalities.yaml`](../config/personalities.yaml) | Personalidades de reescrita do `zettel article`. |

`load_config` faz `AppConfig(**yaml)`: chave presente no YAML vence; chave ausente cai no `Field` default do schema. Um teste ([`tests/test_config.py`](../tests/test_config.py)) exige que **toda** chave do schema exista no YAML, com uma exceção — `gardener.allowed_topics`, que é override só de teste.

Para usar outro arquivo:

```bash
python -m zettel run-all --config ./minha_config.yaml
```

Na web, a variável de ambiente `ZETTEL_CONFIG` cumpre o mesmo papel.

> **Sobre os valores abaixo**: o bloco a seguir é o **catálogo de knobs com os defaults do schema** (`zettel/config.py`). O `config/config.yaml` deste repositório está calibrado para o vault local (Ollama, CUDA, limiares ajustados) e **diverge propositalmente** de vários desses defaults — ele é a fonte operacional; este catálogo é a referência do que existe e do que cada chave significa.

---

## Catálogo completo

```yaml
# ── Caminhos ────────────────────────────────────────────────────────────
vault_path: ./vault             # vault Obsidian (00_Inbox ... 90_Assets)
inbox_path: ./data/inbox        # drop zone de PDF/Markdown para o harvest
chroma_path: ./data/chroma      # indice vetorial persistente (ChromaDB)
state_db_path: ./data/state.db  # SQLite: estado, FTS5, grafo, cache de LLM
cache_path: ./data/cache        # cache intermediario (checkpointer do article, dumps)
prompts_path: ./prompts         # templates .md dos prompts

# ── LLM ─────────────────────────────────────────────────────────────────
# Knobs de amostragem sao GLOBAIS. Cada fase declara a propria identidade
# (provider + model + base_url) — nao ha heranca de um "modelo unico".
llm:
  temperature: 0             # 0 = deterministico (reduz drift)
  top_p: 1                   # nucleus sampling (encaminhado ao client LangChain)
  max_retries: 2             # retries do client em falha HTTP
  prompt_cache: true         # prefix cache do provedor (System + Human)
  harvest:                   # metadados bibliograficos ABNT
    provider: openai         # openai | anthropic | ollama | gemini | openrouter | opencode | deepseek
    model: gpt-4o-mini
    base_url: null           # gateways OpenAI-compatible / Ollama
  extract:                   # Prompt 1 — notas de literatura
    provider: openai
    model: gpt-4o-mini
    base_url: null
  review:                    # dedupe de conceitos pos-aprovacao
    provider: openai
    model: gpt-4o-mini
    base_url: null
  connect:                   # Prompt 2 — notas permanentes
    provider: openai
    model: gpt-4o-mini
    base_url: null
  garden:                    # MOCs taxonomicos e hub
    provider: openai
    model: gpt-4o-mini
    base_url: null
  ask:                       # zettel ask
    provider: openai
    model: gpt-4o-mini
    base_url: null
  article:                   # zettel article (todos os nos do grafo)
    provider: openai
    model: gpt-4o-mini
    base_url: null
  images:                    # descricao multimodal — precisa ser um modelo vision
    provider: openai
    model: gpt-4o-mini
    base_url: null

# ── Embeddings ──────────────────────────────────────────────────────────
embedding:
  provider: openai                    # openai | sentence-transformers | ollama | gemini
  model: text-embedding-3-small
  base_url: null                      # ollama: default http://localhost:11434 (host nativo); gemini: ignorado
  allow_fallback: false               # false = erro se faltar API key
                                      # (evita cair no default 384-d do Chroma sem aviso)
  dimensions: null                    # truncagem MRL. null = dimensao nativa do modelo.
                                      # Vale para ollama (langchain_ollama), para os
                                      # text-embedding-3-* da OpenAI e para o
                                      # gemini-embedding-001 (768 / 1536 / 3072).
                                      # Trocar exige `zettel reindex --force`.

# ── Chunking ────────────────────────────────────────────────────────────
chunking:
  chunk_size: 1000           # caracteres por chunk (nao tokens)
  chunk_overlap: 200         # sobreposicao entre chunks consecutivos
  min_section_chars: 200     # secoes (H3+) menores sao fundidas com a seguinte

# ── Imagens (extracao no harvest + descricao multimodal) ───────────────
images:
  enabled: false             # extrai imagens de PDF (Docling) e Markdown e as descreve
  scale: 2.0                 # images_scale do Docling
  min_width: 64              # descarta imagens menores (icones/logos)
  min_height: 64
  context_chars: 600         # caracteres ao redor da imagem usados como contexto
  min_interval_seconds: 0.4  # pacing entre descricoes (evita estourar o TPM)
  rate_limit_max_retries: 8  # retries por imagem em 429 (nao marca failed)
  rate_limit_backoff_max: 60 # teto de espera (s)
  rate_limit_abort_after: 5  # 429 esgotados consecutivos => pausa o lote (fica pending)

# ── Formulas e codigo (enriquecimento do Docling no harvest de PDF) ────
formulas:
  enabled: false             # regiao de formula vira LaTeX no texto
code:
  enabled: false             # bloco de codigo do PDF decodificado como texto

# ── Linkagem / Deduplicacao ────────────────────────────────────────────
linking:
  topk: 5                    # default do Retriever e do RAG de connect/sync
  dedupe_threshold: 0.90     # similaridade; L2 = 2 * (1 - threshold) no extract
                             # aplicado SO a notas da mesma fonte (ver pipeline.md)
  preflight_output_tokens_per_note: 1200  # alvo de saida por nota no pre-voo (nao e teto)
  distant_analogy_topk: 5
  distant_analogy_min_similarity: 0.40
  corroborates_min_similarity: 0.85  # mesma ideia em fonte diferente => aresta corroborates
  corroborates_max_edges: 3          # teto de arestas de corroboracao por nota

# ── Harvest (duplicatas + metadados bibliograficos ABNT) ───────────────
harvest:
  # Camada 5 (similaridade semantica). Desligada: manter o indice-alvo exige
  # embedar todo chunk de toda fonte. Governa escrita E leitura juntas.
  # Ligar exige `zettel reindex --collection chunks`. Ver pipeline.md.
  semantic_duplicate_enabled: false
  duplicate_chunk_threshold: 0.88   # similaridade minima p/ suspeita semantica (camada 5)
  duplicate_sample_size: 5          # chunks amostrados do arquivo novo
  non_interactive_duplicate_action: skip   # skip | continue | abort
  biblio_confidence_threshold: 0.7  # abaixo disso, pede confirmacao do tipo documental
  biblio_llm_enabled: true          # enriquece metadados via LLM apos as heuristicas
  biblio_text_sample_chars: 5000    # amostra inicial (capa/folha de rosto) enviada ao LLM

# ── Literature review (aprovacao seletiva de LIT por chunk) ────────────
# Limiares sao heuristicas iniciais (ADR-017), nao calibracao empirica.
# O corte "muito baixo" (0.4) vive em review.py, nao no YAML.
literature_review:
  auto_approve_min_confidence: 0.85
  batch_sample_size: 20              # max drafts listados no review interativo
  drafts_subdir: 00_Inbox/Review     # relativo ao vault

# ── Filtragem de candidatos a notas permanentes ────────────────────────
extraction:
  min_relevance_score: 3     # score minimo de relevancia (1-5)
  min_thesis_words: 5        # palavras minimas na tese
  require_anchor_quote: true # exigir citacao-ancora
  min_definition_words: 10   # palavras minimas na definicao
  preflight_output_tokens_per_chunk: 800  # alvo de saida por chunk no pre-voo (nao e teto)

# ── Recuperacao (busca hibrida + GraphRAG leve) ────────────────────────
retrieval:
  mode: hybrid               # hybrid (vetor + BM25) | vector (so Chroma, legado)
  rrf_k: 60                  # constante do Reciprocal Rank Fusion
  topic_index_boost: true    # termo do Topic Index vira semente extra (ainda passa pelo piso)
  topic_index_max_seeds: 5   # teto de notas trazidas por essa via em uma consulta
  relevance_floor:
    enabled: true            # piso ABSOLUTO de relevancia (alem do ranking RRF)
    min_vector_similarity: 0.70   # similaridade coseno minima (calibre por corpus)
    bm25_hit_bypasses_floor: true # match lexical real pode dispensar a similaridade
    bm25_bypass_max_rank: 5       # ... mas so quando o match lexical for forte (top-5)
    absolute_min_similarity: 0.15 # piso rigido que nem o bypass do BM25 derruba
  graph_expansion:
    enabled: true            # expande resultados pelas conexoes tipadas entre notas
    max_hops: 1              # saltos no grafo (1 ja traz o valor principal)
    decay: 0.5               # atenuacao do score por salto
    max_neighbors: 10        # teto de vizinhos trazidos ao contexto
    relation_weights:        # omitir = DEFAULT_RELATION_WEIGHTS em config.py
      contradicts: 1.0
      extends: 0.9
      depends_on: 0.9
      supports: 0.8
      exemplifies: 0.7
      related: 0.5
      corroborates: 0.45     # convergencia de autoria; peso governa TRAVESSIA, nao importancia
      manual: 0.95           # peso quando origin=manual (wikilink no corpo)
  ask:
    topk: 8                  # notas semente do comando `ask`
    max_context_notes: 8     # teto de notas no contexto do LLM
    max_chars_per_note: 1500 # truncagem do corpo de cada nota no contexto
  article:
    topk: 20                 # notas semente do comando `article`
    max_context_notes: 24
    max_chars_per_note: 1200
    max_hops: 2              # expansao de grafo mais ampla que a do ask
    max_sections: 8          # teto de secoes no outline
    max_figures: 6           # teto de figuras no catalogo
    chars_per_section_draft: 2500
    personalities_path: ./config/personalities.yaml
    default_personality: neutral   # neutral = nao reescreve via LLM
    enrich_query_count: 6          # queries extras geradas no enricher
    max_judge_iterations: 3        # ciclos draft <-> judge
    judge_min_score: 7.0           # media minima para APPROVED
    writer_temperature: null       # null = llm.temperature
    judge_temperature: 0.2
    enrich_temperature: 0.2

# ── Dominio do acervo (prompts + few-shots) ────────────────────────────
domain:
  name: "Geral"              # preenche {domain} em extract/connect/garden
  examples_path: ./config/domain_examples.yaml

# ── Gardener (MOCs taxonomicos; zettel garden) ─────────────────────────
gardener:
  min_cluster_size: 5        # notas minimas para tentar clusterizar; o HDBSCAN usa max(este, min_notes_for_moc)
  min_notes_for_moc: 3       # cluster menor que isso nao vira MOC
  strict_topics: true        # rejeitar MOCs fora das categorias da taxonomia
  topics_path: ./config/moc_topics.yaml  # pilar > categoria > topicos
  cluster_within_category: true          # clusteriza dentro de cada bucket da taxonomia
  category_label_template: "{pilar}: {categoria}"  # texto embeddado por categoria
  category_label_mode: label  # label | leaves_in_label | max_leaf (#295, so muda pela regra pre-registrada)
  assign_min_similarity: null  # cosseno minimo p/ atribuir categoria; abaixo -> cluster livre
  overlap_threshold: 0.4     # fracao das entradas de uma subsecao do MOC que caem no cluster -> incremental
  graph_cohesion_enabled: true
  graph_cohesion_min_ratio: 0.0  # densidade ponderada 0..1; 0 = so log; >0 rejeita cluster fraco
  umap_n_neighbors: null     # null = auto min(15, n-1)
  hdbscan_min_samples: null  # null = default do HDBSCAN
  random_state: 42           # semente do UMAP/KMeans; null = nao deterministico
  max_entries_per_moc: 10    # teto de notas de entrada por MOC (ADR-060)
  min_entries_per_subtopic: 3  # k sub-clusters num MOC so se k*3 <= teto; senao MOC de MOCs (#296)
  model_refit_growth: 0.5    # modelo de cluster por categoria em data/cache/garden; reajusta se as notas novas passam de 50% (#300)
  proposed_edge_factor: 0.5  # arestas de LLM propostas valem metade no grau/BFS dos hubs, coesao e entradas (#299)
  warn_min_traversable_share: 0.5  # avisa se menos da metade das arestas e percorrivel
  warn_min_reach: 0.5        # avisa se menos da metade das notas esta a 2 saltos de uma porta

# ── MOCs hub (zettel garden --hubs) ────────────────────────────────────
hub_mocs:
  selection_mode: percentile # percentile (escala com o vault) | absolute (limiar fixo)
  hub_percentile: 0.90       # modo percentile: 0.90 = top 10% por grau ponderado
  top_n_hubs: 10             # teto de hubs processados por execucao
  min_weighted_degree: 8.0   # modo absolute: grau ponderado minimo
  max_hops: 2                # profundidade BFS a partir do hub
  max_neighbors: 15          # teto do cluster (hub + vizinhos de maior peso)
  min_neighbors: 8           # vizinhanca minima; abaixo disso o hub e ignorado
  decay: 0.5                 # atenuacao do peso por salto
  min_neighbor_weight: 0.3   # peso BFS minimo para o vizinho entrar
  dedup_subset_threshold: 0.8  # descarta hub cuja vizinhanca ja esta contida em outra

# ── Camada de decisao tipada (TypeSafe Jev, ADR-055) ───────────────────
decision:
  provider: typesafe
  model: jev-1.13.0            # fixo, nunca jev-latest
  base_url: null               # null = endpoint publico
  timeout_s: 10.0
  max_retries: 2
  order_permutations: 3        # copias de cada choice com a ordem das opcoes rotacionada
  instructions_language: en    # en | pt -- idioma das instrucoes; o conteudo segue PT-BR
  input_price_per_mtok: 0.042  # US$ por milhao de tokens de entrada (saida e gratis)
  corroborates_band_min: 0.75  # pares de outra fonte julgados a partir deste cosseno
  sites:                       # off | shadow -- o YAML operacional liga shadow
    dedupe: off
    moc_category: off
    article_judge: off
    corroborates: off

# ── Interface web e MCP (ADR-022, ADR-023, ADR-073) ───────────────────────
web:
  job_retention_days: 90         # jobs encerrados mais antigos saem na subida; 0 guarda todos
  article_pause_ttl_hours: 24    # pausa de artigo sem decisao expira depois disto; 0 nunca expira
  mcp_allowed_hosts:             # hosts aceitos no header Host em /mcp (na VPS, inclua o dominio)
    - 127.0.0.1
    - "127.0.0.1:*"
    - localhost
    - "localhost:*"
    - "[::1]"
    - "[::1]:*"
  mcp_allow_write: false         # bot: cadastro, avaliacao, leitura e nota sem modelo (YAML operacional liga)
  mcp_allow_paid: false          # bot: catalogo, busca semantica, pergunta, artigo e nota com modelo
  auto_sync_interval_seconds: 0.0   # varredura do vault por edicoes externas (0 desliga; YAML operacional: 10)
  auto_sync_debounce_seconds: 15.0  # espera sem novas edicoes antes de enfileirar sync

# ── Sync de estado entre instancias (ADR-075) ─────────────────────────
sync:
  role: autonomous          # hub | replica | autonomous. A replica nao se promove.
  upstream_url: ""          # so a replica: URL do hub
  interval_seconds: 60      # pausa apos cada replicacao (null usa web.auto_sync_interval_seconds)
  lease_seconds: 1800       # reserva de extract, connect, garden e summarize
  carry_note_bodies: false  # true: notas e imagens viajam no sync; o resto fica no Syncthing
  undelete_hours: 24        # corpo guardado depois de apagar o arquivo no Obsidian

# ── Estante (ADR-068) ───────────────────────────────────────────────────
library:
  rating_path: ./config/library.yaml   # generos, criterios e perfis de avaliacao
  document_types: [livro]              # harvest destes tipos cria a nota LIV
  initial_status: quero_ler            # status de um livro criado sem status
  format_letters: {fisico: F, digital: D, audiolivro: A}   # letra do codigo "0001 - F"
  online_lookup: true                  # pesquisa por ISBN/titulo e capas (Google Books; Open Library a pedido)

# ── Gerais ─────────────────────────────────────────────────────────────
language: pt-BR              # idioma dos prompts e do texto gerado
log_level: INFO              # raiz do pipeline (httpx/openai ficam em WARNING)
device: auto                 # auto | cpu | cuda (Docling + sentence-transformers)
```

Notas de uso:

- `chunking.*` entra no hash de paginação — mudar esses valores re-chunka as fontes no próximo `harvest`/`rechunk`. Veja [operacao.md](operacao.md#zettel-rechunk).
- `harvest.*`, `extraction.*` e `literature_review.*` são explicados em contexto no [pipeline](pipeline.md).
- `retrieval.*` tem uma seção própria em [recuperacao.md](recuperacao.md).
- `gardener.*` e `hub_mocs.*` estão detalhados em [pipeline.md](pipeline.md#fase-4--garden-jardim).
- `gardener.allowed_topics` existe no schema como override de testes e **não** deve aparecer no YAML: a whitelist real vem de `topics_path`.
- `library.*` é a Estante. O vocabulário fica em [`config/library.yaml`](../config/library.yaml):
  - **grupos de gêneros** (`genre_groups`: forma, gênero ficcional, não ficção, público, marcador), na ordem em que aparecem na tela;
  - **gêneros**, cada um com grupo, natureza (`ficcao`, `nao_ficcao`, `neutro`), `reflective` (liga a leitura reflexiva em não ficção; num gênero neutro, só quando o livro não é não ficção) e `aliases` (categorias do Google Books, em inglês, que sugerem o gênero no cadastro);
  - **assuntos sugeridos** (`subjects`): a área do livro, como Programação ou Economia; não mudam a avaliação nem o modo de leitura;
  - **critérios**, com chave em inglês e rótulo em PT-BR;
  - **perfis**, em ordem, cada um com `when: {genres_any, nature, translated}` e `weights`; vale o primeiro que casa. O último, `geral`, não tem `when` e pega o livro sem gênero que decida.

  Um vocabulário inválido é recusado ao carregar. O `doctor` mostra o erro, e `extract`, `connect` e `ask` seguem em modo conceito. `retrieval.article.academic_include_reflective` (padrão `false`) decide se as notas reflexivas entram no artigo acadêmico.
- `decision.*` não é uma fase de LLM; veja [Camada de decisão tipada](#camada-de-decisão-tipada-typesafe-jev).
- `web.*` controla retenção da fila, expiração de artigos pausados, permissões/hosts do `/mcp` ([interface-web.md](interface-web.md#mcp)) e o watcher de auto-sync do `vault/` (`auto_sync_interval_seconds: 0` desliga o watcher; o `config/config.yaml` operacional usa `10` s e debounce de `15` s; veja [sincronizacao.md](sincronizacao.md)).
- `ZETTEL_SYNC_ROLE`, `ZETTEL_SYNC_UPSTREAM_URL`, `ZETTEL_SYNC_CARRY_NOTE_BODIES` e `ZETTEL_SYNC_INTERVAL_SECONDS`, quando não vazias, substituem `sync.role`, `sync.upstream_url`, `sync.carry_note_bodies` e `sync.interval_seconds` depois do YAML. É o que o painel do Coolify configura, sem editar o arquivo. `ZETTEL_PUBLISH_PORT` é só a porta do host no `docker-compose.yml` (padrão 5000). `ZETTEL_SYNC_TOKEN` continua o bearer.
- `sync.role` é `hub` (responde `POST /sync/push` e `GET /sync/pull`), `replica` (puxa `sync.upstream_url` e não se promove se o hub cair) ou `autonomous` (padrão; as rotas respondem 409). O bearer é `ZETTEL_SYNC_TOKEN` (503 se o hub não tiver). `sync.interval_seconds` tem padrão `60` s contados após o término de cada rodada (`null` usa o intervalo do watcher). Uma época diferente responde 409 e não faz rebase. `zettel db-sync --from-hub` baixa o banco, o Chroma e o vault do hub e conserva a época. `POST /sync/lease` reserva os ids dessas fases por `sync.lease_seconds` (30 min, renovável pelo mesmo holder). A tabela `sync_leases` não replica. Sem resposta do hub, a fase roda sem reserva. `sync.carry_note_bodies` (padrão desligado) faz o push levar o markdown e os bytes de `90_Assets/` por hash. No disco, a nota é a mescla em três vias da base local, do arquivo e do texto da linha. O resto do vault viaja em `vault_files` (enviado uma vez por época) e no `db-sync --from-hub`. Apagar o arquivo no Obsidian apaga a linha (manual e do pipeline). `sync-manual --undelete` devolve o texto por `sync.undelete_hours`. O marcador que impede a linha de voltar sai quando o par confirma.

---

## Provedores de LLM suportados

Cada fase (`harvest`, `extract`, `review`, `connect`, `garden`, `ask`, `article`, `images`) declara o próprio `provider` / `model` / `base_url`. Dá para misturar — por exemplo, `extract` na nuvem e `garden` no Ollama. A identidade do modelo de visão fica em `llm.images` (não existe mais `images.model`).

Os knobs de amostragem (`temperature`, `top_p`, `max_retries`, `prompt_cache`) são globais, em `llm.*`.

### OpenAI (padrão)

```yaml
llm:
  extract:
    provider: openai
    model: gpt-4o-mini    # ou gpt-4o, gpt-4-turbo
    base_url: null
  prompt_cache: true
```

Requer: `OPENAI_API_KEY`.

### Gateways OpenAI-compatible (OpenRouter, OpenCode, vLLM, LM Studio, Azure-compatible)

```yaml
llm:
  extract:
    provider: openrouter   # ou opencode | compatible | azure
    model: openai/gpt-4o-mini
    base_url: https://openrouter.ai/api/v1
  prompt_cache: true
```

Usa `ChatOpenAI` com o `base_url` da fase. A chave segue o que o gateway espera (normalmente `OPENAI_API_KEY`).

### DeepSeek

```yaml
llm:
  ask:
    provider: deepseek
    model: deepseek-v4-flash
    base_url: https://api.deepseek.com
```

Usa o endpoint OpenAI-compatible (`https://api.deepseek.com`). Requer `DEEPSEEK_API_KEY` — não reutiliza `OPENAI_API_KEY`, para poder misturar DeepSeek numa fase e OpenAI nas outras. Não use o endpoint Anthropic (`/anthropic`): `provider: anthropic` ignora `base_url`.

### Anthropic

```yaml
llm:
  extract:
    provider: anthropic
    model: claude-sonnet-4-20250514
    base_url: null
  prompt_cache: true
```

Requer: `ANTHROPIC_API_KEY` e `uv add langchain-anthropic`.

### Gemini

```yaml
llm:
  extract:
    provider: gemini
    model: gemini-2.0-flash
    base_url: null
  prompt_cache: true
```

Requer: `GOOGLE_API_KEY` (ou equivalente do SDK). Usa `ChatGoogleGenerativeAI`; o pacote `langchain-google-genai` já vem instalado.

### Ollama (local)

```yaml
llm:
  extract:
    provider: ollama
    model: llama3.1        # ou qualquer modelo local
    base_url: null         # default nativo do Ollama
```

Requer: Ollama rodando localmente. O pacote `langchain-ollama` já vem instalado.

---

## Camada de decisão tipada (TypeSafe Jev)

O Jev não gera texto: responde perguntas tipadas — `noul` (sim/não como probabilidade de 0 a 1), `choice` (uma entre opções rotuladas), `score` (posição numa escala ordenada) — com a distribuição de probabilidade e uma confiança. Por isso ele **não** é um `provider` de `llm.*` e não passa por `get_llm`: tem o bloco `decision` e a chave `TYPESAFE_API_KEY` no `.env` ([ADR-055](adrs/generated/LLM/ADR-055-typed-decision-layer-shadow.md)).

Hoje só existe o modo **shadow**. Com `decision.sites.<site>: shadow`, o pipeline toma a decisão de sempre e, logo depois, pergunta ao Jev o que ele decidiria; o veredito vai para a tabela `decision_shadow` do `state.db` e **nada o lê para decidir**. A saída do pipeline é idêntica com shadow ligado ou desligado.

| Site | Onde roda | Linha de base gravada |
|---|---|---|
| `dedupe` | `review`, depois do LLM de dedupe da mesma fonte | decisão do LLM (`refine_existing`/`merge` viram `link`) + nota alvo; a escolha `m`/`d` do revisor vira rótulo humano |
| `moc_category` | `garden`, antes de rotear cada cluster | categoria do argmax de embedding |
| `article_judge` | `article`, depois do juiz | as quatro notas do LLM (0–10); uma pergunta por dimensão |
| `corroborates` | `connect`, depois de montar as conexões | cosseno e se a aresta `corroborates` foi criada; julga também pares **abaixo** de 0,85 (a partir de `corroborates_band_min`), nas duas ordens |

Sem a chave (ou sem o pacote `typesafe-sdk`) a camada **falha aberta**: o pipeline segue e a linha registra o erro. `zettel doctor` mostra o estado da camada. Para ler o resultado:

```bash
.venv/Scripts/python.exe scripts/report_decision_shadow.py
```

Trocar qualquer decisão pelo Jev exige uma issue própria, condicionada às regras pré-registradas em [`evals/preregistration/206-jev-camada-decisao.md`](../evals/preregistration/206-jev-camada-decisao.md).

## Prompt caching do provedor vs cache SQLite

Há **dois** mecanismos distintos, que costumam ser confundidos:

1. **`llm_cache` (SQLite)** — se a mesma chamada (prompt + inputs + modelo + temperatura) se repetir, a resposta completa é reutilizada: `$0`, sem HTTP. É o `cache_hits` que aparece nos logs e no `zettel status`. A chave é o `llm_call_checksum` (veja [arquitetura.md](arquitetura.md#estrategia-anti-drift)).
2. **Prompt caching do provedor** — atua entre chamadas *diferentes* que compartilham o mesmo prefixo de instruções (ex.: N chunks no `extract`). Os templates em `prompts/` usam o marcador `<!-- zettel:user -->`: o trecho **antes** vira `SystemMessage` (estável) e o **depois** vira `HumanMessage` (payload da chamada). OpenAI e Gemini aproveitam o prefixo implicitamente; Anthropic recebe `cache_control` explícito (`apply_prompt_cache_hints`); Ollama e gateways OpenAI-compatible ganham apenas o layout (reuso de KV, sem efeito em billing).

Contadores: `prompt_cache_read_tokens` / `prompt_cache_write_tokens` nos logs `COST` — observabilidade apenas; a estimativa em USD via LiteLLM ainda usa tokens de entrada/saída totais, e o desconto real aparece na fatura do provedor. Templates curtos podem ficar abaixo do mínimo do provedor (~1k–2k tokens) e não gerar hit.

Para comparar com e sem, desligue os hints e o layout com `llm.prompt_cache: false`:

```yaml
llm:
  prompt_cache: false
```

---

## Provedores de embedding suportados

### OpenAI (padrão)

```yaml
embedding:
  provider: openai
  model: text-embedding-3-small
  dimensions: null      # ou 512 / 1024 ... (MRL suportado nos text-embedding-3-*)
```

Requer: `OPENAI_API_KEY`.

### Sentence-Transformers (local via PyTorch)

```yaml
embedding:
  provider: sentence-transformers
  model: all-MiniLM-L6-v2
```

Usa o `device` da config (`auto` / `cpu` / `cuda`).

### Ollama (local)

```yaml
embedding:
  provider: ollama
  model: qwen3-embedding
  dimensions: 1024      # truncagem MRL; null = nativo (qwen3-embedding 8B = 4096)
  # base_url: http://localhost:11434   # opcional; host nativo do Ollama
```

Requer: Ollama rodando com o modelo de embedding puxado (`ollama pull qwen3-embedding`).

### Gemini (Google)

```yaml
embedding:
  provider: gemini
  model: gemini-embedding-001
  dimensions: 1024      # MRL; o Google recomenda 768 / 1536 / 3072. null = 3072
```

Requer: `GOOGLE_API_KEY` (ou `GEMINI_API_KEY`) no `.env` — a mesma chave do LLM Gemini. O cliente roda num processo filho (`python -m zettel.embedding_worker`), que não abre o Chroma e encerra depois de uma hora sem pedido. A normalização e a repetição de erro transitório ficam neste processo.

- **Assimétrico:** texto indexado vai como `RETRIEVAL_DOCUMENT`; toda busca (`ask`, `catalog`, RAG do `connect`, `sync`) vai como `RETRIEVAL_QUERY`. Nada a configurar — o Chroma chama o lado de consulta do adaptador.
- **Normalização:** abaixo de 3072 dimensões o Gemini não devolve vetores unitários; o adaptador normaliza, porque o piso de relevância assume norma 1.
- **Limite de requisições:** 429 (`RESOURCE_EXHAUSTED`) e 5xx são repetidos com espera exponencial (1s → 60s, até 6 tentativas) e aviso no log. Um limite por minuto se resolve sozinho; cota diária esgotada ainda falha. Se um `run-all` cair no meio, rodar a fase de novo retoma de onde parou.
- **Custo:** `gemini-embedding-001` é precificado pelo mapa do LiteLLM e aparece em `zettel status` como qualquer embedding pago.

Depois de trocar para o Gemini, os limiares **precisam** ser remedidos (veja abaixo): consulta × documento dá similaridades diferentes de documento × documento.

Para adicionar outro provider: uma entrada em `_EF_BUILDERS` (`zettel/index.py`), um método `_build_*_ef` e o nome no `Literal` de `EmbeddingConfig.provider` (ADR-052).

### `allow_fallback`

`allow_fallback: false` (padrão) faz o sistema **falhar** se a API key estiver ausente (OpenAI ou Gemini), em vez de cair silenciosamente na função de embedding default do Chroma (384 dimensões) — o que misturaria espaços vetoriais incompatíveis sem aviso.

---

## Trocar o modelo de embedding

O espaço vetorial é identificado pela tripla **`provider` / `model` / `dimensions`**, gravada na metadata das coleções do Chroma. Mudar **qualquer um dos três** torna os vetores antigos incompatíveis.

1. Edite `embedding.provider`, `embedding.model` e/ou `embedding.dimensions` (e opcionalmente `base_url`) em `config/config.yaml`.
2. No próximo comando que abre o índice (`harvest`, `extract`, `connect`, `ask`, `reindex`…), o CLI detecta o drift, avisa e pede confirmação.
3. Confirmando (ou passando `--yes`), roda automaticamente um `reindex --force`: regenera todos os embeddings a partir do SQLite, **sem** chamar o LLM e **sem** reescrever notas `.md`.

Forçando na mão:

```bash
python -m zettel reindex --force
python -m zettel reindex --force --yes   # sem prompt (scripts/CI)
```

Sem `--force` após uma troca de modelo, sources/chunks já indexados **não** seriam regenerados (só as notas permanentes), misturando espaços vetoriais. Por isso, ao detectar drift, o `reindex` aplica `--force` automaticamente.

Depois da troca, se a qualidade da busca degradar, recalibre:

- `retrieval.relevance_floor.min_vector_similarity` e `retrieval.chapter_floor.min_vector_similarity` — dependem do modelo; meça com `scripts/probe_relevance_floor.py` (e `--collection chapter_summaries`);
- `linking.dedupe_threshold` e `harvest.duplicate_chunk_threshold` — limiares de dedupe, calibrados sobre distância L2 crua. O segundo só tem efeito com `harvest.semantic_duplicate_enabled: true`.
- `linking.corroborates_min_similarity` — também sobre similaridade vetorial crua, derivada dos hits que o `Retriever` já trouxe no `connect`. Não custa embedding nem chamada de LLM adicionais.

O `zettel doctor` também reporta drift de embedding e a presença da credencial do provider de embedding ("Embedding credential").

---

## Fórmulas e código em PDF

Sem enriquecimento, o Docling detecta uma região de fórmula e escreve só um marcador no lugar — `<!-- formula-not-decoded -->` — e a fórmula nunca chega aos chunks nem ao prompt do `extract`. `formulas.enabled` decodifica a região em LaTeX no próprio texto; `code.enabled` faz o mesmo com blocos de código. Vale só para PDF: Markdown nativo não passa pelo Docling e já traz os dois como texto.

- **Um modelo para os dois.** Ambos rodam o `CodeFormulaV2`, um modelo local de visão, baixado do Hugging Face na primeira colheita com qualquer um ligado. A conversão fica mais lenta nas páginas que têm fórmula ou código.
- **GPU sem `bfloat16` nativo.** O Docling carrega o `CodeFormulaV2` em `bfloat16`. Em GPUs que não suportam esse tipo nativamente (ex.: RTX série 20, compute capability 7.5), o torch o emula gastando *mais* memória que `float32`. Numa RTX 2060 de 6 GB, um PDF de 7 páginas chegou a 8,63 GB de pico e 13 minutos, transbordando para a RAM do sistema, e uma colheita real morreu com corrupção de heap sem traceback. O harvest detecta a GPU e carrega o modelo em `float16` nesse caso: 2,45 GB e 2 minutos, com texto idêntico ao de `float32`. Nenhuma configuração a fazer.
- **Mudar a opção muda o texto extraído.** Ela entra no `docling_config_hash`, então uma colheita retomada não mistura páginas convertidas com e sem enriquecimento.
- **E, com o texto, muda o `chunk_id`.** Recolher uma fonte depois de ligar a opção gera chunks novos: rótulos humanos do gold set presos aos antigos (`evals/gold/`) deixam de corresponder a chunks existentes para essa fonte.

Fontes já colhidas não são reprocessadas sozinhas; para aplicar a uma fonte existente, é preciso recolhê-la.

---

## Ver também

- [Instalação](instalacao.md) — chaves de API e `.env`
- [Recuperação](recuperacao.md) — o que cada knob de `retrieval.*` faz na prática
- [Prompts e taxonomia](prompts.md) — personalizar `prompts/` e `moc_topics.yaml`
- [Arquitetura](arquitetura.md#custos-de-llm-e-embeddings) — como os custos são estimados e registrados
