"""Restore is the source of truth: a snapshot replaces the other database."""

from __future__ import annotations

from zettel.config import AppConfig
from zettel.index import VectorIndex
from zettel.state import StateDB
from zettel.sync_epoch import (
    adopt_snapshot,
    ensure_sync_identity,
    export_snapshot,
    rotate_sync_epoch,
)


def test_rotate_replaces_the_epoch_and_keeps_the_device(tmp_path):
    db = StateDB(tmp_path / "state.db")
    device, epoch = ensure_sync_identity(db)
    again_device, again_epoch = ensure_sync_identity(db)
    assert again_device == device and again_epoch == epoch
    rotated = rotate_sync_epoch(db)
    assert rotated != epoch
    assert ensure_sync_identity(db) == (device, rotated)
    db.close()


def test_seed_adopts_the_snapshot_epoch_without_embedding(tmp_path, monkeypatch):
    from zettel import index

    from tests.fakes import token_hash_ef_builder

    monkeypatch.setitem(index._EF_BUILDERS, "openai", token_hash_ef_builder)
    origin = StateDB(tmp_path / "origin.db")
    origin.upsert_source("@S", "S2024", "Titulo Fonte", ["Autor Um"], 2024, "fc", "/p/f.md", "md")
    _device, epoch = ensure_sync_identity(origin)
    chroma = tmp_path / "origin-chroma"
    idx = VectorIndex(chroma, "openai", "modelo")
    idx.attach_state(origin)
    idx.upsert_source(
        "@S",
        "Titulo Fonte -- Autor Um",
        {"citekey": "S2024", "title": "Titulo Fonte", "origin_type": "md"},
    )
    idx.close()
    snap = tmp_path / "snap.db"
    export_snapshot(origin, snap)
    origin.close()

    calls = {"n": 0}
    real = VectorIndex._embed_document

    def counting(self, document: str) -> list[float]:
        calls["n"] += 1
        return real(self, document)

    monkeypatch.setattr(VectorIndex, "_embed_document", counting)
    cfg = AppConfig(
        state_db_path=tmp_path / "adopted" / "state.db",
        chroma_path=tmp_path / "adopted" / "chroma",
        cache_path=tmp_path / "adopted" / "cache",
        vault_path=tmp_path / "adopted" / "vault",
        embedding={"provider": "openai", "model": "modelo"},
    )
    adopted, warning = adopt_snapshot(cfg, snap)
    assert warning is None
    assert adopted == epoch
    assert calls["n"] == 0
    adopted_db = StateDB(cfg.state_db_path)
    assert adopted_db.get_source("@S")["title"] == "Titulo Fonte"
    assert adopted_db.get_embedding("sources", "@S") is not None
    assert ensure_sync_identity(adopted_db)[1] == epoch
    adopted_db.close()
    idx = VectorIndex(cfg.chroma_path, "openai", "modelo")
    assert idx.existing_ids("sources", ["@S"]) == {"@S"}
    idx.close()
