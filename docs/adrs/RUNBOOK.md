# ADR Runbook — Quick Reference Guide

**Purpose**: Answer "Which ADRs should I read?" for common tasks  
**How to use**: Search by task type, then consult linked ADRs  
**Updated**: 2026-09-06

---

## By Task Type

### Ingestion & Extraction

#### "I want to add support for a new document format (Word, RTF, etc.)"
```
Read ADRs:
  1. ADR-012 (Docling is mandatory PDF extractor)
     → Docling handles PDF extraction + page inference
  2. ADR-014 (Hybrid chunking strategy)
     → Text is split at H3-H6 boundaries, fallback recursive splitter
  3. ADR-007 (Layered hashing)
     → New format must produce deterministic hashes

Questions to answer:
  - Can Docling extract this format, or do you need a separate extractor?
  - How does your format handle heading hierarchy? (H1-H6)
  - How do you assign page numbers? (relevant for citations)
  - Is extraction deterministic across re-runs?
```

#### "PDF extraction is failing / producing bad chunks"
```
Read ADRs:
  1. ADR-012 (Docling + fallback)
     → Docling is primary. If it fails, harvest fails (no fallback).
  2. ADR-013 (3-layer page inference)
     → Page detection: explicit metadata → text pattern → interpolation
  3. ADR-014 (Hybrid chunking)
     → Check if document has H3-H6 headings (structural chunking needs them)

Debug steps:
  - Check Docling version (pinned, not floating)
  - Verify GPU available (soft dependency, CPU fallback ok)
  - Test with `zettel dump-extraction --source-id @citekey` 
    to see extracted text before chunking
  - Check numbered page markers in extracted text (<!-- zettel:page N -->, one per file page)
```

#### "I want to turn semantic duplicate detection (layer 5) on or off"
```
Flag: harvest.semantic_duplicate_enabled (default: false)

Read ADRs:
  1. ADR-046 (Bibliographic duplicate layers)
     -> Layers 3-4 (DOI/ISBN, title+author) cover catalogued material
        deterministically; layer 5 is the net for metadata-less documents
  2. ADR-011 (Three-layer duplicate detection)
     -> duplicate_chunk_threshold 0.88 is uncalibrated; inert while flag is off

The flag gates THREE points at once. Never split them:
  - chunking.chunk_and_persist  -> no chunk embeddings
  - pipeline._process_file      -> layer 5 not consulted
  - rebuild.run_reindex         -> `chunks` collection untouched (not even --force reset)

Turning it ON:
  1. Set harvest.semantic_duplicate_enabled: true in config/config.yaml
  2. Run `zettel reindex --collection chunks` to populate the target index
     from the corpus you already have
  - Without step 2 the layer queries an empty collection and detects nothing

Turning it OFF with the collection already populated:
  - Safe. Deletes (rechunk/purge/delete-source) stay unconditional, so cleanup
    still works. The stale collection is simply ignored.

Impact:
  - Chunk embedding is the largest single slice of harvest wall-clock
    (~2s/chunk on a local model; a 47-chunk source is ~90s)
  - SQLite and FTS5 keep every chunk in BOTH modes -- only the vector index
    is skipped. Nothing else reads that collection.
  - Gating only the write side would make layer 5 query an index the pipeline
    stopped populating: a SILENT FALSE NEGATIVE, not an error

Decide by corpus, not by taste:
  - Mostly catalogued material (DOI/ISBN, reliable title+author) -> leave off
  - Lots of handouts, coursepacks, coverless PDFs -> turn on and reindex
```

#### "I want to change chunk size or overlap"
```
Read ADRs:
  1. ADR-014 (Hybrid chunking strategy)
     → Global config, not per-document
  2. ADR-007 (Layered hashing)
     → Changing chunk boundaries invalidates stored checksums
     → Old sources must be re-harvested

Impact:
  - ⚠️ All previously harvested sources will have different chunk hashes
  - ⚠️ Dedup layer-5 (semantic) will re-trigger on "previously seen" content
       (only when harvest.semantic_duplicate_enabled is true — off by default)
  - ⚠️ No automatic migration; operator must decide which sources to rechunk

Before changing:
  - Document why change is necessary
  - Plan re-harvest of critical sources
  - Test on subset first
```

---

### Literature Notes & Review

#### "Confidence thresholds (0.4 / auto-approve) seem wrong"
```
Read ADRs:
  1. ADR-017 (Confidence-band HITL approval gate)
     → Thresholds are initial heuristic estimates, not empirically calibrated
     → YAML is the operational source for auto_approve_min_confidence
       (may differ from the ADR historical default 0.7)
  2. ADR-016 (Post-approval dedup timing)
     → Dedup happens after approval, not before

Also see:
  - CLAUDE.md Phase 2b (review.py) — same heuristic intent
  - config/config.yaml literature_review.auto_approve_min_confidence
  - review.py _LOW_CONFIDENCE_MAX = 0.4 (hard-coded very-low cut)

Action — measure first, never retune from intuition:

  .venv/Scripts/python.exe scripts/calibrate_review_confidence.py

  Rescores every chunk from the persisted summary_json. ZERO LLM calls,
  zero embedding calls — it reads only data extract already wrote. Prints:
    - old vs new distribution (min / median / max / stdev / pass rate)
    - a threshold sweep, so you pick a cut with the curve in front of you
    - a REACHABILITY table (see below)
    - a warning when the corpus is a single source

  Reachability is the check that matters. Before issue #152 a chunk at
  relevance_score == min_relevance_score had a ceiling of 0.70 against a
  0.75 threshold: an entire class of valid candidates could NEVER
  auto-approve, and that read as "the model is strict" rather than as the
  structural bug it was. If any row prints INALCANCAVEL, the weights are
  wrong — not the threshold.

  Since #152 the threshold is NOT a percentile. It sits just under the
  score a flawless chunk earns at the relevance floor (0.80), so a chunk
  auto-approves unless a defect was actually detected — the filter dropped
  a candidate. Moving it up starts
  rejecting clean chunks for no nameable reason; moving it down stops
  catching real defects. Change the WEIGHTS only with the harness output
  and a reachability table attached to the GitHub issue.

  Then: monitor how many drafts land in each band after harvest/extract,
  and open an issue with the numbers if the workload looks unbalanced.

Caveat: a calibration is only as wide as its corpus. The current default
was set on 1 source / 13 scored chunks — provisional, not calibrated.
Re-run the harness after harvesting a broader corpus.
```

#### "Web review UI should approve below-threshold chunks"
```
Read ADRs:
  1. ADR-018 (Web/CLI validation asymmetry)
     → Server-side enforcement: both web and CLI respect threshold
  2. ADR-017 (Confidence bands)
     → Threshold is a uniform gate, not a display hint

Status:
  - ✅ ADR-018 resolved: threshold now enforced server-side
  - ❌ No implicit override path (was a security gap)
  - 💡 If override needed in future: explicit "Force Approve (admin)" 
       button with audit trail (not yet implemented)

If urgent:
  - Create GitHub issue: "Need explicit force-approve mechanism for review UI"
  - Reference ADR-018 for context
```

#### "Literature notes are not being indexed into Chroma"
```
They are not supposed to be. The `literature_notes` collection was REMOVED
(ADR-015, amendment 2026-09-07) because nothing ever read it back.

Read ADRs:
  1. ADR-015 amendment  -> LIT notes live in the vault + SQLite only
  2. ADR-036            -> LIT targets are not in the topic index at all
                           (amended 2026-09-10); the Retriever scores permanent notes
  3. ADR-002            -> 5 collections: sources, chunks, permanent_notes,
                           mocs, chapter_summaries (ADR-047)

If what you actually want is "find the source material about X":
  - `zettel summarize` then `zettel catalog "assunto"` (ADR-047)
  - That is the supported path; LIT notes were never searchable.
```

#### "Chapter/source summaries: which ADR, and what is safe to tune?"
```
Read ADRs:
  1. ADR-047 (Chapter summaries as a library-level routing index)
     -> chapter = search unit (embedded); source summary = reduce (NOT embedded)
  2. ADR-036 -> the "routing, not representation" rule this depends on
  3. ADR-015 amendment -> why a new collection needs a named reader
  4. ADR-043 -> why an LLM summary may route but never be evidence

Commands:
  zettel summarize [--source-id @Citekey]   # LLM, gated by chapter_checksum
  zettel catalog "assunto" [--show-context] # NO LLM, ever

Regeneration is checksum-gated:
  - summary_checksum == chapter_checksum  -> skipped, zero cost
  - a rechunk/re-harvest changes chapter_checksum -> summary marked STALE
  - stale summaries are flagged, never deleted (a good summary should not be
    lost to a trivial re-chunk)

retrieval.chapter_floor -- measured, but re-measure on YOUR corpus:
  scripts/probe_relevance_floor.py --collection chapter_summaries

  Measured 2026-09-07 over 71 summarized chapters (ollama/qwen3-embedding@1024d):
    off-domain (6 queries): min 0.676 | median 0.685 | max 0.693
    self-match (20 titles): min 0.745 | median 0.821 | max 0.883
    margin 0.052 -> floor belongs in (0.693, 0.72];  SET TO 0.70

  It is a SEPARATE object from the note floor even though both read 0.70 today
  -- two independent measurements agreeing, not inheritance. The test pins them
  as separate objects and does NOT assert the values differ.

  The margin is thin: off-topic chapters land at 0.707-0.723. Raising toward
  0.72 costs real recall (the probe says so). A rejected chapter still appears
  in `candidates` with its floor_reason, so an over-strict floor is visible.

  The number does NOT transfer across embedding models. Re-probe after a swap.

Turning a summary into evidence is OUT OF BOUNDS:
  - `ask` must never reach search_chapter_summaries / query_chapter_summaries
  - tests/test_catalog.py parses zettel/ask.py and fails if it does
```

---

### Permanent Notes & Graph

#### "Quero escrever notas no Obsidian, sem rede, e sincronizar depois"
```
Read ADRs:
  1. ADR-066 (Obsidian as an offline authoring surface)
     → templates gerados dos scaffolds, setup do Templater no init, sync sem embedding
  2. ADR-030 (Manual notes adopted at sync time)
     → sync-manual e o unico ponto de adocao; notas manuais nao passam pelo portao
  3. ADR-064 (Managed blocks refuse malformed markers)
     → nota editada a mao com marcador quebrado e recusada, nunca reescrita

Debug:
  - `zettel doctor`: "Obsidian (templates)", "Vetores de notas", "Notas sem arquivo"
  - `zettel sync-manual`: lista "Nao adotada" (motivo por nota) e vetores pendentes
  - Nota apagada no vault: o proximo `sync-manual` remove a linha (manual ou pipeline); `sync-manual --undelete` devolve o texto em 24 h
```

#### "Permanent notes are not retrievable via hybrid search"
```
Read ADRs:
  1. ADR-003 (Hybrid dense+BM25 retrieval with RRF + relevance floor)
     → Dense embedding + BM25 + relevance floor + graph expansion
  2. ADR-010 (Result transparency: hits vs candidates)
     → Results show both high-confidence hits and near-miss candidates
  3. ADR-009 (Graph-based expansion)
     → Optional BFS expansion finds conceptually-opposite notes (contradicts edge)

Debug:
  - Run `zettel ask "your query" --show-context` to see what retrieval finds
  - Check `candidates` list: was the note near-miss but below floor?
  - If so, check `floor_reason` for why it was rejected
  - Try graph expansion: `zettel ask "..." --hop-depth 2`
```

#### "Uma pergunta fora do acervo devolve notas / o piso deixa passar ruido"
```
Read ADRs:
  1. ADR-003 + seu ADDENDUM de 2026-09-09 (bypass do BM25)
  2. ADR-010 (hits vs candidates -- o motivo aparece em --show-context)
  3. ADR-047 (o `catalog` nao tem triagem de LLM, entao expoe o piso cru)

O bypass lexical tem DUAS condicoes, nao uma:
  bm25_bypass_max_rank      (5)    -> criterio RELATIVO: foi bem entre os que casaram
  bm25_bypass_min_coverage  (0.5)  -> criterio ABSOLUTO: quanto da pergunta esta na nota

Por que o rank sozinho nao bastava: `_fts_match_expr` junta os termos com OR, e
quando o pool de match e menor que o corte, "top 5" quer dizer "todos". Medido
em 2026-09-09, "como fazer risoto de cogumelos" casava 4 notas pela palavra
"fazer" e as 4 furavam o piso com similaridade 0.58-0.64.

Diagnostico, nesta ordem:
  1. `zettel ask "<pergunta>" --show-context` e leia o floor_reason de cada linha.
     Ele nomeia as duas etapas, ex.:
       "cobertura lexical 33% < 50% (bm25 rank 1), sem bypass; similaridade 0.64
        abaixo do piso (0.70)"
  2. Se muita coisa passa por "match lexical forte", meca:

     .venv/Scripts/python.exe scripts/probe_bm25_bypass.py

     Zero chamada de LLM e zero embedding -- so SQLite/FTS5. Ele avisa quando o
     pool de match e menor que bm25_bypass_max_rank (o sintoma da causa-raiz) e
     varre o limiar de cobertura mostrando os dois lados do trade-off.
     EDITE a lista dentro-do-dominio (--in-domain-file): a embutida descreve
     ESTE acervo.
  3. Se o problema for similaridade e nao lexical, o probe do piso e outro:
     scripts/probe_relevance_floor.py

Ao mexer no limiar, a regra inegociavel: MANTENHA consultas de um termo so
(siglas, jargao) na banda dentro-do-dominio. E o caso de uso que o bypass existe
para resgatar (ADR-003); elas marcam cobertura 1.00 e qualquer gate que as mate
esta errado, por melhor que suprima ruido. Foi por isso que a cobertura venceu
"casar pelo menos N termos": N>=2 tornaria o bypass inalcancavel para uma sigla.

  bm25_bypass_min_coverage: 0.0 restaura o comportamento antigo (so rank).
```

#### "I want to change note relation types (contradicts, supports, etc.)"
```
Read ADRs:
  1. ADR-008 (Repository pattern: StateDB and VectorIndex)
     → Relation types stored in note_connections table
  2. ADR-009 (Graph expansion)
     → Each relation type has a weight (contradicts highest priority)
  3. ADR-003 (Hybrid retrieval)
     → Graph expansion uses these weights to score neighbors
  4. ADR-009 amendment (manual origin)
     → Body wikilinks are `related` + `origin=manual` and weighted as `manual` (0.95)

Before changing:
  - Update weights in DEFAULT_RELATION_WEIGHTS (config.py)
  - Re-run `zettel sync-manual --rebuild-graph` if you change existing edges
  - Test retrieval with new weights
  - Do not downgrade an already-typed LLM edge when the author also writes the wikilink
```

---

### MOC Generation & Clustering

#### "MOC clusters don't match my taxonomy"
```
Read ADRs:
  1. ADR-019 (Taxonomy-first MOC clustering with UMAP+HDBSCAN)
     → Primary: embed category labels as `{pilar}: {categoria}`, assign, cluster within
  2. ADR-004 / ADR-042 (YAML-first; domain is top-level, not a gardener field)
     → moc_topics.yaml defines category labels; category names must be globally unique
  3. ADR-021 (Single LLM call per cluster routing)
     → Each cluster routed through signature match → overlap → category → generation

Debug:
  - Check moc_topics.yaml: are your categories defined?
  - Run `zettel garden --recreate` to force regeneration
  - Check config.gardener.cluster_within_category (should be true for taxonomy-first)
  
If labels don't match:
  - Edit moc_topics.yaml
  - Re-run garden (ADR-021 will reuse existing MOCs if overlap >= threshold)
```

#### "Hub MOCs are empty / not generating"
```
Read ADRs:
  1. ADR-020 (Hub-anchored MOC generation)
     → Complementary to taxonomy-first; opt-in via `--hubs` flag
  2. ADR-021 (Single-call routing)
     → Each hub cluster routed through same decision tree
  3. ADR-009 (Graph expansion)
     → Hub neighborhoods discovered via BFS over note_connections

Debug:
  - Are notes actually connected? (check note_connections table)
  - Run `zettel garden --hubs --recreate` to force regeneration
  - Check config.hub_mocs settings (percentile vs absolute ranking) and gardener.proposed_edge_factor
  - Verify notes are "approved" status (only approved notes included)
```

#### "MOC generation is taking too long"
```
Read ADRs:
  1. ADR-021 (Single LLM call per cluster routing)
     → Hard ceiling: one LLM call per cluster
  2. ADR-007 (Layered hashing)
     → Signature matching avoids redundant LLM calls
  3. ADR-003 (Hybrid retrieval)
     → Graph expansion adds query cost (bounded by max_neighbors)

Optimization:
  - Check how many clusters are being generated
  - If many identical clusters: ADR-021 routing should skip LLM via signature match
  - If overlap detection is slow: check overlap_threshold (may be too strict)
  - If graph expansion is slow: reduce max_hops or hop_decay
```

---

### LLM & Caching

#### "LLM calls are expensive / I want to reduce cost"
```
Read ADRs:
  1. ADR-025 (System+Human prompt split)
     → Stable system instructions → prefix reuse on OpenAI/Gemini/Ollama
     → Anthropic explicit cache_control hint
  2. ADR-007 (Layered hashing)
     → Deterministic LLM call caching: same input → cached response
  3. ADR-024 (Multi-provider strategy)
     → Can switch providers via config (OpenAI/Anthropic/Gemini/Ollama)

Cost-saving levers:
  - ✅ Prompt caching: already on (ADR-025, config.llm.prompt_cache)
  - ✅ Deterministic caching: already on (ADR-007, llm_cache table)
  - ✅ Confidence-band review: only approve high-conf → less downstream LLM calls
  - ✅ Single-call routing: MOC generation limited to 1 call per cluster
  - 🔧 Switch provider: edit config.yaml llm.provider
  - 🔧 Reduce garden frequency: garden only when new notes added
```

#### "I want to switch from OpenAI to Anthropic (or vice versa)"
```
Read ADRs:
  1. ADR-024 (Multi-provider LLM strategy)
     → Provider chosen at startup via config.yaml
  2. ADR-025 (System+Human prompt split)
     → Works with any provider; Anthropic gets explicit cache hints

Steps:
  1. Edit config/config.yaml:
     llm:
       provider: anthropic  # was: openai
       model: claude-3-5-sonnet-20241022
  2. Set ANTHROPIC_API_KEY in .env
  3. Re-run pipeline (all LLM calls go through new provider)
  4. ⚠️ Note: llm_cache checksums don't change, so cached responses reused
     (this is good — no cost spike on switch)
```

#### "I want to use a local LLM (Ollama)"
```
Read ADRs:
  1. ADR-024 (Multi-provider strategy)
     → Ollama supported via LangChain ChatOllama client
  2. ADR-025 (Prompt caching)
     → Ollama works but no explicit cache hints (still benefits from split)

Setup:
  1. Start Ollama locally: ollama serve
  2. Edit config/config.yaml:
     llm:
       provider: ollama
       model: llama2  # or your model
       base_url: http://localhost:11434
  3. Test: .venv/Scripts/python.exe -m zettel status
  4. Run pipeline (will use local Ollama)

Note:
  - Cost tracking will show $0 (local LLM)
  - Prompt cache doesn't apply (Ollama limitation)
```

#### "LLM is down / connection refused / extract marked every chunk failed"
```
Read ADRs:
  1. ADR-059 (Fail-fast on LLM unavailability)
     → Transport/auth errors abort harvest/extract/connect on the first item
     → That item stays pending (not failed); re-run the same command
  2. ADR-024 (Multi-provider strategy)
     → No automatic fallback to another provider
  3. Images (rate_limit_abort_after) are a different policy: consecutive 429s

Debug:
  - Message starts with "LLM indisponível"
  - llm.max_retries is the per-call HTTP budget; then the phase stops
  - zettel retry-failed is for parse/content failures, not an outage
  - Check the provider is up (Ollama running, API key, model pulled)
```

#### "Gemini thinking is on / I want to turn reasoning off"
```
Read ADRs:
  1. ADR-048 (Per-phase LLM thinking mode)
     -> llm.<fase>.thinking: null = default do vendor; false ou 0 desliga
     -> niveis: minimal | low | medium | high; inteiro = budget em tokens
  2. ADR-024 (Multi-provider strategy)
     -> o mapeamento vive so em get_llm; nao ha fallback de provider

Debug:
  - Connect usa Gemini 3; thinking costuma vir ligado no vendor
  - Anthropic Haiku/Sonnet 5.5 e Opus 5.x: get_llm omite temperature/top_p;
    thinking false vira output_config.effort low (nao {type: disabled})
  - Trocar thinking invalida o cache SQLite daquela chamada
```

---

### Web UI & Job Queue

#### "Web review job is stuck / taking too long"
```
Read ADRs:
  1. ADR-023 (SQLite-backed persistent job queue)
     → Single worker thread; one job at a time (409 on second submit)
  2. ADR-022 (FastAPI server-rendered)
     → SSE streams progress; no bidirectional client state

Debug:
  - Check web_jobs table for status (queued/running/completed/failed/interrupted)
  - View web_job_events for progress checkpoints
  - If running: wait (single worker, no parallelism)
  - If stuck: restart server (jobs marked interrupted on startup)
  
Limits:
  - No concurrent jobs (by design, to protect shared SQLite/vault)
  - Single Uvicorn worker (no multiprocessing)
```

#### "Web UI validation is too strict / too loose"
```
Read ADRs:
  1. ADR-018 (Web/CLI validation asymmetry)
     → Both now enforce threshold server-side (was a gap)
  2. ADR-022 (FastAPI server-rendered)
     → All form validation is server-side + client-side hints
  3. ADR-004 (YAML-first config)
     → Thresholds configured globally

To adjust:
  - Edit config/config.yaml: literature_review.auto_approve_min_confidence
  - The new number is still a heuristic (ADR-017), not a calibrated contract
  - Both CLI and web will enforce the new threshold
  - No bypass path (security by design)
  - Changing the 0.4 very-low cut requires a code change in review.py
    (propose via GitHub issue; see "Confidence thresholds" above)
```

---

### Persistence & Dual-Store

#### "SQLite and ChromaDB are out of sync"
```
Read ADRs:
  1. ADR-005 (Dual-store persistence without cross-store transactions)
     → SQLite and ChromaDB write separately; inconsistency window exists
  2. ADR-001 (SQLite with WAL+FTS5)
     → SQLite is source of truth for state
  3. ADR-008 (Repository pattern)
     → StateDB and VectorIndex are the access layer

Recovery:
  1. Run `zettel reindex` to rebuild ChromaDB from SQLite
     (reads all notes/chunks from SQLite, re-embeds into Chroma)
  2. Or `zettel sync-manual --rebuild-graph` (re-indexes only manual notes)
  
Prevention:
  - Single worker job queue (ADR-023) limits concurrent mutations
  - Phase-based checkpointing (status fields) tolerates partial failure
  - No guaranteed protection; manual reconciliation is the safety net
```

#### "I'm getting 'file already exists' on harvest"
```
Read ADRs:
  1. ADR-011 (Three-layer duplicate detection)
     → File hash → extraction hash → semantic similarity (in order)
  2. ADR-007 (Layered hashing)
     → Each layer produces checksums for comparison

Debug:
  - Layer 1 (file hash): Is the exact same file in inbox twice?
  - Layer 2 (extraction hash): Did you export the same PDF in different format?
  - Layer 3 (semantic): Is this a reformatted version of an existing source?

Action:
  - Remove duplicate file from inbox
  - Or use `--force` to re-harvest (careful!)
  - Or use `--skip-duplicates` to skip all duplicates
```

---

### Configuration & Schema

#### "I want to add a new configuration option"
```
Read ADRs:
  1. ADR-004 (YAML-first configuration)
     → All keys must be in config.yaml (Pydantic defaults are fallback only)
  2. ADR-006 (Pydantic v2 config DTOs)
     → config.py defines schema; YAML provides values

Steps:
  1. Add field to config.py schema (nested class, typed)
  2. Add field to config/config.yaml with a value
  3. Access via config.<path>.<to>.<field>
  
Example:
  config.py:
    class GardenerConfig(BaseModel):
      new_option: str = Field(default="value")
  
  config.yaml:
    gardener:
      new_option: value
  
  In code:
    cfg = AppConfig()
    print(cfg.gardener.new_option)
```

#### "I want to change how configs are loaded"
```
Read ADRs:
  1. ADR-004 (YAML-first configuration)
     → Single source of truth is config.yaml
  2. ADR-006 (Pydantic v2)
     → Validation is strict; all keys checked
  3. ADR-001 (SQLite state)
     → Some runtime state is persisted (separate from config)

⚠️ Before changing:
  - Config loading is used by 25+ modules
  - Tests rely on Field defaults when config.yaml is missing
  - Changing validation could break unrelated code
  
Recommended:
  - Keep YAML-first pattern
  - Add a --validate-config flag if needed
  - Document any breaking changes in migration guide
```

---

## By Module (What ADRs Govern This Code?)

| Module | Key ADRs | Governance |
|--------|----------|-----------|
| **harvester/** (package) | 011, 012, 013, 014, 027, 033, 046 | Extraction strategy, chunking, dedup (5 camadas), paging, package layout |
| **extractor.py** | 015, 016, 025, 034, 042, 045 | Literature note format, dedup timing + **scope (per-source)**, prompting, domain few-shots |
| **review.py** | 016, 017, 018, 045 | Approval gate, thresholds, validation, dedupe escopada por fonte |
| **connector/** (package) | 003, 009, 010, 025, 043, 045, 053 | Retrieval (RAG), graph expansion, distant analogies as suggestions, corroboracao entre fontes, `extends` do refine_existing, package layout |
| **retrieval.py** | 003, 009, 010, 043, 047 | Hybrid fusion, floor (parametrizado; bypass = rank + cobertura), graph expansion, distant-analogy, resumos de capitulo |
| **gardener.py** | 019, 021, 025, 042 | Taxonomy clustering, routing, prompting |
| **gardener_hub.py** | 020, 021, 025 | Hub MOCs, routing, prompting |
| **web/ (pacote), web_app.py** | 022, 023, 018, 039, 040 | Server rendering, job queue, validation, JSON pickers |
| **config.py** | 004, 006, 042 | YAML-first, Pydantic schema, DomainConfig |
| **state.py** | 001, 005, 007, 008, 047 | SQLite persistence, hashing, repository pattern, resumos + FTS de capitulo |
| **index.py** | 002, 008, 015, 047 | ChromaDB (5 colecoes; `literature_notes` removida, `chapter_summaries` adicionada), repository pattern |
| **llm.py** | 024, 025 | Multi-provider, prompt caching |
| **article.py** | 028, 003, 009, 010, 024, 025 | Article domain helpers: catalog, outline, drafting, assembly, judge |
| **article_graph/** (package) | 028, 029 | LangGraph orchestration (13 nodes, HITL interrupts, judge loop), package layout |
| **ask.py** | 003, 009, 010 | Hybrid retrieval, relevance floor, graph expansion |
| **summarize.py** | 047, 007, 025, 037 | Resumo de capitulo/fonte, gate por checksum, blocos no vault |
| **catalog.py** | 047, 010, 003 | Busca de catalogo (dois sinais, sem LLM) |
| **cli/** (package) | 026, 032 | Typer/Rich framework (all commands routed through), package layout |
| **domain_examples.py** | 042 | Leaf loader for few-shots (`domain.examples_path`) |
| **manual_lit.py** | 030, 043 | Manual LIT adoption; `suggest-links` without Prompt 2 |
| **sync.py** | 030, 031, 059, 066 | Adoption, images, sync offline (vetores pendentes), grafo manual em duas passadas, notas movidas/apagadas |
| **obsidian.py, new_note.py** | 030, 066 | Templates do Obsidian gerados dos scaffolds, setup do Templater no `init` |

---

## Troubleshooting Flowchart

```
"Something is broken"
  │
  ├─ Ingestion/Harvest issue?
  │  └─ Check: ADR-011, ADR-012, ADR-013, ADR-014
  │
  ├─ Literature notes / Review issue?
  │  └─ Check: ADR-015, ADR-016, ADR-017, ADR-018
  │
  ├─ Retrieval / Search issue?
  │  └─ Check: ADR-003, ADR-009, ADR-010
  │
  ├─ MOC generation issue?
  │  └─ Check: ADR-019, ADR-020, ADR-021
  │
  ├─ Web UI / Job queue issue?
  │  └─ Check: ADR-022, ADR-023
  │
  ├─ Data consistency issue?
  │  └─ Check: ADR-001, ADR-005, ADR-007, ADR-008
  │
  ├─ Configuration issue?
  │  └─ Check: ADR-004, ADR-006
  │
  └─ LLM / Cost issue?
     └─ Check: ADR-024, ADR-025
```

---

## When to Create a New ADR

You should open a GitHub issue for a new ADR if you find yourself:
- Designing a new feature that affects architecture (not just tactics)
- Making a choice between multiple technical strategies
- Setting a pattern that future code will follow
- Accepting a trade-off that's not obvious

**Don't** open an ADR for:
- Bug fixes (document in PR)
- Behavior-preserving refactoring inside a module (document in commit message)
- One-off feature tweaks

**Exception — structural refactors do get an ADR.** When a refactor changes module boundaries or the
public import surface (splitting a monolith into a package, moving a public API), record it: future
readers need to know why the layout is what it is, and the import rules are a pattern future code
follows. Precedents: [ADR-027](./generated/HARVEST/ADR-027-harvest-phase-as-python-package.md)
(`harvester.py` → `harvester/`) and
[ADR-029](./generated/QA-WRITING/ADR-029-article-graph-as-python-package.md)
(`article_graph.py` → `article_graph/`).

---

**Last updated**: 2026-09-01  
**Maintained by**: Architecture team  
**Related documents**: [ADR-INDEX.md](./ADR-INDEX.md), [ACTION-PLAN-2026-08-31.md](./ACTION-PLAN-2026-08-31.md)
