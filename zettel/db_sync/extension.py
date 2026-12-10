"""Load the sqlite-sync extension shipped with the app."""

from __future__ import annotations

import contextlib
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


def cloudsync_loaded_version(conn: sqlite3.Connection) -> str | None:
    """Return ``cloudsync_version()`` when already loaded on ``conn``, else None."""
    try:
        row = conn.execute("SELECT cloudsync_version()").fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def load_cloudsync(conn: sqlite3.Connection) -> str:
    """Load cloudsync once per connection and return ``cloudsync_version()``."""
    already = cloudsync_loaded_version(conn)
    if already is not None:
        return already
    path = extension_file()
    if not path.is_file():
        raise CloudSyncError(f"Extensao sqlite-sync ausente: {path}")
    conn.enable_load_extension(True)
    try:
        conn.load_extension(str(path))
    except sqlite3.OperationalError as exc:
        raise CloudSyncError(f"Nao foi possivel carregar {path.name}: {exc}") from exc
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.enable_load_extension(False)
    version = cloudsync_loaded_version(conn)
    if not version:
        raise CloudSyncError("cloudsync_version() nao respondeu")
    return version


def terminate_cloudsync(conn: sqlite3.Connection) -> None:
    """Release per-connection statements allocated by sqlite-sync before closing."""
    if cloudsync_loaded_version(conn) is None:
        return
    try:
        conn.execute("SELECT cloudsync_terminate()")
    except sqlite3.Error:
        return
