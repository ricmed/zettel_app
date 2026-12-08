"""Restore mints a new epoch. The device id stays."""

from __future__ import annotations

from zettel.state import StateDB
from zettel.sync_epoch import ensure_sync_identity, rotate_sync_epoch


def test_rotate_replaces_the_epoch_and_keeps_the_device(tmp_path):
    db = StateDB(tmp_path / "state.db")
    device, epoch = ensure_sync_identity(db)
    again_device, again_epoch = ensure_sync_identity(db)
    assert again_device == device and again_epoch == epoch
    rotated = rotate_sync_epoch(db)
    assert rotated != epoch
    assert ensure_sync_identity(db) == (device, rotated)
    db.close()
