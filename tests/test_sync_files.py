"""Note files merge on disk. Images travel by hash."""

from __future__ import annotations

import hashlib
from pathlib import Path

from zettel.config import AppConfig
from zettel.db_sync import converge, prepare
from zettel.db_sync.files import (
    asset_relpath,
    atomic_write_text,
    capture_files,
    materialize_files,
    merge_text,
)
from zettel.hashing import sha256_hex
from zettel.state import StateDB
from zettel.vault import compose_note


def _selects_note_text(sql: str) -> bool:
    folded = " ".join(sql.split())
    if not folded.upper().startswith("SELECT"):
        return False
    head = folded.split(" FROM ", 1)[0]
    return any(
        token in head
        for token in (
            " body",
            "body,",
            "literature_body",
            "card_body",
            "lit_body",
            "base_text",
            "frontmatter_json",
        )
    )


def test_edits_in_different_paragraphs_both_survive():
    meta = {"title": "T"}
    base = compose_note(meta, "Um.\n\nDois.\n")
    local = compose_note(meta, "UM.\n\nDois.\n")
    remote = compose_note(meta, "Um.\n\nTres.\n")
    merged = merge_text(base, local, remote)
    assert "UM." in merged
    assert "Tres." in merged
    assert "<<<<<<<" not in merged


def test_a_managed_block_clash_keeps_one_block():
    start = "<!-- zettel:auto-chapter-map:start -->"
    end = "<!-- zettel:auto-chapter-map:end -->"
    local = f"# Indice do pc\n\n{start}\n- antiga\n- do pc\n- da ztl\n{end}\n"
    remote = f"# Indice da vps\n\n{start}\n- antiga\n- da vps\n{end}\n"
    merged = merge_text(None, local, remote)
    assert merged.count(start) == 1
    assert merged.count(end) == 1
    assert "<<<<<<<" not in merged
    assert "- da ztl" in merged


def test_the_same_line_keeps_both_sides():
    meta = {"title": "T"}
    base = compose_note(meta, "Um.\n")
    merged = merge_text(base, compose_note(meta, "UM.\n"), compose_note(meta, "Um um.\n"))
    assert "UM." in merged
    assert "Um um." in merged


def test_materialize_writes_the_merge_and_leaves_no_temp_file(tmp_path):
    vault = tmp_path / "vault"
    rel = "30_Permanent/nota.md"
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    meta = {"title": "T"}
    base = compose_note(meta, "Um.\n\nDois.\n")
    path = vault / rel
    atomic_write_text(path, compose_note(meta, "UM.\n\nDois.\n"))
    db.conn.execute(
        "INSERT INTO sync_file_bases (path, base_text, base_sha) VALUES (?, ?, ?)",
        (rel, base, "base"),
    )
    db.conn.execute(
        """INSERT INTO notes (
               note_id, path, title, body, frontmatter_json, origin, created_at, updated_at
           ) VALUES ('n1', ?, 'T', ?, ?, 'manual', '2026-12-06T00:00:00+00:00',
                     '2026-12-06T00:00:00+00:00')""",
        (rel, "Um.\n\nTres.\n", '{"title": "T"}'),
    )
    db.conn.commit()
    materialize_files(cfg, db)
    text = path.read_text(encoding="utf-8")
    assert "UM." in text
    assert "Tres." in text
    assert not path.with_name(path.name + ".zettel-tmp").exists()
    db.close()


def test_second_materialize_does_not_read_an_unchanged_file(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    rel = "30_Permanent/nota.md"
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    text = compose_note({"title": "T"}, "Um.\n")
    atomic_write_text(vault / rel, text)
    db.conn.execute(
        """INSERT INTO notes (
               note_id, path, title, body, frontmatter_json, origin, created_at, updated_at
           ) VALUES ('n1', ?, 'T', ?, ?, 'manual', '2026-12-09T00:00:00+00:00',
                     '2026-12-09T00:00:00+00:00')""",
        (rel, "Um.\n", '{"title": "T"}'),
    )
    db.conn.commit()
    materialize_files(cfg, db)
    reads = {"bytes": 0, "text": 0}
    real_bytes = type(vault).read_bytes
    real_text = type(vault).read_text

    def count_bytes(self):
        reads["bytes"] += 1
        return real_bytes(self)

    def count_text(self, *args, **kwargs):
        reads["text"] += 1
        return real_text(self, *args, **kwargs)

    monkeypatch.setattr(type(vault), "read_bytes", count_bytes)
    monkeypatch.setattr(type(vault), "read_text", count_text)
    seen: list[str] = []
    db.conn.set_trace_callback(seen.append)
    materialize_files(cfg, db)
    db.conn.set_trace_callback(None)
    assert reads == {"bytes": 0, "text": 0}
    assert not any(_selects_note_text(sql) for sql in seen)
    db.close()


def test_a_changed_row_hash_merges_without_a_file_edit(tmp_path):
    vault = tmp_path / "vault"
    rel = "30_Permanent/nota.md"
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    original = compose_note({"title": "T"}, "Um.\n")
    remote = compose_note({"title": "T"}, "Dois.\n")
    atomic_write_text(vault / rel, original)
    db.conn.execute(
        """INSERT INTO notes (
               note_id, path, title, body, frontmatter_json, origin, created_at, updated_at
           ) VALUES ('n1', ?, 'T', ?, ?, 'manual', '2026-12-09T00:00:00+00:00',
                     '2026-12-09T00:00:00+00:00')""",
        (rel, "Um.\n", '{"title": "T"}'),
    )
    db.conn.commit()
    materialize_files(cfg, db)
    db.conn.execute(
        "UPDATE notes SET body=?, file_checksum=? WHERE note_id='n1'",
        ("Dois.\n", sha256_hex(remote)),
    )
    db.conn.commit()
    materialize_files(cfg, db)
    assert "Dois." in (vault / rel).read_text(encoding="utf-8")
    db.close()


def test_update_source_texts_stores_lit_sha(tmp_path):
    db = StateDB(tmp_path / "state.db")
    db.conn.execute(
        """INSERT INTO sources (
               source_id, citekey, title, authors, file_checksum, origin_path, origin_type,
               created_at, updated_at
           ) VALUES ('@A2024', 'A2024', 'T', '[]', 'x', 'a.md', 'md',
                     '2026-12-09T00:00:00+00:00', '2026-12-09T00:00:00+00:00')"""
    )
    db.conn.commit()
    text = "---\ntitle: T\n---\n\nIndice.\n"
    db.update_source_texts("@A2024", lit_body=text)
    row = db.get_source("@A2024")
    assert row["lit_sha"] == sha256_hex(text)
    assert row["lit_body"] == text
    db.close()


def test_materialize_keeps_a_shelf_cover_before_the_blob_exists(tmp_path):
    from zettel.library.covers import store_cover

    vault = tmp_path / "vault"
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    data = b"\xff\xd8\xff\xd8shelf-cover"
    rel = store_cover(vault, data, ".jpg")
    db.conn.execute(
        """INSERT INTO sources (
               source_id, citekey, title, authors, file_checksum, origin_path, origin_type,
               created_at, updated_at, cover
           ) VALUES ('@A2024', 'A2024', 'T', '[]', 'x', 'a.md', 'md',
                     '2026-12-09T00:00:00+00:00', '2026-12-09T00:00:00+00:00', ?)""",
        (rel,),
    )
    db.conn.commit()
    materialize_files(cfg, db)
    assert (vault / rel).read_bytes() == data
    stored = db.conn.execute("SELECT ext, content FROM asset_blobs").fetchone()
    assert stored[0] == ".jpg"
    assert stored[1] == data
    db.close()


def test_store_cover_blob_survives_materialize_without_a_shelf_row(tmp_path):
    from zettel.library.covers import store_cover

    vault = tmp_path / "vault"
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    data = b"\xff\xd8\xff\xd8uploaded"
    rel = store_cover(vault, data, ".jpg", db=db)
    materialize_files(cfg, db)
    assert (vault / rel).read_bytes() == data
    db.close()


def test_a_carried_image_arrives_and_a_delete_removes_it(tmp_path):
    right_vault = tmp_path / "right"
    left = StateDB(tmp_path / "left.db")
    right = StateDB(tmp_path / "right.db")
    prepare(left.conn)
    prepare(right.conn)
    data = b"\x89PNG\r\n\x1a\nfake"
    digest = hashlib.sha256(data).hexdigest()
    left.conn.execute(
        "INSERT INTO asset_blobs (image_checksum, content, ext) VALUES (?, ?, '.png')",
        (digest, data),
    )
    left.conn.commit()
    converge(left.conn, right.conn)
    cfg = AppConfig(vault_path=right_vault, sync={"carry_note_bodies": True})
    materialize_files(cfg, right)
    written = list((right_vault / "90_Assets").glob("img-*.png"))
    assert len(written) == 1
    assert written[0].read_bytes() == data
    left.conn.execute("DELETE FROM asset_blobs WHERE image_checksum=?", (digest,))
    left.conn.commit()
    converge(left.conn, right.conn)
    materialize_files(cfg, right)
    assert list((right_vault / "90_Assets").glob("img-*.png")) == []
    left.close()
    right.close()


def test_quiet_asset_capture_and_materialize_do_not_read_blob_content(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    data = b"\x89PNG\r\n\x1a\nquiet-asset"
    digest = hashlib.sha256(data).hexdigest()
    rel = asset_relpath(digest, ".png")
    img_path = vault / rel
    img_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_bytes(data)

    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    try:
        db.conn.execute(
            """INSERT INTO sources (
                   source_id, citekey, title, authors, file_checksum, origin_path, origin_type,
                   created_at, updated_at
               ) VALUES ('@A2024', 'A2024', 'T', '[]', 'x', 'a.md', 'md',
                         '2026-12-09T00:00:00+00:00', '2026-12-09T00:00:00+00:00')"""
        )
        db.conn.execute(
            """INSERT INTO assets (asset_id, source_id, path, image_checksum, created_at)
               VALUES ('a1', '@A2024', ?, ?, '2026-12-09T00:00:00+00:00')""",
            (rel, digest),
        )
        db.conn.commit()

        capture_files(cfg, db)
        materialize_files(cfg, db)

        reads = 0
        real_read_bytes = Path.read_bytes

        def counting_read_bytes(self: Path) -> bytes:
            nonlocal reads
            reads += 1
            return real_read_bytes(self)

        seen: list[str] = []
        monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
        db.conn.set_trace_callback(seen.append)
        capture_files(cfg, db)
        assert materialize_files(cfg, db) == set()
        db.conn.set_trace_callback(None)

        assert reads == 0
        assert not any("SELECT content FROM asset_blobs" in sql for sql in seen)
        assert not any(
            sql.lstrip().upper().startswith(("INSERT", "UPDATE")) and "asset_blobs" in sql
            for sql in seen
        )
    finally:
        db.close()
