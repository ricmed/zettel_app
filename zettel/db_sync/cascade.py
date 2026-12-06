"""A file deleted in Obsidian deletes the rows, and the delete travels.

The body is kept for ``sync.undelete_hours`` so ``--undelete`` can write the
file back. The marker stays until the peer acks, so a later payload does not
recreate the row. The chunk of a granular LIT stays; its concepts and ZTLs go.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from zettel.config import AppConfig
from zettel.state import StateDB
from zettel.time import now_utc_iso
from zettel.vault import compose_note


def path_blocked(db: StateDB, rel: str) -> bool:
    """True while an unacked delete still owns this vault path."""
    row = db._fetchone(
        "SELECT 1 AS hit FROM sync_tombstones WHERE path=? AND acked=0",
        (rel,),
    )
    return row is not None


def enforce_tombstones(db: StateDB) -> None:
    """Delete rows a peer tried to recreate before acknowledging the delete."""
    for row in db._fetchall("SELECT kind, item_id FROM sync_tombstones WHERE acked=0"):
        kind, item_id = row["kind"], row["item_id"]
        if kind == "note" and db.get_note(item_id):
            db.delete_note(item_id)
        elif kind == "moc" and db.get_moc(item_id):
            db.delete_mocs([item_id])
        elif kind == "source" and db.get_source(item_id):
            db.delete_source_cascade(item_id)


def ack_tombstones(db: StateDB) -> None:
    """The peer applied the delete. The marker can go; the body may already be gone."""
    db.conn.execute("UPDATE sync_tombstones SET acked=1 WHERE acked=0")
    db.conn.commit()


def expire_bodies(db: StateDB, *, hours: float, now: datetime | None = None) -> None:
    """Drop the saved text after the undelete window. The marker stays."""
    moment = now or datetime.now(UTC)
    for row in db._fetchall(
        "SELECT kind, item_id, deleted_at FROM sync_tombstones WHERE body != ''"
    ):
        deleted = datetime.fromisoformat(row["deleted_at"])
        if moment - deleted > timedelta(hours=hours):
            db.conn.execute(
                "UPDATE sync_tombstones SET body='' WHERE kind=? AND item_id=?",
                (row["kind"], row["item_id"]),
            )
    db.conn.commit()


def undelete(cfg: AppConfig, db: StateDB, *, now: datetime | None = None) -> list[str]:
    """Write back files deleted within the window and drop their markers."""
    from zettel.db_sync.files import atomic_write_text
    from zettel.retention import path_inside_vault

    expire_bodies(db, hours=cfg.sync.undelete_hours, now=now)
    restored: list[str] = []
    vault = Path(cfg.vault_path)
    rows = db._fetchall("SELECT kind, item_id, path, body FROM sync_tombstones WHERE body != ''")
    for row in rows:
        path = path_inside_vault(vault, row["path"])
        if path is None or not row["body"]:
            continue
        atomic_write_text(path, row["body"])
        db.conn.execute(
            "DELETE FROM sync_tombstones WHERE kind=? AND item_id=?",
            (row["kind"], row["item_id"]),
        )
        restored.append(row["path"])
    db.conn.commit()
    return restored


def cascade_missing(
    cfg: AppConfig, db: StateDB, *, vault: Path, seen: set[str] | None = None
) -> list[dict]:
    """Delete rows whose vault file is gone. Returns the missing descriptors."""
    from zettel.sync import _stored_file_exists

    expire_bodies(db, hours=cfg.sync.undelete_hours)
    skip = seen or set()
    missing: list[dict] = []
    for note in list(db.list_notes()):
        if note["note_id"] in skip:
            continue
        path = note.get("path") or ""
        if path and not _stored_file_exists(path, vault):
            _cascade_note(cfg, db, note["note_id"])
            missing.append(_desc("nota", note["note_id"], path, note.get("origin") or ""))
    for moc in list(db.list_mocs()):
        if moc["moc_id"] in skip:
            continue
        path = moc.get("path") or ""
        if path and not _stored_file_exists(path, vault) and db.get_moc(moc["moc_id"]):
            _cascade_moc(cfg, db, moc)
            missing.append(_desc("moc", moc["moc_id"], path, moc.get("origin") or ""))
    for chunk in db._fetchall(
        "SELECT chunk_id, literature_note_path, literature_body, source_id FROM chunks "
        "WHERE literature_note_path IS NOT NULL AND literature_note_path != ''"
    ):
        path = chunk["literature_note_path"]
        if _stored_file_exists(path, vault) or path_blocked(db, path):
            continue
        _cascade_literature(cfg, db, chunk)
        missing.append(_desc("literatura", chunk["chunk_id"], path, ""))
    for source in db._fetchall(
        "SELECT source_id, card_path, card_body, origin FROM sources "
        "WHERE card_path IS NOT NULL AND card_path != ''"
    ):
        path = source["card_path"]
        if _stored_file_exists(path, vault) or path_blocked(db, path):
            continue
        _cascade_source(cfg, db, source)
        missing.append(_desc("fonte", source["source_id"], path, source.get("origin") or ""))
    db.conn.commit()
    return missing


def _cascade_note(cfg: AppConfig, db: StateDB, note_id: str) -> None:
    note = db.get_note(note_id)
    if note is None:
        return
    if note.get("path") and path_blocked(db, note["path"]):
        return
    _remember(db, "note", note_id, note.get("path") or "", _note_text(note))
    hub = db.find_moc_by_hub_note_id(note_id)
    if hub is not None:
        _cascade_moc(cfg, db, hub)
    _strip_links(cfg, db, note_id)
    _unlink(cfg, note.get("path") or "")
    db.delete_note(note_id)


def _cascade_moc(cfg: AppConfig, db: StateDB, moc: dict) -> None:
    from zettel.moc_backrefs import clear_moc_backrefs
    from zettel.topic_index import SCOPE_MOC

    if db.get_moc(moc["moc_id"]) is None:
        return
    _remember(db, "moc", moc["moc_id"], moc.get("path") or "", _note_text(moc))
    clear_moc_backrefs(db, moc, vault=cfg.vault_path, vault_timezone=cfg.vault_timezone)
    db.delete_topic_index_scope(SCOPE_MOC, moc["moc_id"])
    _unlink(cfg, moc.get("path") or "")
    db.delete_mocs([moc["moc_id"]])


def _cascade_literature(cfg: AppConfig, db: StateDB, chunk: dict) -> None:
    path = chunk["literature_note_path"] or ""
    _remember(db, "literature", chunk["chunk_id"], path, chunk.get("literature_body") or "")
    for concept in db.get_concepts_for_chunk(chunk["chunk_id"]):
        if concept.get("note_id"):
            _cascade_note(cfg, db, concept["note_id"])
        db.conn.execute("DELETE FROM concepts WHERE concept_id=?", (concept["concept_id"],))
    db.conn.commit()


def _cascade_source(cfg: AppConfig, db: StateDB, source: dict) -> None:
    source_id = source["source_id"]
    _remember(db, "source", source_id, source.get("card_path") or "", source.get("card_body") or "")
    for note in db._fetchall("SELECT note_id FROM notes WHERE source_id=?", (source_id,)):
        _cascade_note(cfg, db, note["note_id"])
    for chunk in db._fetchall(
        "SELECT chunk_id, literature_note_path, literature_body FROM chunks WHERE source_id=?",
        (source_id,),
    ):
        lit = chunk["literature_note_path"] or ""
        if lit:
            _remember(db, "literature", chunk["chunk_id"], lit, chunk.get("literature_body") or "")
            _unlink(cfg, lit)
    db.delete_source_cascade(source_id)


def _unlink(cfg: AppConfig, stored: str) -> None:
    from zettel.retention import path_inside_vault

    if not stored:
        return
    file = path_inside_vault(Path(cfg.vault_path), stored)
    if file is not None and file.is_file():
        file.unlink()


def _remember(db: StateDB, kind: str, item_id: str, path: str, body: str) -> None:
    db.conn.execute(
        """INSERT INTO sync_tombstones (kind, item_id, path, body, deleted_at, acked)
           VALUES (?, ?, ?, ?, ?, 0)
           ON CONFLICT(kind, item_id) DO NOTHING""",
        (kind, item_id, path, body or "", now_utc_iso()),
    )
    db.conn.commit()


def _note_text(row: dict) -> str:
    raw_meta = row.get("frontmatter_json") or "{}"
    try:
        import json

        meta = json.loads(raw_meta)
    except json.JSONDecodeError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return compose_note(meta, row.get("body") or "")


def _strip_links(cfg: AppConfig, db: StateDB, note_id: str) -> None:
    """Remove wikilinks that point at ``note_id`` from the other notes' bodies."""
    from zettel.retention import path_inside_vault

    for note in db.list_notes():
        if note["note_id"] == note_id:
            continue
        body = note.get("body") or ""
        if note_id not in body:
            continue
        cleaned = _without_link(body, note_id)
        if cleaned == body:
            continue
        db.conn.execute(
            "UPDATE notes SET body=?, updated_at=? WHERE note_id=?",
            (cleaned, now_utc_iso(), note["note_id"]),
        )
        path = path_inside_vault(Path(cfg.vault_path), note.get("path") or "")
        if path is not None and path.is_file():
            text = path.read_text(encoding="utf-8")
            path.write_text(_without_link(text, note_id), encoding="utf-8", newline="\n")
    db.conn.commit()


def _without_link(text: str, note_id: str) -> str:
    return re.sub(
        r"\[\[[^\]]*" + re.escape(note_id) + r"[^\]]*\]\]",
        "",
        text,
    )


def _desc(kind: str, item_id: str, path: str, origin: str) -> dict:
    return {"kind": kind, "id": item_id, "path": path, "origin": origin, "pruned": True}
