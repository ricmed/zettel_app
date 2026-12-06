"""Load the sqlite-sync extension shipped with the app."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parents[1] / "resources" / "cloudsync"


class CloudSyncError(RuntimeError):
    """The extension is missing or SQLite refused to load it."""


def extension_file() -> Path:
    """Platform binary, or ``ZETTEL_CLOUDSYNC_EXTENSION`` when set."""
    override = os.environ.get("ZETTEL_CLOUDSYNC_EXTENSION")
    if override:
        return Path(override)
    name = "cloudsync.dll" if sys.platform == "win32" else "cloudsync.so"
    return _PACKAGE / name


def load_cloudsync(conn: sqlite3.Connection) -> str:
    """Load cloudsync and return ``cloudsync_version()``."""
    path = extension_file()
    if not path.is_file():
        raise CloudSyncError(f"Extensao sqlite-sync ausente: {path}")
    conn.enable_load_extension(True)
    try:
        conn.load_extension(str(path))
    except sqlite3.OperationalError as exc:
        raise CloudSyncError(f"Nao foi possivel carregar {path.name}: {exc}") from exc
    row = conn.execute("SELECT cloudsync_version()").fetchone()
    if row is None or not row[0]:
        raise CloudSyncError("cloudsync_version() nao respondeu")
    return str(row[0])
