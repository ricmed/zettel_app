"""Search without a query vector: vocabulary, cache and the provisional floor."""

from __future__ import annotations

from zettel.config import AppConfig
from zettel.retrieval import Retriever
from zettel.state import StateDB

from tests.fakes import FakeVectorIndex, calls_to


def test_vocabulary_survives_when_the_query_vector_is_down(tmp_path):
    db = StateDB(tmp_path / "state.db")
    db.upsert_note("n1", "@S", "/p/n1.md", "Outra", body="uma nota sem o termo")
    db.replace_topic_index_terms(
        "moc",
        "m1",
        [
            {
                "term": "zetteltermo",
                "term_folded": "zetteltermo",
                "target": "n1",
                "note_id": "n1",
            }
        ],
    )
    idx = FakeVectorIndex(fail_on={"query_similar_notes": (1, ConnectionError("sem rede"))})
    result = Retriever(AppConfig(), db, idx).search_notes("zetteltermo", expand_graph=False)
    assert [hit.note_id for hit in result.hits] == ["n1"]
    assert result.hits[0].origin == "vocabulary"
    assert result.hits[0].passed_floor
    db.close()


def test_a_cached_query_vector_is_used_when_the_provider_is_down(tmp_path):
    db = StateDB(tmp_path / "state.db")
    db.upsert_note("n2", "@S", "/p/n2.md", "Grafo", body="conhecimento")
    idx = FakeVectorIndex(
        notes={"n2": 0.1},
        fail_on={"query_similar_notes": (1, ConnectionError("sem rede"))},
    )
    retriever = Retriever(AppConfig(), db, idx)
    retriever.remember_query_vector("grafo", [0.2, 0.4])
    result = retriever.search_notes("grafo", expand_graph=False)
    assert "n2" in [hit.note_id for hit in result.hits]
    assert calls_to(idx, "query_similar_notes_by_vector")
    db.close()


def test_similar_to_note_uses_the_stored_vector(tmp_path):
    from zettel.state.embeddings import pack_f32

    db = StateDB(tmp_path / "state.db")
    db.upsert_note("n1", "@S", "/p/n1.md", "Origem", body="origem")
    db.upsert_note("n2", "@S", "/p/n2.md", "Vizinha", body="vizinha")
    db.upsert_embedding(
        "permanent_notes",
        "n1",
        "hash",
        "openai",
        "text-embedding-3-small",
        2,
        pack_f32([1.0, 0.0]),
    )
    idx = FakeVectorIndex(notes={"n2": 0.1})
    result = Retriever(AppConfig(), db, idx).similar_to_note("n1")
    assert [hit.note_id for hit in result.hits] == ["n2"]
    assert calls_to(idx, "query_similar_notes_by_vector")
    db.close()


def test_title_channel_does_not_return_a_body_only_match(tmp_path):
    db = StateDB(tmp_path / "state.db")
    if not db.fts_enabled:
        db.close()
        return
    db.upsert_note("n1", "@S", "/p/n1.md", "Sazonalidade", body="outro assunto")
    db.upsert_note("n2", "@S", "/p/n2.md", "Outra nota", body="sazonalidade no corpo")
    ids = {row["note_id"] for row in db.search_note_titles_fts("sazonalidade")}
    assert ids == {"n1"}
    db.close()


def test_novector_floor_is_its_own_object():
    cfg = AppConfig()
    assert cfg.retrieval.novector_floor is not cfg.retrieval.relevance_floor
    assert cfg.retrieval.novector_floor.min_vector_similarity == 0.20
