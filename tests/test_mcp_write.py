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
                        "pageCount": 256,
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
        assert "Contagem do catálogo: 256" in text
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


def test_atualizar_literatura_refuses_when_write_is_off(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, write=True) as client:
        src = _call(client, "cadastrar_fonte", {"title": "Ensaios", "authors": "Montaigne"})
        source_id = src["structuredContent"]["source_id"]
        lit = _call(
            client,
            "cadastrar_literatura",
            {"source_id": source_id, "topic": "Leitura", "summary": "Original"},
        )
        chunk_id = lit["structuredContent"]["chunk_id"]
        path = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit["structuredContent"]["path_name"])
        )
        before = path.read_bytes()

    with _client(tmp_path, monkeypatch, write=False) as client:
        blocked = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_id, "summary": "Novo resumo"},
        )
        assert blocked["isError"] is True
        assert "desligada" in blocked["content"][0]["text"]
    assert path.read_bytes() == before


def test_atualizar_literatura_rejects_missing_pipeline_and_malformed(tmp_path, monkeypatch):
    from zettel.state import StateDB
    from zettel.stored_path import store_vault
    from zettel.vault import build_literature_chunk_note, safe_write_note

    with _client(tmp_path, monkeypatch, write=True) as client:
        empty = _call(client, "atualizar_literatura", {"chunk_id": "   ", "summary": "X"})
        assert empty["isError"] is True
        assert "ausente" in empty["content"][0]["text"]

        missing = _call(
            client, "atualizar_literatura", {"chunk_id": "@NaoExiste::manual::0001", "summary": "X"}
        )
        assert missing["isError"] is True
        assert "Literatura não encontrada" in missing["content"][0]["text"]

        src = _call(client, "cadastrar_fonte", {"title": "Obra", "authors": "Autor"})
        source_id = src["structuredContent"]["source_id"]

        # Pipeline LIT must be refused and remain untouched byte-for-byte.
        pipe_path = tmp_path / "vault" / "20_Literature" / source_id.lstrip("@") / "LIT - pipe.md"
        pipe_chunk_id = f"{source_id}::ch001::abcd1234"
        pipe_meta, pipe_body = build_literature_chunk_note(
            source_id=source_id,
            citekey=source_id.lstrip("@"),
            title="Obra",
            chunk_id=pipe_chunk_id,
            chunk_index=1,
            literature_id=pipe_chunk_id,
            summary="Resumo pipeline",
            key_concepts=["conceito"],
            candidates=[{"thesis": "Tese pipeline"}],
            source_text="Trecho pipeline",
            status="approved",
            origin="pipeline",
        )
        safe_write_note(pipe_path, pipe_meta, pipe_body)
        pipe_before = pipe_path.read_bytes()

        db = StateDB(tmp_path / "state.db")
        try:
            db.upsert_chapter(
                chapter_id=f"{source_id}::ch001",
                source_id=source_id,
                title="Cap 1",
                chapter_checksum="chk",
                locator="cap 1",
            )
            db.upsert_chunk(
                chunk_id=pipe_chunk_id,
                source_id=source_id,
                chapter_id=f"{source_id}::ch001",
                text="Trecho pipeline",
                chunk_checksum="cchk",
                locator="cap 1",
                status="persisted",
                literature_note_path=store_vault(pipe_path, tmp_path / "vault"),
                literature_id=pipe_chunk_id,
            )
        finally:
            db.close()

        refused_pipe = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": pipe_chunk_id, "summary": "Tentativa"},
        )
        assert refused_pipe["isError"] is True
        assert "manual" in refused_pipe["content"][0]["text"]
        assert pipe_path.read_bytes() == pipe_before

        # Malformed auto-source-excerpt block aborts without writing (ADR-064).
        lit = _call(
            client,
            "cadastrar_literatura",
            {"source_id": source_id, "topic": "Bloco", "excerpt": "Trecho bom."},
        )
        bad_chunk_id = lit["structuredContent"]["chunk_id"]
        bad_path = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit["structuredContent"]["path_name"])
        )
        broken_text = bad_path.read_text(encoding="utf-8").replace(
            "<!-- zettel:auto-source-excerpt:end -->", ""
        )
        bad_path.write_text(broken_text, encoding="utf-8", newline="\n")
        bad_before = bad_path.read_bytes()

        refused_bad = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": bad_chunk_id, "excerpt": "Outro trecho."},
        )
        assert refused_bad["isError"] is True
        assert "malformado" in refused_bad["content"][0]["text"]
        assert bad_path.read_bytes() == bad_before


def test_atualizar_literatura_partial_update_preserves_fields_and_ztl(tmp_path, monkeypatch):
    from zettel.manual_lit import adopt_manual_literature
    from zettel.markdown_fences import h2_section
    from zettel.state import StateDB
    from zettel.vault import parse_frontmatter, read_managed_block

    with _client(tmp_path, monkeypatch, write=True) as client:
        src = _call(
            client,
            "cadastrar_fonte",
            {
                "title": "Dialética",
                "authors": "Autor Teste",
                "nature": "nao_ficcao",
                "reading_mode": "conceito",
            },
        )
        source_id = src["structuredContent"]["source_id"]
        lit = _call(
            client,
            "cadastrar_literatura",
            {
                "source_id": source_id,
                "topic": "Método",
                "page": 10,
                "excerpt": "Trecho inicial preservado.",
                "summary": "Resumo inicial.",
                "concepts": "memoria, atencao",
                "candidate": "Tese inicial.",
            },
        )
        assert lit["isError"] is False, lit
        chunk_id = lit["structuredContent"]["chunk_id"]
        lit_path = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit["structuredContent"]["path_name"])
        )

        # Add a second candidate line to ensure it and auto-candidate-quotes survive.
        raw = lit_path.read_text(encoding="utf-8")
        quotes_before = read_managed_block(raw, "auto-candidate-quotes")
        assert quotes_before is not None
        raw = raw.replace(
            "- [ ] **Tese inicial.**",
            "- [ ] **Tese inicial.**\n- [ ] **Segunda tese preservada.**",
        )
        lit_path.write_text(raw, encoding="utf-8", newline="\n")
        meta_pre, body_pre = parse_frontmatter(raw)
        from zettel.config import load_config

        cfg = load_config(_config(tmp_path, write=True))
        db = StateDB(tmp_path / "state.db")
        try:
            adopt_manual_literature(cfg, db, None, lit_path, meta_pre, body_pre)
        finally:
            db.close()

        note = _call(client, "cadastrar_nota", {"chunk_id": chunk_id, "usar_modelo": False})
        assert note["isError"] is False, note
        note_id = note["structuredContent"]["note_id"]
        ztl_path = next((tmp_path / "vault" / "30_Permanent").glob(f"*{note_id}*"))
        ztl_before = ztl_path.read_bytes()

        bad_kind = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_id, "reflection_kind": "desconhecido"},
        )
        assert bad_kind["isError"] is True

        upd = _call(
            client,
            "atualizar_literatura",
            {
                "chunk_id": chunk_id,
                "summary": "Resumo enriquecido para nova tentativa.",
                "candidate": "Tese enriquecida com mecanismo claro.",
                "reflection_kind": "metafora",
                "characters": "Pessoa X",
            },
        )
        assert upd["isError"] is False, upd
        sc = upd["structuredContent"]
        assert sc["chunk_id"] == chunk_id
        assert sc["updated"] == ["summary", "candidate"]
        assert sc["ignored"] == ["reflection_kind", "characters"]
        assert sc["note_ids"] == [note_id]

        # Existing ZTL stays untouched byte-for-byte.
        assert ztl_path.read_bytes() == ztl_before

        updated_text = lit_path.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(updated_text)
        assert meta.get("page_in_book") == 10
        assert "reflection_kind" not in meta
        assert "characters" not in meta
        assert h2_section(body, "Resumo") == "Resumo enriquecido para nova tentativa."
        assert h2_section(body, "Conceitos-chave") == "#memoria #atencao"
        assert (
            read_managed_block(updated_text, "auto-source-excerpt") == "Trecho inicial preservado."
        )
        cand_sec = h2_section(body, "Candidatos a Nota Permanente")
        assert "- [ ] **Tese enriquecida com mecanismo claro.**" in cand_sec
        assert "- [ ] **Segunda tese preservada.**" in cand_sec
        assert "Tese inicial." not in cand_sec
        assert read_managed_block(updated_text, "auto-candidate-quotes") == quotes_before

        db = StateDB(tmp_path / "state.db")
        try:
            row = db.get_chunk(chunk_id)
        finally:
            db.close()
        assert row is not None
        payload = json.loads(row["summary_json"])
        assert payload["summary"] == "Resumo enriquecido para nova tentativa."
        assert payload["candidates"][0]["thesis"] == "Tese enriquecida com mecanismo claro."
        assert payload["candidates"][1]["thesis"] == "Segunda tese preservada."
        assert payload["key_concepts"] == ["memoria", "atencao"]

        # Second update: excerpt, concepts and page; previous summary and candidate remain.
        upd2 = _call(
            client,
            "atualizar_literatura",
            {
                "chunk_id": chunk_id,
                "excerpt": "Novo trecho literal.",
                "concepts": "percepcao, foco",
                "page": 42,
            },
        )
        assert upd2["isError"] is False, upd2
        assert upd2["structuredContent"]["updated"] == ["concepts", "excerpt", "page"]
        assert "ignored" not in upd2["structuredContent"]
        assert ztl_path.read_bytes() == ztl_before

        updated_text2 = lit_path.read_text(encoding="utf-8")
        meta2, body2 = parse_frontmatter(updated_text2)
        assert meta2.get("page_in_book") == 42
        assert h2_section(body2, "Resumo") == "Resumo enriquecido para nova tentativa."
        assert h2_section(body2, "Conceitos-chave") == "#percepcao #foco"
        assert read_managed_block(updated_text2, "auto-source-excerpt") == "Novo trecho literal."

        db = StateDB(tmp_path / "state.db")
        try:
            row2 = db.get_chunk(chunk_id)
        finally:
            db.close()
        assert row2["text"] == "Novo trecho literal."
        assert row2["page_in_book"] == 42


def test_cadastrar_literatura_reflective_keeps_summary_concepts_and_candidate(
    tmp_path, monkeypatch
):
    from zettel.markdown_fences import h2_section
    from zettel.vault import parse_frontmatter

    with _client(tmp_path, monkeypatch, write=True) as client:
        src = _call(
            client,
            "cadastrar_fonte",
            {
                "title": "A Sociedade",
                "authors": "Scalzi",
                "reading_mode": "reflexao",
            },
        )
        source_id = src["structuredContent"]["source_id"]
        lit = _call(
            client,
            "cadastrar_literatura",
            {
                "source_id": source_id,
                "topic": "Entrega",
                "excerpt": "O turno acaba no aplicativo.",
                "summary": "O emprego virou entrega por aplicativo.",
                "concepts": "aplicativo, entrega",
                "candidate": "A entrega por aplicativo esvazia o emprego.",
            },
        )
        assert lit["isError"] is False, lit
        path = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit["structuredContent"]["path_name"])
        )
        _meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        assert h2_section(body, "Resumo") == "O emprego virou entrega por aplicativo."
        conceitos = h2_section(body, "Conceitos-chave")
        assert "#aplicativo" in conceitos
        assert "#entrega" in conceitos
        assert "A entrega por aplicativo esvazia o emprego." in h2_section(
            body, "Candidatos a Nota Permanente"
        )
        assert "_Preencha o resumo._" not in body

        read = _call(
            client,
            "obter_literatura",
            {"chunk_id": lit["structuredContent"]["chunk_id"]},
        )
        assert read["isError"] is False, read
        text = read["content"][0]["text"]
        _head, _, after_resumo = text.partition("Resumo:\n")
        resumo_block, _, after_conceitos = after_resumo.partition("\nConceitos:\n")
        conceitos_block, _, candidato_block = after_conceitos.partition("\nCandidato:\n")
        idea = "A entrega por aplicativo esvazia o emprego."
        assert "O emprego virou entrega por aplicativo." in resumo_block
        assert "aplicativo" in conceitos_block
        assert "entrega" in conceitos_block
        assert idea in candidato_block
        assert idea not in conceitos_block
        assert idea not in resumo_block


def test_atualizar_literatura_reflective_source_writes_frontmatter(tmp_path, monkeypatch):
    from zettel.vault import parse_frontmatter

    with _client(tmp_path, monkeypatch, write=True) as client:
        src = _call(
            client,
            "cadastrar_fonte",
            {
                "title": "Memórias Póstumas",
                "authors": "Machado de Assis",
                "reading_mode": "reflexao",
            },
        )
        source_id = src["structuredContent"]["source_id"]
        lit = _call(
            client,
            "cadastrar_literatura",
            {"source_id": source_id, "topic": "Emplasto", "summary": "Ideia fixa."},
        )
        chunk_id = lit["structuredContent"]["chunk_id"]
        lit_path = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit["structuredContent"]["path_name"])
        )

        upd = _call(
            client,
            "atualizar_literatura",
            {
                "chunk_id": chunk_id,
                "reflection_kind": "metafora",
                "characters": "Brás Cubas, Virgília",
                "candidate": "A ideia fixa consome o autor.",
            },
        )
        assert upd["isError"] is False, upd
        sc = upd["structuredContent"]
        assert sc["updated"] == ["candidate", "reflection_kind", "characters"]
        assert "ignored" not in sc
        assert sc["note_ids"] == []
        assert "cadastrar_nota" in upd["content"][0]["text"]

        meta, _body = parse_frontmatter(lit_path.read_text(encoding="utf-8"))
        assert meta["reading_mode"] == "reflexao"
        assert meta["reflection_kind"] == "metafora"
        assert meta["characters"] == ["Brás Cubas", "Virgília"]


def test_atualizar_literatura_guards_chunk_id_fenced_checklist_and_other_managed_blocks(
    tmp_path, monkeypatch
):
    from zettel.markdown_fences import h2_section
    from zettel.state import StateDB
    from zettel.vault import parse_frontmatter

    with _client(tmp_path, monkeypatch, write=True) as client:
        src = _call(client, "cadastrar_fonte", {"title": "Obra Segura", "authors": "Autor"})
        source_id = src["structuredContent"]["source_id"]

        lit_a = _call(
            client,
            "cadastrar_literatura",
            {
                "source_id": source_id,
                "topic": "Nota A",
                "candidate": "Tese real.",
                "excerpt": "Trecho A.",
            },
        )
        lit_b = _call(
            client,
            "cadastrar_literatura",
            {
                "source_id": source_id,
                "topic": "Nota B",
                "candidate": "Tese B intacta.",
                "excerpt": "Trecho B.",
            },
        )
        chunk_a = lit_a["structuredContent"]["chunk_id"]
        chunk_b = lit_b["structuredContent"]["chunk_id"]
        path_a = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit_a["structuredContent"]["path_name"])
        )
        path_b = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit_b["structuredContent"]["path_name"])
        )

        # 1. Fenced checklist example before the real candidate must be ignored.
        raw_a = path_a.read_text(encoding="utf-8")
        raw_a = raw_a.replace(
            "- [ ] **Tese real.**",
            "```markdown\n- [ ] **Exemplo cercado.**\n```\n\n- [ ] **Tese real.**",
        )
        path_a.write_text(raw_a, encoding="utf-8", newline="\n")

        upd_fenced = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_a, "candidate": "Tese real atualizada."},
        )
        assert upd_fenced["isError"] is False, upd_fenced
        cand_sec = h2_section(
            parse_frontmatter(path_a.read_text(encoding="utf-8"))[1],
            "Candidatos a Nota Permanente",
        )
        assert "```markdown\n- [ ] **Exemplo cercado.**\n```" in cand_sec
        assert "- [ ] **Tese real atualizada.**" in cand_sec
        assert "- [ ] **Tese real.**" not in cand_sec

        db = StateDB(tmp_path / "state.db")
        try:
            row_a = db.get_chunk(chunk_a)
            assert row_a is not None
            assert [c["thesis"] for c in json.loads(row_a["summary_json"])["candidates"]] == [
                "Tese real atualizada."
            ]

            # 2. Stale literature_note_path pointing to another chunk_id must abort before writing.
            row_b = db.get_chunk(chunk_b)
            assert row_b is not None
            db.conn.execute(
                "UPDATE chunks SET literature_note_path = ? WHERE chunk_id = ?",
                (row_b["literature_note_path"], chunk_a),
            )
            db.conn.commit()
        finally:
            db.close()

        before_b = path_b.read_bytes()
        mismatch = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_a, "summary": "Não pode gravar na Nota B."},
        )
        assert mismatch["isError"] is True
        assert "chunk_id" in mismatch["content"][0]["text"]
        assert path_b.read_bytes() == before_b

        # 3. Malformed auto-candidate-quotes aborts even when only summary is updated (ADR-064).
        broken_b = path_b.read_text(encoding="utf-8").replace(
            "<!-- zettel:auto-candidate-quotes:end -->", ""
        )
        path_b.write_text(broken_b, encoding="utf-8", newline="\n")
        broken_b_bytes = path_b.read_bytes()

        malformed_other = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_b, "summary": "Não pode reescrever nota quebrada."},
        )
        assert malformed_other["isError"] is True
        assert "malformado" in malformed_other["content"][0]["text"]
        assert path_b.read_bytes() == broken_b_bytes

        # 4. Mismatched frontmatter source_id against chunks.source_id must abort before writing.
        other_src = _call(client, "cadastrar_fonte", {"title": "Outra Obra", "authors": "Outro"})
        other_source_id = other_src["structuredContent"]["source_id"]
        lit_c = _call(
            client,
            "cadastrar_literatura",
            {"source_id": source_id, "topic": "Nota C", "summary": "Resumo original."},
        )
        chunk_c = lit_c["structuredContent"]["chunk_id"]
        path_c = next(
            (tmp_path / "vault" / "20_Literature").rglob(lit_c["structuredContent"]["path_name"])
        )
        from zettel.vault import compose_note

        meta_c, body_c = parse_frontmatter(path_c.read_text(encoding="utf-8"))
        meta_c["source_id"] = other_source_id
        path_c.write_text(compose_note(meta_c, body_c), encoding="utf-8", newline="\n")
        before_c = path_c.read_bytes()

        mismatch_src = _call(
            client,
            "atualizar_literatura",
            {"chunk_id": chunk_c, "summary": "Tentativa com source_id divergente."},
        )
        assert mismatch_src["isError"] is True
        assert "source_id" in mismatch_src["content"][0]["text"]
        assert path_c.read_bytes() == before_c


def test_cadastrar_fonte_reports_gaps_and_keeps_a_comma_inside_one_author(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, write=True) as client:
        created = _call(client, "cadastrar_fonte", {"title": "O Hobbit"})
        assert created["isError"] is False, created
        gaps = created["structuredContent"]["faltando"]
        assert {"autor", "editora", "subtítulo", "país"} <= set(gaps)
        assert "grau" not in gaps and "periódico" not in gaps
        source_id = created["structuredContent"]["source_id"]
        card = _call(client, "obter_fonte", {"source_id": source_id})
        assert card["structuredContent"]["faltando"] == gaps

        named = _call(
            client,
            "cadastrar_fonte",
            {"title": "O Senhor dos Anéis", "authors": "Tolkien, J. R. R."},
        )
        assert named["isError"] is False, named
        from zettel.library.book_file import load_book

        book = load_book(client.app.state.service.cfg, named["structuredContent"]["source_id"])
        assert book.authors == ["Tolkien, J. R. R."]


def test_tese_reading_end_pages_and_update_keep_the_title(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, write=True) as client:
        thesis = _call(
            client,
            "cadastrar_fonte",
            {
                "title": "Uma tese",
                "document_type": "tese",
                "authors": "Ada Lovelace",
                "year": "2020",
                "institution": "USP",
                "degree": "Doutorado",
            },
        )
        assert thesis["isError"] is False, thesis
        assert "editora" not in thesis["structuredContent"]["faltando"]
        from zettel.library.book_file import load_book

        cfg = client.app.state.service.cfg
        book = load_book(cfg, thesis["structuredContent"]["source_id"])
        assert book.meta["institution"] == "USP"
        assert book.meta["degree"] == "Doutorado"

        unread = _call(
            client,
            "cadastrar_fonte",
            {"title": "Lido sem data", "status": "lido"},
        )
        assert unread["isError"] is False, unread
        assert "término da leitura" in unread["structuredContent"]["faltando"]

        finished = _call(
            client,
            "cadastrar_fonte",
            {"title": "Lido com data", "reading_end": "2024-05-01"},
        )
        assert finished["isError"] is False, finished
        assert "término da leitura" not in finished["structuredContent"]["faltando"]
        done = load_book(cfg, finished["structuredContent"]["source_id"])
        assert done.status == "lido"
        assert done.meta["readings"] == [{"start": None, "end": "2024-05-01"}]
        again = _call(
            client,
            "atualizar_fonte",
            {
                "source_id": done.source_id,
                "version": finished["structuredContent"]["version"],
                "reading_end": "2024-06-02",
            },
        )
        assert again["isError"] is False, again
        replaced = load_book(cfg, done.source_id)
        assert replaced.meta["readings"] == [{"start": None, "end": "2024-06-02"}]

        comic = _call(
            client, "cadastrar_fonte", {"title": "Watchmen", "document_type": "quadrinho"}
        )
        assert comic["isError"] is True
        assert "gênero" in comic["content"][0]["text"]

        counted = _call(client, "cadastrar_fonte", {"title": "Contagem", "page_count": "320"})
        assert counted["isError"] is False, counted
        counted_book = load_book(cfg, counted["structuredContent"]["source_id"])
        assert counted_book.meta["page_count"] == 320
        row = client.app.state.service.db().get_source(counted["structuredContent"]["source_id"])
        assert "pages" not in json.loads(row["bibliography_json"] or "{}")
        numeric = _call(
            client,
            "cadastrar_fonte",
            {"title": "Intervalo numérico", "pages": "320", "document_type": "tese"},
        )
        assert numeric["isError"] is False, numeric
        numeric_row = client.app.state.service.db().get_source(
            numeric["structuredContent"]["source_id"]
        )
        assert json.loads(numeric_row["bibliography_json"])["pages"] == "320"
        ranged = _call(client, "cadastrar_fonte", {"title": "Intervalo", "pages": "45-67"})
        ranged_row = client.app.state.service.db().get_source(
            ranged["structuredContent"]["source_id"]
        )
        assert json.loads(ranged_row["bibliography_json"])["pages"] == "45-67"

        base = _call(client, "cadastrar_fonte", {"title": "Série intacta", "authors": "Autor"})
        updated = _call(
            client,
            "atualizar_fonte",
            {
                "source_id": base["structuredContent"]["source_id"],
                "version": base["structuredContent"]["version"],
                "series": "Cosmos",
                "series_number": "2",
                "title": "",
            },
        )
        assert updated["isError"] is False, updated
        kept = load_book(cfg, base["structuredContent"]["source_id"])
        assert kept.title == "Série intacta"
        assert kept.meta["series"] == "Cosmos"
        assert kept.meta["series_number"] == 2
