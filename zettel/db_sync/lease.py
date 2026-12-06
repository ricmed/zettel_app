"""Hub lease for the LLM queues. The table stays on the hub and is not replicated.

A replica whose hub does not answer runs the phase without a lease. Two connects
that both reach the hub do not both receive the same concept id.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.request import Request, urlopen

from zettel.config import AppConfig
from zettel.state import StateDB
from zettel.sync_epoch import ensure_sync_identity

logger = logging.getLogger(__name__)

PHASES = ("extract", "connect", "garden", "summarize")
# One row so two gardens do not both rewrite the MOCs.
GARDEN_PHASE = "__phase__"
MAX_IDS = 10000


class LeaseError(ValueError):
    """The request cannot be stored. The route turns this into HTTP 400."""


def grant_lease(
    db: StateDB,
    phase: str,
    ids: list[str],
    holder: str,
    *,
    ttl_seconds: float,
    now: datetime | None = None,
) -> tuple[list[str], str]:
    """Give ``holder`` the free ids. The same holder renews. Returns ``(ids, expires_at)``."""
    _check(phase, ids, holder)
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        raise LeaseError("o relogio do lease precisa de fuso")
    expires = (moment + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")
    current = moment.isoformat(timespec="seconds")
    unique = list(dict.fromkeys(ids))
    granted: list[str] = []
    db.conn.commit()
    try:
        db.conn.execute("BEGIN IMMEDIATE")
        db.conn.execute("DELETE FROM sync_leases WHERE expires_at <= ?", (current,))
        for item_id in unique:
            row = db.conn.execute(
                "SELECT holder FROM sync_leases WHERE phase=? AND item_id=?",
                (phase, item_id),
            ).fetchone()
            if row is not None and row[0] != holder:
                continue
            db.conn.execute(
                """INSERT INTO sync_leases (phase, item_id, holder, expires_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(phase, item_id) DO UPDATE SET
                     expires_at=excluded.expires_at""",
                (phase, item_id, holder, expires),
            )
            granted.append(item_id)
        db.conn.commit()
    except Exception:
        db.conn.rollback()
        raise
    return granted, expires


def release_lease(db: StateDB, phase: str, ids: list[str], holder: str) -> int:
    """Drop this holder's rows. Another holder keeps theirs."""
    if phase not in PHASES or not ids:
        return 0
    cur = db.conn.executemany(
        "DELETE FROM sync_leases WHERE phase=? AND item_id=? AND holder=?",
        [(phase, item_id, holder) for item_id in ids],
    )
    db.conn.commit()
    return cur.rowcount


def take_lease(
    cfg: AppConfig,
    db: StateDB,
    phase: str,
    ids: list[str],
    *,
    opener=urlopen,
) -> list[str] | None:
    """Ids this instance may consume.

    ``None`` means there is no lease (autonomous, or the hub did not answer):
    the caller keeps the whole queue. A list is the granted subset.
    """
    if cfg.sync.role == "autonomous":
        return None
    if not ids:
        return []
    holder = ensure_sync_identity(db)[0]
    if cfg.sync.role == "hub":
        granted, _expires = grant_lease(db, phase, ids, holder, ttl_seconds=cfg.sync.lease_seconds)
        return granted
    body = _post(cfg, phase, ids, holder, release=False, opener=opener)
    if body is None:
        return None
    return [str(item) for item in body.get("granted", [])]


def drop_lease(
    cfg: AppConfig,
    db: StateDB,
    phase: str,
    ids: list[str],
    *,
    opener=urlopen,
) -> None:
    """Release what ``take_lease`` granted. A network error leaves the TTL."""
    if cfg.sync.role == "autonomous" or not ids:
        return
    holder = ensure_sync_identity(db)[0]
    if cfg.sync.role == "hub":
        release_lease(db, phase, ids, holder)
        return
    _post(cfg, phase, ids, holder, release=True, opener=opener)


def _check(phase: str, ids: list[str], holder: str) -> None:
    if phase not in PHASES:
        raise LeaseError("fase de lease desconhecida")
    if not holder.strip():
        raise LeaseError("holder vazio")
    if len(ids) > MAX_IDS:
        raise LeaseError("lease com ids demais")


def _post(
    cfg: AppConfig,
    phase: str,
    ids: list[str],
    holder: str,
    *,
    release: bool,
    opener,
) -> dict | None:
    upstream = (cfg.sync.upstream_url or "").strip().rstrip("/")
    if not upstream.startswith(("http://", "https://")):
        logger.warning("Lease sem upstream; a fase segue sem reserva")
        return None
    from zettel.web.security import sync_token

    payload = json.dumps(
        {"phase": phase, "ids": ids, "holder": holder, "release": release}
    ).encode()
    request = Request(  # noqa: S310
        f"{upstream}/sync/lease",
        data=payload,
        headers={
            "Authorization": f"Bearer {sync_token()}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with opener(request, timeout=30) as response:
            status = getattr(response, "status", 200)
            raw = response.read()
    except OSError as exc:
        logger.warning("Hub de lease indisponivel (%s); a fase segue sem reserva", exc)
        return None
    if status != 200:
        logger.warning("Hub de lease respondeu %s; a fase segue sem reserva", status)
        return None
    try:
        body = json.loads(raw.decode() or "{}")
    except json.JSONDecodeError:
        return None
    return body if isinstance(body, dict) else None
