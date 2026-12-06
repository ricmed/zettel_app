"""Ask the connect title rewriter for a new title of 10 existing ZTLs.

The notes are those whose stored title is exactly 100 characters, the length
the old slice produced. The same rewrite the connect uses receives the thesis
and the definition. Nothing is written to the vault, to SQLite or to Chroma.

    .venv/Scripts/python.exe scripts/probe_note_titles.py
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zettel.config import load_config
from zettel.connector.prompt import TITLE_MAX_CHARS, request_note_title
from zettel.llm import LLMUnavailableError, get_llm
from zettel.note_content import note_sections
from zettel.vault import parse_frontmatter

_SEED = 20261205
_SAMPLE = 10


class _MemoryCache:
    """Cache the rewrite without touching ``state.db``."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get_cached_llm_response(self, checksum: str) -> str | None:
        return self.store.get(checksum)

    def cache_llm_response(self, checksum: str, response: str, **_meta: str) -> None:
        self.store[checksum] = response


def _titles(vault: Path) -> list[tuple[Path, str, str]]:
    found: list[tuple[Path, str, str]] = []
    folder = vault / "30_Permanent"
    for path in folder.glob("ZTL - *.md"):
        if ".sync-conflict" in path.name:
            continue
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        title = str(meta.get("title") or "").strip()
        if len(title) == TITLE_MAX_CHARS:
            found.append((path, title, body))
    return found


def _accepted(proposed: str, stored: str) -> bool:
    """A probe title has to be a new finished sentence, not the stored cut."""
    text = " ".join(proposed.split())
    if not text or len(text) > TITLE_MAX_CHARS:
        return False
    return not stored.startswith(text)


def main() -> int:
    cfg = load_config()
    rows = _titles(Path(cfg.vault_path))
    if len(rows) < _SAMPLE:
        print(f"so {len(rows)} ZTL(s) com titulo de {TITLE_MAX_CHARS} caracteres")
        return 1
    sample = random.Random(_SEED).sample(rows, _SAMPLE)  # noqa: S311
    llm = get_llm(cfg, "connect")
    cache = _MemoryCache()
    failed = 0
    for index, (path, title, body) in enumerate(sample, 1):
        sections = note_sections(title, body)
        thesis = sections["thesis"]
        definition = sections["definition"]
        proposed = ""
        previous = ""
        try:
            for _attempt in range(2):
                try:
                    proposed = request_note_title(
                        cfg,
                        cache,
                        llm,
                        thesis=thesis,
                        definition=definition,
                        rejected_title=title,
                        previous_attempt=previous,
                    )
                except TypeError as exc:
                    print(f"resposta sem titulo: {exc}")
                    proposed = ""
                    continue
                if _accepted(proposed, title):
                    break
                previous = proposed
        except LLMUnavailableError as exc:
            print(f"provedor indisponivel: {exc}")
            return 1
        ok = _accepted(proposed, title)
        failed += not ok
        print(f"===== {index} {'ok' if ok else 'FALHOU'} =====")
        print(f"ARQUIVO: {path.name}")
        print(f"ANTIGO ({len(title)}): {title}")
        print(f"NOVO ({len(' '.join(proposed.split()))}): {proposed}")
        print(f"TESE: {thesis}")
        print(f"DEF: {' '.join(definition.split())[:500]}")
        print()
    print(f"{_SAMPLE - failed}/{_SAMPLE} titulos dentro do limite e sem corte")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
