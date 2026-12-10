# ADR-030: Manual Notes Are Adopted at Sync Time and Bypass the Review Gate

**Status:** Accepted
**Date:** 2026-09-02
**Depends on:** [ADR-015: Granular Per-Chunk Literature Notes with Readable Filenames](../EXTRACT/ADR-015-granular-literature-notes-readable-filenames.md)
**Used by:**
- [ADR-XXX: Vault-First Image Adoption for Manual Notes](../ASSETS/ADR-031-vault-first-image-adoption.md)

**Related to:**
- [ADR-XXX: Confidence-Band Human-in-the-Loop Approval Gate](../REVIEW/ADR-017-confidence-band-hitl-approval-gate.md)
- [ADR-XXX: Post-Approval Concept Deduplication Timing](../REVIEW/ADR-016-post-approval-concept-deduplication-timing.md)
- [ADR-XXX: Dual-Store Persistence Without Cross-Store Transactions](../INFRA/ADR-005-dual-store-persistence.md)

## Context and Problem Statement

The pipeline (`harvest → extract → review → connect → garden`) assumes every note descends from a harvested file: a source produces chapters, chapters produce chunks, chunks produce literature notes, and literature notes produce concepts that become permanent notes. Notes the user writes by hand in Obsidian have no such lineage. `zettel new-note` scaffolds a file and `zettel sync-manual` adopts it afterwards — a deliberate vault-first split, since the user's editor is Obsidian and the vault is the source of truth.

That split worked for permanent notes and MOCs, whose adoption needs only a `notes`/`mocs` row plus an embedding. It did not work for literature notes. A granular LIT written by hand carries a synthetic `chunk_id` in its frontmatter but no `chunks` row, and `sync._sync_literature` only ever *updated* an existing row. The consequence was a silent dead end: the file existed in `20_Literature/{Citekey}/`, looked identical to an approved pipeline note, and was invisible to SQLite, to the `literature_notes` collection, to the source's literature index, and therefore to `ask`, `article` and `connect`. There was likewise no way to turn a literature note into a permanent note, because `concepts.chunk_id` is NOT NULL with a foreign key to `chunks`, so no concept could exist without that missing row.

A second question sits underneath: does hand-written content belong in the confidence-band approval gate ([ADR-017](../REVIEW/ADR-017-confidence-band-hitl-approval-gate.md))? That gate exists to keep un-inspected LLM output out of the graph. Its input, `review_confidence`, is produced by the extractor and has no meaning for text a human typed.

## Decision Drivers

* The vault must stay the source of truth: adoption is something `sync-manual` does to what it finds, not something a command must be run in the right order to enable.
* A hand-written literature note should be indistinguishable downstream from an approved pipeline one — same collection, same index entry, same `literature_ref` shape — or half the system silently ignores it.
* The approval gate protects against un-inspected LLM output. Asking a user to approve text they just wrote is ceremony, not oversight.
* Reusing the connector's Prompt 2 for the LLM-assisted permanent note avoids a second prompt, a second RAG path and a second relation-typing implementation drifting away from the pipeline's.
* `PRAGMA foreign_keys=ON` makes the `chunks` row a hard prerequisite for any `concepts` row, so the LIT-to-ZTL path cannot sidestep it.
* Adoption runs on every sync over the whole vault, so it must be idempotent and cheap for unchanged notes.

## Considered Options

* Synthesize the missing `chunks` row (plus a per-source synthetic chapter) during `sync-manual`, then reuse the existing post-approval steps verbatim.
* Introduce a parallel "manual literature note" concept with its own table, its own collection entry and its own index rendering, bypassing `chunks` entirely.
* Require the user to route manual notes through `extract` + `review` so the pipeline's own machinery produces the rows.

## Decision Outcome

Chosen option: "Synthesize the missing `chunks` row during `sync-manual`," because the chunk row is the only thing the downstream machinery was actually missing. Once it exists, embedding into `literature_notes`, the `auto-lit-index` refresh, `connector.literature_ref_for_chunk`, `delete-source` cascade and FTS all work with no code of their own. The alternative — a parallel manual concept — would have duplicated each of those five behaviours and guaranteed drift.

Concretely, `zettel/manual_lit.py` owns adoption. `ensure_manual_chapter` creates one `{source_id}::ch000` chapter titled `Manual` per source, satisfying the NOT NULL foreign key. `adopt_manual_literature` reads the excerpt out of the `auto-source-excerpt` managed block as `chunks.text`, rebuilds `summary_json` by parsing the note's own `## Resumo` / `## Conceitos-chave` / `## Candidatos a Nota Permanente` sections, writes the chunk as `status='persisted'`, embeds through the same `review._literature_embed_text` the approval path uses, and calls `review._refresh_literature_index`. Idempotency comes from a checksum over excerpt plus body, mirroring how `_sync_permanent` compares `note_semantic_checksum`.

Manual notes are adopted directly as `persisted`: they never enter `awaiting_review`, never appear in the review queue, and are never scored. [ADR-017](../REVIEW/ADR-017-confidence-band-hitl-approval-gate.md)'s gate is hereby scoped to LLM-generated content only.

For permanent notes, `create_permanent_from_literature` offers two paths from a literature note. Without `--llm` it writes a pre-filled scaffold (thesis, definition, `literature_ref`, `source_ref`, `source_locator`, supporting excerpt) and does **not** insert a new `concepts` row. If extract/review already left `approved` concepts with `note_id` NULL for that idea, the scaffold **consumes** them (`status=noted`, `note_id` of the manual ZTL) so a later `zettel connect` cannot mint a duplicate. `sync-manual` does the same when adopting a hand-written ZTL. With `--llm` it derives a `PermanentNoteCandidate` from the note's own sections, persists it as an `approved` concept, and calls `connector.run_connect(..., origin="manual")` — inheriting hybrid RAG, Prompt 2, ULID minting, typed `note_connections`, `auto-backlinks` maintenance, the deterministic LLM cache and cost accounting. The only change required in the connector was threading an `origin` parameter so manual output stays distinguishable from pipeline output. When that call yields no note, the concept row survives as `approved`, so `zettel connect` retries it later. Connect itself also refuses to overwrite an `origin: manual` note: if a covering ZTL already exists, it marks the concept `noted` and skips the LLM.

The Chroma `chunks` collection is deliberately **not** written to. Its thresholds (`harvest.duplicate_chunk_threshold`) are calibrated on raw L2 distance for harvest-time duplicate detection, and a hand-typed excerpt — often a placeholder — is not a harvested chunk. SQLite FTS5 is still populated, for free, by `upsert_chunk`.

### Positive Consequences

* A hand-written literature note is now retrievable by `ask` and `article` and citable by `connect`, which was previously impossible.
* The LIT-to-ZTL path exercises the same code as the pipeline, so improvements to Prompt 2 or to relation typing benefit both automatically.
* `origin: manual` on both notes and sources keeps provenance auditable and survives `garden --recreate`, which only purges pipeline MOCs.

### Negative Consequences

* `chunks` now holds rows that never came from a harvested file. Any code that assumes `chunks.text` is verbatim extracted source text must tolerate a user-typed excerpt, or an empty one.
* Adoption parses the note body with regexes over `##` headings. A user who restructures those headings loses `summary_json` fidelity (the note itself and its embedding are unaffected).

## Pros and Cons of the Options

### Synthesize the chunks row at sync time (chosen)

* Good, because embedding, index refresh, `literature_ref` resolution, purge cascade and FTS all work with no new code.
* Good, because it unblocks `concepts` and therefore lets the LIT-to-ZTL path reuse the connector wholesale.
* Good, because adoption stays a property of `sync-manual`, so the user never has to run commands in a particular order.
* Bad, because it widens the meaning of a `chunks` row beyond "a slice of extracted text".

### Parallel manual-literature concept

* Good, because pipeline tables keep a single, narrow meaning.
* Bad, because `literature_notes` embedding, index rendering, `literature_ref`, purge and FTS would each need a second implementation.
* Bad, because two implementations of the same five behaviours will drift.

### Route manual notes through extract + review

* Good, because it reuses the pipeline with no new module at all.
* Bad, because it would run an LLM over text the user already wrote, and charge for it.
* Bad, because it would ask the user to approve their own writing, which the approval gate was never meant to cover.

## Consequences

`sync-manual` is now the single adoption point for every note type, and its literature branch dispatches on `origin`: `manual` goes through `adopt_manual_literature`, `pipeline` keeps the lightweight `update_chunk_review` path so a harvested chunk's real text and checksum are never overwritten by whatever is in the note file.

Because manual notes reach `permanent_notes` through `sync._sync_permanent` and the gardener clusters over `idx.get_all_permanent_embeddings()`, manual notes participate in MOC generation with no gardener change at all.

A related latent bug was fixed alongside this: `literature_chunk_wikilink_for_row` recomputed a note's filename from its database row, which only matches for pipeline-named files. It now prefers `chunks.literature_note_path` whenever that file still exists, so both hand-written and hand-renamed notes get links that resolve. The harvester's literature index was also moved to the flat, title-slugged path every generated wikilink already pointed at.

**Web exposure**: `/notes/new` scaffolds SRC, LIT and ZTL (including `--from-lit`) and is the web counterpart of `zettel new-note`. Layout and JSON pickers are [ADR-039](../WEB/ADR-039-web-as-python-package.md) and [ADR-040](../WEB/ADR-040-json-pickers-progressive-enhancement.md). A granular LIT or a ZTL on that form can carry images; they are stored and registered by the same adoption as a pasted embed ([ADR-031](../ASSETS/ADR-031-vault-first-image-adoption.md), issue #337). There is still no separate page for attaching a figure to a note that already exists.

This decision supersedes the DISCARD verdict recorded for "Decision 4: Manual Note Adoption Pattern (Vault-First Design)" in `docs/adrs/SYNC-module-analysis.md`, which scored 42/150 when the pattern was only a folder convention.

## References

* `zettel/manual_lit.py` — adoption, body parsing, candidate derivation, LIT-to-ZTL
* `zettel/manual_lit.py:46-56` — `ensure_manual_chapter` (NOT NULL FK on `chunks.chapter_id`)
* `zettel/sync.py` — `_sync_literature` dispatch on `origin`
* `zettel/connector/run.py` — `run_connect(..., origin=...)`
* `zettel/vault.py` — `literature_chunk_wikilink_for_row` prefers the on-disk path
* `zettel/state/schema.py` — `concepts.chunk_id` NOT NULL with FK to `chunks`
* `tests/test_manual_flow.py` — end-to-end coverage of SRC → LIT → ZTL

## Amendment (2026-09-06)

SRC→ZTL for fiction and authorial notes does **not** run Prompt 2. `zettel suggest-links` writes retrieval (including distant analogies) into `auto-connections` and leaves the author's prose intact. The review/connect rejection gate was designed for LLM output; applying it to the author's own idea is out of scope. See issue #165 and [ADR-043](../RETRIEVAL/ADR-043-distant-analogies-as-suggestions.md).

## Amendment (2026-09-07)

Adoption no longer embeds into `literature_notes` — that collection was removed ([ADR-015 amendment](../EXTRACT/ADR-015-granular-literature-notes-readable-filenames.md)). The rationale above rests on five behaviours the synthesized `chunks` row unlocks for free; four survive (the `auto-lit-index` refresh, `connector.literature_ref_for_chunk`, the `delete-source` cascade, FTS). The argument weakens rather than breaks: the chunk row is still the only thing the downstream machinery was missing.

Correction to the surrounding docs: an adopted manual LIT does **not** appear in `ask`/`article`. The `Retriever` scores permanent notes, never LIT (ADR-036) — that was true before this change and is now also true of the vector store.

## Addendum (2026-10-20): adopting a generated MOC (issue #300)

**Status:** Accepted amendment. A MOC the garden generated can now become a manual note: `zettel adopt-moc <moc_id>` (or "Adotar MOC" on the web) sets `origin: manual` in the file and in SQLite and clears the routing signature, keeping the body, the `auto-moc-backrefs` blocks and the `topic_index_terms` rows. The next `sync-manual` sees a manual MOC whose checksum differs and syncs it like any hand-edited MOC; no garden pipeline rewrites or purges it again (ADR-061).

## Addendum (2026-10-26): image on `/notes/new` (issue #337)

A granular LIT, a blank ZTL or a ZTL derived from a LIT can include up to six images on the create form. The file is copied into `90_Assets/` and the embed is written into the note. When the source is already in SQLite the asset row is registered in that request (`status='pending'`). The CLI does not grow a flag: pasting the image in Obsidian and running `sync-manual` is unchanged. Details in the [ADR-031 addendum](../ASSETS/ADR-031-vault-first-image-adoption.md).

## Addendum (2026-11-03): notes written in Obsidian (epic #340)

**Status:** Accepted amendment. The adoption point stays `sync-manual`, and notes can now be written in Obsidian itself, offline, with the structure `new-note` writes. The decision is [ADR-066](./ADR-066-obsidian-offline-authoring.md). Five changes to this ADR's mechanics follow from it:

- **Shared scaffolds.** Templates generated from the same scaffolds as `new-note`.
- **No vault deletion.** `init` no longer deletes the vault.
- **Per-note sync.** Each note is synced on its own, and a note that cannot be adopted is reported.
- **Sync without embedding.** The sync runs without an embedding credential and finishes vectors later.
- **Vault changes reach SQLite.** An edited SRC is re-synced, the manual graph follows the bodies (second pass, removed links), and moved or deleted notes are tracked (`--prune`).

A granular LIT without `origin` is adopted as manual. One with an unknown `origin` is refused and reported, no longer skipped in silence.

## Addendum (2026-11-08): the LIV note and reading notes written on the bookshelf (#389, #394)

The Estante ([ADR-068](../WEB/ADR-068-estante-books-as-liv-notes.md)) adds a fifth kind of manual note: the book (`60_Estante/LIV - ...`, `type: book`, `origin: manual`).

* **The mirror.** `sync-manual` refreshes the `books` mirror and relinks orphaned LIVs. No review gate applies: the LIV holds the reader's own data.
* **Reading notes.** A note written from a book's page is a manual granular LIT, adopted at once by `adopt_manual_literature`. A book without a source first gets a manual SRC, carrying the ISBN, through `sync.sync_source_note`. A reflective reading note carries `reading_mode`, `reflection_kind` and `characters` in its frontmatter, and `build_candidate_from_literature` reads them back ([ADR-069](../EXTRACT/ADR-069-reflective-prompts-by-reading-mode.md)).
* **The chapter id.** The manual chapter id became `{source_id}::manual` (was `::ch000`). A PDF harvested later into the same source writes its first chapter as `::ch000`, which would have replaced the hand-written chunks.

## Addendum (2026-11-21): the granular LIT file is retained in full (issue #415)

**Status:** Accepted amendment. `sync-manual` still adopts the note, and the vault file is still what Obsidian edits. At the end of that run, `retention.flush` stores the granular LIT markdown in `chunks.literature_body` — the whole file, not the embeddable text. The skip key is `whole_file_sha256` of that file, so a frontmatter-only edit, or an edit that only touches a managed block, refreshes the row. `rebuild` and `init` recreate a missing granular LIT from `literature_body` when the column is set, and from `summary_json` only when it is empty. An existing manual file is not overwritten, including by `rebuild --force`. See [ADR-072](../INFRA/ADR-072-encrypted-backup-archive.md).

## Addendum (2026-12-06): deleting the file deletes the row (#497)

**Status:** Accepted amendment. A missing vault file is a delete, for a manual note and for a pipeline note. `sync-manual` no longer only reports it, and `--prune` no longer decides.

* A missing SRC removes the source, its chunks, its literature files and the permanent notes of that source.
* A missing granular LIT removes its concepts and their permanent notes. The chunk row stays.
* A missing ZTL removes its edges, the wikilink from the other notes' bodies, and the hub MOC anchored on it.
* The markdown is kept in `sync_tombstones` for `sync.undelete_hours` (24). `sync-manual --undelete` writes those files back and drops the marker. After the window the body is cleared and the marker stays.
* Until the peer sends `X-Sync-Applied: 1`, an unacked marker deletes a recreated row again. The ack retires the block. The delete of the row itself still travels by the sqlite-sync CRDT.
