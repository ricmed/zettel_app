"""Tests for bibliographic metadata (ABNT) inference, formatting, and harvest integration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from zettel.bibliography import (
    BibliographicMetadata,
    _merge_biblio,
    enrich_with_llm,
    form_fields_from_metadata,
    format_abnt,
    format_authors_abnt,
    frontmatter_biblio_fields,
    infer_from_file_metadata,
    invert_author_name,
    is_complete,
    metadata_from_manual_seed,
    missing_required,
    required_fields,
    required_filled_only_by_llm,
)
from zettel.config import AppConfig, HarvestConfig
from zettel.harvester import resolve_bibliography as _resolve_bibliography
from zettel.harvester.pipeline import HarvestDeclined, _process_file
from zettel.state import StateDB
from zettel.vault import build_source_note, compose_note, parse_frontmatter

from tests.fakes import FakeVectorIndex

# ── Author / required fields ───────────────────────────────────────────


def test_invert_author_name():
    assert invert_author_name("João Silva Santos") == "SANTOS, João Silva"
    assert invert_author_name("Platão") == "PLATÃO"


def test_format_authors_abnt_et_al():
    authors = ["A Um", "B Dois", "C Tres", "D Quatro"]
    assert format_authors_abnt(authors) == "UM, A et al."


def test_required_fields_livro():
    assert "place" in required_fields("livro")
    assert "publisher" in required_fields("livro")
    assert missing_required(BibliographicMetadata(document_type="livro", title="T")) == [
        "authors",
        "place",
        "publisher",
        "year",
    ]


def test_is_complete_requires_confidence_and_fields():
    meta = BibliographicMetadata(
        document_type="livro",
        confidence=0.9,
        authors=["Ada Lovelace"],
        title="Notas",
        place="Londres",
        publisher="Murray",
        year=1843,
    )
    assert is_complete(meta, 0.7)
    meta.confidence = 0.2
    assert not is_complete(meta, 0.7)


# ── ABNT formatters ────────────────────────────────────────────────────


def test_format_abnt_livro():
    meta = BibliographicMetadata(
        document_type="livro",
        authors=["Karl Marx"],
        title="O Capital",
        subtitle="Critica da economia politica",
        edition="2",
        place="Sao Paulo",
        publisher="Boitempo",
        year=2013,
        translator="Rubens Enderle",
    )
    ref = format_abnt(meta)
    assert ref.startswith("MARX, Karl.")
    assert "O Capital: Critica da economia politica." in ref
    assert "Traducao: Rubens Enderle." in ref
    assert "Rubens Enderle. 2. ed. Sao Paulo: Boitempo, 2013." in ref
    assert ".." not in ref


@pytest.mark.parametrize(
    ("edition", "expected"),
    [
        ("2", "2. ed. "),
        ("2 ed", "2. ed. "),
        ("2. ed.", "2. ed. "),
        ("2ª edição", "2. ed. "),
        ("3rd edition", "3. ed. "),
        ("ed. rev. e ampl.", "ed. rev. e ampl. "),
        # ABNT practice names the edition only from the second on.
        ("1", ""),
        ("1. ed.", ""),
        ("1st edition", ""),
    ],
)
def test_edition_is_written_the_abnt_way_with_one_period(edition, expected):
    meta = BibliographicMetadata(
        document_type="livro", authors=["Ana Lima"], title="Obra", edition=edition, year=2020
    )
    assert format_abnt(meta) == f"LIMA, Ana. Obra. {expected}2020."


def test_a_chapter_leaves_out_the_first_edition_too():
    meta = BibliographicMetadata(
        document_type="capitulo_livro",
        chapter_authors=["Ana Lima"],
        chapter_title="Risco",
        book_title="Finanças",
        edition="1",
        year=2020,
    )
    assert format_abnt(meta) == "LIMA, Ana. Risco. In: Finanças. 2020."


def test_an_author_list_ending_in_a_period_gets_no_second_one():
    """An initial (``Bijan M. D.``) or ``et al.`` already closes the element."""
    initials = BibliographicMetadata(
        document_type="livro",
        authors=["Terence M. Yhip", "Bijan M. D. Alagheband"],
        title="The Practice of Lending",
        year=2020,
    )
    assert format_abnt(initials).startswith(
        "YHIP, Terence M.; ALAGHEBAND, Bijan M. D. The Practice of Lending. 2020."
    )
    many = BibliographicMetadata(
        document_type="relatorio",
        authors=["Ana Lima", "Bia Souza", "Caio Reis", "Davi Melo"],
        title="Relatório anual?",
        year=2021,
    )
    assert format_abnt(many) == "LIMA, Ana et al. Relatório anual? 2021."


def test_a_journal_title_keeps_its_ellipsis():
    meta = BibliographicMetadata(
        document_type="artigo_periodico",
        authors=["Ana Lima"],
        title="Crédito... e risco",
        journal="Revista",
        year=2019,
    )
    assert "Crédito... e risco." in format_abnt(meta)


def test_metadata_from_manual_seed_does_not_guess_document_type():
    meta = metadata_from_manual_seed(
        title="O Capital",
        authors=["Karl Marx"],
        year=2013,
    )
    assert meta.document_type is None
    assert form_fields_from_metadata(meta)["abnt_reference"] == ""


def test_metadata_from_manual_seed_formats_livro_for_the_form():
    meta = metadata_from_manual_seed(
        title="O Capital",
        authors=["Karl Marx"],
        year=2013,
        document_type="livro",
        place="Sao Paulo",
        publisher="Boitempo",
    )
    payload = form_fields_from_metadata(meta)
    assert payload["abnt_reference"].startswith("MARX, Karl.")
    assert "Sao Paulo: Boitempo, 2013." in payload["abnt_reference"]
    assert payload["publisher"] == "Boitempo"
    assert payload["place"] == "Sao Paulo"


def test_merge_biblio_prefer_seed_keeps_user_fields():
    seed = BibliographicMetadata(
        document_type="livro",
        title="O Capital",
        publisher="Boitempo",
    )
    llm_meta = BibliographicMetadata(
        document_type="artigo_periodico",
        publisher="Outra",
        place="Sao Paulo",
    )
    merged = _merge_biblio(seed, llm_meta, prefer_seed=True)
    assert merged.document_type == "livro"
    assert merged.publisher == "Boitempo"
    assert merged.place == "Sao Paulo"


def test_format_abnt_artigo_periodico():
    meta = BibliographicMetadata(
        document_type="artigo_periodico",
        authors=["Ana Silva", "Bruno Costa"],
        title="Aprendizado profundo em saude",
        journal="Revista Brasileira de IA",
        place="Rio de Janeiro",
        volume="12",
        issue="3",
        pages="45-60",
        year=2021,
        doi="10.1234/rbia.2021",
    )
    ref = format_abnt(meta)
    assert "SILVA, Ana; COSTA, Bruno." in ref
    assert "Revista Brasileira de IA," in ref
    assert "v. 12" in ref
    assert "n. 3" in ref
    assert "p. 45-60" in ref
    assert "2021." in ref
    assert "DOI: 10.1234/rbia.2021." in ref


def test_format_abnt_artigo_internet():
    meta = BibliographicMetadata(
        document_type="artigo_internet",
        authors=["Carla Dias"],
        title="Guia de Zettelkasten",
        site_name="Blog Notas",
        year=2024,
        url="https://example.com/zk",
        accessed_at="2024-06-15",
    )
    ref = format_abnt(meta)
    assert "DIAS, Carla." in ref
    assert "Disponivel em: https://example.com/zk." in ref
    assert "Acesso em: 15 jun. 2024." in ref


def test_format_abnt_material_curso():
    meta = BibliographicMetadata(
        document_type="material_curso",
        authors=["Prof. Lima"],
        title="Slides aula 3",
        institution="USP",
        course="Ciencia da Computacao",
        discipline="IA",
        place="Sao Paulo",
        year=2023,
    )
    ref = format_abnt(meta)
    assert "LIMA, Prof." in ref or "LIMA, Prof" in ref
    assert "IA — Ciencia da Computacao." in ref
    assert "USP, Sao Paulo," in ref


def test_format_abnt_tese():
    meta = BibliographicMetadata(
        document_type="tese",
        authors=["Maria Souza"],
        title="Grafos de conhecimento",
        year=2020,
        institution="UNICAMP",
        place="Campinas",
        degree="Tese (Doutorado)",
        advisor="Joao Pedro",
    )
    ref = format_abnt(meta)
    assert "SOUZA, Maria." in ref
    assert "Tese (Doutorado)" in ref
    assert "UNICAMP" in ref
    assert "Orientacao: Joao Pedro." in ref


# ── Heuristics ─────────────────────────────────────────────────────────


def test_infer_tese_from_keywords():
    meta = infer_from_file_metadata(
        {"title": "Estudo X", "authors": ["A B"], "year": 2019},
        "Esta tese (doutorado) analisa o fenomeno Y.",
        "estudo.pdf",
    )
    assert meta.document_type == "tese"
    assert meta.title == "Estudo X"


def test_infer_artigo_internet_from_url():
    meta = infer_from_file_metadata(
        {"title": "Post", "authors": []},
        "Veja em https://site.org/artigo mais detalhes.",
        "post.html.md",
    )
    assert meta.document_type == "artigo_internet"
    assert meta.url and meta.url.startswith("https://")


def test_discurso_filename_is_not_course_material():
    meta = infer_from_file_metadata({}, "Texto sobre o metodo.", "Discurso do método.pdf")
    assert meta.document_type != "material_curso"
    assert meta.provenance["document_type"] == "heuristic"


def test_hipotese_filename_is_not_a_thesis():
    meta = infer_from_file_metadata({}, "um ensaio curto.", "hipótese.pdf")
    assert meta.document_type != "tese"


def test_user_frontmatter_is_not_overwritten_by_the_model(monkeypatch, tmp_path):
    cfg = AppConfig(
        vault_path=tmp_path / "vault",
        prompts_path=Path("prompts"),
        harvest=HarvestConfig(biblio_llm_enabled=True),
    )
    db = StateDB(tmp_path / "state.db")
    seed = infer_from_file_metadata(
        {
            "title": "O Capital",
            "authors": ["Karl Marx"],
            "year": 2013,
            "_user_fields": ["title", "authors", "year"],
        },
        "texto do livro",
        "capital.md",
    )
    assert seed.provenance["authors"] == "user"

    monkeypatch.setattr("zettel.bibliography.get_llm", lambda *_a, **_k: object())
    monkeypatch.setattr(
        "zettel.bibliography.call_llm",
        lambda *_a, **_k: json.dumps(
            {
                "document_type": "livro",
                "title": "Alucinado",
                "authors": ["Outra Pessoa"],
                "year": 1999,
                "place": "Sao Paulo",
                "publisher": "Boitempo",
                "confidence": 0.95,
            }
        ),
    )
    merged = enrich_with_llm(cfg, db, seed, "texto do livro", "capital.md")
    assert merged.authors == ["Karl Marx"]
    assert merged.title == "O Capital"
    assert merged.year == 2013
    assert merged.place == "Sao Paulo"
    assert merged.provenance["authors"] == "user"
    assert merged.provenance["place"] == "llm"
    db.close()


def test_infer_respects_frontmatter_document_type():
    meta = infer_from_file_metadata(
        {
            "title": "Cap 1",
            "authors": ["X Y"],
            "year": 2010,
            "document_type": "capitulo_livro",
            "place": "SP",
            "publisher": "Ed",
        },
        "texto qualquer",
        "cap.md",
    )
    assert meta.document_type == "capitulo_livro"
    assert meta.confidence >= 0.85
    assert meta.place == "SP"


# ── Vault frontmatter ──────────────────────────────────────────────────


def test_build_source_note_includes_abnt_and_fields():
    meta, body = build_source_note(
        "@Marx2013Capital",
        "Marx2013Capital",
        "O Capital",
        ["Karl Marx"],
        2013,
        "/inbox/x.pdf",
        "pdf",
        "abc",
        document_type="livro",
        biblio_fields={
            "place": "Sao Paulo",
            "publisher": "Boitempo",
            "edition": "2. ed.",
        },
        abnt_reference="MARX, Karl. O Capital. 2. ed. Sao Paulo: Boitempo, 2013.",
    )
    assert meta["document_type"] == "livro"
    assert meta["citekey"] == "Marx2013Capital"
    assert meta["place"] == "Sao Paulo"
    assert meta["publisher"] == "Boitempo"
    assert "abnt_reference" in meta
    assert "## Referencia ABNT" in body
    assert "Boitempo" in body

    content = compose_note(meta, body)
    parsed, _ = parse_frontmatter(content)
    assert parsed["abnt_reference"].startswith("MARX")
    assert parsed["edition"] == "2. ed."


def test_frontmatter_biblio_fields_omits_core():
    meta = BibliographicMetadata(
        document_type="livro",
        title="T",
        authors=["A B"],
        year=2000,
        place="SP",
        publisher="Ed",
    )
    fields = frontmatter_biblio_fields(meta)
    assert "title" not in fields
    assert "authors" not in fields
    assert fields["place"] == "SP"


# ── Non-interactive harvest path ───────────────────────────────────────


@pytest.fixture
def db(tmp_path):
    d = StateDB(tmp_path / "state.db")
    yield d
    d.close()


@pytest.fixture
def cfg(tmp_path):
    c = AppConfig(
        vault_path=tmp_path / "vault",
        harvest=HarvestConfig(biblio_llm_enabled=False, biblio_confidence_threshold=0.7),
    )
    (tmp_path / "vault" / "10_Sources").mkdir(parents=True, exist_ok=True)
    (tmp_path / "vault" / "20_Literature").mkdir(parents=True, exist_ok=True)
    return c


def test_noninteractive_refuses_a_record_filled_only_by_the_model(cfg, tmp_path):
    names = ["document_type", "authors", "title", "place", "publisher", "year"]
    meta = BibliographicMetadata(
        document_type="livro",
        confidence=0.9,
        title="T",
        authors=["A B"],
        year=2020,
        place="SP",
        publisher="Ed",
        provenance=dict.fromkeys(names, "llm"),
    )
    assert required_filled_only_by_llm(meta)
    assert is_complete(meta, cfg.harvest.biblio_confidence_threshold)
    assert (
        _resolve_bibliography(
            tmp_path / "x.pdf",
            meta,
            interactive=False,
            skip_biblio=False,
            cfg=cfg,
        )
        is None
    )
    meta.provenance = {**meta.provenance, "authors": "user"}
    assert (
        _resolve_bibliography(
            tmp_path / "x.pdf",
            meta,
            interactive=False,
            skip_biblio=False,
            cfg=cfg,
        )
        is meta
    )


def test_resolve_bibliography_noninteractive_skips_without_flag(cfg, tmp_path):
    incomplete = BibliographicMetadata(
        document_type="livro",
        confidence=0.4,
        title="T",
        authors=["A B"],
        year=2020,
    )
    result = _resolve_bibliography(
        tmp_path / "x.pdf",
        incomplete,
        interactive=False,
        skip_biblio=False,
        cfg=cfg,
    )
    assert result is None


def test_resolve_bibliography_noninteractive_allows_with_skip_biblio(cfg, tmp_path):
    incomplete = BibliographicMetadata(
        document_type="livro",
        confidence=0.4,
        title="T",
        authors=["A B"],
        year=2020,
    )
    result = _resolve_bibliography(
        tmp_path / "x.pdf",
        incomplete,
        interactive=False,
        skip_biblio=True,
        cfg=cfg,
    )
    assert result is incomplete


def test_process_file_skips_incomplete_biblio_noninteractive(db, cfg, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    path = inbox / "book.md"
    path.write_text("# Meu Livro\n\nauthor: Fulano Silva\nyear: 2020\n\nCorpo.", encoding="utf-8")
    # Without YAML frontmatter place/publisher, livro is incomplete.
    path.write_text(
        "---\ntitle: Meu Livro\nauthor: Fulano Silva\nyear: 2020\n---\n\nCorpo do livro.",
        encoding="utf-8",
    )
    idx = FakeVectorIndex()
    with pytest.raises(HarvestDeclined) as declined:
        _process_file(
            cfg,
            db,
            idx,
            path,
            run_id=db.start_run("sig"),
            interactive=False,
            skip_biblio=False,
        )
    assert declined.value.reason == "biblio_incomplete"
    assert "incompletos" in declined.value.message


def test_process_file_persists_biblio_with_complete_frontmatter(db, cfg, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    path = inbox / "book.md"
    path.write_text(
        "---\n"
        "title: O Capital\n"
        "author: Karl Marx\n"
        "year: 2013\n"
        "document_type: livro\n"
        "place: Sao Paulo\n"
        "publisher: Boitempo\n"
        "edition: 2. ed.\n"
        "---\n\n"
        "Texto do livro completo o bastante para chunking.\n",
        encoding="utf-8",
    )
    idx = FakeVectorIndex()
    sid, stats = _process_file(
        cfg,
        db,
        idx,
        path,
        run_id=db.start_run("sig"),
        interactive=False,
        skip_biblio=False,
    )
    assert sid is not None
    assert stats.get("chunks", 0) >= 1

    src = db.get_source(sid)
    assert src["document_type"] == "livro"
    assert src["abnt_reference"]
    assert "MARX" in src["abnt_reference"]
    biblio = json.loads(src["bibliography_json"])
    assert biblio["place"] == "Sao Paulo"
    assert biblio["publisher"] == "Boitempo"

    # SRC note on disk carries flat fields + abnt_reference
    src_files = list((tmp_path / "vault" / "10_Sources").glob("SRC - *.md"))
    assert len(src_files) == 1
    content = src_files[0].read_text(encoding="utf-8")
    fm, body = parse_frontmatter(content)
    assert fm["document_type"] == "livro"
    assert fm["place"] == "Sao Paulo"
    assert "abnt_reference" in fm
    assert "## Referencia ABNT" in body


def test_prepared_review_persists_edits_without_reextracting(db, cfg, tmp_path, monkeypatch):
    from zettel.hashing import file_sha256
    from zettel.paging import compute_docling_config_hash

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    path = inbox / "livro.txt"
    path.write_text("Arquivo recebido para revisão.", encoding="utf-8")
    text = "# Obra corrigida\n\n" + "Trecho da obra para indexação. " * 25
    prepared = {
        "checksum": file_sha256(path),
        "config_hash": compute_docling_config_hash(cfg),
        "text": text,
        "metadata": {"title": "Obra original"},
        "biblio": BibliographicMetadata(
            document_type="livro",
            confidence=0.9,
            title="Obra corrigida",
            authors=["Ana Silva"],
            year=2024,
            publisher="Nova Editora",
            place="Rio de Janeiro",
            subtitle="Complemento",
            isbn="978-0-123",
        ).model_dump(),
        "abnt_reference": "Referência corrigida manualmente.",
    }
    monkeypatch.setattr(
        "zettel.harvester.extract.extract_text",
        lambda *args: pytest.fail("Não deve repetir a extração"),
    )
    monkeypatch.setattr(
        "zettel.bibliography.build_bibliographic_metadata",
        lambda *args: pytest.fail("Não deve repetir o LLM bibliográfico"),
    )
    sid, stats = _process_file(
        cfg,
        db,
        FakeVectorIndex(),
        path,
        run_id=db.start_run("sig"),
        interactive=False,
        prepared=prepared,
    )
    assert sid and stats.get("chunks", 0) >= 1
    src = db.get_source(sid)
    assert src["title"] == "Obra corrigida"
    assert src["abnt_reference"] == "Referência corrigida manualmente."
    assert json.loads(src["bibliography_json"])["subtitle"] == "Complemento"
    note = next((tmp_path / "vault" / "10_Sources").glob("SRC - *.md"))
    assert "Referência corrigida manualmente." in note.read_text(encoding="utf-8")


def test_prepared_review_rejects_changed_file_before_writing(db, cfg, tmp_path):
    from zettel.hashing import file_sha256

    path = tmp_path / "obra.md"
    path.write_text("# Obra", encoding="utf-8")
    prepared = {"checksum": file_sha256(path), "text": "# Obra", "metadata": {}, "biblio": {}}
    path.write_text("# Outra obra", encoding="utf-8")
    with pytest.raises(ValueError, match="mudou após a revisão"):
        _process_file(
            cfg,
            db,
            FakeVectorIndex(),
            path,
            run_id=db.start_run("sig"),
            interactive=False,
            prepared=prepared,
        )
    assert db.list_sources() == []


def test_review_cannot_succeed_by_reusing_source_with_different_bibliography(
    db,
    cfg,
    tmp_path,
):
    from zettel.hashing import file_sha256
    from zettel.paging import compute_docling_config_hash

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    path = inbox / "livro.md"
    path.write_text(
        "---\ntitle: Obra\n"
        "author: Ana Silva\nyear: 2024\n"
        "document_type: livro\nplace: São Paulo\npublisher: Editora\n"
        "---\n\n" + "Trecho suficiente para gerar chunks. " * 4,
        encoding="utf-8",
    )
    sid, _ = _process_file(
        cfg,
        db,
        FakeVectorIndex(),
        path,
        run_id=db.start_run("sig"),
        interactive=False,
    )
    assert sid
    original = db.get_source(sid)
    prepared = {
        "checksum": file_sha256(path),
        "config_hash": compute_docling_config_hash(cfg),
        "text": "# Obra",
        "metadata": {},
        "biblio": BibliographicMetadata(
            document_type="livro",
            title="Título corrigido",
            authors=["Ana Silva"],
            year=2024,
            place="São Paulo",
            publisher="Editora",
            confidence=0.9,
        ).model_dump(),
        "abnt_reference": "Referência corrigida.",
    }
    with pytest.raises(ValueError, match="revisão não foi aplicada"):
        _process_file(
            cfg,
            db,
            FakeVectorIndex(),
            path,
            run_id=db.start_run("sig"),
            interactive=False,
            prepared=prepared,
        )
    assert db.get_source(sid)["bibliography_json"] == original["bibliography_json"]
    assert db.get_source(sid)["abnt_reference"] == original["abnt_reference"]
    duplicate = inbox / "copia.md"
    duplicate.write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="revisão não foi aplicada"):
        _process_file(
            cfg,
            db,
            FakeVectorIndex(),
            duplicate,
            run_id=db.start_run("sig"),
            interactive=False,
            prepared=prepared,
        )
    assert db.get_file(str(duplicate)) is None


def test_prepared_review_rejects_changed_extraction_configuration(db, cfg, tmp_path):
    from zettel.hashing import file_sha256
    from zettel.paging import compute_docling_config_hash

    path = tmp_path / "obra.md"
    path.write_text("# Obra", encoding="utf-8")
    prepared = {
        "checksum": file_sha256(path),
        "config_hash": compute_docling_config_hash(cfg),
        "text": "# Obra",
        "metadata": {},
        "biblio": {},
    }
    cfg.images.enabled = not cfg.images.enabled
    with pytest.raises(ValueError, match="configuração de extração mudou"):
        _process_file(
            cfg,
            db,
            FakeVectorIndex(),
            path,
            run_id=db.start_run("sig"),
            interactive=False,
            prepared=prepared,
        )
    assert db.list_sources() == []


def test_process_file_skip_biblio_persists_partial(db, cfg, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    path = inbox / "partial.md"
    path.write_text(
        "---\ntitle: Rascunho\nauthor: Alguem\nyear: 2022\n---\n\nTexto parcial sem editora.",
        encoding="utf-8",
    )
    idx = FakeVectorIndex()
    sid, _ = _process_file(
        cfg,
        db,
        idx,
        path,
        run_id=db.start_run("sig"),
        interactive=False,
        skip_biblio=True,
    )
    assert sid is not None
    src = db.get_source(sid)
    assert src["title"] == "Rascunho"
    # May lack place/publisher; still stored.
    assert src.get("bibliography_json")
