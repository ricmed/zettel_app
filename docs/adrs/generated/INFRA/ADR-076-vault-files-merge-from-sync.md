# ADR-076: Vault notes and images are materialized from the sync rows

**Status:** Accepted
**Date:** 2026-12-06
**Issue:** #496

## Context

sqlite-sync (ADR-075) replicates rows. The note the author edits is a file. While Syncthing copies the vault, the file and the row can diverge, and a `.sync-conflict` is a second channel for the same text. Images are content-addressed already (`90_Assets/img-<hash>`).

## Decision

`sync.carry_note_bodies` defaults to off. Syncthing keeps carrying the vault, including notes and images, until a later delivery removes it.

When the flag is on, `capture_files` runs `retention.flush` before a payload is exported, so the row holds the current markdown and `asset_blobs` holds the image bytes keyed by SHA-256. `materialize_files` runs after a payload is applied.

The row merge is still the sqlite-sync CRDT. It is not a three-way merge of the text. The disk merge is. `sync_file_bases` is local and stores the last text written for that path. The file becomes the three-way merge of that base, the bytes on disk and the text reconstructed from the row. Frontmatter merges by key. The body merges by line. A line both sides changed is written with conflict markers, not dropped. The write is atomic: a sibling `*.zettel-tmp` is replaced onto the destination, with LF.

Paths live on the row (`notes.path`, `mocs.path`, `projects.path`, `chunks.literature_note_path`, `sources.card_path`, `sources.lit_path`). An image file is `90_Assets/img-<16 hex of the checksum><ext>`. A delete of `asset_blobs` removes that file. The same hash is the same bytes, so there is no line merge for images.

`sync_file_bases` does not travel. `asset_blobs` does.

## Consequences

Two editors of different paragraphs end up with both paragraphs, on disk, after the next exchange. Two editors of the same line see both versions in the file. Turning the flag on does not by itself stop Syncthing: the rest of the vault (`00_Inbox/`, templates, `.obsidian/`, canvases) still moves there until that sidecar is removed.

## Addendum 2026-12-06

`vault_files` (#498) carries the path and the SHA-256 of `00_Inbox/`, `99_Templates/`, `.claude/skills/`, `*.canvas` and the JSON files under `.obsidian/`, including `graph.json`. The bytes live in `cache_path/sync-blobs/` and move through `GET` and `POST /sync/blob/{sha256}`. `workspace.json`, `workspace-mobile.json` and `.obsidian/cache` do not travel. The Syncthing service is gone from `docker-compose.yml`. A leftover `.sync-conflict` file is still ignored by the readers.

## Addendum 2026-12-10

To eliminate redundant disk hashing, `asset_blobs` BLOB reads, and repeated `POST /sync/blob/{sha256}` uploads on quiet cycles, two local tables (excluded from `SYNC_TABLES`) now persist per-instance state: `sync_published_blobs(upstream_url, sync_epoch, sha256)` tracks hashes confirmed by the hub (both on `publish_blobs` upload and `fetch_blobs` download) so each blob uploads once per `(upstream_url, sync_epoch)`, and `sync_blob_stats(path, sha256, mtime_ns, size)` records the last seen `(mtime_ns, size)` for `vault_files` and `90_Assets/`. Quiet passes of `capture_vault_files`, `materialize_vault_files`, `_capture_assets`, and `_materialize_assets` skip `read_bytes()`, `INSERT/UPDATE` on `vault_files`, and `SELECT content FROM asset_blobs` whenever `(sha256, mtime_ns, size)` match.

## References

* `zettel/db_sync/files.py`
* ADR-075
* `docs_project/ANALISE-sincronizacao-bancos.md` section 11
