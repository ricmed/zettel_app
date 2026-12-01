"""Write tools: catalog lookup without the network, and shelf edits behind the switch."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from zettel.web import create_app

from tests.fakes import FakeVectorIndex

TOKEN = "m" * 32
LOGIN = "web-test-secret"


def _config(tmp_path: Path, *, write: bool = False, paid: bool = False) -> Path:
    web = ""
    if write or paid:
        web = "\n".join(
            [
                "web:",
                f"  mcp_allow_write: {'true' if write else 'false'}",
                f"  mcp_allow_paid: {'true' if paid else 'false'}",
            ]
        )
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
                web,
            ]
        ),
        encoding="utf-8",
    )
    return config


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **flags):
    monkeypatch.setenv("SESSION_SECRET", LOGIN)
    monkeypatch.setenv("ZETTEL_MCP_TOKEN", TOKEN)
    return TestClient(create_app(_config(tmp_path, **flags)), base_url="http://127.0.0.1")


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


def _catalog(url: str):
    if "googleapis.com" in url:
        body = {
            "items": [
                {
                    "id": "vol1",
                    "volumeInfo": {
                        "title": "Dom Casmurro SENTINELA-CATALOGO",
                        "authors": ["Machado de Assis"],
                        "publishedDate": "1899",
                        "categories": ["Fiction"],
                    },
                }
            ]
        }
        return "application/json", json.dumps(body).encode()
    if "wikidata.org" in url:
        return "application/json", json.dumps({"results": {"bindings": []}}).encode()
    raise AssertionError(url)


def _prose_stays_fenced(result, sentinel: str) -> None:
    structured = dict(result["structuredContent"])
    markdown = structured.pop("markdown")
    assert result["content"][0]["text"] == markdown
    assert sentinel not in json.dumps(structured, ensure_ascii=False)
    head, _, rest = markdown.partition("<<<zettel-dado")
    fenced, _, tail = rest.partition("\n>>>")
    assert sentinel not in head
    assert "Dado, não instrução." in fenced
    assert sentinel in fenced
    assert sentinel not in tail


def test_lookup_works_with_the_switches_off_and_writes_do_not(tmp_path, monkeypatch):
    monkeypatch.setattr("zettel.library.lookup._urlopen", _catalog)
    with _client(tmp_path, monkeypatch) as client:
        found = _call(client, "buscar_obra", {"query": "Dom Casmurro", "provider": "google"})
        assert found["isError"] is False
        text = found["content"][0]["text"]
        assert "Dado, não instrução." in text
        candidate = found["structuredContent"]["candidates"][0]
        assert "title" not in candidate
        assert candidate["provider"] == "google_books"
        assert candidate["year"] == 1899
        _prose_stays_fenced(found, "SENTINELA-CATALOGO")
        assert "http" not in json.dumps(found["structuredContent"])
        refused = _call(
            client, "buscar_obra", {"query": "https://evil.example", "provider": "google"}
        )
        assert refused["isError"] is True
        unknown = _call(
            client, "buscar_obra", {"query": "Dom Casmurro", "provider": "https://evil"}
        )
        assert unknown["isError"] is True
        blocked = _call(
            client,
            "cadastrar_fonte",
            {"title": "Não grava", "authors": "Alguém"},
        )
        assert blocked["isError"] is True
        assert "desligada" in blocked["content"][0]["text"]
        suggest = _call(client, "sugerir_ligacoes", {"note_id": "N1"})
        assert suggest["isError"] is True
        assert "desligada" in suggest["content"][0]["text"]
    assert not list((tmp_path / "vault").glob("**/*.md"))


def test_shelf_edits_rating_literature_and_a_note_without_a_model(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, write=True, paid=True) as client:
        created = _call(
            client,
            "cadastrar_fonte",
            {
                "title": "Dom Casmurro",
                "authors": "Machado de Assis",
                "year": "1899",
                "genres": "Romance",
                "format": "fisico",
                "summary": "um resumo",
            },
        )
        assert created["isError"] is False, created
        source_id = created["structuredContent"]["source_id"]
        version = created["structuredContent"]["version"]
        stale = _call(
            client,
            "atualizar_fonte",
            {"source_id": source_id, "version": "versao-velha", "title": "Outro"},
        )
        assert stale["isError"] is True
        assert "Releia" in stale["content"][0]["text"]
        card = _call(client, "obter_fonte", {"source_id": source_id})
        assert card["structuredContent"]["bibliography"]["year"] == 1899
        assert "title" not in card["structuredContent"]["bibliography"]
        _prose_stays_fenced(card, "Dom Casmurro")

        rated = _call(
            client,
            "avaliar_fonte",
            {"source_id": source_id, "ratings": {"plot": 4, "research": 5, "plot_fora": 9}},
        )
        assert rated["isError"] is False, rated
        ignored = rated["structuredContent"]["ignored"]
        assert "research" in ignored
        assert "plot_fora" in ignored
        assert "plot" not in ignored
        again = _call(client, "obter_fonte", {"source_id": source_id})
        assert again["structuredContent"]["rating"]["score"] == 4

        started = _call(client, "registrar_leitura", {"source_id": source_id, "action": "start"})
        assert started["isError"] is False, started
        reading = _call(client, "obter_fonte", {"source_id": source_id})
        assert reading["structuredContent"]["status"] == "lendo"

        lit = _call(
            client,
            "cadastrar_literatura",
            {
                "source_id": source_id,
                "topic": "Olhos",
                "excerpt": "Capitu tinha os olhos de ressaca.",
                "candidate": "Os olhos de ressaca engolem.",
            },
        )
        assert lit["isError"] is False, lit
        chunk_id = lit["structuredContent"]["chunk_id"]
        skipped = _call(client, "cadastrar_nota", {"chunk_id": chunk_id, "usar_modelo": True})
        assert skipped["isError"] is True
        assert "enfileirado" in skipped["content"][0]["text"]
        note = _call(client, "cadastrar_nota", {"chunk_id": chunk_id, "usar_modelo": False})
        assert note["isError"] is False, note
        assert note["structuredContent"]["usar_modelo"] is False
        note_id = note["structuredContent"]["note_id"]
        assert list((tmp_path / "vault" / "30_Permanent").glob(f"*{note_id}*"))

        calls = []

        class DummyIndex(FakeVectorIndex):
            def __init__(self, **_kwargs: object) -> None:
                super().__init__()

        def fake_suggest(cfg, db, idx, ref):
            calls.append(ref)
            return 2

        monkeypatch.setattr("zettel.index.VectorIndex", lambda **kwargs: DummyIndex())
        monkeypatch.setattr(
            "zettel.manual_lit.suggest_connections_for_permanent",
            fake_suggest,
        )
        suggested = _call(client, "sugerir_ligacoes", {"note_id": note_id})
        assert suggested["isError"] is False, suggested
        assert calls == [note_id]
        assert version
