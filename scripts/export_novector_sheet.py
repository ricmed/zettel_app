"""Write the unlabeled sheet for search without a query vector.

Questions may come from note titles (``--from-db``). The label column stays empty.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zettel.evals.novector_gold import write_sheet


def questions_from_titles(db_path: Path, limit: int) -> list[str]:
    from zettel.state import StateDB

    db = StateDB(db_path)
    try:
        notes = db._fetchall(
            "SELECT title FROM notes WHERE title IS NOT NULL AND title != '' "
            "ORDER BY note_id LIMIT ?",
            (limit,),
        )
    finally:
        db.close()
    return [row["title"] for row in notes]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--from-db", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=249)
    args = parser.parse_args()
    questions = questions_from_titles(args.from_db, args.limit) if args.from_db else []
    write_sheet(args.out, questions)
    print(f"planilha sem rotulos: {args.out} ({len(questions)} perguntas)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
