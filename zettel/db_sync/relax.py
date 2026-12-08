"""Let a peer row land when its timestamp is NULL.

sqlite-sync applies a column as it arrived. ``notes.updated_at`` is NOT NULL
and has no default, so one NULL from the other instance aborts the whole
payload. The column becomes nullable, the payload is applied again, and a
missing timestamp is filled from ``created_at`` or from now.
"""

from __future__ import annotations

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
    indexes = [
        row[0]
        for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table,),
        )
    ]
    defs = [_column_sql(row) for row in info]
    cols = ", ".join(f'"{row[1]}"' for row in info)
    fresh = f"{table}__sync"
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(f'CREATE TABLE "{fresh}" ({", ".join(defs)})')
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


def _column_sql(row: tuple) -> str:
    name, declared, not_null, default, primary = row[1], row[2], row[3], row[4], row[5]
    if name in _TIMESTAMPS:
        not_null = 0
    parts = [f'"{name}"', declared or "TEXT"]
    if primary:
        parts.append("PRIMARY KEY")
    elif not_null:
        parts.append("NOT NULL")
    if default is not None:
        parts.append(f"DEFAULT {default}")
    return " ".join(parts)
