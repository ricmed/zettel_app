"""Histórico do chat. Uma instância, uma pessoa, duas tabelas."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def ensure_thread(conn) -> str:
    row = conn.execute("SELECT thread_id FROM chat_threads LIMIT 1").fetchone()
    if row is not None:
        return str(row["thread_id"])
    thread_id = uuid4().hex
    conn.execute(
        "INSERT INTO chat_threads (thread_id, created_at) VALUES (?, ?)",
        (thread_id, _now()),
    )
    conn.commit()
    return thread_id


def add_message(
    conn,
    thread_id: str,
    *,
    role: str,
    body: str = "",
    tool_name: str | None = None,
    arguments: dict[str, Any] | None = None,
    status: str = "done",
) -> int:
    cur = conn.execute(
        "INSERT INTO chat_messages "
        "(thread_id, role, body, tool_name, arguments_json, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            thread_id,
            role,
            body or "",
            tool_name,
            None if arguments is None else json.dumps(arguments, ensure_ascii=False),
            status,
            _now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_messages(conn, thread_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM chat_messages WHERE thread_id=? ORDER BY message_id",
        (thread_id,),
    ).fetchall()
    return [_row(row) for row in rows]


def get_message(conn, message_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM chat_messages WHERE message_id=?",
        (message_id,),
    ).fetchone()
    return _row(row) if row else None


def claim_pending(conn, message_id: int) -> dict | None:
    """Uma confirmação só. O segundo POST encontra a linha fora de pending."""
    cur = conn.execute(
        "UPDATE chat_messages SET status='running' WHERE message_id=? AND status='pending'",
        (message_id,),
    )
    conn.commit()
    if cur.rowcount != 1:
        return None
    return get_message(conn, message_id)


def settle(conn, message_id: int, *, status: str, body: str) -> None:
    conn.execute(
        "UPDATE chat_messages SET status=?, body=? WHERE message_id=?",
        (status, body, message_id),
    )
    conn.commit()


def cancel(conn, message_id: int) -> bool:
    cur = conn.execute(
        "UPDATE chat_messages SET status='cancelled', body='Cancelado.' "
        "WHERE message_id=? AND status='pending'",
        (message_id,),
    )
    conn.commit()
    return cur.rowcount == 1


def _row(row) -> dict:
    item = dict(row)
    raw = item.get("arguments_json")
    item["arguments"] = json.loads(raw) if raw else {}
    return item
