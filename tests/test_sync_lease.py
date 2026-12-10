"""The hub lease: one concept, one connect."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.error import URLError

from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.connector.run import run_connect
from zettel.db_sync.lease import grant_lease, release_lease, take_lease
from zettel.gardener import run_garden
from zettel.state import StateDB
from zettel.web import create_app

from tests.fakes import FakeVectorIndex
from tests.web_support import SECRET, write_web_config


def test_the_first_holder_keeps_the_concept_until_the_lease_expires(tmp_path):
    db = StateDB(tmp_path / "state.db")
    start = datetime(2026, 12, 6, tzinfo=UTC)
    first, _expires = grant_lease(db, "connect", ["c1"], "pc", ttl_seconds=1800, now=start)
    second, _expires = grant_lease(
        db, "connect", ["c1"], "vps", ttl_seconds=1800, now=start + timedelta(minutes=10)
    )
    renewed, _expires = grant_lease(
        db, "connect", ["c1"], "pc", ttl_seconds=1800, now=start + timedelta(minutes=11)
    )
    later, _expires = grant_lease(
        db, "connect", ["c1"], "vps", ttl_seconds=1800, now=start + timedelta(minutes=50)
    )
    assert first == ["c1"]
    assert second == []
    assert renewed == ["c1"]
    assert later == ["c1"]
    db.close()


def test_autonomous_does_not_write_a_lease(tmp_path):
    cfg = AppConfig(state_db_path=tmp_path / "state.db")
    db = StateDB(cfg.state_db_path)
    assert take_lease(cfg, db, "connect", ["c1"]) is None
    count = db.conn.execute("SELECT COUNT(*) FROM sync_leases").fetchone()[0]
    assert count == 0
    db.close()


def test_replica_without_a_hub_runs_without_a_lease(tmp_path):
    cfg = AppConfig(
        state_db_path=tmp_path / "state.db",
        sync={"role": "replica", "upstream_url": "http://127.0.0.1:9"},
    )
    db = StateDB(cfg.state_db_path)

    def opener(request, timeout=30):
        raise URLError("recusou")

    assert take_lease(cfg, db, "connect", ["c1"], opener=opener) is None
    assert cfg.sync.role == "replica"
    count = db.conn.execute("SELECT COUNT(*) FROM sync_leases").fetchone()[0]
    assert count == 0
    db.close()


def test_second_connect_does_not_call_the_model(tmp_path, monkeypatch):
    cfg = AppConfig(state_db_path=tmp_path / "state.db", sync={"role": "hub"})
    db = StateDB(cfg.state_db_path)
    grant_lease(db, "connect", ["c1"], "outra", ttl_seconds=1800)

    def boom(*_args, **_kwargs):
        raise AssertionError("modelo")

    monkeypatch.setattr("zettel.connector.run.get_llm", boom)
    outcome = run_connect(cfg, db, FakeVectorIndex(), [{"concept_id": "c1", "source_id": "@s"}])
    assert outcome.note_ids == []
    holder = db.conn.execute("SELECT holder FROM sync_leases").fetchone()[0]
    assert holder == "outra"
    release_lease(db, "connect", ["c1"], "outra")
    assert take_lease(cfg, db, "connect", ["c1"]) == ["c1"]
    db.close()


def test_second_garden_does_not_call_the_model(tmp_path, monkeypatch):
    cfg = AppConfig(state_db_path=tmp_path / "state.db", sync={"role": "hub"})
    db = StateDB(cfg.state_db_path)
    grant_lease(db, "garden", ["__phase__"], "outra", ttl_seconds=1800)

    def boom(*_args, **_kwargs):
        raise AssertionError("modelo")

    monkeypatch.setattr("zettel.gardener.get_llm", boom)
    assert run_garden(cfg, db, FakeVectorIndex()) == []
    db.close()


def test_hub_lease_route_gives_the_concept_to_one_holder(tmp_path, monkeypatch):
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
    body = {"phase": "connect", "ids": ["c1"], "holder": "pc"}
    with TestClient(create_app(config)) as client:
        headers = {"Authorization": "Bearer segredo-sync"}
        first = client.post("/sync/lease", json=body, headers=headers)
        second = client.post(
            "/sync/lease",
            json={**body, "holder": "vps"},
            headers=headers,
        )
        assert first.status_code == 200
        assert first.json()["granted"] == ["c1"]
        assert second.status_code == 200
        assert second.json()["granted"] == []
        released = client.post(
            "/sync/lease",
            json={**body, "release": True},
            headers=headers,
        )
        assert released.status_code == 200
        again = client.post(
            "/sync/lease",
            json={**body, "holder": "vps"},
            headers=headers,
        )
        assert again.json()["granted"] == ["c1"]
