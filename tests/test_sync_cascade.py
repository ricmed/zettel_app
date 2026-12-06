"""Deleting a file in the vault deletes the rows and keeps the body for a day."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from zettel.config import AppConfig
from zettel.db_sync.cascade import ack_tombstones, cascade_missing, enforce_tombstones, undelete
from zettel.state import StateDB


def _cfg(tmp_path) -> tuple[AppConfig, StateDB]:
    cfg = AppConfig(vault_path=tmp_path / "vault", state_db_path=tmp_path / "state.db")
    (cfg.vault_path / "30_Permanent").mkdir(parents=True)
    (cfg.vault_path / "20_Literature").mkdir()
    (cfg.vault_path / "10_Sources").mkdir()
    return cfg, StateDB(cfg.state_db_path)


def test_a_missing_literature_note_keeps_the_chunk_and_drops_the_ztl(tmp_path):
    cfg, db = _cfg(tmp_path)
    lit = cfg.vault_path / "20_Literature" / "LIT - a.md"
    lit.write_text("texto", encoding="utf-8")
    ztl = cfg.vault_path / "30_Permanent" / "ZTL - n1.md"
    ztl.write_text("nota", encoding="utf-8")
    db.upsert_source("@A", "A", "A", [], 2020, "h", "inbox/a.md", "md")
    db.upsert_chapter("@A::ch", "@A", "Cap", "chk")
    db.upsert_chunk(
        "@A::ch::1",
        "@A",
        "@A::ch",
        "texto",
        "c",
        literature_note_path="20_Literature/LIT - a.md",
    )
    db.conn.execute(
        "UPDATE chunks SET literature_body=? WHERE chunk_id=?",
        ("texto", "@A::ch::1"),
    )
    db.upsert_concept("k1", "@A", "@A::ch::1", note_id="n1", status="noted")
    db.upsert_note("n1", "@A", "30_Permanent/ZTL - n1.md", body="nota")
    db.conn.commit()
    lit.unlink()

    missing = cascade_missing(cfg, db, vault=cfg.vault_path)

    assert db.get_chunk("@A::ch::1") is not None
    assert db.get_concept("k1") is None
    assert db.get_note("n1") is None
    assert not ztl.exists()
    assert any(item["kind"] == "literatura" for item in missing)
    db.close()


def test_a_missing_source_removes_its_notes(tmp_path):
    cfg, db = _cfg(tmp_path)
    db.upsert_source("@A", "A", "A", [], 2020, "h", "inbox/a.md", "md")
    db.conn.execute(
        "UPDATE sources SET card_path=?, card_body=? WHERE source_id=?",
        ("10_Sources/SRC - a.md", "ficha", "@A"),
    )
    db.upsert_note("n1", "@A", "30_Permanent/ZTL - n1.md", body="nota")
    db.conn.commit()

    cascade_missing(cfg, db, vault=cfg.vault_path)

    assert db.get_source("@A") is None
    assert db.get_note("n1") is None
    db.close()


def test_the_body_expires_and_the_marker_blocks_until_ack(tmp_path):
    cfg, db = _cfg(tmp_path)
    path = cfg.vault_path / "30_Permanent" / "ZTL - n1.md"
    db.upsert_note("n1", None, "30_Permanent/ZTL - n1.md", body="volta")
    db.conn.commit()

    cascade_missing(cfg, db, vault=cfg.vault_path)
    assert not path.exists()
    later = datetime.now(UTC) + timedelta(hours=25)
    assert undelete(cfg, db, now=later) == []
    row = db._fetchone("SELECT body, acked FROM sync_tombstones WHERE item_id='n1'")
    assert row["body"] == ""
    assert row["acked"] == 0

    db.upsert_note("n1", None, "30_Permanent/ZTL - n1.md", body="ressurgiu")
    enforce_tombstones(db)
    assert db.get_note("n1") is None
    ack_tombstones(db)
    db.upsert_note("n1", None, "30_Permanent/ZTL - n1.md", body="ressurgiu")
    enforce_tombstones(db)
    assert db.get_note("n1") is not None
    db.close()
