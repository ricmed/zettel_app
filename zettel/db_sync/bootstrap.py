"""One download that installs the hub's database, Chroma and vault.

The epoch in the package is the hub's epoch. Nothing here calls the embedding
provider or ``run_reindex``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from urllib.request import Request, urlopen

from ulid import ULID

from zettel.config import AppConfig
from zettel.state import StateDB
from zettel.sync_epoch import EPOCH_KEY, ensure_sync_identity, meta_get
from zettel.vault import is_sync_artifact

STATE_MEMBER = "state.db"
CHROMA_PREFIX = "chroma/"
VAULT_PREFIX = "vault/"
_SKIP_NAMES = frozenset({"workspace.json", "workspace-mobile.json"})
_FOLDERS = (
    "00_Inbox",
    "10_Sources",
    "20_Literature",
    "30_Permanent",
    "40_MOCs",
    "50_Projetos",
    "90_Assets",
    "99_Templates",
)


class BootstrapError(Exception):
    """The package was refused, or the install did not check out."""


def build_bootstrap(cfg: AppConfig, db: StateDB, dest: Path) -> str:
    """Write the hub package to ``dest`` and return its ``sync_epoch``.

    The caller holds the operation lock. ``dest`` is replaced.
    """
    _device, epoch = ensure_sync_identity(db)
    chroma = Path(cfg.chroma_path)
    if not (chroma / "chroma.sqlite3").is_file():
        raise BootstrapError("Chroma ausente no hub.")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    snapshot = dest.with_suffix(".state.db")
    if snapshot.exists():
        snapshot.unlink()
    target = sqlite3.connect(snapshot)
    try:
        target.execute("PRAGMA journal_mode=DELETE")
        db.conn.backup(target)
        target.commit()
    finally:
        target.close()
    partial = dest.with_suffix(".partial")
    if partial.exists():
        partial.unlink()
    try:
        with zipfile.ZipFile(partial, "w") as archive:
            archive.write(snapshot, STATE_MEMBER, compress_type=zipfile.ZIP_DEFLATED)
            _add_tree(archive, chroma, CHROMA_PREFIX)
            vault = Path(cfg.vault_path)
            for folder in _FOLDERS:
                _add_tree(archive, vault / folder, f"{VAULT_PREFIX}{folder}/")
            _add_tree(
                archive,
                vault / ".claude" / "skills",
                f"{VAULT_PREFIX}.claude/skills/",
            )
            _add_tree(archive, vault / ".obsidian", f"{VAULT_PREFIX}.obsidian/", obsidian=True)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    finally:
        snapshot.unlink(missing_ok=True)
    partial.replace(dest)
    return epoch


def package_destination(cache: Path) -> Path:
    """One archive path per download. Two responses must not share the file."""
    return Path(cache) / f"bootstrap-{ULID()}.zip"


def package_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def fetch_bootstrap(cfg: AppConfig, dest: Path, *, opener=urlopen) -> tuple[str, str]:
    """Download the hub package. Returns ``(epoch, sha256)``."""
    if cfg.sync.role != "replica":
        raise BootstrapError("Este comando só roda na réplica.")
    upstream = (cfg.sync.upstream_url or "").strip().rstrip("/")
    if not upstream.startswith(("http://", "https://")):
        raise BootstrapError("Réplica sem sync.upstream_url.")
    from zettel.web.security import sync_token

    token = sync_token()
    if not token:
        raise BootstrapError("ZETTEL_SYNC_TOKEN ausente.")
    request = Request(  # noqa: S310 - scheme checked above
        f"{upstream}/sync/bootstrap",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(".partial")
    try:
        with opener(request, timeout=120) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                detail = response.read().decode("utf-8", errors="replace").strip()
                raise BootstrapError(detail or f"Hub respondeu {status}.")
            headers = {key.lower(): value for key, value in response.headers.items()}
            epoch = headers.get("x-sync-epoch", "").strip()
            expected = headers.get("x-sync-sha256", "").strip()
            if not epoch or not expected:
                raise BootstrapError("Resposta do hub sem época ou sem conferência.")
            with partial.open("wb") as handle:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    handle.write(block)
    except BootstrapError:
        partial.unlink(missing_ok=True)
        raise
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise BootstrapError(f"Hub indisponível ({exc}).") from exc
    digest = package_sha256(partial)
    if digest != expected:
        partial.unlink(missing_ok=True)
        raise BootstrapError("O pacote chegou incompleto.")
    partial.replace(dest)
    return epoch, digest


def install_bootstrap(cfg: AppConfig, package: Path, epoch: str) -> None:
    """Replace the local database, Chroma and packaged vault files.

    Refuses before deleting anything when the embedding identity differs or
    the epoch inside the database is not ``epoch``.
    """
    package = Path(package)
    work = package.with_name(package.name + ".dir")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    try:
        try:
            _extract(package, work)
            _require_identity(cfg, work)
            stored = _epoch_of(work / STATE_MEMBER)
            if stored != epoch:
                raise BootstrapError("A época de dentro do pacote não é a do hub.")
            _replace_database(Path(cfg.state_db_path), work / STATE_MEMBER)
            _replace_tree(Path(cfg.chroma_path), work / "chroma")
            _copy_vault(Path(cfg.vault_path), work / "vault")
        except BootstrapError:
            raise
        except OSError as exc:
            raise BootstrapError(f"Não foi possível instalar ({exc}).") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_from_hub(cfg: AppConfig) -> str:
    """Download the hub and install it. Returns the epoch both sides now share."""
    dest = Path(cfg.cache_path) / "bootstrap.zip"
    try:
        epoch, _digest = fetch_bootstrap(cfg, dest)
        install_bootstrap(cfg, dest, epoch)
        confirm_bootstrap(cfg, epoch)
    finally:
        dest.unlink(missing_ok=True)
    return epoch


def confirm_bootstrap(cfg: AppConfig, epoch: str) -> None:
    """Raise when the installed copy is not the hub's epoch or the replica is incomplete."""
    db = StateDB(cfg.state_db_path)
    try:
        stored = meta_get(db, EPOCH_KEY)
    finally:
        db.close()
    if stored != epoch:
        raise BootstrapError("A época instalada não é a do hub.")
    if not (Path(cfg.chroma_path) / "chroma.sqlite3").is_file():
        raise BootstrapError("O Chroma instalado está incompleto.")
    from zettel.db_sync.replica import doctor_rows

    rows = {name: (ok, detail) for name, ok, detail in doctor_rows(cfg)}
    for name in ("Sync papel", "Sync upstream", "Sync extensao"):
        ok, detail = rows[name]
        if not ok:
            raise BootstrapError(f"{name}: {detail}")
    if rows["Sync papel"][1] != "replica":
        raise BootstrapError("O papel local não é replica.")


def _add_tree(archive: zipfile.ZipFile, root: Path, prefix: str, *, obsidian: bool = False) -> None:
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames if name != ".venv" and not (obsidian and name == "cache")
        ]
        for filename in filenames:
            path = current / filename
            if obsidian and filename in _SKIP_NAMES:
                continue
            if is_sync_artifact(path) or not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            archive.write(path, f"{prefix}{relative}", compress_type=_compress(filename))


def _compress(filename: str) -> int:
    if PurePosixPath(filename).suffix.lower() in {".md", ".json", ".yaml", ".yml", ".txt"}:
        return zipfile.ZIP_DEFLATED
    return zipfile.ZIP_STORED


def _extract(package: Path, work: Path) -> None:
    with zipfile.ZipFile(package) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            target = _member_target(work, info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)


def _member_target(work: Path, name: str) -> Path:
    pure = PurePosixPath(name)
    if pure.is_absolute() or ".." in pure.parts or "\\" in name:
        raise BootstrapError("Pacote recusado.")
    if (
        name != STATE_MEMBER
        and not name.startswith(CHROMA_PREFIX)
        and not name.startswith(VAULT_PREFIX)
    ):
        raise BootstrapError("Pacote recusado.")
    target = (work / Path(*pure.parts)).resolve()
    if not _inside(target, work.resolve()):
        raise BootstrapError("Pacote recusado.")
    return target


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _require_identity(cfg: AppConfig, work: Path) -> None:
    from zettel.index import embedding_identity_conflict

    found: list[tuple[str, str, int]] = []
    db_path = work / STATE_MEMBER
    if not db_path.is_file():
        raise BootstrapError("Pacote sem state.db.")
    if not (work / "chroma" / "chroma.sqlite3").is_file():
        raise BootstrapError("Pacote sem Chroma.")
    connection = sqlite3.connect(db_path)
    try:
        try:
            rows = connection.execute(
                "SELECT DISTINCT provider, model, dimensions FROM embeddings"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
    finally:
        connection.close()
    found.extend(
        (str(provider), str(model), int(dimensions)) for provider, model, dimensions in rows
    )
    if not found:
        found.extend(_chroma_identities(work / "chroma" / "chroma.sqlite3"))
    conflict = embedding_identity_conflict(
        found,
        provider=cfg.embedding.provider,
        model=cfg.embedding.model,
        dimensions=cfg.embedding.dimensions,
    )
    if conflict:
        raise BootstrapError(f"Modelo de embedding diferente ({conflict}).")


def _chroma_identities(database: Path) -> list[tuple[str, str, int]]:
    """Provider, model and width stored on the Chroma collections.

    Read with a read-only SQLite connection. Opening the store through Chroma
    keeps ``chroma.sqlite3`` locked on Windows and can rewrite the directory.
    """
    uri = "file:" + quote(database.resolve().as_posix(), safe="/:") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        try:
            rows = connection.execute(
                "SELECT collection_id, key, str_value, int_value FROM collection_metadata "
                "WHERE key IN ('embedding_provider', 'embedding_model', 'embedding_dimensions')"
            ).fetchall()
        except sqlite3.Error:
            return []
    finally:
        connection.close()
    by_collection: dict[str, dict[str, str | int]] = {}
    for collection_id, key, text, number in rows:
        slot = by_collection.setdefault(str(collection_id), {})
        if key == "embedding_dimensions" and number is not None:
            slot[key] = int(number)
        elif text:
            slot[key] = str(text)
    found: list[tuple[str, str, int]] = []
    for slot in by_collection.values():
        provider = slot.get("embedding_provider")
        model = slot.get("embedding_model")
        dimensions = slot.get("embedding_dimensions")
        if not isinstance(provider, str) or not isinstance(model, str):
            continue
        if not isinstance(dimensions, int):
            continue
        triple = (provider, model, dimensions)
        if triple not in found:
            found.append(triple)
    return found


def _epoch_of(database: Path) -> str:
    db = StateDB(database)
    try:
        return meta_get(db, EPOCH_KEY) or ""
    finally:
        db.close()


def _replace_database(dest: Path, snapshot: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        sidecar = dest.with_name(dest.name + suffix)
        if sidecar.exists():
            sidecar.unlink()
    temporary = dest.with_name(dest.name + ".bootstrap")
    shutil.copy2(snapshot, temporary)
    temporary.replace(dest)


def _replace_tree(dest: Path, source: Path) -> None:
    previous = dest.with_name(dest.name + ".bootstrap-old")
    if previous.exists():
        shutil.rmtree(previous)
    moved = False
    if dest.exists():
        dest.rename(previous)
        moved = True
    try:
        shutil.copytree(source, dest)
    except Exception:
        if moved and not dest.exists():
            previous.rename(dest)
        raise
    else:
        if previous.exists():
            shutil.rmtree(previous)


def _copy_vault(vault: Path, source: Path) -> None:
    if not source.is_dir():
        return
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        target = vault / relative
        if not _inside(target.resolve(), vault.resolve()):
            raise BootstrapError("Pacote recusado.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
