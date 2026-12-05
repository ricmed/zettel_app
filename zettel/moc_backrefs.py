"""Sync MOC back-reference blocks on permanent notes."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from zettel.gardener_assign import extract_note_ids_from_moc_body
from zettel.stored_path import open_stored
from zettel.vault import (
    note_filename,
    parse_frontmatter,
    read_managed_block,
    safe_update_managed_blocks,
)

if TYPE_CHECKING:
    from zettel.state import StateDB

logger = logging.getLogger(__name__)

MOC_BACKREFS_BLOCK = "auto-moc-backrefs"


def moc_wikilink(
    moc_id: str,
    topic: str = "",
    *,
    path: str | Path | None = None,
) -> str:
    """Build a wikilink to a MOC note file on disk."""
    if path:
        stem = Path(path).stem
        if stem:
            return f"[[{stem}]]"
    slug_topic = topic or moc_id
    prefix = "HUB" if str(path or "").startswith("HUB -") else "MOC"
    return f"[[{note_filename(prefix, moc_id, slug_topic).removesuffix('.md')}]]"


def moc_link_line(
    moc_id: str,
    topic: str = "",
    *,
    path: str | Path | None = None,
) -> str:
    return f"- {moc_wikilink(moc_id, topic, path=path)}"


def _note_path_from_db(db: StateDB, note_id: str, vault: Path | None = None) -> Path | None:
    note = db.get_note(note_id)
    if not note or not note.get("path"):
        return None
    path = open_stored(note["path"], vault)
    return path if path is not None and path.is_file() else None


def _link_references_moc(line: str, moc_id: str, stem: str | None = None) -> bool:
    """A backref line points at this MOC by id or, for a MOC named by hand, by file stem."""
    return moc_id in line or bool(stem and f"[[{stem}]]" in line)


def _add_moc_link_to_note(note_path: Path, link_line: str, *, vault_timezone: str) -> bool:
    content = note_path.read_text(encoding="utf-8")
    existing = read_managed_block(content, MOC_BACKREFS_BLOCK)
    if existing and link_line.strip() in existing:
        return False
    inner = f"{existing}\n{link_line}".strip() if existing else link_line
    return safe_update_managed_blocks(
        note_path, {MOC_BACKREFS_BLOCK: inner}, vault_timezone=vault_timezone
    )


def _remove_moc_link_from_note(
    note_path: Path, moc_id: str, *, vault_timezone: str, stem: str | None = None
) -> bool:
    content = note_path.read_text(encoding="utf-8")
    existing = read_managed_block(content, MOC_BACKREFS_BLOCK)
    if not existing:
        return False
    lines = [
        line
        for line in existing.splitlines()
        if line.strip() and not _link_references_moc(line, moc_id, stem)
    ]
    return safe_update_managed_blocks(
        note_path, {MOC_BACKREFS_BLOCK: "\n".join(lines)}, vault_timezone=vault_timezone
    )


def sync_moc_backrefs(
    db: StateDB,
    moc_id: str,
    moc_topic: str,
    moc_path: Path | str,
    *,
    vault_timezone: str = "America/Sao_Paulo",
    vault: Path | None = None,
    previous_body: str | None = None,
    new_body: str | None = None,
) -> list[Path]:
    """Update permanent-note backref blocks after a MOC is written or changed.

    Returns the note files that were written.
    """
    path = Path(moc_path)
    if new_body is None:
        if not path.is_file():
            return []
        _, new_body = parse_frontmatter(path.read_text(encoding="utf-8"))

    new_ids = extract_note_ids_from_moc_body(new_body or "")
    old_ids = extract_note_ids_from_moc_body(previous_body or "") if previous_body else set()
    link_line = moc_link_line(moc_id, moc_topic, path=path)
    written: list[Path] = []

    for note_id in old_ids - new_ids:
        note_path = _note_path_from_db(db, note_id, vault)
        if note_path and _remove_moc_link_from_note(
            note_path, moc_id, vault_timezone=vault_timezone, stem=path.stem
        ):
            written.append(note_path)

    for note_id in new_ids - old_ids:
        note_path = _note_path_from_db(db, note_id, vault)
        if note_path and _add_moc_link_to_note(note_path, link_line, vault_timezone=vault_timezone):
            written.append(note_path)

    _sync_moc_topic_index(db, moc_id, new_ids)
    return written


def _sync_moc_topic_index(db: StateDB, moc_id: str, note_ids: set[str]) -> None:
    """Refresh the MOC's topic-index lookup rows (SQLite only, ADR-036).

    Hung off the backref sync because that is the one function every MOC write
    already goes through (taxonomy pipeline, hub pipeline and manual sync).
    """
    from zettel.topic_index import (
        SCOPE_MOC,
        sources_from_permanent_notes,
        sync_topic_index,
    )

    sync_topic_index(
        db,
        SCOPE_MOC,
        moc_id,
        sources_from_permanent_notes(db, sorted(note_ids)),
    )


def clear_moc_backrefs(
    db: StateDB,
    moc: dict,
    *,
    vault: Path | None = None,
    vault_timezone: str = "America/Sao_Paulo",
) -> None:
    """Remove this MOC from all permanent notes that referenced it."""
    body = moc.get("body") or ""
    if not body and moc.get("path"):
        moc_path = open_stored(moc["path"], vault) or Path(moc["path"])
        if moc_path.is_file():
            _, body = parse_frontmatter(moc_path.read_text(encoding="utf-8"))

    moc_id = moc.get("moc_id", "")
    if not moc_id:
        return

    stem = Path(moc["path"]).stem if moc.get("path") else None
    for note_id in extract_note_ids_from_moc_body(body):
        note_path = _note_path_from_db(db, note_id, vault)
        if note_path:
            _remove_moc_link_from_note(note_path, moc_id, vault_timezone=vault_timezone, stem=stem)

    from zettel.topic_index import SCOPE_MOC

    db.delete_topic_index_scope(SCOPE_MOC, moc_id)
