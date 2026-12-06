"""Hub, replica and autonomous. A replica does not promote itself."""

from __future__ import annotations

from urllib.error import URLError

from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.db_sync.replica import doctor_rows, effective_interval_seconds, replicate_once
from zettel.state import StateDB
from zettel.web import create_app

from tests.web_support import SECRET, write_web_config


def test_null_interval_follows_the_vault_watcher():
    cfg = AppConfig(web={"auto_sync_interval_seconds": 10})
    assert cfg.sync.interval_seconds is None
    assert effective_interval_seconds(cfg) == 10
    cfg.sync.interval_seconds = 4
    assert effective_interval_seconds(cfg) == 4


def test_replica_stays_replica_when_the_hub_is_down(tmp_path):
    cfg = AppConfig(
        state_db_path=tmp_path / "state.db",
        vault_path=tmp_path / "vault",
        cache_path=tmp_path / "cache",
        sync={"role": "replica", "upstream_url": "http://127.0.0.1:9"},
    )
    db = StateDB(cfg.state_db_path)

    def opener(request, timeout=30):
        raise URLError("recusou")

    message = replicate_once(cfg, db, opener=opener)
    assert cfg.sync.role == "replica"
    assert "indisponivel" in message
    db.close()


def test_doctor_flags_a_replica_without_upstream():
    cfg = AppConfig(sync={"role": "replica", "upstream_url": ""})
    rows = {name: (ok, detail) for name, ok, detail in doctor_rows(cfg)}
    assert rows["Sync papel"][1] == "replica"
    assert rows["Sync upstream"][0] is False


def test_hub_push_and_pull_use_the_sync_token(tmp_path, monkeypatch):
    config = write_web_config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8") + "\nsync:\n  role: hub\n  upstream_url: ''\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    with TestClient(create_app(config)) as client:
        denied = client.post("/sync/push", content=b"")
        assert denied.status_code == 401
        pushed = client.post(
            "/sync/push",
            content=b"",
            headers={"Authorization": "Bearer segredo-sync"},
        )
        assert pushed.status_code == 200
        epoch = pushed.headers["x-sync-epoch"]
        assert epoch
        mismatch = client.get(
            "/sync/pull",
            headers={"Authorization": "Bearer segredo-sync", "X-Sync-Epoch": "outra-epoca"},
        )
        assert mismatch.status_code == 409
        same = client.get(
            "/sync/pull",
            headers={"Authorization": "Bearer segredo-sync", "X-Sync-Epoch": epoch},
        )
        assert same.status_code == 200


def test_autonomous_does_not_serve_sync(tmp_path, monkeypatch):
    config = write_web_config(tmp_path)
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    with TestClient(create_app(config)) as client:
        response = client.get("/sync/pull", headers={"Authorization": "Bearer segredo-sync"})
        assert response.status_code == 409
        assert "nao e hub" in response.text
