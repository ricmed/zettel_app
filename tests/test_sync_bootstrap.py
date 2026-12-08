"""The hub package installs the database, Chroma and vault without embedding."""

from __future__ import annotations

import zipfile

import pytest
from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.db_sync.bootstrap import (
    BootstrapError,
    build_bootstrap,
    confirm_bootstrap,
    install_bootstrap,
    package_destination,
)
from zettel.state import StateDB
from zettel.sync_epoch import EPOCH_KEY, ensure_sync_identity, meta_get
from zettel.web import create_app

from tests.web_support import SECRET, write_web_config


def _hub(tmp_path):
    vault = tmp_path / "vault"
    (vault / "30_Permanent").mkdir(parents=True)
    (vault / "30_Permanent" / "nota.md").write_text("tese", encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "graph.json").write_text("{}", encoding="utf-8")
    (vault / ".obsidian" / "workspace.json").write_text("local", encoding="utf-8")
    skill = vault / ".claude" / "skills" / "pacote"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("skill", encoding="utf-8")
    (vault / ".claude" / "settings.json").write_text("local", encoding="utf-8")
    chroma = tmp_path / "chroma"
    chroma.mkdir()
    (chroma / "chroma.sqlite3").write_bytes(b"chroma-pronto")
    cfg = AppConfig(
        state_db_path=tmp_path / "state.db",
        chroma_path=chroma,
        vault_path=vault,
        cache_path=tmp_path / "cache",
        embedding={"provider": "gemini", "model": "gemini-embedding-2", "dimensions": 8},
    )
    db = StateDB(cfg.state_db_path)
    _device, epoch = ensure_sync_identity(db)
    return cfg, db, epoch


def test_install_keeps_the_epoch_and_does_not_reindex(tmp_path, monkeypatch):
    cfg, db, epoch = _hub(tmp_path)
    package = tmp_path / "bootstrap.zip"
    assert build_bootstrap(cfg, db, package) == epoch
    db.close()
    with zipfile.ZipFile(package) as archive:
        names = set(archive.namelist())
    assert "state.db" in names
    assert "chroma/chroma.sqlite3" in names
    assert "vault/30_Permanent/nota.md" in names
    assert "vault/.obsidian/graph.json" in names
    assert "vault/.obsidian/workspace.json" not in names
    assert "vault/.claude/skills/pacote/SKILL.md" in names
    assert "vault/.claude/settings.json" not in names

    def explode(*_args, **_kwargs):
        raise AssertionError("reindex")

    monkeypatch.setattr("zettel.rebuild.run_reindex", explode)
    monkeypatch.setattr("zettel.index.VectorIndex._embed_document", explode)
    monkeypatch.setattr("zettel.index.VectorIndex.embed_texts", explode)
    monkeypatch.setattr("zettel.index.peek_stored_embedding_identity", explode)
    dest = AppConfig(
        state_db_path=tmp_path / "pc" / "state.db",
        chroma_path=tmp_path / "pc" / "chroma",
        vault_path=tmp_path / "pc" / "vault",
        cache_path=tmp_path / "pc" / "cache",
        embedding={"provider": "gemini", "model": "gemini-embedding-2", "dimensions": 8},
        sync={"role": "replica", "upstream_url": "https://zettel-app.ricmed.dev"},
    )
    install_bootstrap(dest, package, epoch)
    installed = StateDB(dest.state_db_path)
    try:
        assert meta_get(installed, EPOCH_KEY) == epoch
    finally:
        installed.close()
    assert (dest.chroma_path / "chroma.sqlite3").read_bytes() == b"chroma-pronto"
    assert (dest.vault_path / "30_Permanent" / "nota.md").read_text(encoding="utf-8") == "tese"
    assert (dest.vault_path / ".obsidian" / "graph.json").is_file()
    assert (dest.vault_path / ".claude" / "skills" / "pacote" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "skill"
    confirm_bootstrap(dest, epoch)


def test_chroma_identity_is_read_without_opening_the_client(tmp_path, monkeypatch):
    import sqlite3

    cfg, db, epoch = _hub(tmp_path)
    chroma_db = tmp_path / "chroma" / "chroma.sqlite3"
    chroma_db.unlink()
    connection = sqlite3.connect(chroma_db)
    connection.execute(
        "CREATE TABLE collection_metadata ("
        "collection_id TEXT, key TEXT, str_value TEXT, int_value INTEGER, "
        "float_value REAL, bool_value INTEGER)"
    )
    connection.executemany(
        "INSERT INTO collection_metadata VALUES (?, ?, ?, ?, NULL, NULL)",
        [
            ("c", "embedding_provider", "gemini", None),
            ("c", "embedding_model", "outro-modelo", None),
            ("c", "embedding_dimensions", None, 8),
        ],
    )
    connection.commit()
    connection.close()
    package = tmp_path / "bootstrap.zip"
    build_bootstrap(cfg, db, package)
    db.close()
    original = chroma_db.read_bytes()
    dest = AppConfig(
        state_db_path=tmp_path / "pc" / "state.db",
        chroma_path=tmp_path / "pc" / "chroma",
        vault_path=tmp_path / "pc" / "vault",
        cache_path=tmp_path / "pc" / "cache",
        embedding={"provider": "gemini", "model": "gemini-embedding-2", "dimensions": 8},
    )
    StateDB(dest.state_db_path).close()
    dest.state_db_path.write_bytes(b"local")

    def explode(*_args, **_kwargs):
        raise AssertionError("chroma aberto")

    monkeypatch.setattr("zettel.index.peek_stored_embedding_identity", explode)
    with pytest.raises(BootstrapError, match="Modelo de embedding diferente"):
        install_bootstrap(dest, package, epoch)
    assert dest.state_db_path.read_bytes() == b"local"
    assert chroma_db.read_bytes() == original


def test_each_download_gets_its_own_archive(tmp_path):
    one = package_destination(tmp_path)
    two = package_destination(tmp_path)
    assert one != two
    assert one.parent == two.parent == tmp_path
    assert one.name.startswith("bootstrap-") and one.suffix == ".zip"


def test_a_different_embedding_model_is_refused_before_replace(tmp_path):
    cfg, db, epoch = _hub(tmp_path)
    db.upsert_embedding(
        "permanent_notes", "n1", "abc", "gemini", "outro-modelo", 8, b"\x00\x00\x00\x00"
    )
    package = tmp_path / "bootstrap.zip"
    build_bootstrap(cfg, db, package)
    db.close()
    dest = AppConfig(
        state_db_path=tmp_path / "pc" / "state.db",
        chroma_path=tmp_path / "pc" / "chroma",
        vault_path=tmp_path / "pc" / "vault",
        cache_path=tmp_path / "pc" / "cache",
        embedding={"provider": "gemini", "model": "gemini-embedding-2", "dimensions": 8},
    )
    StateDB(dest.state_db_path).close()
    (dest.state_db_path).write_bytes(b"local")
    with pytest.raises(BootstrapError, match="Modelo de embedding diferente"):
        install_bootstrap(dest, package, epoch)
    assert dest.state_db_path.read_bytes() == b"local"


def test_the_hub_route_serves_the_package(tmp_path, monkeypatch):
    config = write_web_config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8") + "\nsync:\n  role: hub\n  upstream_url: ''\n",
        encoding="utf-8",
    )
    chroma = tmp_path / "chroma"
    chroma.mkdir()
    (chroma / "chroma.sqlite3").write_bytes(b"chroma-pronto")
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    monkeypatch.delenv("ZETTEL_SYNC_ROLE", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", raising=False)
    with TestClient(create_app(config)) as client:
        denied = client.get("/sync/bootstrap")
        assert denied.status_code == 401
        response = client.get("/sync/bootstrap", headers={"Authorization": "Bearer segredo-sync"})
        assert response.status_code == 200
        assert response.headers["x-sync-epoch"]
        body = response.content
        assert _sha256(body) == response.headers["x-sync-sha256"]
        assert zipfile.ZipFile(__import__("io").BytesIO(body)).namelist()


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()
