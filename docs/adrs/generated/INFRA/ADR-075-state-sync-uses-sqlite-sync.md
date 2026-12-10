# ADR-075: State sync uses sqlite-sync

**Status:** Accepted
**Date:** 2026-12-06
**Issue:** #493

## Context

The vault can move between the VPS and a PC. The SQLite state cannot: copying an open database corrupts it, and re-embedding on each machine is paid. The analysis in `docs_project/ANALISE-sincronizacao-bancos.md` compared a replication log in the application (option H) with sqlite-sync plus Postgres (option I). Option H was the recommendation unless a spike showed that sqlite-sync met the bar.

## Spike

`docs_project/SPIKE-sqlite-sync.md` records the result. sqlite-sync 1.2.4 passed:

- `sqlitecloud/sqlite-sync-postgres:17` loads `cloudsync` and reports version 1.2.4.
- The same version loads in CPython 3.12 on Windows (`cloudsync.dll`) and in Linux CPython 3.12 (`cloudsync.so`).
- Three tables with foreign keys (`sources`, `chapters`, `chunks`) converge when two clients exchange `cloudsync_payload_encode` blobs and the hub applies them with `cloudsync_payload_apply`.
- A delete beats a concurrent edit of the same row. `PRAGMA foreign_key_check` stays empty.
- The repository `LICENSE` is Apache 2.0, which allows personal self-hosted use. A Node package README asks for a commercial contact before production or managed-service use. That sentence is not in the license.

## Decision

The replication engine is sqlite-sync (option I), in `zettel/db_sync/`. The binaries live under `zettel/resources/cloudsync/` with the upstream notice.

The merge is the extension's CRDT (default algorithm `cls`). It is **not** the domain rules in section 9.2 of the analysis. In particular the CRDT does not implement "pipeline status only moves forward" or "a human edge decision beats `proposed`". What the spike and the tests do show is that a delete wins over a concurrent update, including a delete of an `llm_cache` key, and that two clients reach the same rows.

`cloudsync_init` rejects a single-column `INTEGER PRIMARY KEY` and a `NOT NULL` column without `DEFAULT`. Those checks are skipped with the third argument `3` (flags 1 and 2). That is how `runs`, `llm_cache` and the rest of the synced tables are initialized.

`cloudsync_network_init` is not called. It requires a managed database id from the SQLite Cloud dashboard. The hub the spike proved is the Postgres `cloudsync` extension: a client sends a payload, Postgres applies it, and the other client pulls `cloudsync_changes_select`. `converge` is that exchange between two SQLite connections, which is what the tests run. A later HTTP layer carries the same blobs.

Tables that stay local: `web_jobs`, `web_job_runs`, `web_job_events`, `web_auth`, `web_harvest_reviews`, `chat_threads`, `chat_messages`, `app_meta`, `query_embeddings`. FTS and Chroma stay derived.

## Consequences

Two instances that exchange payloads converge, and a cache delete is not resurrected by a concurrent edit of that key. Status-only-forward and human-wins-proposed are not enforced by this merge. Foreign keys can still break if a column is filled with its `DEFAULT` mid-merge; the tests check `foreign_key_check` on the reduced schema and on the cache table.

## Addendum 2026-12-06

`POST /sync/lease` (#495) reserves ids for `extract`, `connect`, `garden` and `summarize` on the hub for `sync.lease_seconds` (30 minutes, renewed by the same holder). `sync_leases` is local and is not in `SYNC_TABLES`. A replica whose hub does not answer runs the phase without a lease; that is the case the analysis already accepted for a local model or a hub outage. Two connects that both reach the hub do not both receive the same concept id, so they do not write two permanent notes for it. The phase releases its rows when it finishes. Garden also reserves a phase sentinel so two gardens do not both rewrite the MOCs.

## Addendum 2026-12-09

A push against a quiet vault does not reread each Markdown file and does not open Chroma. `sync_file_bases` keeps the file stat beside the merge base, so a later pass with the same stat only calls `stat`. Paths that the push itself wrote join the watcher baseline and do not enqueue `sync`. A web job that opened the vector index closes it before the worker takes the next job. `cloudsync_payload_encode` leaves `cloudsync_changes` in place (DELETE is rejected). `export_payload` records the offered `db_version` in the local table `zettel_sync_export` and repeats that blob until the peer sends `X-Sync-Ack-Version`. The sent cursor never moves past a version that was not in a blob. The CRDT metadata stays.

## Addendum 2026-12-09 (quiet bodies)

A quiet push still walked every note body out of SQLite into one list, which is what grew the hub process after the file stat skip. `materialize_files` now reads the stored hash (`file_checksum`, `literature_sha`, `card_sha`, `lit_sha`) and loads that one row only when the hash differs from `sync_file_bases.base_sha` or is still empty. `flush` decides from `mtime_ns` and `size` and does not read `base_text`. The 10 s interval is unchanged.

## Addendum 2026-12-10

Closing a `StateDB` without calling `SELECT cloudsync_terminate()` left per-connection prepared statements allocated by `sqlite-sync` (~400 across 23 tables), turning `sqlite3_close_v2` into a zombie connection holding ~11 MiB of RSS and three file handles (`state.db`, `-wal`, `-shm`). `StateDB.close()` now calls `terminate_cloudsync(self.conn)` when the extension was loaded, `load_cloudsync()` skips reloading on the same connection, and `prepare()` runs `cloudsync_init` only for `SYNC_TABLES` lacking `cloudsync_table_settings`, `<table>_cloudsync`, or any of their three `cloudsync_after_*` triggers (preserving re-initialization after `relax_timestamps`). `StateDB._connect()` also sets `PRAGMA journal_size_limit = 16777216` and reuses an in-process `(st_dev, st_ino)` + `PRAGMA schema_version` cache (cleared in `reopen()`) to skip repeating `SCHEMA_SQL` on already-migrated files. The default `sync.interval_seconds` rises to `60` s (measured after each round finishes; `ZETTEL_SYNC_INTERVAL_SECONDS` overrides via environment, and explicit `null` keeps inheriting `web.auto_sync_interval_seconds`).

## References

* `zettel/db_sync/`
* `docs_project/SPIKE-sqlite-sync.md`
* `docs_project/ANALISE-sincronizacao-bancos.md` sections 5.I and 9.2
