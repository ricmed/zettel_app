"""Global run_uid, and the migration that keeps an existing state.db."""

from __future__ import annotations

import sqlite3

from zettel.state import StateDB


def test_start_run_keeps_a_local_id_and_a_global_uid(tmp_path):
    db = StateDB(tmp_path / "state.db")
    first = db.start_run("harvest")
    second = db.start_run("connect")
    assert isinstance(first, int) and isinstance(second, int)
    assert first != second
    uid_a = db.get_run(first)["run_uid"]
    uid_b = db.get_run(second)["run_uid"]
    assert len(uid_a) == 26 and uid_a != uid_b

    db.record_run_usage(
        first,
        [{"kind": "llm", "provider": "p", "model": "m", "calls": 1, "cost_usd": 0.1}],
    )
    usage = db._fetchone("SELECT run_uid FROM run_usage WHERE run_id=?", (first,))
    assert usage["run_uid"] == uid_a

    db.save_garden_report(first, "garden", "{}")
    report = db._fetchone("SELECT run_uid FROM garden_reports WHERE run_id=?", (first,))
    assert report["run_uid"] == uid_a

    db.upsert_note_connection("n1", "n2", "related", run_id=first)
    edge = db._fetchone("SELECT run_id, run_uid FROM note_connections")
    assert edge["run_id"] == first and edge["run_uid"] == uid_a

    db.record_review_event(
        source_id="@S",
        chunk_id="c1",
        decision="approved",
        mode="cli",
        surface="cli",
        snapshot={"ok": True},
        run_id=first,
    )
    event = db._fetchone("SELECT run_id, run_uid FROM review_events")
    assert event["run_id"] == first and event["run_uid"] == uid_a
    db.close()


def test_opening_an_old_database_backfills_run_uid(tmp_path):
    path = tmp_path / "state.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            pipeline_signature TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            duplicate_file_count INTEGER NOT NULL DEFAULT 0,
            duplicate_content_count INTEGER NOT NULL DEFAULT 0,
            duplicate_semantic_count INTEGER NOT NULL DEFAULT 0,
            duplicate_biblio_count INTEGER NOT NULL DEFAULT 0,
            cost_usd_total REAL NOT NULL DEFAULT 0,
            cost_usd_llm REAL NOT NULL DEFAULT 0,
            cost_usd_embedding REAL NOT NULL DEFAULT 0,
            tokens_prompt INTEGER NOT NULL DEFAULT 0,
            tokens_completion INTEGER NOT NULL DEFAULT 0,
            tokens_embedding INTEGER NOT NULL DEFAULT 0,
            llm_calls INTEGER NOT NULL DEFAULT 0,
            cache_hits INTEGER NOT NULL DEFAULT 0,
            prompt_cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            prompt_cache_write_tokens INTEGER NOT NULL DEFAULT 0
        )"""
    )
    conn.execute(
        "INSERT INTO runs (pipeline_signature, started_at, status) VALUES (?, ?, 'completed')",
        ("harvest", "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()

    db = StateDB(path)
    row = db.get_run(1)
    assert row["pipeline_signature"] == "harvest"
    assert row["status"] == "completed"
    uid = row["run_uid"]
    assert len(uid) == 26
    db.close()
    again = StateDB(path)
    assert again.get_run(1)["run_uid"] == uid
    again.close()
