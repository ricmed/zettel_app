# CLAUDE.md

This file gives Claude Code (claude.ai/code) and other agents the working knowledge of this repository: conventions, commands, invariants that tests enforce, the seams to patch, and the current value of every knob that was measured. Rationale, measurement history and user-facing detail live elsewhere (see "Where to read more" at the end); when a fact here needs its story, follow the ADR it names.

Keep this file under 80 KB with no line over 1,500 characters (`tests/test_docs_adr_references.py`). A new behaviour gets one or two sentences here and its detail in the ADR or in `docs/`.

## Important Conventions

- All generated content is in **PT-BR** by default (configurable via `config.yaml`). This file and code identifiers are in English; the Estante module keeps comments and values in PT-BR.
- **No backward compatibility.** The vault and `state.db` are development data and can be reset at will. There is no migration layer: a schema change means `zettel init --reset`. Do not add legacy paths, shims or fallbacks for old data.
- Do not write junk code. Implement changes in an organized and concise manner, matching the surrounding code.
- Dependencies are managed with **uv**.
- Vault note filenames: `PREFIX - IDENTIFIER - slug.md`. SRC and the literature index use `AuthorYear` (Unicode letters allowed, e.g. `Gonçalves2021`); granular LIT is `LIT - AuthorYear - pNNN - topic-NNNN.md`; ZTL/MOC/PRJ use a ULID. The citekey keeps only letters and digits from the surname; vault path builders drop `/`, `\` and `..`. `@` belongs in `source_id` and the CLI, never in vault paths.
- Vault structure: `00_Inbox/`, `10_Sources/` (SRC, also the shelf card, ADR-070), `20_Literature/` (index at folder root + `{Citekey}/` granular notes), `30_Permanent/`, `40_MOCs/`, `50_Projetos/` (Mesas, ADR-067), `90_Assets/`.
- IDs: sources `@citekey`; chunks `source_id::chapter_id::short_hash`; concepts `{chunk_id}::concept::{8 hex}`; notes, MOCs and projects ULID.
- ChromaDB metadata accepts only str/int/float/bool; lists are joined with `", "` by `_sanitize_metadata()`.
- Windows cp1252 console: no Unicode arrows or special characters in CLI help strings (UnicodeEncodeError).
- Files written for the vault use `newline="\n"` (Windows would write CRLF).
- Branches, issues, PRs and commits follow `CONTRIBUTING.md` (mirrored by `.cursor/rules/entrega.mdc` and `.agents/rules/entrega.md`; Antigravity entrypoint in `AGENTS.md`). Commit only what changed in the current session.

## Build & Run Commands

```bash
# Fresh clone: installs uv, picks the torch build (nvidia-smi -> cu126, else cpu), .env + SESSION_SECRET, init, doctor
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1 # scripts/setup.sh on Linux/macOS

# Install by hand: torch comes in through Docling, the extra picks the build
uv sync --extra cu126 # or --extra cpu; then uv run --no-sync (plain uv run drops the extra)

# Run the CLI (all commands go through this)
.venv/Scripts/python.exe -m zettel <command>

# Run all tests
.venv/Scripts/python.exe -m pytest tests/ -v

# Edit loop: skip the slow tests (UMAP, Docling, scikit-learn, subprocesses), in parallel
.venv/Scripts/python.exe -m pytest -m "not slow" -n auto

# Coverage as CI runs it (fails under [tool.coverage.report] fail_under)
.venv/Scripts/python.exe -m pytest -n auto --cov

# Lint / format (Ruff — pyproject.toml, .cursor/rules/python-ruff.mdc)
.venv/Scripts/python.exe -m ruff check zettel tests --fix
.venv/Scripts/python.exe -m ruff format zettel tests

# Single test file / single test function
.venv/Scripts/python.exe -m pytest tests/test_hashing.py -v
.venv/Scripts/python.exe -m pytest tests/test_hashing.py::test_normalize_collapses_whitespace -v

# Check dependencies and config integrity
.venv/Scripts/python.exe -m zettel doctor

# Encrypted backup / restore (.zettelbak). PATH is required; restore writes into this project. See docs/cli.md
.venv/Scripts/python.exe -m zettel backup acervo.zettelbak
.venv/Scripts/python.exe -m zettel restore acervo.zettelbak

# Web UI (not a Typer subcommand — separate FastAPI app)
uvicorn zettel.web:app --host 0.0.0.0 --port 5000

# Web UI and CLI in Docker (TORCH_EXTRA=cpu|cu126; data/, vault/, config/ mounted).
# The vault moves with the state sync (vault_files and /sync/blob), not Syncthing.
docker compose up -d
docker compose run --rm zettel python -m zettel <command>
# Local hub+replica (pre-PR): scripts/local-dual-init.ps1 then local-dual-up.ps1

# Web UI tests, by name (a new tests/test_web_*.py is included automatically)
.venv/Scripts/python.exe -m pytest tests/ -k web

# Replay a run's random order (the seed is printed in the header)
.venv/Scripts/python.exe -m pytest --randomly-seed=N

# Pipeline contract: one Markdown through run-all, fake LLM + token-hash embedding (#322)
.venv/Scripts/python.exe -m pytest tests/test_pipeline_smoke.py -v

# Ask evaluation harness (offline: no LLM, no network)
.venv/Scripts/python.exe -m pytest tests/evals/ -v
.venv/Scripts/python.exe -m zettel.evals.replay evals/configs/current-ask.yaml

# Typed decision layer (ADR-055): gold-set probe (live, needs --yes) and shadow report (offline)
.venv/Scripts/python.exe scripts/probe_jev_gold.py --task extract --lang en
.venv/Scripts/python.exe scripts/report_decision_shadow.py
```

### Environment

- Python 3.12, venv at `.venv/`, `pyproject.toml` + `uv.lock` (`pylock.toml` is `uv export --format pylock.toml`). The `dev` group holds test-only packages (`hypothesis`, `pytest`, `ruff`).
- torch/torchvision come in through Docling. The `cpu` and `cu126` extras (conflicting, both `<2.14`) only pick the build from the PyTorch index. uv has no default extra: after `uv sync --extra ...` run with `uv run --no-sync` or the venv interpreter, or a plain `uv run` swaps in Docling's PyPI torch.
- The cu126 Windows `torchvision` wheels in `uv.lock` carry hashes measured from the download (that index publishes no sha256). On a torch/torchvision hash mismatch the setup script refreshes only those two lock entries and syncs once more.
- `.env` is loaded by python-dotenv (not system env vars). `SESSION_SECRET` (web login), `ZETTEL_MCP_TOKEN` and `ZETTEL_SYNC_TOKEN` are read from the process environment at startup, not from `config.yaml`. `ZETTEL_SYNC_ROLE`, `ZETTEL_SYNC_UPSTREAM_URL`, `ZETTEL_SYNC_CARRY_NOTE_BODIES` and `ZETTEL_SYNC_INTERVAL_SECONDS`, when non-empty, override `sync.*` after the YAML load (Coolify panel or `.env`). `ZETTEL_CONFIG` points `create_app()` / `WebApplication` at an alternate YAML (tests).
- `config.device` is `auto`.

### CI and test strategy (ADR-065)

- CI (`.github/workflows/tests.yml`) runs `uv sync --frozen --extra cpu`, `ruff check`, `ruff format --check` and `pytest -n auto --cov` on every push to `main` and every PR, and uploads `coverage.xml`. `[tool.coverage.report] fail_under` is the measured total rounded down and only rises.
- On a PR, the `measurements` job (`python -m zettel.evals.measurement_map --base origin/main`, #333) comments which gold-set measurements in `evals/measurement_map.yaml` cover the change. A new prompt, or a renamed config key the map names, fails `tests/evals/test_measurement_map.py` until the map says which measurement covers it or why none does.
- `[tool.pytest.ini_options]` (#326): `--strict-markers --strict-config`; a `DeprecationWarning` from `zettel` is an error, third-party warnings are ignored only by name with reason and issue; `timeout = 300`; `pytest-randomly` shuffles every run. Marker `slow` is for tests whose own body needs UMAP/numba, Docling, scikit-learn or a subprocess, plus the pipeline smoke test.
- No wall-clock assertion outside `slow` (a growth rate is a ratio of two sizes, interleaved, best of five). Waiting on the web worker goes through `tests.web_support.wait_for_job` (condition + 30 s deadline), never a fixed count of sleeps.
- **Hermetic suite (#324).** `tests/conftest.py` sets `LITELLM_LOCAL_MODEL_COST_MAP` before anything imports litellm, and an autouse fixture refuses every `connect`/`getaddrinfo` outside loopback (`NetworkBlockedInTests`) and removes the `*_PROXY` variables. Loopback stays open for asyncio's Windows self-pipe and the web `TestClient`.
- A test that needs the real `VectorIndex`/Chroma takes the `token_hash_embedding` fixture (offline unit-norm embedding in `tests/fakes.py`, registered in `index._EF_BUILDERS`). Never `allow_fallback=True`: Chroma's default downloads an 83 MB ONNX model.
- `tests/fakes.py` is a helper module: test files import from it, never from each other. `FakeVectorIndex` (#327) is the canonical index double (real signatures, per-collection stores, configured hits as id -> cosine distance, `fail_on`, `calls_to` / `deleted`). Other behaviour subclasses it with the real parameter names; `tests/test_fakes_contract.py` checks signatures and result shapes, requires every index fake to derive from it and forbids imports between test files.
- Web tests share `tests/web_support.py` (`web_test_client`, `login`, `wait_for_job`) and the `web_client` fixture. CLI tests use `tests/cli_support.py` (`cli_instance`: operational config moved into `tmp_path`, offline embedding, `install_fake_llm`).
- `tests/test_threshold_boundaries.py` probes the retrieval thresholds at `theta ± 0.005` and `theta`, reading `theta` from `AppConfig`: `retrieval.relevance_floor`, `retrieval.chapter_floor`, `linking.corroborates_min_similarity` and `linking.distant_analogy_min_similarity` (`tests/test_decision.py` does `decision.corroborates_band_min`). `linking.dedupe_threshold` and `harvest.duplicate_chunk_threshold` have no boundary probe. `tests/test_config.py` pins `config.yaml` to the schema defaults.

## Architecture

Pipeline that converts PDF/Markdown files into Obsidian-compatible Zettelkasten notes:

```
harvest → extract → review → connect → garden
```

Side paths: `summarize`/`catalog` (routing artifacts), `sync-manual` (notes written by hand), `ask`/`article`/`skill` (reading the vault), the Estante (bookshelf) and the Mesa (writing projects). User-facing detail of each phase is in `docs/pipeline.md`; the decision records are indexed in `docs/adrs/ADR-INDEX.md`.

### Phase 1 — harvest (`zettel/harvester/`, `paging.py`)

- Scans `data/inbox/`, extracts text, generates citekeys, writes the SRC (`SRC - AuthorYear - slug.md`) and the literature **index** (`LIT - AuthorYear - slug.md`), chunks, runs duplicate detection and indexes chunks. It does not write per-chunk LIT files.
- **PDF is Docling only** (ADR-012): no fallback; a missing Docling or a failed conversion raises `harvester.extract.PdfExtractionError`. One `DocumentConverter` per file, released in a `finally`. Before Docling, `assert_pdf_has_text_layer` probes 4 pages with `pypdfium2` and raises `EmptyTextLayerError` for a scan (ADR-033). `compute_docling_config_hash` includes the chunking/image/formula/code knobs and the installed `docling`/`docling-core` versions.
- `extract_text` is the single sanitization point: `text_sanitize.strip_invisible_unicode` runs **before** the extraction checksum. White-on-white and tiny text is signaled (`find_render_hidden_text`) and kept (#248).
- `run_harvest` returns `HarvestOutcome` (`source_ids`, `skipped` for failures — CLI exits 1 —, `declined` for `HarvestDeclined`: reused/skipped duplicate, incomplete bibliography, modified file kept, `embedding_pending` when the source-card vector was not written). One bad file does not stop the inbox. `idx.upsert_source` fails open (ADR-059): an embedding outage still writes the chunks and the next harvest that reaches the index writes the vector.
- **Paging** (ADR-013). PDF content start comes from `/PageLabels`, HITL, `--content-start-file`/`--content-start-book`, or a silent heuristic; `--skip-paging` forces 1=1. Pages before the start produce no chunks. Docling's per-page export is persisted as one `<!-- zettel:page N -->` marker per file page in `extracted_text` (used only when it covers `1..total_pages_file`); chunks are located by offset (`exact`/`fuzzy`/`inferred`/`unknown`). The printed number comes from the text-layer series (`source_printed_pages`, read with pdfium) or the linear offset. Docling `prov.page_no` is the file index, not the printed number. **Native Markdown has no pages**: its locator is `section_path`.
- `zettel set-paging` repairs printed numbers without an LLM call (renames granular LIT, rewrites ZTL wikilinks, `page` and `auto-evidence`); it refuses a non-PDF source.
- **Chunking** (ADR-014): structural H3–H6 + LangChain splitter. A fence and its framing prose stay together up to `chunking.chunk_size * fence_section_slack` (1.5); a Markdown table outside a fence is an atom with the same budget, split by row with the header repeated above it. This is representation and cost, not extraction yield.
- **Fences.** `zettel/markdown_fences.py` (leaf module: `iter_fenced_spans`, `offset_is_fenced`, `headings_outside_fences`, `h2_section`) is the only fence scanner. Every Markdown reader goes through it; **never read headings with a raw `^#` regex** (#204). `repair_docling_code_fences` (`zettel/code_fence_repair.py`) rejoins listings cut at page markers, in `extract_pdf_docling` and in `run_rechunk`; text without numbered page markers is unchanged.
- Structure: a single leading H1 in native Markdown is the document title (prefixes every `section_path`); a PDF with a hierarchical outline maps chapter -> H1 and section -> H3.
- Chapter row and its chunks commit in one transaction; `processing_status` stays `in_progress` until the pass (including Chroma embeds) ends, so a crash resumes.
- Dumps: `--dump-chunks` / `zettel dump-chunks` (what extract will see, under `data/cache/chunk-dumps/`) and `--dump-extraction` / `zettel dump-extraction` (`extracted_text`, under `data/cache/extraction-dumps/`).
- `zettel rechunk` rewrites `extracted_text` and `extraction_checksum` together; a stale page map needs a re-harvest.

### Duplicate detection (`harvester/pipeline.py` `_process_file`, ADR-011, ADR-046)

Five layers, cheapest and most certain first; layers 1, 2, 5 in `harvester/duplicates.py`, 3 and 4 in `harvester/biblio_dedupe.py`. Every decision is recorded with `db.record_duplicate(run_id, layer)` and shown by `zettel status` and the harvest summary.

1. **File hash**: same bytes elsewhere -> renamed copy, reuse the `source_id`.
2. **Extraction hash**: same normalized text -> reuse the source.
3. **DOI / ISBN** (indexed, stored normalized; DOI first). DOI is an identity. ISBN (valid check digit) merges silently only when titles match and neither record is `capitulo_livro`/`anais_evento`; otherwise it asks. A hit on a source with no `extracted_text` (the manual SRC of a shelved book) extracts into that source and keeps its `::manual` chapter (#392).
4. **Title + author**: normalized title **and** a shared surname; always asks, defaults to `continue` without a TTY (merging is irreversible). A differing year is reported, never used to reject.
5. **Semantic** (`harvest.semantic_duplicate_enabled: false` by default): samples chunks against Chroma `chunks` (`harvest.duplicate_chunk_threshold`, 0.76 cosine, uncalibrated). **The flag gates write and read together and must never be split**: `chunking.chunk_and_persist`, `pipeline._process_file` and `rebuild.run_reindex` all read it. Turning it on requires `zettel reindex --collection chunks`.

Layers 3 and 4 run before any embedding and before `generate_citekey`. Bibliographic field origin is stored in `bibliography_json.provenance` (`user` from frontmatter is never overwritten by the LLM; ADR-057). `harvest.modified_file_action` (`skip`/`update`/`new`) governs a known path whose bytes changed. MinHash (`zettel/harvester/minhash.py`) exists but is not wired in (#251).

### Phase 2 — extract (`extractor.py`)

- Each `pending` chunk goes through Prompt 1 (`prompts/literature_note.md`, or `prompts/literature_note_reflective.md` for a `reflexao` source — `extractor.Prompt1Set`, ADR-069) and becomes a **draft** LIT under `00_Inbox/Review/{Citekey}/` with the source excerpt in `auto-source-excerpt`. Chunk status is checkpointed (`awaiting_review`) after every chunk.
- `_check_candidate`: `anchor_quote` must be grounded (`quote_is_grounded`, never relaxed). Floor `anchor_quote_min_words` drops the candidate; the ceiling is `anchor_quote_max_words * anchor_quote_max_words_tolerance` (25 * 1.5), and a longer grounded quote is cut to the 25-word window with most overlap with the thesis (#253). An anchor grounded inside a fence is exempt from the floor (#204). Dropped candidates go to `summary_json.rejected_candidates`.
- A foundational definition of a central concept is a valid candidate at relevance 3; a chunk with a definition and a deeper idea yields two candidates.
- Optional author-judgement lists `decision_rules`, `anti_patterns`, `named_frameworks` (ADR-034): never cause rejection, truncated at 3, rendered in `auto-decision`; the ZTL frontmatter copies them from the candidate, not from the LLM.
- A chunk with a pending image on the same chapter and page ± 1 stays `pending` (#258). `LLMUnavailableError` during vision aborts extract. Parse failures go to `llm_failures` with the raw answer (#256).
- There is deliberately **no pre-LLM gate on code-dominated chunks** (ADR-049, #154).
- `review_confidence` (`extractor._score_review_confidence`) = 0.50 relevance + 0.50 integrity, no length term; the relevance floor earns `_RELEVANCE_FLOOR_CREDIT` (0.6). Re-measure with `scripts/calibrate_review_confidence.py` (no LLM) before touching weights; `tests/test_calibrate_review_confidence.py` fails if a relevance level becomes unreachable (ADR-017).

### Phase 2b — review (`review.py`, ADR-017)

- HITL approval of drafts. Limiar `literature_review.auto_approve_min_confidence` = 0.75 (just under what a flawless chunk earns at the relevance floor; provisional). The very-low cut (0.4) is an untuned heuristic (`docs/adrs/RUNBOOK.md`). Menu keys and queues are in `docs/pipeline.md` and `docs/cli.md`.
- Queue order is `review.review_queue_key` (defects first, then ascending confidence), shared by CLI and web.
- **Extract rejections** (`status=rejected` with no candidate in `summary_json`, `review.extract_rejected_chunks`) are not a confidence band. `requeue_extract_rejected` (back to `pending`), `force_extract_rejected` (sets `summary_json.force_extract`: selectivity ignored, grounding still applies, flag in the cache key) and `discard_extract_rejected` (hard delete). Web: `/review?queue=rejected`, `requeueable_extract_ids`. Requeue and force do not open the vector index.
- `run-all` leaves drafts pending unless `--auto-approve` (#254); it passes the harvest's `source_ids` so a threshold approval covers only that run. `--yes` keeps the limiar gate.
- `approve_chunk` writes the approved LIT to `20_Literature/{Citekey}/`, updates SQLite and deletes the draft last. The LIT gains `auto-lit-permanent` (`review.sync_lit_permanent_links`, refreshed by connect). The literature index's chapter map (`summarize.refresh_chapter_map`) is the only place the index lists LIT notes; batches rewrite it once per source.
- **Dedupe proposes, the reviewer decides.** A redundant candidate (LLM `ignore` or `_intra_batch_dedupe`) becomes `status='dedupe_pending'` with `concepts.dedupe_json` (`reason`, `target_note_id`, `duplicate_of`, `compared_note_ids`); keep sets `approved` + `override`, which skips every later dedupe check. Non-interactive paths leave proposals pending (`review.review_followups`). Web: `/review?queue=duplicates`.
- **Dedupe is scoped to one source** (`extractor._same_source_notes`): hits from other sources are corroboration, resolved by connect, and skip the dedupe LLM call. `refine_existing` writes `refines_note_id` to `dedupe_json` and connect injects an `extends` edge.
- The dedupe LLM sees each existing note in full (`extractor.existing_note_contents`, via `zettel/note_content.py`, capped by `linking.dedupe_note_chars`) with `prompts/dedupe_decision.md` (claims, not topics). Kept by explicit decision, #218 open (ADR-016). Rescore from recorded answers with `scripts/probe_dedupe_context.py`.
- Rejected drafts are deleted and the row kept as `rejected`; `zettel purge-rejected` hard-deletes them from SQLite and Chroma `chunks` and VACUUMs (`--no-compact` skips).
- **LIT notes are not embedded**: there is no literature collection. They live in the vault and SQLite.

### Images in the LIT and the ZTL

`prompts/image_description.md` ends with `Conteudo: nenhum` or `Conteudo: conceitual` (kept in `assets.description`). `nenhum` is dropped before the concept is stored, in connect's `prepare_candidate` and in `resolve_images`. On a granular LIT the first `![Imagem](90_Assets/...)` of each path gets an `auto-image-caption` block and leaves `## Imagens Relacionadas`; `manual_lit._excerpt` strips the caption.

### Phase 3 — connect (`zettel/connector/`, ADR-053)

- Takes `approved` concepts, retrieves context with the hybrid `Retriever` (`strict_embedding`: a provider failure raises `LLMUnavailableError` before Prompt 2), calls Prompt 2 and writes one ZTL per candidate. A `reflexao` source uses `prompts/permanent_note_reflective.md`. The title is one finished sentence of at most 100 characters; a longer one is rewritten (`prompts/note_title.md`, up to twice) and, if it still does not fit, the note is written with the original title whole (`title_over_limit` in provenance). The filename slug of that title stops on a hyphen inside the 255-byte path component.
- Layout: `run.py` (`load_approved_candidates`, `run_connect`), `note.py` (`ConnectSession`, `prepare_candidate` without LLM, `finish_candidate`), `parallel.py` (`connect_by_source`), `prompt.py` (cached call, PT-BR guard, title rewrite, `ConnectRejected`), `context.py` (RAG, taxonomy, distant analogies, images), `links.py` (relations, corroboration, `rebuild_auto_backlinks`).
- **Seams.** Siblings import by absolute path and never from `__init__` (`tests/test_connector_package.py`). Monkeypatch the consuming submodule: `zettel.connector.prompt.call_llm`, `zettel.connector.run.get_llm`.
- **State.** A concept is `connecting` (note_id set) until embedding and edges succeed, then `noted`; `load_approved_candidates` also returns `connecting`, so a failure resumes the same file and cache. The ZTL is written to SQLite once, after `auto-connections` lands. A Prompt 2 rejection is `connect_rejected`; `--requeue-rejected` / `--force-rejected` reopen it. Any escaping exception records the run as `failed`.
- Each connection is validated on its own (unknown type, duplicate, target outside the RAG block, fifth connection: dropped, note still written). Targets are canonicalized to a ULID and dropped if missing; no phantom wikilinks. `auto-backlinks` is rebuilt from incoming edges.
- Queue order: `source_id`, chapter, `chunk_index`, `rowid`. `linking.connect_parallel_sources` (4) overlaps different sources with one Prompt 2 call in flight per source; only the HTTP call runs in the thread pool, everything else on the main thread (`CostTracker.absorb`). `run_connect` primes every candidate's query embedding in batch (`prime_query_embeddings`, cleared in `finally`; #366).
- Current settings: `linking.prompt2_mode: combined` (`split` waits for `evals/preregistration/288-escrita-ligacao.md`; `thesis_drift_min_similarity` 0, so a rewritten thesis is not flagged); `llm.connect.thinking: false` (ADR-048); `linking.rag_note_chars` 150 per neighbour (#212); relation types applied in order `contradicts > depends_on > exemplifies > extends > supports > related`, 0-4 connections, shared topic is no relation (#231, ADR-009); `linking.llm_edges: propose` (an LLM edge is not traversed until `zettel links` or `/review?queue=links` accepts it); `linking.seed_same_source_max` 0. Compare prompts with `scripts/probe_connect_context.py`.
- RAG context has three groups: embedding neighbours, graph neighbours (`linking.graph_expansion`) and distant analogies (outside the taxonomy bucket, `linking.distant_analogy_min_similarity`). Distant analogies go to `auto-connections`, not `note_connections` (ADR-043). `{domain}` is `domain.name`; few-shots from `domain.examples_path` (ADR-042).
- **ZTL frontmatter is lean**: `page` (structural, from `chunks.page_in_book`; omitted for Markdown), `citation_page_confidence`, `chunk_id`, judgement lists. `literature_ref` (granular LIT, `with_alias=True`), `source_locator`, `citation`, `anchor_quote` and per-note LLM cost live in `notes.provenance_json` (`citation.note_provenance` / `load_provenance`); `upsert_note` COALESCEs it. A manual `--from-lit` scaffold keeps `literature_ref` in frontmatter (used by `claim_concepts_for_note`).
- `zettel reconnect` replaces outgoing `origin='llm'` edges of written notes, keeps `manual` and `derived`, and does not rewrite the body. Isolated `connect` sees the whole vault; `run-all` passes the harvest `source_ids`.

### Citation provenance (`zettel/citation.py`, ADR-051)

The citation is derived by code, never through the LLM. `resolve_citation(source, chunk, anchor_quote)` is the single definition (connect and `new-note ztl --from-lit`). `page` is where the grounded anchor sits: `paging.locate_quote_pages` searches the numbered page map from the chunk's `page_in_file` up to three pages ahead, matching the first and last five folded words (a quote across a break gives `p. 42-43`); fallback `chunks.page_in_book`, recorded in `citation_page_confidence` (`quote`/`chunk`). `citation` is ABNT author-date (`format_abnt_in_text`; no page for Markdown). The `auto-evidence` block under `## Fonte` holds citation and passage and is stripped from the embedding. Grounding proves the anchor is literal; whether it supports the thesis is checked by the human.

### Corroboration (`connector.links.corroborating_note_ids`, ADR-045)

- A RAG seed (`hop == 0`) from a **different `source_id`** with cosine >= `linking.corroborates_min_similarity` (**0.76**, ADR-058; measured on `gemini-embedding-2@1536`, another model needs a new measurement) gets a `corroborates` edge, up to `linking.corroborates_max_edges` (3). Zero extra embeddings or LLM calls.
- Persisted with `origin='derived'`, one row (the inverse renders as `corroborado por`). Graph weight 0.45, below `related` (0.5) on purpose: weight governs traversal, not importance; `tests/test_config.py` pins `corroborates <= related`.
- `corroborates` is **absent from `prompts/permanent_note.md`** (pinned by `tests/test_prompts.py`); `demote_llm_corroborates` turns a model-emitted one into `supports` before injection.
- `scripts/rebuild_corroborates.py` recomputes outgoing edges (dry-run by default, `--apply`).

### Phase 4 — garden (`gardener.py`, `gardener_assign.py`, `garden_entries.py`, ADR-060, ADR-061)

- **MOCs and hubs are entry points, not complete indexes.** `garden_entries.select_entry_notes` keeps `gardener.max_entries_per_moc` (10) notes per cluster by `gardener.entry_selection` (`internal_degree`, provisional; `scripts/probe_moc_entry_points.py`, `evals/preregistration/297-portas-de-entrada.md`). A note outside every MOC is expected; there is no "other notes" list. Subsections hold at most `max_entries_per_subsection` (5); entries are `MOCEntry(note_id, orientation)` rendered by `render_moc_body`.
- **Assignment.** Category labels from `gardener.topics_path` (`gardener_assign.category_pairs`, shared with connect's distant analogies) embedded as `{pilar}: {categoria}`; notes go to taxonomy buckets (`category_label_mode` and `assign_min_similarity` off by default until `evals/preregistration/295-atribuicao-categoria.md`). Category names must be globally unique.
- **Clustering** within each category with UMAP+HDBSCAN (or KMeans), seeded by `gardener.random_state` (42). `effective_min_cluster_size = max(min_cluster_size, min_notes_for_moc)`. `ClusterReport` records the backend; KMeans warns. Stability: `scripts/probe_garden_stability.py`.
- **Stable MOCs** (ADR-061). `fit_bucket` -> `BucketModel`, kept by `BucketModelStore` under `cache_path/garden/` for a fingerprint that includes the installed numpy/joblib/scikit-learn/umap-learn/hdbscan versions (#331). Unchanged notes keep their label, others use `approximate_predict`; `--refit`, a fingerprint change or growth above `gardener.model_refit_growth` (0.5) refit. A model that fails to load is refitted, never a garden failure.
- **Routing per subject** (#296): `group_subjects` + `plan_subject` (read-only, shared with `--plan`) decide signature skip, overlap incremental (`find_moc_by_note_overlap`), cohesion rejection (`graph_cohesion` weighted density, gate `graph_cohesion_min_ratio` on new MOCs only), one MOC with a subsection per cluster, or a **MOC of MOCs** (`_create_moc_of_mocs`, `parent_moc_id`). Actions: `created`, `submoc`, `moc_of_mocs`, `incremental`, `signature_skip`, `rejected_cohesion`, `failed`.
- `"ignorar"` answers and omitted candidates go to `moc_discards` (keyed by `note_semantic_checksum`), not offered again; `--reoffer-discarded` clears them. `_rebalance` removes entries no cluster sent (`departed`). The summary is rewritten by `prompts/moc_summary_refresh.md` past `summary_refresh_growth` (50%).
- **Ownership** (#292). `StateDB.find_moc_by_topic(topic, *, origins)` matches by folded equality, never substring; `gardener.owns_moc` guards every incremental rewrite; `purge_mocs_by_origin` keeps a file whose frontmatter names another origin. `zettel adopt-moc` / `POST /mocs/{id}/adopt` sets `origin: manual`.
- New MOC topics are validated against the categories by folded equality (`_validate_moc_topic`); otherwise rejected under `strict_topics` or kept as `emergent_topic`. Cluster terms are c-TF-IDF (`gardener.cluster_terms`).
- LLM calls go through `gardener.call_garden_llm` (outage -> `LLMUnavailableError`; bad answer -> `llm_failures` with `phase='garden'`, that cluster skipped). `--recreate` purges only after taxonomy, `get_llm` and label embeddings proved usable (ADR-059).
- There is no Chroma `mocs` collection. After each MOC write, `moc_backrefs.sync_moc_backrefs` maintains `auto-moc-backrefs`. `zettel garden --recreate` is required after a label-template or taxonomy change. `doctor` lists `orphan_moc_files`.
- Every run persists a `garden_report.GardenReport` in `garden_reports` (backend, actions, discards, failures, entries, reach `R_k` over traversable edges, warnings), printed by the CLI, `zettel status` and the web job. `zettel garden --plan` computes it with no LLM call and no write.
- **Edge policy** (#299, ADR-020): `gardener_assign.garden_edge_policy(cfg)` weighs with `retrieval.graph_expansion.relation_weights` (never `DEFAULT_RELATION_WEIGHTS`), proposed LLM edges at `gardener.proposed_edge_factor` (0.5), rejected at 0. It applies to hub degree, hub BFS, cohesion and entry selection. Retrieval, connect and reachability never count proposed edges. Probe: `scripts/probe_hub_policy.py`.

### Phase 4b — hubs (`gardener_hub.py`)

`zettel garden --hubs` ranks notes by weighted degree, expands with `expand_notes`, deduplicates neighbourhoods and routes through `_process_hub_cluster` (incremental via `gardener._update_existing_moc`, else `moc_hub_generation`). The hub is "Porta de entrada" plus `max_entries_per_moc - 1` neighbours. `origin='hub_pipeline'`, `hub_note_id` in frontmatter. `--hubs --recreate` purges only hub MOCs. `StateDB.list_orphan_hub_mocs` flags hubs whose note is gone.

### Phase 2c — summarize and catalog (`summarize.py`, `catalog.py`, ADR-047)

- `zettel summarize` summarizes each chapter from its real text (`chunks.text` in `chunk_index` order) and reduces into a source summary. Chapter summaries are embedded (Chroma `chapter_summaries` + `fts_chapter_summaries`); the source summary is not.
- Both are **routing artifacts, never evidence**: `tests/test_catalog.py` fails if `zettel/ask.py` reaches `search_chapter_summaries` / `query_chapter_summaries` / the chapter floor.
- Regeneration is gated on `chapter_checksum`; an unchanged chapter costs zero calls. `upsert_chapter` does not update summary columns, so a stale summary is flagged, never deleted. Above `summarize.max_input_chars` a chapter is map-reduced.
- Vault surfaces: `auto-source-summary` (`## Resumo geral`) and `auto-chapter-map` (`## Mapa de capitulos`) on the literature index, owned by `summarize._write_blocks`. `generate_summaries` (paid) and `refresh_chapter_map` (free, called by connect) are separate.
- `zettel catalog "assunto"` (and `POST /studio/catalog`) answers which sources and chapters treat a subject and how many notes each chapter produced. **No LLM call.** Signal A walks note hits to chapters; signal B is `Retriever.search_chapter_summaries`. Counts from `db.get_chapter_note_counts` (`COUNT(DISTINCT note_id)`). `CatalogResult` carries `sources` and `candidates`.
- **The chapter floor is its own knob**: `retrieval.chapter_floor` is a separate `RelevanceFloorConfig` (0.40 cosine); equal to the note floor by measurement, not inheritance, so `tests/test_config.py` pins them as separate objects. Re-measure with `scripts/probe_relevance_floor.py --collection chapter_summaries` after an embedding change.

### Hybrid retrieval + GraphRAG (`retrieval.py`, `graph.py`, `ask.py`, `article.py`)

- **`Retriever`** is the single composition point. Dense Chroma + SQLite FTS5 BM25 fused by RRF (`retrieval.rrf_k`; ties keep dense order then BM25-only), plus a title channel, acervo vocabulary and a borrowed vector from stored note embeddings, then the absolute relevance floor, then optional graph expansion. Without a query vector, `retrieval.novector_floor` (provisional 0.20) decides (ADR-074). A cached query vector stays on the dense floor. The tracked sheet `evals/gold/busca-sem-vetor-modelo.csv` has no labels; scoring exits 2 until a person fills `relevant_note_ids` (the working copy is gitignored). `search_notes()` returns `NoteSearchResult(hits, candidates)`: `hits` cleared the floor (+ neighbours, `hop >= 1`) and are the evidence; `candidates` is the raw pool before the floor. Each `RetrievedNote` carries provenance (`vector_rank`, `bm25_rank`, `hop`, `via`, `passed_floor`, `floor_reason`) and its `document` is `note_content` from SQLite (#211). `retrieval.mode` = `hybrid` | `vector`.
- Consumers: connect RAG, sync suggestions, `ask`, `article`, catalog. Deliberately **not** migrated: extractor dedupe and harvester layer 3, which keep their own cosine thresholds (`linking.dedupe_threshold`, `harvest.duplicate_chunk_threshold`).
- **Relevance floor** (`_apply_relevance_floor`, `RelevanceFloorConfig`, ADR-003, ADR-058), in order: (1) `absolute_min_similarity` (-0.70 cosine) hard backstop; (2) a BM25 hit bypasses the similarity check only within `bm25_bypass_max_rank` (5) **and** with `bm25_bypass_min_coverage` (0.5) of the query's FTS terms (`search_terms.fts_query_terms`); (3) `min_vector_similarity` (0.40 cosine); (4) a weak BM25-only hit with no vector fails. Re-measure with `scripts/probe_relevance_floor.py` after any embedding change.
- **Topic-index boost** (ADR-036): a question term in the topic index fetches the routed note with `VectorIndex.query_notes_by_ids` so it faces the floor with a real distance, never as a bypass (`origin == "topic_index"`).
- **`graph.expand_notes`**: Python BFS over `note_connections`, undirected, weighted by relation (`DEFAULT_RELATION_WEIGHTS`; `contradicts` highest) and hop decay; per-edge weight is `state.connections.edge_weight`. Only seeds that cleared the floor. `proposed_factor` (default 0) is for the garden only.
- **`ask`** (`run_ask`, `prompts/ask.md`): with no hits the LLM is **not called** and a deterministic "no evidence" answer returns; `AskResult.candidates` and `retrieval_params` feed `--show-context`. `save_ask_note` writes to `00_Inbox/`. `ask` keeps the BM25 fall-through when the dense search fails (#329).
- **`article`** (`run_article`, CLI and `/studio` job `article`, ADR-028, ADR-056): LangGraph StateGraph (enrich, search, context HITL, catalog, outline HITL, drafts, assemble, personality, judge loop, save to `00_Inbox/ART - ...md`). Academic citations are per note from `notes.provenance_json` (ADR-051); `verify_article` flags quoted spans not in a catalog anchor. Domain helpers in `zettel/article.py`, orchestration in `zettel/article_graph/` (`runtime`, `search`, `nodes`, `graph`).
- **Article seams**: every LLM call goes through `zettel/article.py`'s `call_llm`/`get_llm` module globals (tests patch them there); `build_article_graph` and `run_article_graph` stay in `article_graph/graph.py` (tests patch `zettel.article_graph.graph.build_article_graph`).
- **FTS5** (`state/fts.py`, `search_terms.py`): `fts_notes`/`fts_chunks`/`fts_chapter_summaries` (`unicode61 remove_diacritics`), synced explicitly in the upserts, not by triggers. `search_terms.fts_match_expr` quotes every term (never interpolate raw text into MATCH) and drops `PT_STOPWORDS`. `search_terms.py` is a stdlib leaf that also owns `fold` (SQL `zfold`). `rebuild_fts()` runs in `zettel reindex`.

### Ask evaluation harness (`zettel/evals/`, `tests/evals/`, `evals/`, ADR-038)

- Isolated by assertion: `zettel/evals/` is never imported by `harvest|extract|connect|ask` (subprocess test), and tests make `socket.connect` and `llm.call_llm` raise. It reads only the public `AskResult`.
- `manifest.py`: runs are comparable only with identical condition, fixture and question hashes, models, `FLOOR_KEYS` and `commit_sha`; `build_manifest` refuses credential-shaped values. `score.py`: `routing_miss`, `floor_reject`, `answer_fail`, `ok`, `unknown`. `replay.py` writes stable JSON; `evals/results/` is the baseline, `.eval-work/` is gitignored.
- `stats.py` is the single definition of `wilson`, `paired_exact_p`, `paired_mid_p`, `mcnemar_power`, `items_for_power`, `connor_items`. `scripts/plan_gold_round.py` sizes a round before labelling; `evals/preregistration/MODELO.md` asks for size and power. Rules bind on the exact p.
- A null result is valid; no comparison between conditions is published without an identical question/model envelope.

### Typed decision layer (`zettel/decision/`, ADR-055)

- Client for TypeSafe Jev (`noul`, `choice`, `score` with probabilities). Not an LLM phase: own config block `decision`, credential `TYPESAFE_API_KEY`, `typesafe-sdk` imported lazily.
- **Shadow only.** `decision.sites.{dedupe,moc_category,article_judge,corroborates}` are `off|shadow`; a hook writes one `decision_shadow` row after the pipeline's own decision and **nothing reads those rows to decide**. Switching a decision needs its own issue and the pre-registered numbers (`evals/preregistration/206-jev-camada-decisao.md`, `208-jev-corroborates.md`). The corroborates gate was measured and Jev does not decide the edge (#226).
- Every `choice` is asked `decision.order_permutations` (3) times with rotated options in one request; model pinned (`jev-1.13.0`); questions live in `zettel/decision/sites.py` because option keys are code contracts.
- **Fail-open** (opposite of ADR-059): errors land on the row. Usage is `CostTracker.record_decision` (`jev:<site>`), counted in `cost_usd_total`, never in LLM counters.
- `zettel.decision.client.get_decision_client` is the one seam; `tests/conftest.py` replaces the SDK builder. Siblings import by absolute path; `__init__` re-exports nothing.
- Tools: `scripts/probe_jev_gold.py`, `scripts/report_decision_shadow.py`, `scripts/export_decision_gold.py --site ...` (blind sheet, refuses to overwrite without `--force`), `scripts/score_decision_gold.py`.

### Instance sync (`zettel/db_sync/`, ADR-072, ADR-075)

`/sync/push` and `/sync/pull` use `ZETTEL_SYNC_TOKEN` and only answer when `sync.role` is `hub`. A `replica` pulls `sync.upstream_url` and does not promote itself if the hub is down. `sync.interval_seconds` defaults to `60` s counted after each round finishes (separate from `web.auto_sync_interval_seconds`; explicit `null` inherits the watcher, ADR-075). `zettel/db_sync/` replicates synced tables with sqlite-sync payloads. The merge is the extension's CRDT: deletes win, including `llm_cache`. It does not enforce the domain status rules. `cloudsync_network_init` is not used. `StateDB.close()` calls `cloudsync_terminate()` to free per-connection prepared statements, `prepare()` initializes only uninitialized `SYNC_TABLES`, and `StateDB._connect()` bounds the WAL (`journal_size_limit`) and caches validated schema state per process.

`POST /sync/lease` reserves extract, connect, garden and summarize ids on the hub (`sync_leases`, not replicated, `sync.lease_seconds`). A replica with no hub runs the phase anyway. Two connects that reach the hub do not both take the same concept (#495). `sync.carry_note_bodies` (default off) flushes markdown into the row and writes it back with a three-way merge against local `sync_file_bases`; `90_Assets` travels by hash in `asset_blobs`. The row merge stays the sqlite-sync CRDT. `vault_files` plus `GET /sync/blob/{sha256}` carry `00_Inbox/`, templates, canvases, skills and `.obsidian/graph.json`, while local `sync_published_blobs` avoids re-uploading confirmed hashes per epoch and `sync_blob_stats` skips rereading unchanged `vault_files` and `90_Assets/`. `workspace.json` and `.obsidian/cache` stay on the machine. Compose has no Syncthing service (ADR-076, #498). A vault file that disappears deletes the row, manual or pipeline: a SRC takes its notes, a granular LIT takes its concepts and ZTLs and keeps the chunk, a ZTL takes its edges and hub MOC. The body lasts `sync.undelete_hours` for `sync-manual --undelete`. The marker blocks a recreated row until the peer sends `X-Sync-Applied` (ADR-030).

`app_meta.sync_epoch` is a ULID. `restore` and `init --reset` mint a new one. `GET /sync/bootstrap` and `zettel db-sync --from-hub` copy the hub's database, Chroma directory and vault, including `.claude/skills`, and keep that epoch. They do not call the embedding provider (ADR-072).

Local dual stack (pre-PR): `scripts/local-dual-*.ps1` + `docker-compose.hub-local.yml` run a hub on `:5000` and a host replica on `:5001` with isolated trees under `.local-instances/` (`docs_project/ROTEIRO-teste-sync-local-dual.md`); MCP stays on the hub.

A push with a quiet vault does not reread the Markdown files and does not open Chroma; the vector index closes at the end of the web job. That push compares the stored file hash with the merge base and does not load the note body when they match.

`runs`, `run_usage` and `garden_reports` carry a global `run_uid` (ULID). `run_id` stays the local integer `web_job_runs` uses. `note_connections` and `review_events` store that `run_uid`. Opening an older `state.db` adds the column and backfills one ULID per existing run. The rows are not transported until sync ships a finished run.

### LLM cost pre-flight (`preflight.py`, ADR-037)

`estimate_extract` / `estimate_connect` / `estimate_article` / `estimate_summarize` / `estimate_garden` are **pure functions, no LLM call**, returning a frozen `PreflightEstimate`. With history for the phase's current model, `phase_history` reads `run_usage`; otherwise `chars // 4` and the config targets (`extraction.preflight_output_tokens_per_chunk`, `linking.preflight_output_tokens_per_note` — targets, not caps). `price_calls` prices one request at a time (tiered prices). The response cache is not discounted (upper bound). `cli.deps.preflight_gate` asks; `--yes` or a non-TTY stdin passes; the `run_*` functions never ask. Wired into `extract`, `connect`, `run-all` and `article`; `garden --plan` prints an estimate with no gate. The web worker does not ask: `/pipeline` shows the estimate beside the button.

### Agent Skill export (`skill_export.py`, `topic_index.py`, ADR-035, ADR-036)

- `zettel skill --source-id | --moc-id | --topic` (also the `/studio` job `skill`) projects an approved slice as a flat Agent Skill under `<vault>/.claude/skills/<slug>/` (`SKILL.md`, `notes/`, `cheatsheet.md`, `glossary.md`). Deterministic: no LLM call, no writes to SQLite/Chroma. Only the Core section is budgeted (`SKILL_TOKEN_BUDGET`). `--overwrite` clears the pack.
- `topic_index.build_term_map` is the single definition of which terms route to a note (named frameworks, then tags, then thesis head; at most 3 notes per term). `sync_topic_index` writes only `topic_index_terms` in SQLite; no vault note carries a topic index.

### sync-manual (`sync.py`, ADR-030, ADR-066)

- Scans `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/` for manual or edited notes, assigns IDs/checksums, indexes them and writes suggestions into `auto-connections`.
- **Body links are edges.** `_extract_body_edges` persists `[[wikilinks]]` outside managed blocks as `related` with `origin='manual'` (weight `manual` 0.95, ADR-009), reconciled with the body (a removed link deletes the edge; `llm`/`derived` untouched). Edges come from a second pass (`sync._link_notes`) once every note is in SQLite. `vault.ZTL_LINK_RE` is the one link pattern (also `gardener_assign.NOTE_ID_RE`). `--rebuild-graph` backfills from SQLite.
- Moved files are repointed (`update_note_path` / `update_moc_path`). A missing file is a delete for a manual note and a pipeline note (`cascade_missing`); `--prune` no longer decides, and `--undelete` restores the body for `sync.undelete_hours`. `repair_permanent_links` rewrites stale ZTL targets and rebuilds `auto-backlinks`.
- **Per-note isolation** (#342): `NoteRejected` or an unexpected error counts the note `failed` in `stats['failures']` with the file untouched; only `sqlite3.Error` stops the run.
- **Fails open on embedding** (#343): `sync._Vectors` opens the index lazily; an outage stops further embeds, not the run (`embedding_pending`, `embedding_offline`). `run_sync_manual` takes an index, a callable that opens it, or `None`.
- An edited SRC is resynced (`sync._resync_source`, `update_source_bibliography`, provenance `user`); an author/year change runs `citation.refresh_source_citations`.
- **Image adoption** (ADR-031): `assets.adopt_vault_images` copies referenced images into `90_Assets/` content-addressed, rewrites the ref and registers a `pending` asset. Not gated on `images.enabled`; the original is never deleted.
- **Retention** (#415): `retention.flush` copies every note's markdown (pipeline included) into SQLite keyed by the file sha256 (`chunks.literature_body`, `sources.card_body`, `sources.lit_body`, notes/MOCs body + frontmatter, `projects`). `rebuild` or `init` recreate a missing file from that copy; `--force` never overwrites a manual file.

### Manual notes (`new_note.py`, `manual_lit.py`, `obsidian.py`, `purge_source.py`)

- `zettel new-note ztl|src|lit|moc` scaffolds notes with `origin: manual` and does not touch SQLite/Chroma (index with `sync-manual`); `src` also writes the literature index. `new_note.next_manual_chunk_index` is the default `chunk_index`. Web: `/notes/new` (up to six images).
- `manual_lit.adopt_manual_literature` synthesizes the `chunks` row of a hand-written granular LIT (chapter `{source_id}::manual`, #392), rebuilds `summary_json` from the note's sections, takes `chunks.text` from `auto-source-excerpt`, and does not embed. **Manual notes never enter the review gate.** `sync._sync_literature` adopts only `origin: manual`.
- `new-note ztl --from-lit` (`create_permanent_from_literature`): with `--llm` it persists an `approved` concept and runs `run_connect(..., origin="manual")`; without it, writes a scaffold and marks matching approved concepts `noted`. `zettel suggest-links` writes RAG suggestions into `auto-connections` without Prompt 2.
- `zettel obsidian-templates` / `obsidian-setup` (#344, #345): Templater templates plus `99_Templates/scripts/zettel.js` from `zettel/obsidian_runtime.js` and a `RENDER` generated by running the `new_note` scaffold functions with sentinels (a leftover sentinel raises). `tests/test_obsidian_templates.py` runs the script under Node and compares with the Python scaffold. Templater is pinned (`obsidian.templater_version`, `templater_sha256`); an unreadable `.obsidian` JSON raises `ObsidianSettingsError` and is never overwritten.
- `zettel delete-source @citekey` removes a source from vault, SQLite and Chroma; ZTLs are kept (dead wikilinks stripped, `source_id` cleared) unless `--delete-permanent`. VACUUM by default.

### Estante (`zettel/library/`, ADR-068, ADR-069, ADR-070)

- The shelf card is the SRC note (`type: source`, kept by `init --reset`). One frontmatter holds three roles: indexed identity (title, authors, year, type, DOI, ISBN), edition bibliography (publisher, place, the `pages` interval and the ABNT string) and reading (code, status, genres, `page_count`). `atualizar_fonte` writes all three; an empty argument keeps the current value. The shelf POST and `atualizar_fonte` rewrite the ABNT string through `refresh_source_header`. Reader fields live on that file and on the `sources` row; **there is no `books` table**. Document types in `library.document_types` appear on the shelf (`capitulo_livro` does not). `zettel migrate-acervo` copies old shelf notes onto the SRC. User-facing detail: `docs/interface-web.md`.
- `book_file.py`: `FIELD_ORDER` (every key always present); `code_number` is a universal never-reused sequence and `code` is `"0001 - F"`. Body sections `## Resumo` and `## Impressões` are verbatim author text; harvest and rebuild rewrite only the bibliographic header. `save_book(expected_version=)` raises `BookConflict`; written as LF, CRLF folded on read. Bibliography stays on the SRC and in `sources` (ADR-057). The shelf POST and `cadastrar_fonte` / `atualizar_fonte` call `refresh_source_header`, the same header and ABNT rewrite, and leave resumo and impressões in place. The open card also edits DOI, journal, volume, issue, URL, institution and the chapter fields; a blank post leaves a value already on the SRC.
- The shelf count is `page_count` on the SRC and on `sources`. `refresh_source_header` and `merge_frontmatter` move an integer `pages` to `page_count` when they rewrite the file; a string `pages`, including a numeric one from harvest or `new-note --pages`, stays the bibliographic interval. The reader does not fall back to `pages`. `build_source_note` writes `citekey` on the harvested SRC.
- `schema.py` loads `config/library.yaml` (genre groups, genres with `nature`/`reflective`/`aliases`, subjects, criteria, ordered profiles), validated at load (`LibrarySchemaError`) and cached by mtime.
- `rating.py`: the first matching profile decides (last one, `geral`, has no `when`); score `ceil(Σw·n/Σw·100)/100` over rated criteria only (`tests/test_library_rating.py`).
- `mirror.refresh(db, cfg)` keeps reader columns on `sources` in step with the files (re-reads on mtime/size or `library.yaml` change) and computes `score`, `nature`, `reading_mode`. It runs on `/books`, `sync-manual`, after harvest, and before `extract`, `connect`, `ask`, `article`. `library_health` feeds `doctor`.
- `reading_mode.effective_reading_mode`: the SRC's `reading_mode`, else `reflexao` for fiction or a reflective genre, else `conceito`; off-shelf sources are `conceito`; a broken `library.yaml` makes every source `conceito` with a warning.
- **Reflective prompts** (ADR-069): `literature_note_reflective.md` and `permanent_note_reflective.md`, few-shots in `config/domain_examples.yaml`; optional `reflection_kind` (`schemas.REFLECTION_KINDS`) and `characters` copied by code to the ZTL (`vault.reflection_frontmatter`). The academic article excludes reflective sources (`Retriever.search_notes(exclude_source_ids=)`) unless `retrieval.article.academic_include_reflective`. Measurement: `evals/preregistration/396-leitura-reflexiva.md`.
- External lookups: `lookup.py` (Google Books, optional `GOOGLE_BOOKS_API_KEY`, or Open Library; no automatic fallback, `BookLookupError`; `_urlopen` is the seam), `wikidata.py` (`work_facts`, through `lookup._get_json`), `covers.py` (stored with `assets._save_image` and copied into `asset_blobs`, not an `assets` row; materialize copies that file into the table before it deletes an `img-*` the table does not name). Cover references (`COVER_REF_RE`) never let a form URL reach the network. `library.online_lookup` turns them off.

### Mesa (`project_file.py`, `projects.py`, `project_suggest.py`, `manuscript*.py`, ADR-067)

- A project is the vault note `50_Projetos/PRJ - <ULID> - <slug>.md` (`type: project`, `origin: manual`). The file is the live record; `retention.flush` keeps a `projects` row only to recreate it.
- `project_file.py` is the line grammar (H2 outside fences = section; a lone `- [[ZTL …]]` list item = card; indented lines = annotation; everything else verbatim), with `render_body(parse_body(t)) == t` pinned by Hypothesis. `save_project(expected_version=)` raises `ProjectConflict`.
- `project_suggest.converse` is the side panel: no LLM, traversable edges only. Section search uses `retrieval.browse_topk` (12, shared with `/notes/semantica`).
- Export: `manuscript.build_manuscript` (citations, figures, `[Complementar: …]` gaps, `## Referências` from `bibliography.reference_entries`) and `manuscript_export.py` (bundle, DOCX via `pypandoc-binary` and `zettel/resources/manuscript-reference.docx`, JSON Canvas). CLI `zettel manuscript`.

### Web UI (`zettel/web/`, `web_app.py`, `templates/`, `static/`)

Server-rendered FastAPI, no Node/bundler (ADR-022, ADR-039: `zettel/web/server.py` holds `create_app`; parametric detail routes register last). Pages and routes are documented in `docs/interface-web.md`.

- **Handlers are plain `def`, never `async def`** (ADR-062): they all block (SQLite, YAML, Chroma, providers) and the server is a single Uvicorn worker. A free-form body uses `form: FormData = Depends(read_form)` (`zettel/web/forms.py`, the only `async` function); `UploadFile` is read with `file.file.read()`. `tests/test_web_package.py` fails on an `async def` handler.
- **`WebApplication`** (`web_app.py`): daemon worker thread on a SQLite job queue (`web_jobs`, `web_job_events`, ADR-023), same modules as the CLI. Opens the index through `index.index_kwargs(cfg)` and the connect queue through `connector.load_approved_candidates(db)` — single definitions, do not duplicate. Config through `ConfigCache` (read once, again on mtime change; deep-copied per job). The worker sleeps on `_wake`.
- **Operation registry** (#318): `web_app.OPERATIONS` maps each name to one `_op_<name>(ctx: JobContext)`. `JobContext.idx` opens Chroma on first use only. `review` actions go through `REVIEW_ACTIONS`. `tests/test_web_package.py` fails if a route submits an unknown operation or a function body is copied between `zettel/web/` modules (shared labels in `zettel/web/labels.py`).
- **Preconditions** (#314): `zettel/web/preconditions.blocker(cfg, operation, state)` is the one rule: the page disables the button with its reason and the handler answers 409 with the same text (`tests/test_web_preconditions.py`).
- **Concurrency**: at most one mutating job at a time (second submit 409). Across processes `zettel/oplock.py` (ADR-023 addendum) holds an OS lock on `data/zettel.lock`: CLI commands in `cli.deps.MUTATING_COMMANDS` take it in `load_deps`; the worker takes it per job and leaves the job `queued` while the CLI holds it. On restart `running`/`awaiting_input` jobs become `interrupted`; `queued` resume. An article parked longer than `web.article_pause_ttl_hours` (24) expires (`StateDB.expire_parked_job`).
- **Auth** (ADR-063): `SESSION_SECRET` is the password, compared as bytes (`security.password_ok`); **nothing computed from it is ever sent to a browser**. Login uses a double-submit token; sessions are signed with a random key in `web_auth` (`POST /logout` rotates it). `LoginThrottle` backs off from the fifth failure. CSRF on all POSTs.
- **MCP** (ADR-073): streamable HTTP at `/mcp`, stateless. Exact `/mcp` is a `Route` registered before the `Mount` so it never 307-redirects (behind a TLS proxy that drops `Authorization`). Bearer `ZETTEL_MCP_TOKEN` (`mcp_token_ok`; unset 503, wrong 401 on its own throttle). No OAuth: clients that need it use `mcp-remote` (`docs/mcp.md`). `web.mcp_allow_write` / `web.mcp_allow_paid` gate the bot; paid tools that enqueue need `confirmar`. `web.mcp_allowed_hosts` lists the public host. Prose in `structuredContent` stays inside `<<<zettel-dado` (#455). `atualizar_literatura` rewrites sections/frontmatter of an existing manual granular LIT and re-adopts it via `adopt_manual_literature`, leaving existing ZTLs untouched. `cadastrar_literatura` writes summary and concepts in both reading modes; `obter_literatura` returns the summary, key concepts and the candidate in separate blocks (#528). `/chat` calls the same Python tools under the browser session; writes and paid tools wait for confirmation in `chat_messages`.
- **Hardening** (#315): `zettel/web/hardening.py` ASGI middleware — CSP without `'unsafe-inline'`, `nosniff`, `Referrer-Policy`, 26 MB body limit from `Content-Length` (chunked 411, except `POST /mcp` up to 1 MiB; `POST /sync/push` up to 512 MiB; `POST /backup/restaurar` up to 10 GiB). **Templates carry no inline script, `on*=` handler or `style=` attribute** (`tests/test_web_hardening.py`); values reach scripts in `zettel/static/` through `data-*`. Markdown is sanitized by `nh3` (`markdown.sanitize_html`); TeX becomes MathML. `safe_error` is an allowlist (`web_app.KNOWN_ERRORS`). `GET /assets/{name}` serves only `img-<16 hex>` rasters (`markdown.ASSET_NAME_RE`).
- **Errors** (#316): every HTML error is `rendering.error_page`; `tests/test_web_guidance.py` fails on `HTMLResponse(..., status_code=...)` in a route module. `zettel/web/errors.py` renders exceptions (400 for form validation, 500 with `ref. <id>`); `/api/` keeps JSON. Every page shows a next-action banner (`zettel/web/next_action.py`).
- **Queues and lists** filter and order light rows and enrich only the visible page (`StateDB.list_chunk_queue`, `proposed_connections_page`; #309). `/notes?q=` uses `fts_notes` (#312). `POST /notes/semantica` and `POST /studio/catalog` are POSTs because the query embedding is paid.
- **Jobs** (#311, #313): `/api/jobs/{id}` is polled once a second (no SSE). Every run a job opens is linked in `web_job_runs`. The worker purges jobs older than `web.job_retention_days` (90).
- **Auto-sync** (#459, #477, #478): with `web.auto_sync_interval_seconds > 0`, `zettel/vault_watch.py` (`VaultWatcher`) scans the note folders by `(mtime_ns, size)` and confirms a stat change with the file SHA-256, so a touch that keeps the bytes does not queue `sync`. It ignores hidden and Syncthing files, waits for the operation lock and queues `sync` after a quiet window. After a successful `sync`, files that run wrote are part of the baseline; a file changed during the run that `sync` did not write stays pending. `sync-manual` deletes a `.sync-conflict-*` copy whose text matches the canonical note (CRLF folded, `updated_at` ignored) and any conflict copy under `.obsidian/`; a copy with other text stays for `doctor`. `rebuild_auto_backlinks` does not replace an existing line with the `wikilink manual` placeholder.
- **Charts** are server-rendered SVG macros (`zettel/templates/_charts.html`).
- **Backup/restore jobs**: the passphrase goes to a temp file outside the vault, never into `payload_json`. The restore form shows upload progress in the browser (`XMLHttpRequest`); the route is unchanged (#468).
- **Not exposed in web** (CLI only): `reconnect`, `delete-source`, `suggest-links`, interactive harvest duplicate resolution, `purge-rejected`, `reindex`/`rebuild`, `garden --recreate`, `init --reset`, `set-paging`, `rechunk`, dumps, `doctor`, `status`, MOC creation, arbitrary output paths. Ask, catalog, summarize, article and skill are on `/studio`; Mesa on `/projetos`; Estante on `/books`; backup on `/backup`.

## Shared infrastructure

- **`config.py`** (`AppConfig`, `load_config`, ADR-006): Pydantic schema with factory defaults; `config/config.yaml` is the operational source and must list every schema key (except `gardener.allowed_topics`). Secrets live in `.env`. LLM identity is per phase (`llm.<phase>`); sampling knobs on `llm.`; embedding on `embedding.*`. Top-level `decision`, `domain` (ADR-042) and `vault_timezone` (ADR-041).
- **`time.py`**: single point for timestamps — `now_utc_iso()` for SQLite; `now_vault_iso` / `now_filename_ts` / `vault_date_iso` for the vault; `format_local_datetime` for the UI (`local_dt`), including the datetime or date YAML reads from frontmatter. Naive timestamps are rejected.
- **`crashlog.py`**: `enable_crash_log()` first thing in `cli.main()` and the web `lifespan`; `faulthandler` writes `data/logs/crash-<ts>-<pid>.log`, deleted on a normal exit; `doctor` flags leftovers.
- **`state/` package** (`StateDB`, ADR-054): SQLite WAL, one mixin per domain over `state/base.py`; DDL in `state/schema.py`. `tests/test_state_package.py` pins the public method set, forbids two mixins defining one name and forbids relative/`__init__` imports. All pipeline modules receive a `StateDB`.
- **`index.py`** (`VectorIndex`, ADR-052, ADR-058): Chroma with `sources`, `chunks`, `permanent_notes`, `chapter_summaries` (no literature or MOC collection). Embedding providers via `_EF_BUILDERS` (OpenAI, SentenceTransformers, Ollama, Gemini; query side routed, L2-normalized). Gemini's client runs in `zettel/embedding_worker` and exits after one idle hour; the parent keeps normalization and retries and does not open Chroma in that child (#530). On Linux the child sets `PR_SET_PDEATHSIG` and only exits if the ppid changes across that call — not when the parent is PID 1 (Docker without tini, #532). Collections use `hnsw.space: cosine`; `zettel.similarity.cosine_from_distance` is the only distance conversion; `collection_space` reads `configuration_json` (never `configuration`, which rebuilds the embedding function). Upserts and `embed_texts(..., label=)` record embedding usage. Credential readiness: `zettel/credentials.py` (`embedding_ready`, `llm_phase_ready`).
- Chroma keeps one `System` per path until `close()`; dropping the client does not release it. `VectorIndex.close()`, `peek_stored_embedding_identity` and a constructor that fails after opening the client all call `close()`. On Linux that `close()` asks glibc to return freed arenas when `malloc_trim` exists, and does not collect the whole heap (ADR-052).
- Vectors are also rows in SQLite `embeddings` (collection, id, input hash, provider, model, dimensions, little-endian float32). `attach_state` writes both stores; `run_reindex` copies whatever Chroma already holds into that table, then rebuilds a reset collection from the rows without calling the provider. `doctor` fails when that identity differs from `embedding.provider/model/dimensions` (ADR-005).
- **`vault.py`**: frontmatter, managed blocks, safe writes that never touch text outside managed blocks. A block is exactly one start and one end marker or absent; anything else raises `MalformedManagedBlock` and the note is skipped unchanged (ADR-064, `tests/test_managed_blocks_properties.py`). `init_vault` never deletes; `init --reset` removes only notes whose `origin` is in `vault.PIPELINE_ORIGINS`. `is_sync_artifact` filters Syncthing files everywhere; `find_sync_conflicts` feeds `doctor`; `discard_identical_sync_conflicts` drops a copy that matches its note (#477).
- **`note_content.py`**: the single definition of what a permanent note claims (`note_sections`, `render_note_content`, `note_content(title, body)`). Every retrieval path, dedupe, decision shadow, `manual_lit`, `topic_index` and `skill_export` use it; there is no other thesis parser.
- **`hashing.py`** (ADR-007): canonical normalization (NFKC, whitespace, dehyphenation of lowercase letter-hyphen-letter only) before hashing. Layered checksums: file -> extraction -> chapter -> chunk -> llm_call -> note_semantic. `compute_llm_call_checksum()` keys the deterministic LLM cache; `llm_cache.request_json` stores only the key.
- **`pricing.py` / `usage.py`**: prices come from the LiteLLM wheel's bundled JSON, without importing the package (ADR-037, #530); `CostTracker` (contextvars, thread-safe) aggregates per run, source and `(kind, provider, model)` into `run_usage`.
- **`schemas.py`**: Pydantic v2 models for data objects and LLM structured outputs.
- **`progress.py`**: `ProgressObserver` protocol; the web worker emits through `JobProgress`.

### LLM provider pattern (`llm.py`, ADR-025, ADR-048, ADR-059)

- `get_llm(cfg, phase)` builds the client for one phase (`harvest`, `extract`, `review`, `connect`, `garden`, `ask`, `article`, `images`, `summarize`, `chat`); identity is `llm.<phase>.{provider,model,base_url,temperature,thinking}`. `thinking: null` is vendor default, `false`/`0` disables; Gemini takes only `thinking_level`.
- Prompt files split system and user with `<!-- zettel:user -->`; `call_llm` sends `SystemMessage` + `HumanMessage` for provider prompt caching (Anthropic gets `cache_control` via `apply_prompt_cache_hints`). Models that take no sampling (`config.omits_sampling`) leave temperature/`top_p` out of the cache key (`config.checksum_sampling`).
- `call_llm` reads `usage_metadata`, prices with the cache discount, records latency and usage on the `CostTracker`. SQLite cache hits cost $0. Upgrade `litellm` to refresh prices.
- Pipeline commands open and close a `runs` row with cost totals; `zettel status` shows cost by phase and by provider.
- `is_llm_unavailable` decides "stop the run" vs "fail this item" in a fixed order (#323): any `ValueError` is never an outage; then a status code (401/403/404/408/429/5xx stop); then the exception type; then a status written in the message. Bare digits never count. CLI commands catch `LLMUnavailableError` with `exit_llm_unavailable`.

### CLI (`zettel/cli/`, ADR-026, ADR-032)

Typer + Rich, entry `python -m zettel` (`zettel/__main__.py`); no `[project.scripts]`. Infrastructure: `app.py`, `deps.py` (composition root, `load_deps`, `get_db`, `get_idx`, embedding-drift prompt, `preflight_gate`), `formatting.py`, `options.py`. One module per phase group (`maintenance`, `backup`, `ingest`, `curation`, `synthesis`, `purge`, `manual`, `pipeline`, `qa`, `writing`, `export`, `diagnostics`); the command list is in `docs/cli.md`.

**Three rules, enforced by AST checks in `tests/test_cli.py`:**

1. **`app.py` imports nothing from the package**, or the import cycle kills `python -m zettel`.
2. **Import order in `__init__.py` is the order of `zettel --help`**; modules are bound to `COMMAND_MODULES` so a cleanup cannot drop commands.
3. **Domain modules are imported inside the command function**, never at module scope, so `--help` does not load chromadb/docling/langchain.

Every command is invoked by `tests/test_cli_commands.py` through `CliRunner` against a throwaway project (#330). A shared `Annotated` option exists only when two or more commands declare the same flag with the same help text.

### Data flow between phases

`extract` writes drafts and concepts `awaiting_review`; `review` promotes them (after same-source dedupe) to `approved`; `connect` loads `get_concepts_by_status("approved", without_notes=True)` from SQLite. All other inter-phase communication goes through StateDB and ChromaDB.

`tests/test_pipeline_smoke.py` is the contract between phases (#322): `zettel run-all --yes --auto-approve` over a two-chapter Markdown with the operational config, a fixed answer per LLM phase (patched `get_llm` in `zettel.llm`, `zettel.extractor`, `zettel.connector.run`, `zettel.gardener`) and a token-hash embedding behind the real Chroma. It asserts the ZTL cites its granular LIT with a code-computed citation, the concept is `noted`, the chapter map lists the note, and a second run changes no byte and makes no LLM call. Renaming a status or a `candidate_json` field breaks only this test.

## Where to read more

- `docs/INDICE.md` — index of the user documentation.
- `docs/pipeline.md` — every phase from the user's side, review keys and queues.
- `docs/cli.md` — every command and flag. `docs/interface-web.md` — pages, routes, Estante, Mesa, MCP clients.
- `docs/configuracao.md` — every config key. `docs/recuperacao.md` — retrieval and floors.
- `docs/notas-manuais.md`, `docs/sincronizacao.md`, `docs/operacao.md`, `docs/troubleshooting.md`, `docs/instalacao.md`, `docs/prompts.md`, `docs/arquitetura.md`.
- `docs/adrs/ADR-INDEX.md` — every decision, with measurements and history in its addenda; `docs/adrs/RUNBOOK.md` — untuned knobs and how to measure them.
- `docs/artigo/` — measurement write-ups per phase.
- `evals/measurement_map.yaml` and `evals/preregistration/` — which measurement covers which change.
