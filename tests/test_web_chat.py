"""The vault chat confirms a write and does not call a model on the network."""

from __future__ import annotations

import re
from types import SimpleNamespace

from zettel.state import StateDB
from zettel.web_app import OPERATIONS

from tests.web_support import login, web_test_client


def _ready(cfg, phase):
    return True


def _embedding(cfg):
    return True


def _reply(content: str, calls: list[dict] | None = None):
    return SimpleNamespace(content=content, tool_calls=calls or [])


class Scripted:
    def __init__(self, steps: list):
        self.steps = list(steps)

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return self.steps.pop(0)


def _quiet(ctx):
    return {"kind": "article", "answer": "pronta"}


def _jobs(tmp_path) -> list[dict]:
    db = StateDB(tmp_path / "state.db")
    try:
        return db.list_web_jobs()
    finally:
        db.close()


def test_the_model_sees_at_most_twenty_messages_or_the_char_cap():
    from zettel.mcp.agent import CHAR_CAP, MESSAGE_CAP, window

    long_rows = [{"role": "user", "body": "a"} for _ in range(30)]
    chosen = window(long_rows)
    assert len(chosen) == MESSAGE_CAP
    heavy = [{"role": "user", "body": "x" * 5000} for _ in range(10)]
    chosen = window(heavy)
    assert sum(len(row["body"]) for row in chosen) <= CHAR_CAP
    assert chosen[-1]["body"] == heavy[-1]["body"]


def test_a_read_runs_and_the_answer_is_sanitized(tmp_path, monkeypatch):
    monkeypatch.setattr("zettel.web.preconditions.llm_phase_ready", _ready)
    monkeypatch.setattr(
        "zettel.mcp.agent._llm",
        lambda cfg: Scripted(
            [
                _reply("", [{"name": "buscar_notas", "args": {"query": "olhos"}, "id": "1"}]),
                _reply("Não há notas.\n\n<script>alert(1)</script>"),
            ]
        ),
    )
    with web_test_client(tmp_path, monkeypatch) as client:
        anonymous = client.get("/chat", follow_redirects=False)
        assert anonymous.status_code == 303
        csrf = login(client)
        sent = client.post(
            "/chat",
            data={"csrf": csrf, "message": "o que há sobre olhos?"},
            follow_redirects=True,
        )
        assert sent.status_code == 200
        assert "Não há notas." in sent.text
        assert "<script>alert" not in sent.text
        assert "Copiar" in sent.text
        assert 'src="/static/chat.js"' in sent.text
        assert "Notas (0)" in sent.text
    assert _jobs(tmp_path) == []


def test_a_write_card_can_be_cancelled_and_is_not_written(tmp_path, monkeypatch):
    monkeypatch.setattr("zettel.web.preconditions.llm_phase_ready", _ready)
    monkeypatch.setattr(
        "zettel.mcp.agent._llm",
        lambda cfg: Scripted(
            [
                _reply(
                    "", [{"name": "cadastrar_fonte", "args": {"title": "Dom Casmurro"}, "id": "1"}]
                )
            ]
        ),
    )
    with web_test_client(tmp_path, monkeypatch) as client:
        csrf = login(client)
        page = client.post(
            "/chat",
            data={"csrf": csrf, "message": "cadastra Dom Casmurro"},
            follow_redirects=True,
        )
        assert "Dom Casmurro" in page.text
        assert "Nada foi feito." in page.text
        message_id = re.search(r'name="message_id" value="(\d+)"', page.text).group(1)
        cancelled = client.post(
            "/chat/cancelar",
            data={"csrf": csrf, "message_id": message_id},
            follow_redirects=True,
        )
        assert "Cancelado." in cancelled.text
        assert "Confirmar" not in cancelled.text
        again = client.post(
            "/chat/confirmar",
            data={"csrf": csrf, "message_id": message_id},
            follow_redirects=True,
        )
        assert "já foi decidida" in again.text
    assert list((tmp_path / "vault").rglob("*.md")) == []


def test_confirming_an_article_enqueues_once_and_does_not_call_a_model(tmp_path, monkeypatch):
    monkeypatch.setattr("zettel.web.preconditions.llm_phase_ready", _ready)
    monkeypatch.setattr("zettel.web.preconditions.embedding_ready", _embedding)
    monkeypatch.setattr(
        "zettel.mcp.agent._llm",
        lambda cfg: Scripted(
            [
                _reply(
                    "",
                    [{"name": "escrever_artigo", "args": {"topic": "olhos de ressaca"}, "id": "1"}],
                )
            ]
        ),
    )
    monkeypatch.setitem(OPERATIONS, "article", _quiet)
    with web_test_client(tmp_path, monkeypatch) as client:
        csrf = login(client)
        page = client.post(
            "/chat",
            data={"csrf": csrf, "message": "escreve um artigo"},
            follow_redirects=True,
        )
        assert "fase article" in page.text
        message_id = re.search(r'name="message_id" value="(\d+)"', page.text).group(1)
        confirmed = client.post(
            "/chat/confirmar",
            data={"csrf": csrf, "message_id": message_id},
            follow_redirects=True,
        )
        assert "/jobs/" in confirmed.text
        jobs = _jobs(tmp_path)
        assert len(jobs) == 1
        assert jobs[0]["operation"] == "article"
        assert jobs[0]["payload"]["review_context"] is False
        assert jobs[0]["payload"]["review_outline"] is False
        again = client.post(
            "/chat/confirmar",
            data={"csrf": csrf, "message_id": message_id},
            follow_redirects=True,
        )
        assert "já foi decidida" in again.text
        assert len(_jobs(tmp_path)) == 1
