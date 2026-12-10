"""Score the no-vector gold sheet. Refuses to run while any label is missing."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zettel.evals.novector_gold import load_sheet, missing_labels, score_retrieval


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheet", type=Path, required=True)
    parser.add_argument(
        "--retrieved",
        type=Path,
        required=True,
        help="JSON objeto pergunta -> lista de note_id, na ordem devolvida",
    )
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    rows = load_sheet(args.sheet)
    if missing_labels(rows):
        print("rotulos ausentes: a planilha ainda nao foi rotulada por uma pessoa")
        return 2
    retrieved = json.loads(args.retrieved.read_text(encoding="utf-8"))
    report = score_retrieval(rows, retrieved, k=args.k)
    print(
        f"n={int(report['n'])} recall@{args.k}={report['recall_at_k']:.3f} mrr={report['mrr']:.3f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
