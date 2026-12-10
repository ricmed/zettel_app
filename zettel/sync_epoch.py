"""Epoch of one database (ADR-072).

``run_id`` stays local. ``sync_epoch`` is the generation of the whole database.
``restore`` and ``init --reset`` mint a new one. ``db-sync --from-hub`` installs
the hub's database and keeps that epoch.
"""

from __future__ import annotations

from ulid import ULID

from zettel.state import StateDB

EPOCH_KEY = "sync_epoch"
DEVICE_KEY = "device_id"


def meta_get(db: StateDB, key: str) -> str | None:
    row = db._fetchone("SELECT value FROM app_meta WHERE key=?", (key,))
    return row["value"] if row else None


def meta_set(db: StateDB, key: str, value: str) -> None:
    db.conn.execute(
        "INSERT INTO app_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    db.conn.commit()


def ensure_sync_identity(db: StateDB) -> tuple[str, str]:
    """Return ``(device_id, sync_epoch)``, creating either key once."""
    device = meta_get(db, DEVICE_KEY)
    epoch = meta_get(db, EPOCH_KEY)
    if not device:
        device = str(ULID())
        meta_set(db, DEVICE_KEY, device)
    if not epoch:
        epoch = str(ULID())
        meta_set(db, EPOCH_KEY, epoch)
    return device, epoch


def rotate_sync_epoch(db: StateDB) -> str:
    """Mint a new epoch. The database that does this is the new source of truth."""
    ensure_sync_identity(db)
    epoch = str(ULID())
    meta_set(db, EPOCH_KEY, epoch)
    return epoch
