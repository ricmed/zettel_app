"""The rest of the vault, by hash. Notes and images have their own path.

``vault_files`` carries the path and the SHA-256. The bytes live under
``cache_path/sync-blobs/`` and move through ``GET`` and ``POST /sync/blob``.
``graph.json`` is included. ``workspace.json``, ``workspace-mobile.json`` and
``.obsidian/cache`` are not.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen

from zettel.config import AppConfig
from zettel.retention import path_inside_vault, vault_relative
from zettel.state import StateDB
from zettel.sync_epoch import ensure_sync_identity
from zettel.vault import is_sync_artifact

_SHA = re.compile(r"^[0-9a-f]{64}$")
_SKIP_NAMES = frozenset({"workspace.json", "workspace-mobile.json"})
_SKIP_DIRS = frozenset({"cache", ".stversions", ".stfolder", ".trash"})
_CANVAS_ROOTS = (
    "00_Inbox",
    "10_Sources",
    "20_Literature",
    "30_Permanent",
    "40_MOCs",
    "50_Projetos",
    "99_Templates",
)


def blob_path(cfg: AppConfig, digest: str) -> Path:
    return Path(cfg.cache_path) / "sync-blobs" / digest


def iter_vault_files(vault: Path) -> list[Path]:
    """Files that travel by hash, in stable order."""
    found: list[Path] = []
    for top in ("00_Inbox", "99_Templates"):
        found.extend(_files_under(vault / top))
    found.extend(_files_under(vault / ".claude" / "skills"))
    obsidian = vault / ".obsidian"
    if obsidian.is_dir():
        for path in _files_under(obsidian):
            if path.name in _SKIP_NAMES:
                continue
            if path.suffix.lower() != ".json":
                continue
            found.append(path)
    for top in _CANVAS_ROOTS:
        root = vault / top
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.canvas")):
            if path.is_file() and not _skipped(path, vault):
                found.append(path)
    return sorted(set(found))


def _vault_prefix(vault: Path) -> str:
    return f"{vault.resolve().as_posix()}::"


def blob_stat_key(vault: Path, rel: str) -> str:
    return f"{_vault_prefix(vault)}{rel}"


def load_blob_stats(db: StateDB, vault: Path) -> dict[str, tuple[str, int, int]]:
    """Return cached ``{rel_path: (sha256, mtime_ns, size)}`` scoped to ``vault``."""
    prefix = _vault_prefix(vault)
    offset = len(prefix)
    out: dict[str, tuple[str, int, int]] = {}
    for row in db._fetchall("SELECT path, sha256, mtime_ns, size FROM sync_blob_stats"):
        key = row["path"]
        if key.startswith(prefix):
            out[key[offset:]] = (row["sha256"], int(row["mtime_ns"]), int(row["size"]))
    return out


def upsert_blob_stat(
    db: StateDB, vault: Path, rel: str, digest: str, stat_result: os.stat_result
) -> None:
    """Record ``(sha256, mtime_ns, size)`` scoped to ``vault`` (caller commits)."""
    db.conn.execute(
        """INSERT INTO sync_blob_stats (path, sha256, mtime_ns, size)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(path) DO UPDATE SET
             sha256=excluded.sha256,
             mtime_ns=excluded.mtime_ns,
             size=excluded.size""",
        (blob_stat_key(vault, rel), digest, stat_result.st_mtime_ns, stat_result.st_size),
    )


def delete_blob_stat(db: StateDB, vault: Path, rel: str) -> None:
    db.conn.execute("DELETE FROM sync_blob_stats WHERE path=?", (blob_stat_key(vault, rel),))


def capture_vault_files(cfg: AppConfig, db: StateDB) -> None:
    """Hash the included files and remember bytes the next push can send."""
    vault = Path(cfg.vault_path)
    known = {
        row["path"]: row["sha256"] for row in db._fetchall("SELECT path, sha256 FROM vault_files")
    }
    stats = load_blob_stats(db, vault)
    seen: set[str] = set()
    changed = False
    for path in iter_vault_files(vault):
        rel = vault_relative(path)
        seen.add(rel)
        try:
            st = path.stat()
        except OSError:
            continue
        cached = stats.get(rel)
        if (
            cached is not None
            and cached[1] == st.st_mtime_ns
            and cached[2] == st.st_size
            and blob_path(cfg, cached[0]).is_file()
        ):
            digest = cached[0]
        else:
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            _store_blob(cfg, digest, data)
            upsert_blob_stat(db, vault, rel, digest, st)
            changed = True
        if known.get(rel) != digest:
            db.conn.execute(
                """INSERT INTO vault_files (path, sha256) VALUES (?, ?)
                   ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256""",
                (rel, digest),
            )
            changed = True
    for rel in known:
        if rel not in seen and _managed(rel):
            db.conn.execute("DELETE FROM vault_files WHERE path=?", (rel,))
            delete_blob_stat(db, vault, rel)
            changed = True
    if changed:
        db.conn.commit()


def materialize_vault_files(cfg: AppConfig, db: StateDB) -> set[str]:
    """Write files whose blob is already local, and remove paths the peer deleted.

    Returns the vault-relative paths this call wrote or removed.
    """
    from zettel.db_sync.files import atomic_write_bytes

    vault = Path(cfg.vault_path)
    written: set[str] = set()
    wanted = {
        row["path"]: row["sha256"] for row in db._fetchall("SELECT path, sha256 FROM vault_files")
    }
    stats = load_blob_stats(db, vault)
    stats_changed = False
    for rel, digest in wanted.items():
        dest = path_inside_vault(vault, rel)
        blob = blob_path(cfg, digest)
        if dest is None or not blob.is_file():
            continue
        if dest.is_file():
            try:
                st = dest.stat()
            except OSError:
                st = None
            cached = stats.get(rel)
            if (
                st is not None
                and cached is not None
                and cached[0] == digest
                and cached[1] == st.st_mtime_ns
                and cached[2] == st.st_size
            ):
                continue
            if hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
                if st is not None:
                    upsert_blob_stat(db, vault, rel, digest, st)
                    stats_changed = True
                continue
        atomic_write_bytes(dest, blob.read_bytes())
        try:
            upsert_blob_stat(db, vault, rel, digest, dest.stat())
            stats_changed = True
        except OSError:
            pass
        written.add(rel)
    for path in iter_vault_files(vault):
        rel = vault_relative(path)
        if rel not in wanted and path.is_file():
            path.unlink()
            if rel in stats:
                delete_blob_stat(db, vault, rel)
                stats_changed = True
            written.add(rel)
    if stats_changed:
        db.conn.commit()
    return written


def _mark_published_blob(db: StateDB, upstream: str, epoch: str, digest: str) -> None:
    db.conn.execute(
        """INSERT OR IGNORE INTO sync_published_blobs (upstream_url, sync_epoch, sha256)
           VALUES (?, ?, ?)""",
        (upstream, epoch, digest),
    )
    db.conn.commit()


def publish_blobs(cfg: AppConfig, db: StateDB, *, opener=urlopen) -> str | None:
    """Upload bytes the hub does not have yet. ``None`` when there is nothing to say."""
    upstream = _upstream(cfg)
    if upstream is None:
        return None
    from zettel.web.security import sync_token

    token = sync_token()
    _device, epoch = ensure_sync_identity(db)
    already = {
        row["sha256"]
        for row in db._fetchall(
            "SELECT sha256 FROM sync_published_blobs WHERE upstream_url=? AND sync_epoch=?",
            (upstream, epoch),
        )
    }
    for row in db._fetchall("SELECT DISTINCT sha256 FROM vault_files"):
        digest = row["sha256"]
        if digest in already:
            continue
        blob = blob_path(cfg, digest)
        if not blob.is_file():
            continue
        request = Request(  # noqa: S310
            f"{upstream}/sync/blob/{digest}",
            data=blob.read_bytes(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/octet-stream",
            },
            method="POST",
        )
        try:
            with opener(request, timeout=60) as response:
                status = getattr(response, "status", 200)
                response.read()
        except OSError as exc:
            return f"hub indisponivel ({exc})"
        if status not in (200, 204):
            return f"hub respondeu {status}"
        _mark_published_blob(db, upstream, epoch, digest)
        already.add(digest)
    return None


def fetch_blobs(cfg: AppConfig, db: StateDB, *, opener=urlopen) -> str | None:
    """Download blobs this side is missing. A network error is reported, not raised."""
    upstream = _upstream(cfg)
    if upstream is None:
        return None
    from zettel.web.security import sync_token

    token = sync_token()
    _device, epoch = ensure_sync_identity(db)
    for row in db._fetchall("SELECT DISTINCT sha256 FROM vault_files"):
        digest = row["sha256"]
        if not _SHA.match(digest) or blob_path(cfg, digest).is_file():
            continue
        request = Request(  # noqa: S310
            f"{upstream}/sync/blob/{digest}",
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        try:
            with opener(request, timeout=60) as response:
                status = getattr(response, "status", 200)
                data = response.read()
        except OSError as exc:
            return f"hub indisponivel ({exc})"
        if status != 200:
            return f"hub respondeu {status}"
        _store_blob(cfg, digest, data)
        _mark_published_blob(db, upstream, epoch, digest)
    return None


def store_blob_bytes(cfg: AppConfig, digest: str, data: bytes) -> bool:
    """Keep ``data`` when it really is ``digest``. Returns False on a mismatch."""
    if not _SHA.match(digest) or hashlib.sha256(data).hexdigest() != digest:
        return False
    _store_blob(cfg, digest, data)
    return True


def read_blob(cfg: AppConfig, digest: str) -> bytes | None:
    if not _SHA.match(digest):
        return None
    path = blob_path(cfg, digest)
    if not path.is_file():
        return None
    return path.read_bytes()


def _store_blob(cfg: AppConfig, digest: str, data: bytes) -> None:
    path = blob_path(cfg, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_bytes(data)


def _upstream(cfg: AppConfig) -> str | None:
    upstream = (cfg.sync.upstream_url or "").strip().rstrip("/")
    if cfg.sync.role != "replica" or not upstream.startswith(("http://", "https://")):
        return None
    return upstream


def _managed(rel: str) -> bool:
    """True when this path is one the hash channel owns, so a missing file is a delete."""
    name = Path(rel).name
    if name in _SKIP_NAMES:
        return False
    parts = Path(rel).parts
    if not parts or _SKIP_DIRS.intersection(parts):
        return False
    if parts[0] in {"00_Inbox", "99_Templates"}:
        return True
    if parts[:2] == (".claude", "skills"):
        return True
    if parts[0] == ".obsidian" and name.endswith(".json"):
        return True
    return name.endswith(".canvas")


def _files_under(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and not _skipped(path, root):
            found.append(path)
    return found


def _skipped(path: Path, vault: Path) -> bool:
    if is_sync_artifact(path):
        return True
    try:
        parts = path.relative_to(vault).parts
    except ValueError:
        parts = path.parts
    return bool(_SKIP_DIRS.intersection(parts))
