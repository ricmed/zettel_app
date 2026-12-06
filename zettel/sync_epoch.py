"""Epoch and snapshot adoption between instances (ADR-072).

``run_id`` stays local. ``sync_epoch`` is the generation of the whole database.
Restore and ``init --reset`` mint a new one. ``db-sync --seed-from`` copies the
other side's snapshot, epoch included, and does not rebase.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.request import urlopen

from ulid import ULID

from zettel.config import AppConfig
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


def export_snapshot(db: StateDB, dest: Path) -> None:
    """Consistent copy of ``state.db``, embeddings included, via ``conn.backup``."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    target = sqlite3.connect(dest)
    try:
        target.execute("PRAGMA journal_mode=DELETE")
        db.conn.backup(target)
        target.commit()
    finally:
        target.close()


def _download(url: str, dest: Path) -> None:
    if not url.startswith(("http://", "https://")):
        raise ValueError("O snapshot remoto precisa de uma URL http ou https.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Scheme checked above. file: is rejected before this call.
    with urlopen(url, timeout=60) as response, dest.open("wb") as handle:  # noqa: S310
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            handle.write(chunk)


def resolve_snapshot(source: str, work: Path) -> Path:
    """A local file, or an ``http(s)`` URL downloaded into ``work``."""
    if source.startswith(("http://", "https://")):
        target = work / "seed.db"
        _download(source, target)
        return target
    path = Path(source)
    if not path.is_file():
        raise FileNotFoundError(f"Snapshot nao encontrado: {path}")
    return path


def _replace_database(dest: Path, snapshot: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        path = dest if not suffix else dest.with_name(dest.name + suffix)
        if path.exists():
            path.unlink()
    src = sqlite3.connect(snapshot)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()


def _rebuild_chroma(cfg: AppConfig, db: StateDB) -> str | None:
    """Rebuild Chroma from the ``embeddings`` rows. None when the index cannot open."""
    from zettel.index import VectorIndex, index_kwargs
    from zettel.rebuild import run_reindex

    try:
        idx = VectorIndex(**index_kwargs(cfg))
    except Exception as exc:
        return f"Chroma nao reconstruido ({type(exc).__name__}: {exc})"
    try:
        idx.attach_state(db)
        run_reindex(cfg, db, idx, force=True)
    finally:
        idx.close()
    return None


def adopt_snapshot(
    cfg: AppConfig, source: str | Path, *, work: Path | None = None
) -> tuple[str, str | None]:
    """Replace this database with ``source`` and keep that epoch.

    Returns ``(sync_epoch, chroma_warning)``. The caller must not hold
    ``state.db`` open. Chroma is rebuilt from the vectors in the snapshot.
    When the index cannot open, the database is still adopted and the warning
    explains why the Chroma was left as it was.
    """
    snapshot = resolve_snapshot(str(source), work or Path(cfg.cache_path))
    _replace_database(Path(cfg.state_db_path), snapshot)
    db = StateDB(cfg.state_db_path)
    try:
        _device, epoch = ensure_sync_identity(db)
        return epoch, _rebuild_chroma(cfg, db)
    finally:
        db.close()
