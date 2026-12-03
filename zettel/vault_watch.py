"""Lightweight vault change detector with debounce for automatic sync-manual."""

from __future__ import annotations

import stat
import time
from collections.abc import Callable
from pathlib import Path

from zettel.vault import is_sync_artifact

WATCHED_DIRS: tuple[tuple[str, bool], ...] = (
    ("10_Sources", False),
    ("20_Literature", True),
    ("30_Permanent", False),
    ("40_MOCs", False),
    ("50_Projetos", False),
)


def snapshot_vault(vault_path: Path) -> dict[str, tuple[int, int]]:
    """Return ``{rel_posix_path: (mtime_ns, size)}`` for watched Markdown notes."""
    root = Path(vault_path)
    snap: dict[str, tuple[int, int]] = {}
    for subdir, recursive in WATCHED_DIRS:
        folder = root / subdir
        if not folder.is_dir():
            continue
        pattern = "**/*.md" if recursive else "*.md"
        for path in folder.glob(pattern):
            name = path.name
            if name.startswith(".") or is_sync_artifact(path):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            snap[path.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    return snap


class VaultWatcher:
    """Detect external edits in ``vault_path`` and wait for a quiet debounce window."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._baseline: dict[str, tuple[int, int]] | None = None
        self._pending: dict[str, tuple[int, int]] | None = None
        self._changed_at: float | None = None
        self._last_check: float | None = None

    def reset(
        self,
        vault_path: Path,
        *,
        baseline: dict[str, tuple[int, int]] | None = None,
    ) -> None:
        """Record ``baseline`` (or the current vault state) as the clean baseline."""
        self._baseline = dict(baseline) if baseline is not None else snapshot_vault(vault_path)
        self._pending = None
        self._changed_at = None
        self._last_check = self._clock()

    def mark_enqueued(self) -> None:
        """Push the debounce timer forward after enqueueing a sync job."""
        self._changed_at = self._clock()

    def check(self, vault_path: Path, *, interval: float, debounce: float) -> bool:
        """Return True when the vault changed and stayed quiet for ``debounce`` seconds."""
        if interval <= 0:
            return False
        now = self._clock()
        if self._baseline is None:
            self.reset(vault_path)
            return False
        debounce_due = self._changed_at is not None and (now - self._changed_at) >= debounce
        if (
            self._last_check is not None
            and (now - self._last_check) < interval
            and not debounce_due
        ):
            return False

        self._last_check = now
        current = snapshot_vault(vault_path)
        if current == self._baseline:
            self._pending = None
            self._changed_at = None
            return False
        if current != self._pending:
            self._pending = current
            self._changed_at = now
            if debounce > 0:
                return False
        return self._changed_at is not None and (now - self._changed_at) >= debounce

    def next_wait(
        self,
        *,
        interval: float,
        debounce: float,
        default: float,
        retry_wait: float = 2.0,
    ) -> float:
        """How long the idle worker should sleep before the next poll or debounce check."""
        if interval <= 0:
            return default
        now = self._clock()
        wait = min(default, interval)
        if self._last_check is not None:
            wait = min(wait, max(0.05, interval - (now - self._last_check)))
        if self._changed_at is not None:
            remaining = debounce - (now - self._changed_at)
            if remaining <= 0:
                return min(wait, max(0.05, retry_wait))
            wait = min(wait, max(0.05, remaining))
        return wait
