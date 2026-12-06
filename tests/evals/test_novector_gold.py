"""The no-vector gold sheet stays unlabeled until a person fills it."""

from __future__ import annotations

from zettel.evals.novector_gold import (
    load_sheet,
    missing_labels,
    score_retrieval,
    write_sheet,
)


def test_the_committed_sheet_has_no_labels():
    from pathlib import Path

    sheet = Path("evals/gold/busca-sem-vetor-planilha.csv")
    rows = load_sheet(sheet)
    assert missing_labels(rows)


def test_export_never_writes_a_relevance_label(tmp_path):
    dest = tmp_path / "planilha.csv"
    write_sheet(dest, ["o que e um grafo"])
    rows = load_sheet(dest)
    assert rows == [{"question": "o que e um grafo", "relevant_note_ids": ""}]
    assert missing_labels(rows)


def test_score_refuses_missing_labels():
    import pytest

    with pytest.raises(ValueError, match="rotulos ausentes"):
        score_retrieval(
            [{"question": "q", "relevant_note_ids": ""}],
            {"q": ["n1"]},
        )


def test_score_reports_recall_and_mrr_when_a_person_has_labeled():
    report = score_retrieval(
        [
            {"question": "a", "relevant_note_ids": "n1"},
            {"question": "b", "relevant_note_ids": "n9"},
        ],
        {"a": ["n1", "n2"], "b": ["n3", "n9"]},
        k=5,
    )
    assert report["n"] == 2
    assert report["recall_at_k"] == 1
    assert report["mrr"] == 0.75
