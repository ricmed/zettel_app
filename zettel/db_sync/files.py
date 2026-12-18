"""Materialize note files and images after a sqlite-sync exchange.

The row merge stays the extension's CRDT. The file on disk is a three-way
merge of the last materialized base, the current file and the text that
arrived in the row. ``sync.carry_note_bodies`` gates this. While it is off,
Syncthing still owns the vault files. Images travel by hash in ``asset_blobs``
and land in ``90_Assets/`` under the content-addressed name.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from pathlib import Path

from zettel.config import AppConfig
from zettel.hashing import short_hash
from zettel.retention import path_inside_vault, vault_relative
from zettel.state import StateDB
from zettel.vault import MalformedFrontmatter, compose_note, parse_frontmatter_strict

_ASSET_NAME = re.compile(r"img-[0-9a-f]{16}\.[A-Za-z0-9]+$")


def capture_files(cfg: AppConfig, db: StateDB) -> None:
    """Copy the vault into the rows that the next payload will carry."""
    if not cfg.sync.carry_note_bodies:
        return
    from zettel.retention import flush

    flush(cfg, db)
    _capture_assets(cfg, db)


def materialize_files(cfg: AppConfig, db: StateDB) -> set[str]:
    """Write rows onto the vault. A local edit and a remote edit both survive.

    Returns the vault-relative paths this call wrote or removed.
    """
    if not cfg.sync.carry_note_bodies:
        return set()
    vault = Path(cfg.vault_path)
    written: set[str] = set()
    written |= _materialize_split(db, vault, "notes", "note_id", "path")
    written |= _materialize_split(db, vault, "mocs", "moc_id", "path")
    written |= _materialize_split(db, vault, "projects", "project_id", "path")
    written |= _materialize_whole(
        db,
        vault,
        "chunks",
        "chunk_id",
        "literature_note_path",
        "literature_body",
        "literature_sha",
        "UPDATE chunks SET literature_body=?, literature_note_path=?, literature_sha=? "
        "WHERE chunk_id=?",
    )
    written |= _materialize_whole(
        db,
        vault,
        "sources",
        "source_id",
        "card_path",
        "card_body",
        "card_sha",
        "UPDATE sources SET card_body=?, card_path=?, card_sha=? WHERE source_id=?",
    )
    written |= _materialize_whole(
        db,
        vault,
        "sources",
        "source_id",
        "lit_path",
        "lit_body",
        "lit_sha",
        "UPDATE sources SET lit_body=?, lit_path=?, lit_sha=? WHERE source_id=?",
    )
    written |= _materialize_assets(cfg, db)
    return written


def merge_text(base: str | None, local: str | None, remote: str) -> str:
    """Three-way merge. Frontmatter keys first, then body lines.

    A missing file is an empty local side. A missing base merges the two
    texts against an empty ancestor.
    """
    if local is None:
        return remote
    if base is None:
        base = local if local == remote else ""
        if local == remote:
            return local
    if local == base:
        return remote
    if remote in (base, local):
        return local
    try:
        base_meta, base_body = parse_frontmatter_strict(base)
        local_meta, local_body = parse_frontmatter_strict(local)
        remote_meta, remote_body = parse_frontmatter_strict(remote)
    except MalformedFrontmatter:
        from zettel.vault import unwrap_sync_conflict_blocks

        merged = _join(merge_lines(_lines(base), _lines(local), _lines(remote)))
        return unwrap_sync_conflict_blocks(merged)
    meta = merge_maps(base_meta, local_meta, remote_meta)
    body = _join(merge_lines(_lines(base_body), _lines(local_body), _lines(remote_body)))
    from zettel.vault import unwrap_sync_conflict_blocks

    body = unwrap_sync_conflict_blocks(body)
    if not meta:
        return body
    return compose_note(meta, body)


def merge_lines(base: list[str], local: list[str], remote: list[str]) -> list[str]:
    """Line merge. A line edited on only one side is kept. Both sides stay on a clash."""
    if local == base:
        return list(remote)
    if remote in (base, local):
        return list(local)
    return _stitch(base, _hunks(base, local), _hunks(base, remote))


def merge_maps(base: dict, local: dict, remote: dict) -> dict:
    """Key-wise three-way merge. A clash keeps the local value and records the remote one."""
    merged: dict = {}
    for key in (
        list(base)
        + [key for key in local if key not in base]
        + [key for key in remote if key not in base and key not in local]
    ):
        b = base.get(key, _MISSING)
        left = local.get(key, _MISSING)
        right = remote.get(key, _MISSING)
        if left == right:
            if left is not _MISSING:
                merged[key] = left
            continue
        if left == b:
            if right is not _MISSING:
                merged[key] = right
            continue
        if right == b:
            if left is not _MISSING:
                merged[key] = left
            continue
        if isinstance(left, dict) and isinstance(right, dict) and isinstance(b, dict):
            merged[key] = merge_maps(b, left, right)
            continue
        merged[key] = left
        merged[f"{key}__remoto"] = None if right is _MISSING else right
    return merged


class _Missing:
    pass


_MISSING = _Missing()


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 with LF, then replace the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".zettel-tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".zettel-tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def asset_relpath(checksum: str, ext: str) -> str:
    """Same name ``zettel.assets`` writes: ``90_Assets/img-<16 hex><ext>``."""
    suffix = ext if ext.startswith(".") else f".{ext}"
    return f"90_Assets/img-{short_hash(checksum, 16)}{suffix}"


def _capture_assets(cfg: AppConfig, db: StateDB) -> None:
    from zettel.db_sync.blobs import load_blob_stats, upsert_blob_stat

    vault = Path(cfg.vault_path)
    rows = db._fetchall("SELECT path, image_checksum FROM assets")
    have_blobs = {
        row["image_checksum"] for row in db._fetchall("SELECT image_checksum FROM asset_blobs")
    }
    stats = load_blob_stats(db, vault)
    changed = False

    def ingest(stored: str, *, asset_checksum: str | None) -> None:
        nonlocal changed
        path = path_inside_vault(vault, stored)
        if path is None or not path.is_file():
            return
        try:
            st = path.stat()
        except OSError:
            return
        norm_rel = vault_relative(path)
        cached = stats.get(norm_rel)
        if (
            cached is not None
            and cached[1] == st.st_mtime_ns
            and cached[2] == st.st_size
            and cached[0] in have_blobs
            and (asset_checksum is None or cached[0] == asset_checksum)
        ):
            return
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        ext = path.suffix or ".bin"
        if digest not in have_blobs:
            db.conn.execute(
                """INSERT OR IGNORE INTO asset_blobs (image_checksum, content, ext)
                   VALUES (?, ?, ?)""",
                (digest, data, ext),
            )
            have_blobs.add(digest)
            changed = True
        if asset_checksum is not None and digest != asset_checksum:
            db.conn.execute(
                "UPDATE assets SET image_checksum=? WHERE image_checksum=?",
                (digest, asset_checksum),
            )
            changed = True
        upsert_blob_stat(db, vault, norm_rel, digest, st)
        stats[norm_rel] = (digest, st.st_mtime_ns, st.st_size)
        changed = True

    for row in rows:
        ingest(row["path"] or "", asset_checksum=row["image_checksum"])
    for row in db._fetchall(
        "SELECT cover FROM sources WHERE cover IS NOT NULL AND trim(cover) != ''"
    ):
        ingest(row["cover"], asset_checksum=None)
    if changed:
        db.conn.commit()


def _materialize_assets(cfg: AppConfig, db: StateDB) -> set[str]:
    from zettel.db_sync.blobs import delete_blob_stat, load_blob_stats, upsert_blob_stat

    # Copy figures and shelf covers into ``asset_blobs`` before the delete pass.
    # That pass removes every ``img-*`` the table does not name. A cover is not
    # an ``assets`` row, and the first sync often finds the table empty.
    _capture_assets(cfg, db)
    vault = Path(cfg.vault_path)
    kept: set[Path] = set()
    written: set[str] = set()
    stats = load_blob_stats(db, vault)
    stats_changed = False
    for row in db._fetchall("SELECT image_checksum, ext FROM asset_blobs"):
        checksum = row["image_checksum"]
        rel = asset_relpath(checksum, row["ext"] or ".bin")
        path = path_inside_vault(vault, rel)
        if path is None:
            continue
        kept.add(path)
        if path.is_file():
            try:
                st = path.stat()
            except OSError:
                st = None
            cached = stats.get(rel)
            if (
                st is not None
                and cached is not None
                and cached[0] == checksum
                and cached[1] == st.st_mtime_ns
                and cached[2] == st.st_size
            ):
                continue
            if hashlib.sha256(path.read_bytes()).hexdigest() == checksum:
                if st is not None:
                    upsert_blob_stat(db, vault, rel, checksum, st)
                    stats_changed = True
                continue
        blob_row = db._fetchone(
            "SELECT content FROM asset_blobs WHERE image_checksum=?",
            (checksum,),
        )
        if blob_row is None:
            continue
        atomic_write_bytes(path, bytes(blob_row["content"]))
        try:
            upsert_blob_stat(db, vault, rel, checksum, path.stat())
            stats_changed = True
        except OSError:
            pass
        written.add(rel)
    folder = vault / "90_Assets"
    if folder.is_dir():
        for path in folder.iterdir():
            if path.is_file() and _ASSET_NAME.match(path.name) and path not in kept:
                path.unlink()
                rel = path.relative_to(vault).as_posix()
                if rel in stats:
                    delete_blob_stat(db, vault, rel)
                    stats_changed = True
                written.add(rel)
    if stats_changed:
        db.conn.commit()
    return written


def _materialize_split(
    db: StateDB, vault: Path, table: str, id_col: str, path_col: str
) -> set[str]:
    rows = db._fetchall(
        f"SELECT {id_col}, {path_col}, file_checksum FROM {table} WHERE {path_col} IS NOT NULL"
    )
    written: set[str] = set()
    for row in rows:
        rel = row[path_col] or ""
        path = path_inside_vault(vault, rel)
        if path is None:
            continue
        if _row_is_quiet(db, path, rel, row["file_checksum"]):
            continue
        full = db._fetchone(
            f"SELECT body, frontmatter_json FROM {table} WHERE {id_col}=?",
            (row[id_col],),
        )
        if full is None:
            continue
        try:
            meta = json.loads(full["frontmatter_json"] or "{}")
        except json.JSONDecodeError:
            continue
        if not isinstance(meta, dict):
            continue
        received = compose_note(meta, full["body"] or "")
        merged, wrote = _apply(db, path, rel, received)
        if wrote:
            written.add(rel)
        if merged is None:
            continue
        digest = hashlib.sha256(merged.encode("utf-8")).hexdigest()
        if merged != received:
            try:
                new_meta, body = parse_frontmatter_strict(merged)
            except MalformedFrontmatter:
                continue
            db.conn.execute(
                f"UPDATE {table} SET body=?, frontmatter_json=?, file_checksum=? WHERE {id_col}=?",
                (body, json.dumps(new_meta, ensure_ascii=False), digest, row[id_col]),
            )
        elif row["file_checksum"] != digest:
            db.conn.execute(
                f"UPDATE {table} SET file_checksum=? WHERE {id_col}=?",
                (digest, row[id_col]),
            )
    db.conn.commit()
    return written


def _materialize_whole(
    db: StateDB,
    vault: Path,
    table: str,
    id_col: str,
    path_col: str,
    text_col: str,
    hash_col: str,
    update_sql: str,
) -> set[str]:
    rows = db._fetchall(
        f"SELECT {id_col}, {path_col}, {hash_col} FROM {table} "
        f"WHERE {path_col} IS NOT NULL AND {text_col} IS NOT NULL"
    )
    written: set[str] = set()
    for row in rows:
        rel = row[path_col] or ""
        path = path_inside_vault(vault, rel)
        if path is None:
            continue
        if _row_is_quiet(db, path, rel, row[hash_col]):
            continue
        full = db._fetchone(
            f"SELECT {text_col} AS body_text FROM {table} WHERE {id_col}=?",
            (row[id_col],),
        )
        if full is None or full["body_text"] is None:
            continue
        received = full["body_text"]
        merged, wrote = _apply(db, path, rel, received)
        if wrote:
            written.add(rel)
        if merged is None:
            continue
        digest = hashlib.sha256(merged.encode("utf-8")).hexdigest()
        if merged != received:
            db.conn.execute(update_sql, (merged, vault_relative(path), digest, row[id_col]))
        elif row[hash_col] != digest:
            db.conn.execute(
                f"UPDATE {table} SET {hash_col}=? WHERE {id_col}=?",
                (digest, row[id_col]),
            )
    db.conn.commit()
    return written


def stat_matches(db: StateDB, path: Path, rel: str) -> bool:
    """True when the file's mtime and size still match the last recorded read."""
    try:
        st = path.stat()
    except OSError:
        return False
    row = db._fetchone(
        "SELECT mtime_ns, size FROM sync_file_bases WHERE path=?",
        (rel,),
    )
    if row is None or row["mtime_ns"] is None or row["size"] is None:
        return False
    return row["mtime_ns"] == st.st_mtime_ns and row["size"] == st.st_size


def _base_sha(db: StateDB, rel: str) -> str | None:
    row = db._fetchone("SELECT base_sha FROM sync_file_bases WHERE path=?", (rel,))
    return row["base_sha"] if row else None


def _row_is_quiet(db: StateDB, path: Path, rel: str, checksum: str | None) -> bool:
    """The row hash is the last merge base and the file stat has not moved."""
    if not checksum:
        return False
    return checksum == _base_sha(db, rel) and stat_matches(db, path, rel)


def unchanged_text(db: StateDB, path: Path, rel: str) -> str | None:
    """The stored file text when ``mtime_ns`` and size still match. Otherwise None."""
    try:
        st = path.stat()
    except OSError:
        return None
    row = db._fetchone(
        "SELECT base_text, mtime_ns, size FROM sync_file_bases WHERE path=?",
        (rel,),
    )
    if row is None or row["mtime_ns"] is None or row["size"] is None:
        return None
    if row["mtime_ns"] == st.st_mtime_ns and row["size"] == st.st_size:
        return row["base_text"]
    return None


def remember_base(db: StateDB, rel: str, text: str, path: Path) -> None:
    """Store the merge base and the stat that makes the next quiet pass skip the read."""
    try:
        st = path.stat()
    except OSError:
        return
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    current = db._fetchone(
        "SELECT base_sha, mtime_ns, size FROM sync_file_bases WHERE path=?",
        (rel,),
    )
    if (
        current is not None
        and current["base_sha"] == digest
        and current["mtime_ns"] == st.st_mtime_ns
        and current["size"] == st.st_size
    ):
        return
    db.conn.execute(
        """INSERT INTO sync_file_bases (path, base_text, base_sha, mtime_ns, size)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(path) DO UPDATE SET
             base_text=excluded.base_text,
             base_sha=excluded.base_sha,
             mtime_ns=excluded.mtime_ns,
             size=excluded.size""",
        (rel, text, digest, st.st_mtime_ns, st.st_size),
    )
    db.conn.commit()


def _apply(db: StateDB, path: Path, rel: str, received: str) -> tuple[str | None, bool]:
    from zettel.db_sync.cascade import path_blocked

    if path_blocked(db, rel):
        return None, False
    cached = unchanged_text(db, path, rel) if path.is_file() else None
    if cached is not None:
        local: str | None = cached
        base: str | None = cached
    else:
        local = path.read_text(encoding="utf-8") if path.is_file() else None
        base_row = db._fetchone("SELECT base_text FROM sync_file_bases WHERE path=?", (rel,))
        base = base_row["base_text"] if base_row else None
    merged = merge_text(base, local, received)
    wrote = local != merged
    if wrote:
        atomic_write_text(path, merged)
        remember_base(db, rel, merged, path)
        return merged, True
    if cached is None and local is not None:
        remember_base(db, rel, local, path)
    return merged, False


def _lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized:
        return []
    return normalized.splitlines(keepends=True)


def _join(lines: list[str]) -> str:
    return "".join(lines)


def _hunks(base: list[str], other: list[str]) -> list[tuple[int, int, list[str]]]:
    hunks = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=base, b=other).get_opcodes():
        if tag != "equal":
            hunks.append((i1, i2, list(other[j1:j2])))
    return hunks


def _stitch(
    base: list[str],
    left: list[tuple[int, int, list[str]]],
    right: list[tuple[int, int, list[str]]],
) -> list[str]:
    out: list[str] = []
    pos = 0
    i = j = 0
    while i < len(left) or j < len(right):
        take_left = j >= len(right) or (i < len(left) and left[i][0] <= right[j][0])
        if take_left:
            start, end, text = left[i]
            i += 1
            other = right
            other_index = j
            side = "L"
        else:
            start, end, text = right[j]
            j += 1
            other = left
            other_index = i
            side = "R"
        if start < pos:
            continue
        out.extend(base[pos:start])
        clash = _overlap(other, other_index, start, end)
        if clash is None:
            out.extend(_with_newline(text))
            pos = end
            continue
        _ostart, oend, otext = clash
        if side == "L":
            j += 1
            local, remote = text, otext
        else:
            i += 1
            local, remote = otext, text
        if local == remote:
            out.extend(_with_newline(local))
        else:
            out.extend(_conflict(local, remote))
        pos = max(end, oend)
    out.extend(base[pos:])
    return out


def _overlap(hunks, index, start, end):
    if index >= len(hunks):
        return None
    ostart, oend, text = hunks[index]
    if ostart < end and start < oend:
        return ostart, oend, text
    if ostart == start:
        return ostart, oend, text
    return None


def _with_newline(lines: list[str]) -> list[str]:
    if not lines:
        return []
    if lines[-1].endswith("\n"):
        return lines
    return [*lines[:-1], lines[-1] + "\n"]


def _conflict(local: list[str], remote: list[str]) -> list[str]:
    return [
        "<<<<<<< local\n",
        *_with_newline(local),
        "=======\n",
        *_with_newline(remote),
        ">>>>>>> remoto\n",
    ]
