"""Inbox, templates, canvases and graph.json travel by hash. Workspace does not."""

from __future__ import annotations

import hashlib
import os
from contextlib import nullcontext
from pathlib import Path

from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.db_sync import converge, prepare
from zettel.db_sync.blobs import (
    capture_vault_files,
    fetch_blobs,
    iter_vault_files,
    materialize_vault_files,
    publish_blobs,
)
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


class _FakeBlobResponse:
    def __init__(self, status: int, content: bytes = b"") -> None:
        self.status = status
        self._content = content

    def read(self) -> bytes:
        return self._content


def test_publish_blobs_uploads_each_hash_once_per_epoch(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _vault(vault)
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        cache_path=tmp_path / "cache",
        sync={"role": "replica", "upstream_url": "http://hub.local", "carry_note_bodies": True},
    )
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    db = StateDB(cfg.state_db_path)
    try:
        capture_vault_files(cfg, db)
        uploaded: list[str] = []

        def post_opener(request, timeout=60):
            assert request.get_method() == "POST"
            uploaded.append(request.full_url.rsplit("/", 1)[-1])
            return nullcontext(_FakeBlobResponse(204))

        assert publish_blobs(cfg, db, opener=post_opener) is None
        first_count = len(uploaded)
        assert first_count == len(iter_vault_files(vault))

        uploaded.clear()
        assert publish_blobs(cfg, db, opener=post_opener) is None
        assert uploaded == []

        (vault / "00_Inbox" / "rascunho.md").write_text("oi 2", encoding="utf-8")
        capture_vault_files(cfg, db)
        assert publish_blobs(cfg, db, opener=post_opener) is None
        assert uploaded == [hashlib.sha256(b"oi 2").hexdigest()]

        remote_bytes = b"vindo do hub"
        remote_sha = hashlib.sha256(remote_bytes).hexdigest()
        db.conn.execute(
            "INSERT INTO vault_files (path, sha256) VALUES (?, ?)",
            ("00_Inbox/remoto.md", remote_sha),
        )
        db.conn.commit()

        def get_opener(request, timeout=60):
            assert request.get_method() == "GET"
            return nullcontext(_FakeBlobResponse(200, remote_bytes))

        assert fetch_blobs(cfg, db, opener=get_opener) is None
        uploaded.clear()
        assert publish_blobs(cfg, db, opener=post_opener) is None
        assert uploaded == []
    finally:
        db.close()


def test_quiet_capture_and_materialize_vault_files_skip_disk_reads(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _vault(vault)
    cfg = AppConfig(
        vault_path=vault,
        state_db_path=tmp_path / "state.db",
        cache_path=tmp_path / "cache",
        sync={"carry_note_bodies": True},
    )
    db = StateDB(cfg.state_db_path)
    try:
        capture_vault_files(cfg, db)
        materialize_vault_files(cfg, db)

        reads = 0
        real_read_bytes = Path.read_bytes

        def counting_read_bytes(self: Path) -> bytes:
            nonlocal reads
            reads += 1
            return real_read_bytes(self)

        seen: list[str] = []
        monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
        db.conn.set_trace_callback(seen.append)
        capture_vault_files(cfg, db)
        assert materialize_vault_files(cfg, db) == set()
        db.conn.set_trace_callback(None)

        assert reads == 0
        assert not any(
            sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) and "vault_files" in sql
            for sql in seen
        )
    finally:
        db.close()


def test_blob_stats_are_scoped_to_vault_path(tmp_path):
    vault_a = tmp_path / "vault-a"
    vault_b = tmp_path / "vault-b"
    _vault(vault_a)
    _vault(vault_b)
    file_a = vault_a / "00_Inbox" / "rascunho.md"
    file_b = vault_b / "00_Inbox" / "rascunho.md"
    file_a.write_text("aaaa", encoding="utf-8")
    file_b.write_text("bbbb", encoding="utf-8")
    st_a = file_a.stat()
    os.utime(file_b, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))

    db_path = tmp_path / "state.db"
    cache_path = tmp_path / "cache"
    cfg_a = AppConfig(vault_path=vault_a, state_db_path=db_path, cache_path=cache_path)
    cfg_b = AppConfig(vault_path=vault_b, state_db_path=db_path, cache_path=cache_path)

    db = StateDB(db_path)
    try:
        capture_vault_files(cfg_a, db)
        capture_vault_files(cfg_b, db)
        row = db._fetchone("SELECT sha256 FROM vault_files WHERE path='00_Inbox/rascunho.md'")
        assert row is not None
        assert row["sha256"] == hashlib.sha256(b"bbbb").hexdigest()
    finally:
        db.close()
