# ADR-XXX: Dual-Store Persistence Without Cross-Store Transactions

**Status:** Accepted
**Date:** 2025-03-01
**Related to:**
- [ADR-XXX: Granular Per-Chunk Literature Notes with Readable Filenames](../EXTRACT/ADR-015-granular-literature-notes-readable-filenames.md)
- [ADR-XXX: Web/CLI Auto-Approve Threshold Validation Asymmetry](../REVIEW/ADR-018-web-cli-validation-asymmetry.md)
- [ADR-XXX: Confidence-Band Human-in-the-Loop Approval Gate](../REVIEW/ADR-017-confidence-band-hitl-approval-gate.md)

## Context and Problem Statement

The pipeline persists state across two independent stores: SQLite (`data/state.db`) for relational metadata, pipeline status tracking, and FTS5 lexical search, and ChromaDB (`data/chroma/`) for vector embeddings across five collections. Every data-modifying phase (harvest, extract, review, connect, garden, sync, and web job dispatch) writes to both stores, but the two writes are not part of a single transaction. During harvest, for example, a chunk is first inserted into SQLite with a `pending` status and only afterward embedded and upserted into ChromaDB (`chunk_and_persist` in `zettel/harvester/chunking.py`). If the process crashes between these two calls, the stores diverge: SQLite may reference chunks with no corresponding embedding, or vice versa.

This coupling is architectural rather than incidental — it exists because SQLite and ChromaDB serve different, non-overlapping needs (normalized relational state plus BM25 search versus approximate nearest-neighbor vector search) and neither store natively provides both. The two stores have coexisted since the project's early architecture (18+ months prior to this writing) and have only grown additively (new SQLite tables such as `web_jobs`, new ChromaDB collections such as `literature_notes`) without a cross-store transactional guarantee ever being added.

The same two-step pattern repeats across every phase that mutates state, not just harvest: extraction, review approval, connection, gardening, and manual sync each perform a SQLite write and a ChromaDB write as separate steps, so a partial failure in any of them leaves the vault in a state where the two stores disagree about what has been processed. No incident log or monitoring currently confirms how often this divergence actually manifests in practice; the project's single-user, single-VM, local-disk deployment model may simply mask an otherwise-visible failure mode.

## Decision Drivers

* SQLite and ChromaDB each provide a capability (relational/FTS5 search vs. optimized vector similarity) the other does not, so a single unified store would sacrifice one of the two.
* Adopting a store with native cross-domain transactions (e.g., an external database with vector support) would replace the self-contained, single-VM local-disk deployment with one requiring an external managed dependency.
* Two independently-committing local stores avoid the latency and implementation cost of a distributed or two-phase commit protocol.
* The pipeline's existing checkpoint model (SQLite `status` fields such as `pending`/`awaiting_review`/`approved`) already gives phases a way to resume after a crash, reducing (but not eliminating) the practical impact of a missed cross-store write.
* Any accepted design must leave an operable path to detect and repair drift, since no automatic reconciliation exists today.
* The stores have grown additively for 18+ months (new SQLite tables, new ChromaDB collections) without incident reports forcing a redesign, which weighs against a disruptive migration in the absence of demonstrated harm.

## Considered Options

* Keep two independent stores (SQLite for relational/FTS state, ChromaDB for vectors), accept the inconsistency window as a known risk, and mitigate it with status-field checkpointing plus manual reconciliation tooling.
* Move vector embeddings into SQLite as BLOB columns, unifying persistence under one transactional engine.
* Migrate to a single store with native vector support (e.g., a server-based database with a vector extension), enabling true cross-store ACID transactions.

## Decision Outcome

Chosen option: "Keep two independent stores, mitigate via checkpointing and manual reconciliation," because it preserves each store's specialized strength (SQLite's relational integrity and FTS5 search, ChromaDB's vector search) without introducing an external database dependency or reworking the single-VM local-disk deployment model. The pipeline's phase-based status tracking already tolerates partial progress and resumes from the last checkpoint, and existing tools (`zettel reindex`, `zettel sync-manual --rebuild-graph`) provide a manual path to detect and repair drift when it occurs.

[NEEDS INPUT: The maximum acceptable inconsistency window (how long or how large a divergence between stores is tolerable before it is considered a defect) has not been formally defined by the team.]

### Positive Consequences

* No added infrastructure dependency; both stores run locally within the existing single-VM deployment.
* Each store is used for what it is best at, avoiding a compromise implementation of vector search inside SQLite or of relational integrity inside ChromaDB.
* Existing checkpoint fields and reconciliation commands provide a working, if manual, recovery path.
* The single-writer job queue in the web UI limits how many concurrent operations can be mutating both stores at once, narrowing (though not closing) the practical exposure window.

### Negative Consequences

* A crash between a SQLite write and its corresponding ChromaDB upsert (or the reverse order elsewhere in the pipeline) leaves the two stores in a divergent state with no automatic detection.
* Recovery currently depends on a human running `zettel reindex` or `zettel sync-manual --rebuild-graph`; there is no proactive check that flags drift on its own.
* The risk scales with the size of a run — a harvest processing hundreds of chunks has a correspondingly larger window of exposure per crash.
* Both stores can be snapshotted together by `zettel backup` ([ADR-072](./ADR-072-encrypted-backup-archive.md)). The archive is a snapshot, not a cross-store transaction: a crash can still leave SQLite and Chroma divergent.

## Pros and Cons of the Options

### Keep two independent stores (chosen)

* Good, because it requires no new infrastructure or deployment changes.
* Good, because each store is used for its strongest capability (FTS5 vs. vector search).
* Bad, because there is no atomic guarantee across the two writes.
* Bad, because reconciliation after a crash is manual, not automatic.

### Embed vectors in SQLite (BLOB column)

* Good, because it would provide full transactional consistency between relational state and vector data.
* Bad, because it loses ChromaDB's optimized approximate nearest-neighbor search.
* Bad, because vector similarity search would need to be reimplemented or emulated inside SQLite, with unclear performance at scale.

### Migrate to a unified store with native vector support

* Good, because it would enable true cross-store ACID transactions.
* Bad, because it introduces an external managed database dependency, replacing the current self-contained deployment.
* Bad, because it requires a data migration and changes the operational model away from single-VM local-disk simplicity.
* [NEEDS INPUT: This option's feasibility and cost were not evaluated against a specific target technology or migration plan.]

## Consequences

Every pipeline phase that mutates state must continue to treat the SQLite write and the ChromaDB write as two separate, non-atomic operations, and any new phase added to the pipeline inherits this same obligation. The existing status-field checkpointing pattern (`pending`, `awaiting_review`, `approved`) must be preserved in any future phase so that a crash mid-run remains resumable rather than silently corrupting state.

Because there is no automated detection of divergence, the team currently relies on the absence of visible symptoms as an (unverified) signal that inconsistency is not a practical problem. [NEEDS INPUT: There is no monitoring or incident log confirming how frequently dual-store drift has actually occurred in production use, which makes it difficult to judge whether the current manual-reconciliation approach is sufficient going forward.]

The single-writer job queue in the web UI (rejecting a second mutating job with a 409 while one is running) reduces concurrent-write contention but does not address the crash-during-a-single-job scenario. [NEEDS INPUT: Whether `zettel doctor` should be extended to proactively detect and repair store drift, versus remaining a passive diagnostic, has not been decided.]

## References

* `zettel/harvester/chunking.py` — `chunk_and_persist`, sequential and independent SQLite and ChromaDB writes during chunk ingestion
* `zettel/state/chunks.py` — SQLite-side `upsert_chunk`
* `zettel/index.py` — ChromaDB-side `upsert_chunk`
* `CLAUDE.md` — documents the dual-store architecture and the absence of a cross-store transaction guarantee

## Addendum (2026-10-19): approval writes the file, then SQLite, then deletes the draft (issue #276)

**Status:** Accepted. `approve_chunk` used to delete the review draft before `update_chunk_review`. A crash in that window left the chunk `awaiting_review` with the draft already gone, and the next approval rebuilt the note from `summary_json`, dropping edits made on the draft. The order is now: write the approved file, update SQLite, delete the draft. A failure before the SQLite update leaves the draft in place. A failure of the delete leaves a persisted chunk and a leftover draft. A batch (`a`, the web review job, `run_review(auto_approve=True)`, `approve_high_confidence`) rewrites each source's literature index once after the batch, not once per draft. Measured on 300 persisted chunks of one source: 300 rewrites took 2.08s and one rewrite took 0.006s. `reject_chunk` counts a draft that stays on disk; `zettel status` lists those files. The optional audit sample (`audit_sample_rate`, control items) is not part of this change.

## Addendum (2026-10-19): a ZTL is `noted` only after the vector and the edges (issue #282)

**Status:** Accepted. Connect used to mark the concept `noted` before the embedding upsert and the graph writes. A failure there left a note that `connect` would never see again, and the run row stayed `completed` unless the exception was `LLMUnavailableError`. The concept is now `connecting` as soon as its `note_id` is chosen. `noted` is written after `upsert_permanent_note` and `persist_and_backlink`. There is still no transaction across the vault, SQLite and Chroma. Resume reuses the id and the file.

## Addendum (2026-11-21): one encrypted snapshot of both stores (issue #415)

**Status:** Accepted amendment. The negative consequence that there was no backup of the two stores is closed by [ADR-072](./ADR-072-encrypted-backup-archive.md). `zettel backup` writes one encrypted `.zettelbak` of the SQLite snapshot, Chroma (unless `--no-chroma`), the vault folders that ADR names, and `.env` when it exists. The two writes inside a pipeline run are still not atomic.

## Addendum (2026-12-06): vectors have a source in SQLite (issue #485)

**Status:** Accepted amendment. Chroma stays the search index. The vector itself is now a row in `embeddings`: collection, id, hash of the embedded text, provider, model, dimensions and a little-endian float32 blob. `VectorIndex.attach_state` writes that row on every upsert that computes a vector, and reuses the row when the text and the identity still match, so the provider is not called again. `run_reindex` copies vectors Chroma already holds into the table (no provider call) before a `--force` reset, then upserts the stored vectors back. A missing row still embeds, which is how an acervo that predates the table gets its first copy. `zettel doctor` reports when `embedding.provider`, `model` or pinned `dimensions` differ from the identities stored in the table. The two writes are still not one transaction: a crash can leave Chroma ahead of SQLite, and the next reindex copies Chroma into the table.
