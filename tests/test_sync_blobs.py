"""Inbox, templates, canvases and graph.json travel by hash. Workspace does not."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.db_sync import converge, prepare
from zettel.db_sync.blobs import capture_vault_files, iter_vault_files, materialize_vault_files
from zettel.state import StateDB
from zettel.web import create_app

from tests.web_support import SECRET, write_web_config


def _vault(root):
    for folder in ("00_Inbox", "99_Templates", ".obsidian", ".obsidian/cache", ".claude/skills"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "00_Inbox" / "rascunho.md").write_text("oi", encoding="utf-8")
    (root / "50_Projetos").mkdir()
    (root / "50_Projetos" / "mesa.canvas").write_text("{}", encoding="utf-8")
    (root / ".obsidian" / "graph.json").write_text('{"x":1}', encoding="utf-8")
    (root / ".obsidian" / "workspace.json").write_text('{"abertas":1}', encoding="utf-8")
    (root / ".obsidian" / "cache" / "x.json").write_text("{}", encoding="utf-8")
    (root / ".claude" / "skills" / "SKILL.md").write_text("# s", encoding="utf-8")


def test_graph_json_travels_and_workspace_stays(tmp_path):
    left_vault = tmp_path / "left"
    right_vault = tmp_path / "right"
    _vault(left_vault)
    names = {path.name for path in iter_vault_files(left_vault)}
    assert "graph.json" in names
    assert "rascunho.md" in names
    assert "mesa.canvas" in names
    assert "SKILL.md" in names
    assert "workspace.json" not in names
    assert "x.json" not in names

    left = StateDB(tmp_path / "left.db")
    right = StateDB(tmp_path / "right.db")
    prepare(left.conn)
    prepare(right.conn)
    left_cfg = AppConfig(
        vault_path=left_vault,
        cache_path=tmp_path / "cache-left",
        sync={"carry_note_bodies": True},
    )
    capture_vault_files(left_cfg, left)
    converge(left.conn, right.conn)
    digest = hashlib.sha256(b"oi").hexdigest()
    blob = left_cfg.cache_path / "sync-blobs" / digest
    assert blob.is_file()
    (tmp_path / "cache-right" / "sync-blobs").mkdir(parents=True)
    (tmp_path / "cache-right" / "sync-blobs" / digest).write_bytes(blob.read_bytes())
    for row in left._fetchall("SELECT sha256 FROM vault_files"):
        source = left_cfg.cache_path / "sync-blobs" / row["sha256"]
        target = tmp_path / "cache-right" / "sync-blobs" / row["sha256"]
        target.write_bytes(source.read_bytes())
    right_cfg = AppConfig(vault_path=right_vault, cache_path=tmp_path / "cache-right")
    materialize_vault_files(right_cfg, right)
    assert (right_vault / "00_Inbox" / "rascunho.md").read_text(encoding="utf-8") == "oi"
    assert (right_vault / ".obsidian" / "graph.json").is_file()
    assert not (right_vault / ".obsidian" / "workspace.json").exists()

    (left_vault / "00_Inbox" / "rascunho.md").unlink()
    capture_vault_files(left_cfg, left)
    converge(left.conn, right.conn)
    materialize_vault_files(right_cfg, right)
    assert not (right_vault / "00_Inbox" / "rascunho.md").exists()
    left.close()
    right.close()


def test_the_hub_serves_a_blob_by_hash(tmp_path, monkeypatch):
    config = write_web_config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8") + "\nsync:\n  role: hub\n  upstream_url: ''\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    monkeypatch.delenv("ZETTEL_SYNC_ROLE", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", raising=False)
    data = b"arquivo"
    digest = hashlib.sha256(data).hexdigest()
    headers = {"Authorization": "Bearer segredo-sync"}
    with TestClient(create_app(config)) as client:
        missing = client.get(f"/sync/blob/{digest}", headers=headers)
        assert missing.status_code == 404
        stored = client.post(f"/sync/blob/{digest}", content=data, headers=headers)
        assert stored.status_code == 204
        fetched = client.get(f"/sync/blob/{digest}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.content == data
        bad = client.post(f"/sync/blob/{digest}", content=b"outro", headers=headers)
        assert bad.status_code == 400
