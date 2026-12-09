"""The rest of the vault, by hash. Notes and images have their own path.

``vault_files`` carries the path and the SHA-256. The bytes live under
``cache_path/sync-blobs/`` and move through ``GET`` and ``POST /sync/blob``.
``graph.json`` is included. ``workspace.json``, ``workspace-mobile.json`` and
``.obsidian/cache`` are not.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.request import Request, urlopen

from zettel.config import AppConfig
from zettel.retention import path_inside_vault, vault_relative
from zettel.state import StateDB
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


def capture_vault_files(cfg: AppConfig, db: StateDB) -> None:
    """Hash the included files and remember bytes the next push can send."""
    vault = Path(cfg.vault_path)
    seen: set[str] = set()
    for path in iter_vault_files(vault):
        rel = vault_relative(path)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        _store_blob(cfg, digest, data)
        db.conn.execute(
            """INSERT INTO vault_files (path, sha256) VALUES (?, ?)
               ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256""",
            (rel, digest),
        )
        seen.add(rel)
    for row in db._fetchall("SELECT path FROM vault_files"):
        if row["path"] not in seen and _managed(row["path"]):
            db.conn.execute("DELETE FROM vault_files WHERE path=?", (row["path"],))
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
    for rel, digest in wanted.items():
        dest = path_inside_vault(vault, rel)
        blob = blob_path(cfg, digest)
        if dest is None or not blob.is_file():
            continue
        data = blob.read_bytes()
        if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
            continue
        atomic_write_bytes(dest, data)
        written.add(rel)
    for path in iter_vault_files(vault):
        rel = vault_relative(path)
        if rel not in wanted and path.is_file():
            path.unlink()
            written.add(rel)
    return written


def publish_blobs(cfg: AppConfig, db: StateDB, *, opener=urlopen) -> str | None:
    """Upload bytes the hub does not have yet. ``None`` when there is nothing to say."""
    upstream = _upstream(cfg)
    if upstream is None:
        return None
    from zettel.web.security import sync_token

    token = sync_token()
    for row in db._fetchall("SELECT DISTINCT sha256 FROM vault_files"):
        digest = row["sha256"]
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
    return None


def fetch_blobs(cfg: AppConfig, db: StateDB, *, opener=urlopen) -> str | None:
    """Download blobs this side is missing. A network error is reported, not raised."""
    upstream = _upstream(cfg)
    if upstream is None:
        return None
    from zettel.web.security import sync_token

    token = sync_token()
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
