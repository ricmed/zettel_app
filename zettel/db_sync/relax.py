"""Let a peer row land when its timestamp is NULL.

sqlite-sync applies a column as it arrived. ``notes.updated_at`` is NOT NULL
and has no default, so one NULL from the other instance aborts the whole
payload. The column becomes nullable, the payload is applied again, and a
missing timestamp is filled from ``created_at`` or from now. The rest of the
original ``CREATE TABLE`` (keys, foreign keys, other ``NOT NULL`` columns)
stays as it was.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime

_TIMESTAMPS = frozenset({"created_at", "updated_at"})


def relax_timestamps(conn: sqlite3.Connection, table: str) -> bool:
    """Drop NOT NULL on ``created_at`` and ``updated_at``. False when already open."""
    info = list(conn.execute(f'PRAGMA table_info("{table}")'))
    if not info:
        return False
    if not any(row[1] in _TIMESTAMPS and row[3] for row in info):
        return False
    original = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if original is None or not original[0]:
        return False
    indexes = [
        row[0]
        for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table,),
        )
    ]
    cols = ", ".join(f'"{row[1]}"' for row in info)
    fresh = f"{table}__sync"
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(_rewrite_create(original[0], fresh))
    conn.execute(f'INSERT INTO "{fresh}" ({cols}) SELECT {cols} FROM "{table}"')
    conn.execute(f'DROP TABLE "{table}"')
    conn.execute(f'ALTER TABLE "{fresh}" RENAME TO "{table}"')
    for sql in indexes:
        conn.execute(sql)
    conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    conn.commit()
    return True


def fill_blank_timestamps(conn: sqlite3.Connection, tables: tuple[str, ...]) -> None:
    """Give a NULL ``created_at`` / ``updated_at`` a value after the payload landed."""
    now = datetime.now(UTC).isoformat()
    present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in tables:
        if table not in present:
            continue
        info = list(conn.execute(f'PRAGMA table_info("{table}")'))
        nullable = {row[1] for row in info if row[1] in _TIMESTAMPS and not row[3]}
        if "updated_at" in nullable:
            expr = "COALESCE(created_at, ?)" if "created_at" in {row[1] for row in info} else "?"
            conn.execute(
                f'UPDATE "{table}" SET updated_at = {expr} WHERE updated_at IS NULL',
                (now,),
            )
        if "created_at" in nullable:
            conn.execute(
                f'UPDATE "{table}" SET created_at = COALESCE(updated_at, ?) '
                "WHERE created_at IS NULL",
                (now,),
            )
    conn.commit()


def _rewrite_create(sql: str, new_name: str) -> str:
    """Same ``CREATE TABLE``, with timestamp columns allowed to be NULL."""
    open_paren = sql.find("(")
    if open_paren < 0:
        raise ValueError(sql)
    prefix = re.sub(
        r"(CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)(?:\"[^\"]+\"|\[[^\]]+\]|`[^`]+`|\w+)",
        rf'\1"{new_name}"',
        sql[:open_paren],
        count=1,
        flags=re.IGNORECASE,
    )
    items, suffix = _split_top(sql[open_paren + 1 :])
    return prefix + "(" + ",".join(_relax_item(item) for item in items) + suffix


def _split_top(body: str) -> tuple[list[str], str]:
    items: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    for index, char in enumerate(body):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "'\"`":
            quote = char
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                items.append(body[start:index])
                return items, body[index:]
            depth -= 1
        elif char == "," and depth == 0:
            items.append(body[start:index])
            start = index + 1
    raise ValueError(body)


def _relax_item(item: str) -> str:
    match = re.match(r'\s*(?:"([^"]+)"|\[([^\]]+)\]|`([^`]+)`|(\w+))', item)
    if match is None:
        return item
    name = next(group for group in match.groups() if group)
    if name not in _TIMESTAMPS:
        return item
    return re.sub(r"\bNOT\s+NULL\b", "", item, count=1, flags=re.IGNORECASE)
