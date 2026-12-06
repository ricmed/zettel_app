"""Gold sheet for search without a query vector. Labels stay empty until a person writes them."""

from __future__ import annotations

import csv
from pathlib import Path

COLUMNS = ("question", "relevant_note_ids")


def write_sheet(path: Path, questions: list[str]) -> None:
    """Write questions and an empty label column. Never fills a relevance judgment."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for question in questions:
            writer.writerow({"question": question, "relevant_note_ids": ""})


def load_sheet(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def missing_labels(rows: list[dict[str, str]]) -> bool:
    if not rows:
        return True
    return any(not (row.get("relevant_note_ids") or "").strip() for row in rows)


def score_retrieval(
    rows: list[dict[str, str]],
    retrieved: dict[str, list[str]],
    *,
    k: int = 5,
) -> dict[str, float]:
    """Recall@k (a hit if any relevant id is in the top k) and MRR. Labels required."""
    if missing_labels(rows):
        raise ValueError("rotulos ausentes")
    reciprocal = 0.0
    hits = 0
    for row in rows:
        relevant = {
            item.strip()
            for item in row["relevant_note_ids"].replace(";", " ").split()
            if item.strip()
        }
        ranking = retrieved.get(row["question"], [])[:k]
        if relevant & set(ranking):
            hits += 1
        rank = next(
            (index for index, note_id in enumerate(ranking, start=1) if note_id in relevant), None
        )
        if rank is not None:
            reciprocal += 1.0 / rank
    n = len(rows)
    return {"n": float(n), "recall_at_k": hits / n, "mrr": reciprocal / n}
