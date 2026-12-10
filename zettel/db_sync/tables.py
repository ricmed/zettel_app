"""Tables that travel between instances, and how cloudsync may init them.

Flag 3 skips the integer-primary-key check and the NOT NULL-without-DEFAULT
check. Our schema needs both. The merge itself stays the extension's CRDT.
"""

from __future__ import annotations

# Domain rows and the append-only tables whose deletes must travel (llm_cache).
# Local queues, sessions and the query-vector cache stay on the machine.
SYNC_TABLES: tuple[str, ...] = (
    "files",
    "sources",
    "source_printed_pages",
    "chapters",
    "chunks",
    "concepts",
    "notes",
    "mocs",
    "projects",
    "moc_discards",
    "assets",
    "asset_blobs",
    "llm_cache",
    "decision_shadow",
    "note_connections",
    "topic_index_terms",
    "runs",
    "run_usage",
    "garden_reports",
    "llm_failures",
    "review_events",
    "embeddings",
    "vault_files",
)

# 1 = allow a single-column INTEGER primary key.
# 2 = allow NOT NULL columns without DEFAULT.
SKIP_SCHEMA_CHECKS = 3
