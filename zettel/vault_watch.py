"""Lightweight vault change detector with debounce for automatic sync-manual."""

from __future__ import annotations

import hashlib
import stat
import threading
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

_Stat = tuple[int, int]


def snapshot_vault(vault_path: Path) -> dict[str, _Stat]:
    """Return ``{rel_posix_path: (mtime_ns, size)}`` for watched Markdown notes."""
    root = Path(vault_path)
    snap: dict[str, _Stat] = {}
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


def absorb_sync_writes(
    before: dict[str, _Stat],
    after: dict[str, _Stat],
    written: set[str],
) -> dict[str, _Stat]:
    """Baseline after a sync: own writes count as clean, other edits stay pending.

    A path the sync wrote, or that did not change, takes the post-sync stat.
    A path whose stat changed and that the sync did not write is left out, so
    the next check sees it. A path that disappeared without the sync deleting
    it stays at the pre-sync stat, so the next check sees the removal.
    """
    baseline: dict[str, _Stat] = {}
    for path, file_stat in after.items():
        if path in written or before.get(path) == file_stat:
            baseline[path] = file_stat
    for path, file_stat in before.items():
        if path not in after and path not in written:
            baseline[path] = file_stat
    return baseline


def _sha256(path: Path) -> str | None:
    """SHA-256 of the file bytes. ``None`` when the file cannot be read."""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


class VaultWatcher:
    """Detect external edits in ``vault_path`` and wait for a quiet debounce window.

    The poll compares ``(mtime_ns, size)``. A stat change counts only when the
    file bytes differ from the hash stored for the baseline: a touch that keeps
    the same content updates the baseline and does not enqueue ``sync``.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._baseline: dict[str, _Stat] | None = None
        self._pending: dict[str, _Stat] | None = None
        self._changed_at: float | None = None
        self._last_check: float | None = None
        self._hashes: dict[str, str] = {}
        self._hash_stats: dict[str, _Stat] = {}

    def reset(
        self,
        vault_path: Path,
        *,
        baseline: dict[str, _Stat] | None = None,
    ) -> None:
        """Record ``baseline`` (or the current vault state) as the clean baseline.

        Hashes already taken for a baseline stat are kept. A path whose file
        still has that stat, and no hash yet, is hashed now. A file that has
        moved on from the baseline stat keeps its old hash when the hashed stat
        is the baseline, so a later check can tell a touch from an edit.
        """
        with self._lock:
            self._baseline = dict(baseline) if baseline is not None else snapshot_vault(vault_path)
            self._pending = None
            self._changed_at = None
            self._last_check = self._clock()
            self._align_hashes(vault_path)

    def note_own_writes(self, vault_path: Path, paths: set[str]) -> None:
        """Files this process just wrote are the new baseline, not an external edit."""
        with self._lock:
            if self._baseline is None:
                return
            root = Path(vault_path)
            for rel in paths:
                path = root / rel
                try:
                    file_stat = path.stat()
                except OSError:
                    self._baseline.pop(rel, None)
                    continue
                if not stat.S_ISREG(file_stat.st_mode):
                    self._baseline.pop(rel, None)
                    continue
                self._baseline[rel] = (file_stat.st_mtime_ns, file_stat.st_size)

    def mark_enqueued(self) -> None:
        """Push the debounce timer forward after enqueueing a sync job."""
        with self._lock:
            self._changed_at = self._clock()

    def check(self, vault_path: Path, *, interval: float, debounce: float) -> bool:
        """Return True when the vault content changed and stayed quiet for ``debounce``."""
        if interval <= 0:
            return False
        with self._lock:
            return self._check_locked(vault_path, interval=interval, debounce=debounce)

    def _check_locked(self, vault_path: Path, *, interval: float, debounce: float) -> bool:
        now = self._clock()
        if self._baseline is None:
            self._baseline = snapshot_vault(vault_path)
            self._pending = None
            self._changed_at = None
            self._last_check = now
            self._align_hashes(vault_path)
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
        if current == self._baseline or not self._content_changed(vault_path, current):
            self._baseline = current
            self._pending = None
            self._changed_at = None
            return False
        if current != self._pending:
            self._pending = current
            self._changed_at = now
            if debounce > 0:
                return False
        return self._changed_at is not None and (now - self._changed_at) >= debounce

    def _content_changed(self, vault_path: Path, current: dict[str, _Stat]) -> bool:
        """True when a path was added, removed, or its bytes differ from the baseline hash."""
        base = self._baseline or {}
        if set(base) != set(current):
            return True
        touches: list[tuple[str, _Stat]] = []
        root = Path(vault_path)
        for rel, current_stat in current.items():
            if base[rel] == current_stat:
                continue
            digest = _sha256(root / rel)
            previous = self._hashes.get(rel)
            if digest is None or previous is None or digest != previous:
                return True
            touches.append((rel, current_stat))
        for rel, current_stat in touches:
            self._hash_stats[rel] = current_stat
        return False

    def _align_hashes(self, vault_path: Path) -> None:
        """Keep hashes of the baseline content and fill the ones still on disk."""
        base = self._baseline or {}
        hashes: dict[str, str] = {}
        stats: dict[str, _Stat] = {}
        root = Path(vault_path)
        for rel, baseline_stat in base.items():
            if self._hash_stats.get(rel) == baseline_stat and rel in self._hashes:
                hashes[rel] = self._hashes[rel]
                stats[rel] = baseline_stat
                continue
            path = root / rel
            try:
                file_stat = path.stat()
            except OSError:
                continue
            disk = (file_stat.st_mtime_ns, file_stat.st_size)
            if disk != baseline_stat:
                continue
            digest = _sha256(path)
            if digest is None:
                continue
            hashes[rel] = digest
            stats[rel] = baseline_stat
        self._hashes = hashes
        self._hash_stats = stats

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
