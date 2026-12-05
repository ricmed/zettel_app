# ADR-XXX: Layered Hashing Strategy for Deterministic Caching and Drift Detection
**Status:** Accepted
**Date:** 2025-02-28
**Used by:** [ADR-XXX: Three-Layer Duplicate Detection Strategy for Source Ingestion](../HARVEST/ADR-011-three-layer-duplicate-detection.md)
**Related to:**
- [ADR-XXX: Hybrid Dense+BM25 Retrieval with RRF Fusion and Absolute Relevance Floor](./ADR-003-hybrid-dense-bm25-retrieval.md)
- [ADR-XXX: Hybrid Structural Chunking (H1-H6 Boundaries + Recursive Splitter)](../HARVEST/ADR-014-hybrid-structural-chunking-strategy.md)
- [ADR-XXX: Docling as Primary PDF Extractor with PyMuPDF Fallback](../HARVEST/ADR-012-docling-pdf-extraction-pymupdf-fallback.md)
- [ADR-XXX: Single LLM Call Per Cluster with Intelligent Routing](../GARDEN/ADR-021-single-llm-call-per-cluster-routing.md)
- [ADR-XXX: System+Human Prompt Split for Provider-Agnostic Prompt Caching](../LLM/ADR-025-prompt-caching-system-human-split.md)

<!-- NOTE: Related-to count (5) exceeds the recommended max of 3 — all five are manual/reciprocal-manual relationships preserved per the manual-relationship exception. -->

## Context and Problem Statement

The pipeline needs a way to know, cheaply and deterministically, whether two pieces of content are "the same" at several different granularities: the same file re-uploaded, the same extracted text produced from a different file format, the same chunk seen twice, the same LLM call issued twice, and the same note body unchanged since its last embedding. Each of these checks backs a real cost-saving or correctness mechanism — skipping re-processing on harvest, skipping duplicate chunks in dedupe, reusing a cached LLM response instead of calling the model again, and skipping re-embedding of an unchanged note.

A layered checksum strategy was implemented: `file_checksum -> extraction_checksum -> chapter_checksum -> chunk_checksum -> llm_call_checksum -> note_semantic_checksum`, each a SHA-256 digest, with `chapter_checksum` and `chunk_checksum` computed over canonically normalized text rather than raw bytes. Normalization (NFKC Unicode form, CRLF-to-LF, whitespace collapsing, PDF hyphenation repair, blank-line limiting) exists specifically to prevent false drift: the same logical content extracted from a PDF versus a native Markdown file, or re-saved with different line endings, must still hash identically.

The chapter-level layer, which the evidence gathered for this decision treated as unconfirmed, is in fact implemented (`harvester.py`, chapter upsert path) and follows the same normalize-then-hash pattern as the chunk layer. The strategy has been stable since introduction; the only later addition, `note_semantic_checksum` for embed-skip logic, followed the same normalization convention rather than introducing a new one.

## Decision Drivers

* Harvest's layer-3 semantic duplicate detection and deterministic LLM-response caching both depend on checksums matching exactly for identical content, across at least eight modules (harvester, extractor, connector, gardener, ask, article, sync, rebuild).
* Hashing raw bytes or raw text would register whitespace, Unicode variant forms, and PDF-specific hyphenation artifacts as content drift, causing unnecessary reprocessing and cache misses.
* Different consumers need different invalidation granularities: a whole-file skip is too coarse for chunk-level dedupe, and chunk-level is too coarse for detecting whether a note's embeddable text changed.
* Normalization must be applied identically wherever hashing happens, so that content arriving through different extraction paths (PDF via Docling, native Markdown) becomes comparable.
* Once chosen, the hash algorithm and normalization rules become effectively load-bearing: changing either invalidates every previously stored checksum with no defined migration path.

## Considered Options

* Layered SHA-256 checksums over canonically normalized text (chosen)
* Hashing raw, unnormalized text/bytes at each layer

## Decision Outcome

Chosen option: layered SHA-256 checksums over canonically normalized text, because it gives every consumer a cheap, deterministic equality check at the granularity it needs, while the shared normalization step keeps checksums stable across formatting noise and across extraction formats (PDF vs. Markdown) for the same underlying content. SHA-256 stays (answered 2026-10-16, #245): hashing a file is tens of milliseconds, against half a second to three seconds per page inside Docling, so a faster non-cryptographic hash would not move harvest time, and SHA-256 removes the collision discussion.

Because normalization is shared code (`normalize_text_for_hash`) rather than reimplemented per layer, all six checksum layers stay consistent with each other by construction — a chunk and the extraction it came from will not silently diverge in how whitespace or hyphenation is treated.

## Pros and Cons of the Options

### Layered SHA-256 over normalized text (chosen)

* Good, because deterministic LLM-call caching (extractor, connector, gardener, ask, article) avoids redundant model calls when the same prompt, chunk, model, temperature, language, and RAG context recur
* Good, because normalization prevents PDF-vs-Markdown extraction of the same source, or re-saved line endings, from being treated as different content
* Good, because six independent granularities let each consumer skip exactly the work it doesn't need to redo (file skip, chunk dedupe, embed skip)
* Bad, because `llm_call_checksum` includes `temperature` but not `top_p`, so a `top_p`-only configuration change silently reuses a stale cached response
* Bad, because changing the normalization rules or hash algorithm invalidates every stored checksum at once, with no reconciliation strategy defined

### Raw, unnormalized hashing per layer

* Good, because it removes the shared normalization step entirely, reducing code to maintain
* Bad, because whitespace variance, Unicode form differences, and PDF hyphenation artifacts would register as false content drift
* Bad, because PDF and Markdown extraction of the same source would produce different `extraction_checksum` values despite identical semantic content, defeating harvest's cross-format duplicate detection

## Consequences

All checksum-dependent behavior — harvest idempotency, chunk dedupe, LLM-response caching, and embed-skip — relies on one shared normalization function, so any future change to normalization (for example, a different treatment of PT-BR diacritics) is a breaking, cross-cutting migration rather than a local one. [NEEDS INPUT: What is the intended handling for orphaned `llm_cache` and chunk-checksum entries if normalization rules or the hash algorithm ever change — delete, migrate, or retain for rollback?]

Normalization intentionally preserves PT-BR diacritics, which diverges from the separate `unicode61 remove_diacritics` normalization SQLite FTS5 uses for lexical search — the two normalization schemes are calibrated for different purposes (drift-safe hashing vs. lexical matching) and are not meant to converge, but the divergence is not documented anywhere near either implementation. [NEEDS INPUT: Should this divergence between hashing normalization and FTS5 normalization be explicitly documented as intentional, given it could otherwise look like an inconsistency to a future maintainer?]

The `top_p` gap in `llm_call_checksum` is a live cache-correctness edge case rather than a hypothetical: any run that changes only `top_p` between calls will incorrectly serve a cached response computed under the old value.

## Addendum (2026-09-03): PDF hyphenation repair moved into the extraction path

**Status:** Accepted amendment — does not replace the decision above, extends where the repair runs.

Until this amendment, `normalize_text_for_hash`'s hyphenation repair (`"word-\ncontinuation"` -> `"wordcontinuation"`) only ever ran at hash time, computed over `extraction_checksum`/`chapter_checksum`/`chunk_checksum` — never applied to the text actually persisted in `sources.extracted_text` / `chunks.text`. The broken hyphen reached the extraction LLM prompt, the embedding, and the `anchor_quote` field verbatim, which both hurt retrieval and polluted an `anchor_quote` that is supposed to be a literal copy of the source. It also meant two texts differing only by a hyphenated line break collided at `extraction_checksum` (harvest's layer-2 duplicate detection, [ADR-011](../HARVEST/ADR-011-three-layer-duplicate-detection.md)) while still producing different chunks and embeddings downstream — the checksum layer and the persisted content silently diverged on this one point.

Amendment:

* The regex moved out of `normalize_text_for_hash` and into a new public function, `hashing.dehyphenate_pdf_linebreaks`, called from **both** places: once by `extract_pdf_docling` (`zettel/harvester/extract.py`) right after the Docling markdown export, before the text is ever persisted or hashed; and once (idempotently) by `normalize_text_for_hash` itself, so the hashing path stays correct even for text that reaches it from elsewhere without going through PDF extraction first.
* Refined while extracting: the original regex removed the hyphen unconditionally, silently merging a genuine hyphenated compound (`"bem-\nvindo"` -> `"bemvindo"`) exactly like a line-wrapped word tail (`"pala-\nvra"` -> `"palavra"`). The new function preserves the hyphen when the character after the break is uppercase — a cheap, deliberately weak signal of a genuine compound (a heading, a proper noun) rather than a split word tail. A genuine compound whose continuation happens to be lowercase is still merged incorrectly; there is no cheap fix for that short of a dictionary lookup, and none was attempted.
* PDF-only by construction: the call site is inside `extract_pdf_docling`, never on the Markdown extraction path, so a native Markdown file's legitimate end-of-line hyphen is untouched.
* `extraction_checksum` changes for a PDF re-harvested after this amendment (the persisted text itself is now different, not just the hash normalization of it). Already-harvested sources do not change on their own — the corpus needs an explicit re-harvest, not `rechunk`, since `extracted_text` is the origin data this addendum affects. No silent migration.

## Amendment (2026-10-17): a digit is not a split word (#249)

The pattern used `\w` on both sides of the hyphen, so `2010-\n2020` became `20102020`, `COVID-\n19` became `COVID19` and `pp. 200-\n210` became `pp. 200210`. Those are page ranges and dates, which is what a citation stores. Both sides must now be letters. A lowercase compound (`bem-\nvindo`, `state-\nof-the-art`) is still fused; that limit is unchanged.

The same function still runs in `extract_pdf_docling` and in `normalize_text_for_hash`. A PDF whose persisted text was already fused keeps the fused form until it is extracted again. A text that still contains `digit-\n` hashes differently on the next normalization. There is no migration. Incidence on the current vault cannot be recovered from `extracted_text`, because the old rule already consumed the breaks. The decision rests on the reproduced cases, which corrupt a citation even when rare.

## References

* `zettel/hashing.py` — `normalize_text_for_hash`, `sha256_hex`, `file_sha256`, `short_hash`, `compute_llm_call_checksum`, `compute_embedding_input_hash`; addendum: `dehyphenate_pdf_linebreaks` (single implementation reused by both the extraction and the hashing path)
* `zettel/harvester/extract.py` — addendum: `extract_pdf_docling` calls `dehyphenate_pdf_linebreaks` on the assembled text before returning it for persistence
* `zettel/harvester/pipeline.py` — `_process_file`, file checksum (`file_sha256`) and extraction checksum computation and comparison during harvest
* `zettel/harvester/chunking.py` — `chunk_and_persist`, chapter and chunk checksums (the chapter checksum is what skips unchanged chapters)

## Amendment (2026-10-16): `chapter_checksum` means the chapter's chunks are committed (#237)

The checksum used to be written, and committed, before any chunk of that chapter. A crash in the chunk loop left every chapter row in place and the chunks missing; the next pass treated the checksum match as "unchanged" and did not rewrite them. `source_chunking_incomplete` only checked that the chapter ids existed, so the source looked finished.

`chunk_and_persist` now commits the chapter row and that chapter's chunks in one transaction. The checksum match skips a chapter only when the stored chunk ids are exactly the ids this pass would write. `processing_status` stays `in_progress` until the pass returns, including the Chroma `chunks` upserts when layer 5 is on. Those embeddings stay recomputable: the next pass calls `existing_ids` and embeds what is missing. SQLite is the source of truth. Chunk ids and boundaries are unchanged.

## Amendment (2026-10-17): table padding is collapsed before the extraction checksum (#242)

`extract_text` collapses runs of spaces inside Markdown table rows (outside fences) before `extraction_checksum` is computed. The persisted text changes, so a source harvested with padded Docling tables keeps its old checksum until it is extracted again. `rechunk` does not rewrite `extracted_text`.
* `zettel/extractor.py` — `compute_llm_call_checksum` construction for deterministic response caching
* `zettel/connector/prompt.py` — `compute_llm_call_checksum` usage; `zettel/connector/note.py` — `compute_embedding_input_hash` (embed-skip)
* `zettel/state/llm_cache.py` — `llm_cache` table storing checksum-keyed cached responses; `get_cached_llm_response` / `cache_llm_response`

## Addendum (2026-10-18): the vision cache key is a full LLM call checksum (issue #258)

Image description now uses `compute_llm_call_checksum` (provider, temperature, `top_p`, thinking), with the image checksum in the chunk slot and the context snippet in the RAG slot. A provider change with the same model name no longer replays the old description. Existing vision cache rows miss once. `concept_id` (issue #263) puts `chunk_id` in the prefix (`{chunk_id}::concept::{8 hex}`) so the 32-bit suffix is only unique inside one chunk. Ids change; there is no migration.

## Addendum (2026-12-05): the cache row keeps the key, not the prompt

Recorded here when the figure left `CLAUDE.md` (#465). `llm_cache.request_json` holds only `{phase, model, prompt_checksum}` (`StateDB.cache_llm_response`). The checksum is the key; nothing reads the prompt back, and storing the full system prompt on every row took 76 of 138 MB of a two-book `state.db`.
