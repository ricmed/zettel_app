"""Two sqlite-sync clients converge, and a delete beats a concurrent edit."""

from __future__ import annotations

import os
import sqlite3

import psutil
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from zettel.db_sync import converge, prepare
from zettel.db_sync.extension import (
    CloudSyncError,
    extension_file,
    load_cloudsync,
    terminate_cloudsync,
)
from zettel.state import StateDB

_SCHEMA = """
CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT ''
);
CREATE TABLE chapters (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (source_id) REFERENCES sources(id)
);
CREATE TABLE chunks (
    id TEXT PRIMARY KEY,
    chapter_id TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (chapter_id) REFERENCES chapters(id)
);
CREATE TABLE llm_cache (
    call_checksum TEXT PRIMARY KEY,
    request_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _client() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        load_cloudsync(conn)
    except CloudSyncError as exc:
        pytest.skip(str(exc))
    conn.executescript(_SCHEMA)
    prepare(conn)
    return conn


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {}
    for table in ("sources", "chapters", "chunks", "llm_cache"):
        cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        order = cols[0]
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()
        out[table] = [tuple(row) for row in rows]
    return out


def _apply(conn: sqlite3.Connection, kind: str, n: int) -> None:
    source, chapter, chunk, key = "s1", "c1", f"k{n}", f"h{n}"
    if kind == "put_chunk":
        conn.execute("INSERT OR IGNORE INTO sources (id, title) VALUES (?, '')", (source,))
        conn.execute(
            "INSERT OR IGNORE INTO chapters (id, source_id, title) VALUES (?, ?, '')",
            (chapter, source),
        )
        conn.execute(
            "INSERT INTO chunks (id, chapter_id, body) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (chunk, chapter, f"texto-{n}"),
        )
    elif kind == "edit_chunk":
        conn.execute("UPDATE chunks SET body=? WHERE id=?", (f"edit-{n}", chunk))
    elif kind == "del_chunk":
        conn.execute("DELETE FROM chunks WHERE id=?", (chunk,))
    elif kind == "put_cache":
        conn.execute(
            "INSERT INTO llm_cache (call_checksum, request_json, response_json, created_at) "
            "VALUES (?, '{}', ?, 't') "
            "ON CONFLICT(call_checksum) DO UPDATE SET response_json=excluded.response_json",
            (key, f"resp-{n}"),
        )
    elif kind == "del_cache":
        conn.execute("DELETE FROM llm_cache WHERE call_checksum=?", (key,))
    conn.commit()


def test_delete_wins_over_a_concurrent_edit_and_the_cache_delete_travels():
    left, right = _client(), _client()
    _apply(left, "put_chunk", 0)
    _apply(left, "put_cache", 0)
    converge(left, right)
    assert _snapshot(left) == _snapshot(right)
    assert left.execute("SELECT body FROM chunks WHERE id='k0'").fetchone()[0] == "texto-0"

    left.execute("DELETE FROM chunks WHERE id='k0'")
    left.execute("DELETE FROM llm_cache WHERE call_checksum='h0'")
    right.execute("UPDATE chunks SET body='editado' WHERE id='k0'")
    right.execute("UPDATE llm_cache SET response_json='novo' WHERE call_checksum='h0'")
    left.commit()
    right.commit()
    converge(left, right)

    assert _snapshot(left) == _snapshot(right)
    assert left.execute("SELECT id FROM chunks").fetchall() == []
    assert right.execute("SELECT call_checksum FROM llm_cache").fetchall() == []
    assert left.execute("PRAGMA foreign_key_check").fetchall() == []
    assert right.execute("PRAGMA foreign_key_check").fetchall() == []
    terminate_cloudsync(left)
    terminate_cloudsync(right)
    left.close()
    right.close()


def test_relax_keeps_the_composite_key_and_the_foreign_key():
    from zettel.db_sync.relax import relax_timestamps

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE notes (note_id TEXT PRIMARY KEY)")
    conn.execute(
        """CREATE TABLE decision_shadow (
            site TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (site, subject_id),
            FOREIGN KEY (subject_id) REFERENCES notes(note_id)
        )"""
    )
    assert relax_timestamps(conn, "decision_shadow")
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='decision_shadow'").fetchone()[0]
    assert "PRIMARY KEY (site, subject_id)" in sql
    assert "FOREIGN KEY (subject_id) REFERENCES notes(note_id)" in sql
    assert "site TEXT NOT NULL" in sql
    assert "created_at TEXT NOT NULL" not in sql
    assert "updated_at TEXT NOT NULL" not in sql
    conn.close()


def test_one_payload_opens_every_table_that_rejects_a_null_timestamp():
    from zettel.db_sync import export_payload, import_payload

    sender = sqlite3.connect(":memory:")
    receiver = sqlite3.connect(":memory:")
    sender.executescript(
        """
        CREATE TABLE notes (note_id TEXT PRIMARY KEY, updated_at TEXT);
        CREATE TABLE mocs (moc_id TEXT PRIMARY KEY, updated_at TEXT);
        """
    )
    receiver.executescript(
        """
        CREATE TABLE notes (note_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL);
        CREATE TABLE mocs (moc_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL);
        """
    )
    prepare(sender)
    prepare(receiver)
    sender.execute("INSERT INTO notes (note_id, updated_at) VALUES ('n1', NULL)")
    sender.execute("INSERT INTO mocs (moc_id, updated_at) VALUES ('m1', NULL)")
    sender.commit()
    import_payload(receiver, export_payload(sender))
    assert receiver.execute("SELECT updated_at FROM notes").fetchone()[0]
    assert receiver.execute("SELECT updated_at FROM mocs").fetchone()[0]
    terminate_cloudsync(sender)
    terminate_cloudsync(receiver)
    sender.close()
    receiver.close()


def test_a_null_updated_at_from_the_peer_still_applies():
    from zettel.db_sync import export_payload, import_payload

    sender = sqlite3.connect(":memory:")
    receiver = sqlite3.connect(":memory:")
    sender.execute("CREATE TABLE notes (note_id TEXT PRIMARY KEY, updated_at TEXT)")
    receiver.execute("CREATE TABLE notes (note_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL)")
    prepare(sender)
    prepare(receiver)
    sender.execute("INSERT INTO notes (note_id, updated_at) VALUES ('n1', NULL)")
    sender.commit()
    import_payload(receiver, export_payload(sender))
    row = receiver.execute("SELECT updated_at FROM notes WHERE note_id='n1'").fetchone()
    assert row[0]
    terminate_cloudsync(sender)
    terminate_cloudsync(receiver)
    sender.close()
    receiver.close()


def test_encode_keeps_the_change_log_until_the_peer_acks_it():
    """``cloudsync_payload_encode`` does not consume ``cloudsync_changes``.

    DELETE on that table is rejected. The same blob is encoded again until
    ``ack_export``. A version above the offer does not skip unsent rows.
    """
    from zettel.db_sync import ack_export, export_payload, import_payload, offered_db_version

    sender = sqlite3.connect(":memory:")
    sender.row_factory = sqlite3.Row
    try:
        load_cloudsync(sender)
    except CloudSyncError as exc:
        pytest.skip(str(exc))
    sender.execute("CREATE TABLE notes (note_id TEXT PRIMARY KEY, body TEXT NOT NULL DEFAULT '')")
    prepare(sender)
    sender.execute("INSERT INTO notes (note_id, body) VALUES ('n1', 'a')")
    sender.commit()
    first = export_payload(sender)
    assert first
    assert sender.execute("SELECT COUNT(*) FROM cloudsync_changes").fetchone()[0] > 0
    assert export_payload(sender) == first
    offered = offered_db_version(sender)
    ack_export(sender, offered + 1)
    assert export_payload(sender) == first
    ack_export(sender, offered)
    assert export_payload(sender) is None
    sender.execute("INSERT INTO notes (note_id, body) VALUES ('n2', 'b')")
    sender.commit()
    second = export_payload(sender)
    assert second
    assert second != first
    receiver = sqlite3.connect(":memory:")
    receiver.execute("CREATE TABLE notes (note_id TEXT PRIMARY KEY, body TEXT NOT NULL DEFAULT '')")
    prepare(receiver)
    import_payload(receiver, first)
    import_payload(receiver, second)
    bodies = {
        row[0]: row[1]
        for row in receiver.execute("SELECT note_id, body FROM notes ORDER BY note_id")
    }
    assert bodies == {"n1": "a", "n2": "b"}
    terminate_cloudsync(sender)
    terminate_cloudsync(receiver)
    sender.close()
    receiver.close()


def test_a_real_state_db_ships_an_llm_cache_delete(tmp_path):
    origin = StateDB(tmp_path / "a.db")
    other = StateDB(tmp_path / "b.db")
    prepare(origin.conn)
    prepare(other.conn)
    origin.cache_llm_response("abc", '{"ok": true}', phase="extract", model="m")
    converge(origin.conn, other.conn)
    assert other.get_cached_llm_response("abc") == '{"ok": true}'
    origin.delete_llm_cache(["abc"])
    converge(origin.conn, other.conn)
    assert other.get_cached_llm_response("abc") is None
    origin.close()
    other.close()


@settings(max_examples=20, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(("left", "right")),
            st.sampled_from(("put_chunk", "edit_chunk", "del_chunk", "put_cache", "del_cache")),
            st.integers(min_value=0, max_value=2),
        ),
        max_size=16,
    )
)
def test_random_edits_converge(ops):
    left, right = _client(), _client()
    clients = {"left": left, "right": right}
    for side, kind, n in ops:
        _apply(clients[side], kind, n)
    converge(left, right)
    assert _snapshot(left) == _snapshot(right)
    assert left.execute("PRAGMA foreign_key_check").fetchall() == []
    terminate_cloudsync(left)
    terminate_cloudsync(right)
    left.close()
    right.close()


def test_statedb_open_close_with_prepare_does_not_leak_handles(tmp_path):
    if not extension_file().is_file():
        pytest.skip("extensao sqlite-sync ausente")
    db_path = tmp_path / "state.db"
    for _ in range(2):
        db = StateDB(db_path)
        prepare(db.conn)
        db.close()

    proc = psutil.Process()
    before = proc.num_handles() if os.name == "nt" else proc.num_fds()
    for _ in range(30):
        db = StateDB(db_path)
        prepare(db.conn)
        db.close()
        db.close()
    after = proc.num_handles() if os.name == "nt" else proc.num_fds()
    assert after - before <= 4


def test_prepare_skips_already_initialized_tables_and_repairs_relaxed_table(tmp_path):
    from zettel.db_sync.relax import relax_timestamps

    if not extension_file().is_file():
        pytest.skip("extensao sqlite-sync ausente")
    db = StateDB(tmp_path / "state.db")
    try:
        prepare(db.conn)
        seen: list[str] = []
        db.conn.set_trace_callback(seen.append)
        prepare(db.conn)
        db.conn.set_trace_callback(None)
        assert not any("cloudsync_init" in sql for sql in seen)

        assert relax_timestamps(db.conn, "notes")
        seen.clear()
        db.conn.set_trace_callback(seen.append)
        prepare(db.conn)
        db.conn.set_trace_callback(None)
        inits = [sql for sql in seen if sql.startswith("SELECT cloudsync_init(")]
        assert inits == ["SELECT cloudsync_init('notes', 'cls', 3)"]
        triggers = {
            row[0]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='notes'"
            )
        }
        assert {
            "cloudsync_after_insert_notes",
            "cloudsync_after_update_notes",
            "cloudsync_after_delete_notes",
        }.issubset(triggers)
    finally:
        db.close()
