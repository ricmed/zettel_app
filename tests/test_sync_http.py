"""Hub, replica and autonomous. A replica does not promote itself."""

from __future__ import annotations

from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient
from zettel.config import AppConfig
from zettel.db_sync.replica import doctor_rows, effective_interval_seconds, replicate_once
from zettel.state import StateDB
from zettel.web import create_app

from tests.web_support import SECRET, write_web_config


def test_sync_env_overrides_yaml_and_blank_keeps_it(monkeypatch):
    from zettel.config import SyncConfig, _apply_sync_env

    base = AppConfig(sync=SyncConfig(role="autonomous", upstream_url="", carry_note_bodies=False))
    monkeypatch.delenv("ZETTEL_SYNC_ROLE", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_INTERVAL_SECONDS", raising=False)
    assert _apply_sync_env(base).sync.role == "autonomous"
    assert _apply_sync_env(base).sync.interval_seconds == 60.0

    monkeypatch.setenv("ZETTEL_SYNC_ROLE", "replica")
    monkeypatch.setenv("ZETTEL_SYNC_UPSTREAM_URL", "https://zettel-app.ricmed.dev")
    monkeypatch.setenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", "true")
    monkeypatch.setenv("ZETTEL_SYNC_INTERVAL_SECONDS", "45")
    applied = _apply_sync_env(base).sync
    assert applied.role == "replica"
    assert applied.upstream_url == "https://zettel-app.ricmed.dev"
    assert applied.carry_note_bodies is True
    assert applied.interval_seconds == 45.0

    monkeypatch.setenv("ZETTEL_SYNC_ROLE", " ")
    monkeypatch.setenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", "false")
    monkeypatch.setenv("ZETTEL_SYNC_INTERVAL_SECONDS", "")
    cleared = _apply_sync_env(base).sync
    assert cleared.role == "autonomous"
    assert cleared.carry_note_bodies is False
    assert cleared.interval_seconds == 60.0

    monkeypatch.setenv("ZETTEL_SYNC_INTERVAL_SECONDS", "-5")
    with pytest.raises(ValueError, match="ZETTEL_SYNC_INTERVAL_SECONDS"):
        _apply_sync_env(base)

    monkeypatch.setenv("ZETTEL_SYNC_INTERVAL_SECONDS", "abc")
    with pytest.raises(ValueError, match="ZETTEL_SYNC_INTERVAL_SECONDS"):
        _apply_sync_env(base)


def test_null_interval_follows_the_vault_watcher():
    default_cfg = AppConfig(web={"auto_sync_interval_seconds": 10})
    assert default_cfg.sync.interval_seconds == 60.0
    assert effective_interval_seconds(default_cfg) == 60.0

    cfg = AppConfig(web={"auto_sync_interval_seconds": 10}, sync={"interval_seconds": None})
    assert cfg.sync.interval_seconds is None
    assert effective_interval_seconds(cfg) == 10.0
    cfg.sync.interval_seconds = 4
    assert effective_interval_seconds(cfg) == 4.0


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
    monkeypatch.delenv("ZETTEL_SYNC_ROLE", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("ZETTEL_SYNC_CARRY_NOTE_BODIES", raising=False)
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


def test_pull_repeats_the_blob_until_the_version_is_acked(tmp_path, monkeypatch):
    from zettel.db_sync import prepare
    from zettel.state import StateDB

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
    db = StateDB(tmp_path / "state.db")
    prepare(db.conn)
    db.cache_llm_response("abc", '{"ok": true}', phase="extract", model="m")
    db.close()
    with TestClient(create_app(config)) as client:
        headers = {"Authorization": "Bearer segredo-sync"}
        first = client.get("/sync/pull", headers=headers)
        assert first.status_code == 200
        assert first.content
        version = first.headers["x-sync-db-version"]
        again = client.get("/sync/pull", headers=headers)
        assert again.content == first.content
        acked = client.get(
            "/sync/pull",
            headers={**headers, "X-Sync-Ack-Version": version},
        )
        assert acked.status_code == 200
        assert acked.content == b""


def test_autonomous_does_not_serve_sync(tmp_path, monkeypatch):
    config = write_web_config(tmp_path)
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("ZETTEL_SYNC_TOKEN", "segredo-sync")
    with TestClient(create_app(config)) as client:
        response = client.get("/sync/pull", headers={"Authorization": "Bearer segredo-sync"})
        assert response.status_code == 409
        assert "nao e hub" in response.text


def test_web_worker_keeps_watcher_at_10s_while_replica_waits_60s(tmp_path, monkeypatch):
    from zettel.web_app import ConfigCache, WebWorker

    vault = tmp_path / "vault"
    (vault / "30_Permanent").mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {vault}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                "web:",
                "  auto_sync_interval_seconds: 10",
                "  auto_sync_debounce_seconds: 15",
                "sync:",
                "  role: replica",
                "  upstream_url: http://hub.local",
                "  interval_seconds: 60",
            ]
        ),
        encoding="utf-8",
    )

    now = [100.0]
    calls: list[float] = []

    def fake_replicate(cfg, db):
        calls.append(now[0])
        now[0] += 5.0
        return "sincronizado"

    monkeypatch.setattr("zettel.db_sync.replica.replicate_once", fake_replicate)
    worker = WebWorker(ConfigCache(config), clock=lambda: now[0])
    worker._watcher.reset(vault)

    assert not worker._maybe_enqueue_auto_sync()
    assert calls == [100.0]
    # O watcher foi resetado em 100.0; em 105.0 faltam 5.0 s para a janela de 10 s dele.
    assert worker._idle_wait_seconds() == pytest.approx(5.0)

    now[0] = 110.0
    assert not worker._maybe_enqueue_auto_sync()
    assert calls == [100.0]
    assert worker._idle_wait_seconds() == pytest.approx(10.0)

    now[0] = 155.0
    assert not worker._maybe_enqueue_auto_sync()
    assert calls == [100.0]

    now[0] = 164.0
    assert worker._idle_wait_seconds() == pytest.approx(1.0)

    now[0] = 165.0
    assert not worker._maybe_enqueue_auto_sync()
    assert calls == [100.0, 165.0]
