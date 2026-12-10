"""Replicate SQLite through sqlite-sync payloads.

``cloudsync_network_init`` is not used: it asks for a SQLite Cloud database id.
Two connections converge by exchanging ``cloudsync_payload_encode`` blobs and
applying them with ``cloudsync_payload_apply``. A Postgres hub does the same
apply on its ``cloudsync`` extension; this module is the client side of that
exchange. The merge is the extension's CRDT (CLS), not the domain rules in
section 9.2 of the sync analysis.
"""

from __future__ import annotations

import re
import sqlite3

from zettel.db_sync.extension import load_cloudsync
from zettel.db_sync.tables import SKIP_SCHEMA_CHECKS, SYNC_TABLES

_NOT_NULL = re.compile(r"NOT NULL constraint failed: (\w+)\.(created_at|updated_at)")


def _initialized_sync_tables(conn: sqlite3.Connection) -> set[str]:
    objects = {
        (row[0], row[1])
        for row in conn.execute(
            "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'trigger')"
        )
    }
    if ("table", "cloudsync_table_settings") not in objects:
        return set()
    configured = {
        str(row[0]).lower()
        for row in conn.execute("SELECT DISTINCT tbl_name FROM cloudsync_table_settings")
    }
    ready: set[str] = set()
    for table in SYNC_TABLES:
        if table.lower() not in configured:
            continue
        if ("table", f"{table}_cloudsync") not in objects:
            continue
        if all(
            ("trigger", f"cloudsync_after_{op}_{table}") in objects
            for op in ("insert", "update", "delete")
        ):
            ready.add(table)
    return ready


def prepare(conn: sqlite3.Connection) -> str:
    """Load the extension and init synced tables not yet active on this database."""
    version = load_cloudsync(conn)
    present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ready = _initialized_sync_tables(conn)
    changed = False
    for table in SYNC_TABLES:
        if table not in present or table in ready:
            continue
        conn.execute("SELECT cloudsync_init(?, 'cls', ?)", (table, SKIP_SCHEMA_CHECKS))
        changed = True
    if changed:
        conn.commit()
    return version


_ENCODE_SINCE = """
SELECT cloudsync_payload_encode(
    tbl, pk, col_name, col_value, col_version, db_version, site_id, cl, seq
)
FROM cloudsync_changes
WHERE db_version > ? AND db_version <= ?
"""

_EXPORT_CURSOR = """
CREATE TABLE IF NOT EXISTS zettel_sync_export (
    key TEXT PRIMARY KEY,
    db_version INTEGER NOT NULL
)
"""


def _cursor(conn: sqlite3.Connection, key: str) -> int:
    conn.execute(_EXPORT_CURSOR)
    row = conn.execute(
        "SELECT db_version FROM zettel_sync_export WHERE key=?",
        (key,),
    ).fetchone()
    return int(row[0]) if row else 0


def _set_cursor(conn: sqlite3.Connection, key: str, version: int) -> None:
    conn.execute(
        """INSERT INTO zettel_sync_export (key, db_version) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET db_version=excluded.db_version""",
        (key, version),
    )
    conn.commit()


def offered_db_version(conn: sqlite3.Connection) -> int:
    """Highest ``db_version`` included in the last blob this connection encoded."""
    return _cursor(conn, "offered")


def ack_export(conn: sqlite3.Connection, version: int) -> None:
    """The peer applied changes through ``version``. Later blobs start after it.

    A version above what this connection offered is ignored, so a stale ack
    cannot skip changes that were never in a blob.
    """
    offered = _cursor(conn, "offered")
    sent = _cursor(conn, "sent")
    if version <= sent or version > offered:
        return
    _set_cursor(conn, "sent", version)


def export_payload(conn: sqlite3.Connection) -> bytes | None:
    """Local changes the peer has not acknowledged, as one blob.

    ``cloudsync_payload_encode`` reads ``cloudsync_changes`` and leaves every
    row there. DELETE on that table is rejected, and the CRDT metadata has to
    stay. The sent cursor moves only in ``ack_export``, after the peer has
    applied the blob. Until then the same changes are encoded again.
    """
    sent = _cursor(conn, "sent")
    ceiling = int(
        conn.execute("SELECT IFNULL(MAX(db_version), 0) FROM cloudsync_changes").fetchone()[0]
    )
    if ceiling <= sent:
        return None
    row = conn.execute(_ENCODE_SINCE, (sent, ceiling)).fetchone()
    blob = row[0] if row else None
    if not blob:
        return None
    _set_cursor(conn, "offered", ceiling)
    return blob


def import_payload(conn: sqlite3.Connection, payload: bytes | None) -> None:
    """Apply one peer blob. ``None`` and empty blobs are ignored.

    A NULL ``created_at`` or ``updated_at`` would abort the statement. That
    column is opened once and the same blob is applied again.
    """
    if not payload:
        return
    from zettel.db_sync.relax import fill_blank_timestamps, relax_timestamps

    for _ in range(len(SYNC_TABLES) + 1):
        try:
            _apply_payload(conn, payload)
            break
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            match = _NOT_NULL.search(str(exc))
            if match is None or match.group(1) not in SYNC_TABLES:
                raise
            if not relax_timestamps(conn, match.group(1)):
                raise
            prepare(conn)
    else:
        raise sqlite3.IntegrityError("payload ainda viola created_at ou updated_at")
    fill_blank_timestamps(conn, SYNC_TABLES)


def _apply_payload(conn: sqlite3.Connection, payload: bytes) -> None:
    conn.execute("SELECT cloudsync_payload_apply(?)", (payload,))
    conn.commit()


def converge(left: sqlite3.Connection, right: sqlite3.Connection, *, rounds: int = 4) -> None:
    """Push both ways until neither side still has a payload the other lacks.

    Applying a payload can record the merge itself, so one exchange is not
    always enough. Four rounds covered the spike's delete-versus-edit case.
    """
    for _ in range(rounds):
        from_left = export_payload(left)
        left_version = offered_db_version(left)
        from_right = export_payload(right)
        right_version = offered_db_version(right)
        if from_left is None and from_right is None:
            return
        import_payload(right, from_left)
        import_payload(left, from_right)
        if from_left:
            ack_export(left, left_version)
        if from_right:
            ack_export(right, right_version)
