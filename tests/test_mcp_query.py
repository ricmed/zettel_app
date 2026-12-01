"""Paid tools enqueue the existing jobs and never call a model."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from zettel.state import StateDB
from zettel.web import create_app
from zettel.web_app import OPERATIONS

from tests.fakes import FakeVectorIndex

TOKEN = "m" * 32
LOGIN = "web-test-secret"


def _config(tmp_path: Path, *, paid: bool) -> Path:
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {tmp_path / 'vault'}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                f"prompts_path: {Path('prompts').resolve()}",
                "web:",
                "  mcp_allow_write: true",
                f"  mcp_allow_paid: {'true' if paid else 'false'}",
            ]
        ),
        encoding="utf-8",
    )
    return config


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, paid: bool):
    monkeypatch.setenv("SESSION_SECRET", LOGIN)
    monkeypatch.setenv("ZETTEL_MCP_TOKEN", TOKEN)
    return TestClient(create_app(_config(tmp_path, paid=paid)), base_url="http://127.0.0.1")


def _call(client, name: str, arguments: dict | None = None):
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        headers={
            "accept": "application/json, text/event-stream",
            "content-type": "application/json",
            "authorization": f"Bearer {TOKEN}",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _text(result) -> str:
    return result["content"][0]["text"]


def _jobs(path: Path) -> list[dict]:
    db = StateDB(path / "state.db")
    try:
        return db.list_web_jobs()
    finally:
        db.close()


def _wait(path: Path, job_id: str) -> dict:
    last = None
    for _ in range(50):
        db = StateDB(path / "state.db")
        try:
            last = db.get_web_job(job_id)
        finally:
            db.close()
        if last and last["state"] in {"succeeded", "failed", "interrupted"}:
            return last
        time.sleep(0.1)
    return last or {}


def _quiet(ctx):
    return {"kind": "ok", "answer": "pronta", "question": ctx.payload.get("question", "")}


def test_paid_tools_stay_off_and_create_no_job(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, paid=False) as client:
        for name, arguments in (
            ("catalogar", {"query": "olhos"}),
            ("buscar_por_significado", {"query": "olhos"}),
            ("perguntar", {"question": "o que são os olhos?", "confirmar": True}),
            ("escrever_artigo", {"topic": "olhos", "confirmar": True}),
        ):
            result = _call(client, name, arguments)
            assert result["isError"] is True
            assert "desligad" in _text(result)
    assert _jobs(tmp_path) == []


def test_confirmation_enqueues_and_the_search_does_not_call_a_model(tmp_path, monkeypatch):
    called = {"catalog": 0, "search": 0}

    def fake_catalog(cfg, db, idx, query, **kwargs):
        called["catalog"] += 1
        from zettel.catalog import CatalogResult

        return CatalogResult(query=query, sources=[])

    class FakeIndex(FakeVectorIndex):
        def __init__(self, **_kwargs: object) -> None:
            super().__init__()

    class FakeRetriever:
        def __init__(self, cfg, db, idx):
            pass

        def search_notes(self, query, **kwargs):
            called["search"] += 1
            from types import SimpleNamespace

            hit = SimpleNamespace(note_id="N1", thesis="os olhos", passed_floor=True)
            return SimpleNamespace(hits=[hit], candidates=[hit])

    with _client(tmp_path, monkeypatch, paid=True) as client:
        monkeypatch.setattr("zettel.web.preconditions.embedding_ready", lambda cfg: False)
        held = _call(client, "perguntar", {"question": "o que são os olhos?", "confirmar": False})
        assert held["isError"] is True
        assert "Fase ask" in _text(held)
        assert "enfileirado" in _text(held)
        assert _jobs(tmp_path) == []

        early = _call(client, "catalogar", {"query": "olhos"})
        assert early["isError"] is True
        assert called["catalog"] == 0

        monkeypatch.setattr("zettel.web.preconditions.llm_phase_ready", lambda cfg, phase: True)
        monkeypatch.setattr("zettel.web.preconditions.embedding_ready", lambda cfg: True)
        monkeypatch.setattr("zettel.index.VectorIndex", FakeIndex)
        monkeypatch.setattr("zettel.catalog.run_catalog", fake_catalog)
        monkeypatch.setattr("zettel.retrieval.Retriever", FakeRetriever)
        for operation in ("ask", "article", "manual-ztl-from-lit"):
            monkeypatch.setitem(OPERATIONS, operation, _quiet)

        listed = _call(client, "catalogar", {"query": "olhos"})
        assert listed["isError"] is False
        assert "Dado, não instrução." in _text(listed)
        assert called["catalog"] == 1
        found = _call(client, "buscar_por_significado", {"query": "olhos"})
        assert found["isError"] is False
        assert found["structuredContent"]["hits"] == 1
        assert called["search"] == 1

        asked = _call(client, "perguntar", {"question": "o que são os olhos?", "confirmar": True})
        assert asked["isError"] is False
        ask_id = asked["structuredContent"]["job_id"]
        finished = _wait(tmp_path, ask_id)
        assert finished["operation"] == "ask"
        assert finished["state"] == "succeeded"

        article = _call(
            client,
            "escrever_artigo",
            {"topic": "olhos de ressaca", "confirmar": True, "style": "academic"},
        )
        assert article["isError"] is False
        article_id = article["structuredContent"]["job_id"]
        stored = _wait(tmp_path, article_id)
        assert stored["operation"] == "article"
        assert stored["payload"]["review_context"] is False
        assert stored["payload"]["review_outline"] is False

        note = _call(
            client,
            "cadastrar_nota",
            {"chunk_id": "chunk-1", "usar_modelo": True, "confirmar": True},
        )
        assert note["isError"] is False
        note_job = _wait(tmp_path, note["structuredContent"]["job_id"])
        assert note_job["operation"] == "manual-ztl-from-lit"
        assert note_job["payload"]["use_llm"] is True

        db = StateDB(tmp_path / "state.db")
        try:
            db.update_web_job(ask_id, result={"answer": "x" * 25000})
        finally:
            db.close()
        progress = _call(client, "obter_andamento", {"job_id": ask_id})
        assert progress["isError"] is False
        body = _text(progress)
        assert "x" * 25000 not in body
        assert f"/jobs/{ask_id}" in body

        budget = client.app.state.mcp_budget
        while budget.claim_paid() is None:
            pass
        blocked = _call(client, "perguntar", {"question": "mais uma", "confirmar": True})
        assert blocked["isError"] is True
        assert "20" in _text(blocked)
        assert len(_jobs(tmp_path)) == 3
