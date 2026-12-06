"""Pack and restore an encrypted ``.zettelbak`` archive.

The file on disk is the blob from :func:`zettel.backup.crypto.encrypt_file`.
Inside, after decryption, is a zip of relative POSIX members:

- ``manifest.json`` — format version, UTC timestamp, flags, sha256 per member
- ``state.db`` — SQLite snapshot taken with ``Connection.backup`` (not a copy of the live file)
- ``.env`` — the project env file, when it exists
- ``chroma/<path>`` — the Chroma directory, unless ``include_chroma`` is false
- ``inbox/<path>`` — the inbox, only when ``include_inbox`` is true
- ``vault/10_Sources/``, ``vault/20_Literature/``, ``vault/30_Permanent/``,
  ``vault/40_MOCs/``, ``vault/50_Projetos/``, ``vault/90_Assets/``,
  ``vault/99_Templates/``, ``vault/.obsidian/``

``.obsidian`` drops directories named ``cache`` and plugin ``main.js`` /
``styles.css``. ``data/cache``, ``zettel.lock`` and ``.venv`` are never packed.

Packing hashes each file in blocks and writes the zip to a temporary file
outside the vault. Markdown, JSON, YAML, text, ``.env``, ``manifest.json`` and
``state.db`` are deflated; every other member is stored. Restore decrypts into
a temporary zip, checks each SHA-256, and only then writes a destination.

Restore writes only into the vault, ``state_db_path``, ``chroma_path``,
``inbox_path`` (``inbox/`` members) and the project ``.env``. A member that is
absolute, contains ``..``, a backslash or a drive letter is refused before any
destination file is written.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
import sqlite3
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from zettel.backup.crypto import decrypt_file, encrypt_file
from zettel.config import AppConfig
from zettel.progress import ProgressObserver, report
from zettel.state import StateDB

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
STATE_MEMBER = "state.db"
ENV_MEMBER = ".env"
CHROMA_PREFIX = "chroma/"
INBOX_PREFIX = "inbox/"
VAULT_PREFIX = "vault/"

#: Zip members, and the uncompressed bytes of those members.
MAX_MEMBER_COUNT = 100_000
MAX_UNCOMPRESSED_BYTES = 10 * 1024**3

VAULT_FOLDERS = (
    "10_Sources",
    "20_Literature",
    "30_Permanent",
    "40_MOCs",
    "50_Projetos",
    "90_Assets",
    "99_Templates",
)
VAULT_TOP_LEVEL = frozenset((*VAULT_FOLDERS, ".obsidian"))
_PLUGIN_BINARIES = frozenset({"main.js", "styles.css"})
_READ_CHUNK = 1024 * 1024
_PROGRESS_EVERY = 100
_DEFLATE_SUFFIXES = frozenset({".md", ".json", ".yaml", ".yml", ".txt"})

__all__ = [
    "CHROMA_PREFIX",
    "ENV_MEMBER",
    "FORMAT_VERSION",
    "INBOX_PREFIX",
    "MANIFEST_NAME",
    "MAX_MEMBER_COUNT",
    "MAX_UNCOMPRESSED_BYTES",
    "STATE_MEMBER",
    "VAULT_PREFIX",
    "BackupArchiveError",
    "BackupResult",
    "RestoreResult",
    "create_backup",
    "restore_backup",
]


class BackupArchiveError(Exception):
    """The archive is refused, or the destination path cannot be used."""


@dataclass(frozen=True)
class BackupResult:
    """What ``create_backup`` wrote. Member names include ``manifest.json``."""

    path: Path
    members: tuple[str, ...]
    include_chroma: bool
    include_inbox: bool


@dataclass(frozen=True)
class RestoreResult:
    """What ``restore_backup`` applied.

    ``env_kept`` means an existing ``.env`` was left in place.
    """

    members: tuple[str, ...]
    include_chroma: bool
    include_inbox: bool
    env_written: bool
    env_kept: bool
    session_rotated: bool


def create_backup(
    cfg: AppConfig,
    db: StateDB,
    dest: Path,
    passphrase: str,
    *,
    env_path: Path,
    include_chroma: bool = True,
    include_inbox: bool = False,
    observer: ProgressObserver | None = None,
) -> BackupResult:
    """Flush retention, snapshot SQLite, and write an encrypted archive to ``dest``.

    ``observer`` hears the phases retenção, snapshot, empacotamento and cifra,
    at most one file notice every 100 files, and a closing notice at the total.
    """
    from zettel.retention import flush

    target = Path(dest)
    if target.exists() and target.is_dir():
        raise BackupArchiveError("O destino do backup e um diretorio.")
    if target.resolve() == Path(cfg.state_db_path).resolve():
        raise BackupArchiveError("O destino nao pode ser o banco ao vivo.")

    _phase(observer, "retenção")
    flush(cfg, db)
    with tempfile.TemporaryDirectory(prefix="zettelbak-") as tmp:
        tmp_dir = Path(tmp)
        snapshot = tmp_dir / STATE_MEMBER
        _phase(observer, "snapshot")
        _snapshot_database(db.conn, snapshot)
        files = _gather(
            cfg,
            Path(env_path),
            snapshot,
            target,
            include_chroma=include_chroma,
            include_inbox=include_inbox,
        )
        _phase(observer, "empacotamento")
        zip_path = tmp_dir / "archive.zip"
        names = _write_zip(
            zip_path,
            files,
            include_chroma=include_chroma,
            include_inbox=include_inbox,
            observer=observer,
        )
        _phase(observer, "cifra")
        _publish_encrypted(target, zip_path, passphrase)
    return BackupResult(
        path=target,
        members=tuple(names),
        include_chroma=include_chroma,
        include_inbox=include_inbox,
    )


def restore_backup(
    cfg: AppConfig,
    source: Path,
    passphrase: str,
    *,
    env_path: Path,
    force_env: bool = False,
    rotate_session: bool = False,
    observer: ProgressObserver | None = None,
) -> RestoreResult:
    """Decrypt ``source`` and write it into this project's vault, database, Chroma and ``.env``.

    Refuses a path-traversal member, an oversized archive, or any destination
    outside the vault, the state database, Chroma, the inbox and the project
    ``.env`` — and writes nothing when it refuses. SHA-256 is checked from the
    temporary zip before the first destination is written. Then recreates vault
    files that are in the database but missing on disk.

    ``observer`` hears decifragem, conferência, gravação and rebuild, at most
    one file notice every 100 files, and a closing notice at the total.
    """
    from zettel.rebuild import run_rebuild_vault

    archive = Path(source)
    if not archive.is_file():
        raise BackupArchiveError("Arquivo de backup nao encontrado.")
    env_target = Path(env_path)
    with tempfile.TemporaryDirectory(prefix="zettelbak-") as tmp:
        plain_zip = Path(tmp) / "plain.zip"
        _phase(observer, "decifragem")
        decrypt_file(archive, plain_zip, passphrase)
        _phase(observer, "conferência")
        manifest, plan, names = _inspect_archive(cfg, env_target, plain_zip, observer)
        _phase(observer, "gravação")
        env_written, env_kept = _install_archive(
            plain_zip,
            plan,
            env_path=env_target,
            force_env=force_env,
            observer=observer,
        )

    database = StateDB(cfg.state_db_path)
    try:
        from zettel.sync_epoch import rotate_sync_epoch

        rotate_sync_epoch(database)
        if rotate_session:
            database.rotate_web_session_key()
        _phase(observer, "rebuild")
        run_rebuild_vault(cfg, database, force=False)
    finally:
        database.close()
    return RestoreResult(
        members=tuple(names),
        include_chroma=bool(manifest["include_chroma"]),
        include_inbox=bool(manifest["include_inbox"]),
        env_written=env_written,
        env_kept=env_kept,
        session_rotated=rotate_session,
    )


def _phase(observer: ProgressObserver | None, phase: str) -> None:
    report(observer, phase, phase)


def _tick(observer: ProgressObserver | None, phase: str, index: int, total: int) -> None:
    """One notice per 100 files, plus the last file, so the counter reaches the total.

    A vault of 4890 files otherwise stops at 4800 and the finished job keeps that
    fraction. The closing notice is the one the progress bar renders as full.
    """
    if index != total and index % _PROGRESS_EVERY != 0:
        return
    report(
        observer,
        phase,
        f"{phase}: {index} de {total}",
        current_index=index,
        total_items=total,
    )


def _snapshot_database(conn: sqlite3.Connection, dest: Path) -> None:
    """Copy ``conn`` with the SQLite backup API so a pending WAL is not torn."""
    if dest.exists():
        dest.unlink()
    target = sqlite3.connect(str(dest))
    try:
        target.execute("PRAGMA journal_mode=DELETE")
        conn.backup(target)
        target.commit()
    finally:
        target.close()


def _gather(
    cfg: AppConfig,
    env_path: Path,
    snapshot: Path,
    dest: Path,
    *,
    include_chroma: bool,
    include_inbox: bool,
) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = [(STATE_MEMBER, snapshot)]
    if env_path.is_file():
        found.append((ENV_MEMBER, env_path))
    vault = Path(cfg.vault_path)
    for folder in VAULT_FOLDERS:
        found.extend(_files_under(vault / folder, f"{VAULT_PREFIX}{folder}"))
    found.extend(_files_under(vault / ".obsidian", f"{VAULT_PREFIX}.obsidian", obsidian=True))
    if include_chroma:
        found.extend(_files_under(Path(cfg.chroma_path), "chroma"))
    if include_inbox:
        found.extend(_files_under(Path(cfg.inbox_path), "inbox"))

    cache = Path(cfg.cache_path).resolve()
    blocked = dest.resolve()
    kept: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for name, path in found:
        resolved = path.resolve()
        if resolved == blocked or _within(resolved, cache):
            continue
        if path.name == "zettel.lock" or ".venv" in resolved.parts:
            continue
        if name in seen:
            raise BackupArchiveError("Nome de membro repetido ao montar o backup.")
        seen.add(name)
        kept.append((name, resolved))
    kept.sort(key=lambda item: item[0])
    return kept


def _files_under(root: Path, prefix: str, *, obsidian: bool = False) -> list[tuple[str, Path]]:
    root_resolved = root.resolve()
    if not root_resolved.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for path in _walk_files(root_resolved, drop_cache_dirs=obsidian):
        relative = path.relative_to(root_resolved).as_posix()
        if obsidian and _plugin_binary(relative):
            continue
        found.append((f"{prefix}/{relative}", path))
    return found


def _walk_files(root: Path, *, drop_cache_dirs: bool) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        if not _within(current, root):
            dirnames[:] = []
            continue
        dirnames[:] = [
            name
            for name in dirnames
            if name != ".venv" and not (drop_cache_dirs and name == "cache")
        ]
        for filename in filenames:
            path = current / filename
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved.is_file() and _within(resolved, root):
                yield resolved


def _plugin_binary(relative: str) -> bool:
    pure = PurePosixPath(relative)
    return "plugins" in pure.parts and pure.name in _PLUGIN_BINARIES


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _compress_type(name: str) -> int:
    """Deflate text-like members. Store Chroma, images and every other file."""
    pure = PurePosixPath(name)
    if pure.name in {MANIFEST_NAME, STATE_MEMBER, ENV_MEMBER}:
        return zipfile.ZIP_DEFLATED
    if pure.suffix.lower() in _DEFLATE_SUFFIXES:
        return zipfile.ZIP_DEFLATED
    return zipfile.ZIP_STORED


def _zip_info(name: str, compress_type: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
    info.flag_bits |= 0x800
    info.compress_type = compress_type
    return info


def _write_zip(
    dest: Path,
    files: list[tuple[str, Path]],
    *,
    include_chroma: bool,
    include_inbox: bool,
    observer: ProgressObserver | None,
) -> list[str]:
    """Hash and store ``files`` in name order, then append ``manifest.json``."""
    listed: list[dict[str, str]] = []
    total = len(files)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for index, (name, path) in enumerate(files, start=1):
            listed.append({"path": name, "sha256": _write_member(zf, name, path)})
            _tick(observer, "empacotamento", index, total)
        manifest = {
            "created_at": datetime.now(UTC).isoformat(),
            "format_version": FORMAT_VERSION,
            "include_chroma": include_chroma,
            "include_inbox": include_inbox,
            "members": listed,
        }
        encoded = json.dumps(manifest, ensure_ascii=True, indent=2, sort_keys=True).encode("utf-8")
        _write_bytes_member(zf, MANIFEST_NAME, encoded, zipfile.ZIP_DEFLATED)
    return [name for name, _path in files] + [MANIFEST_NAME]


def _write_member(zf: zipfile.ZipFile, name: str, path: Path) -> str:
    info = _zip_info(name, _compress_type(name))
    digest = hashlib.sha256()
    with zf.open(info, "w") as handle, path.open("rb") as src:
        while True:
            block = src.read(_READ_CHUNK)
            if not block:
                break
            digest.update(block)
            handle.write(block)
    return digest.hexdigest()


def _write_bytes_member(zf: zipfile.ZipFile, name: str, data: bytes, compress_type: int) -> None:
    info = _zip_info(name, compress_type)
    with zf.open(info, "w") as handle:
        handle.write(data)


def _with_manifest(
    files: list[tuple[str, bytes]],
    *,
    include_chroma: bool,
    include_inbox: bool,
) -> list[tuple[str, bytes]]:
    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "format_version": FORMAT_VERSION,
        "include_chroma": include_chroma,
        "include_inbox": include_inbox,
        "members": [
            {"path": name, "sha256": hashlib.sha256(data).hexdigest()} for name, data in files
        ],
    }
    encoded = json.dumps(manifest, ensure_ascii=True, indent=2, sort_keys=True).encode("utf-8")
    return [*files, (MANIFEST_NAME, encoded)]


def _zip_bytes(members: list[tuple[str, bytes]]) -> bytes:
    """In-memory zip used to build a hostile or fully deflated fixture.

    Every member is deflated, which is what archives written before selective
    compression contain. Restore reads both methods.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for name, data in members:
            info = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
            info.flag_bits |= 0x800
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buffer.getvalue()


def _inspect_archive(
    cfg: AppConfig,
    env_path: Path,
    zip_path: Path,
    observer: ProgressObserver | None,
) -> tuple[dict[str, object], dict[str, Path | None], list[str]]:
    """Read the central directory and the manifest, then check every digest.

    Names, destinations, the member cap and the size cap are refused here.
    Nothing outside ``zip_path`` is written.
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if len(infos) > MAX_MEMBER_COUNT:
                raise BackupArchiveError("O backup tem membros demais.")
            if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
                raise BackupArchiveError("O backup descompactado passa do teto de tamanho.")
            names = [info.filename for info in infos]
            if len(set(names)) != len(names):
                raise BackupArchiveError("O backup repete um membro.")
            for name in names:
                _validate_member_name(name)
            if MANIFEST_NAME not in names:
                raise BackupArchiveError("O backup nao tem manifest.json.")
            if STATE_MEMBER not in names:
                raise BackupArchiveError("O backup nao tem state.db.")
            manifest_info = zf.getinfo(MANIFEST_NAME)
            with zf.open(manifest_info, "r") as handle:
                raw = _read_capped(handle, MAX_UNCOMPRESSED_BYTES)
            manifest, digests = _parse_manifest(raw, set(names))
            plan = _plan_restore(cfg, env_path, names)
            _verify_digests(zf, infos, digests, observer)
    except zipfile.BadZipFile as exc:
        raise BackupArchiveError("O backup nao contem um pacote valido.") from exc
    return manifest, plan, names


def _verify_digests(
    zf: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    digests: dict[str, str],
    observer: ProgressObserver | None,
) -> None:
    consumed = 0
    checked = [info for info in infos if info.filename != MANIFEST_NAME]
    total = len(checked)
    for index, info in enumerate(checked, start=1):
        digest, size = _hash_member(zf, info, MAX_UNCOMPRESSED_BYTES - consumed)
        consumed += size
        if digests[info.filename] != digest:
            raise BackupArchiveError("Integridade do backup falhou.")
        _tick(observer, "conferência", index, total)


def _hash_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: int) -> tuple[str, int]:
    if budget < 0:
        raise BackupArchiveError("O backup descompactado passa do teto de tamanho.")
    digest = hashlib.sha256()
    size = 0
    with zf.open(info, "r") as handle:
        while size < budget:
            block = handle.read(min(_READ_CHUNK, budget - size))
            if not block:
                break
            digest.update(block)
            size += len(block)
        if handle.read(1):
            raise BackupArchiveError("O backup descompactado passa do teto de tamanho.")
    return digest.hexdigest(), size


def _read_capped(handle: io.BufferedIOBase, remaining: int) -> bytes:
    if remaining < 0:
        raise BackupArchiveError("O backup descompactado passa do teto de tamanho.")
    chunks: list[bytes] = []
    left = remaining
    while left > 0:
        block = handle.read(min(_READ_CHUNK, left))
        if not block:
            return b"".join(chunks)
        chunks.append(block)
        left -= len(block)
    extra = handle.read(1)
    if extra:
        raise BackupArchiveError("O backup descompactado passa do teto de tamanho.")
    return b"".join(chunks)


def _validate_member_name(name: str) -> None:
    """Refuse absolute paths, ``..``, backslash escapes and drive letters."""
    if not name or name.endswith("/") or "\\" in name or "\x00" in name or "//" in name:
        raise BackupArchiveError("Caminho de membro recusado.")
    if name.startswith(("/", "./", "../")):
        raise BackupArchiveError("Caminho de membro recusado.")
    pure = PurePosixPath(name)
    if pure.is_absolute():
        raise BackupArchiveError("Caminho de membro recusado.")
    for part in pure.parts:
        if part in {"..", "."}:
            raise BackupArchiveError("Caminho de membro recusado.")
        if len(part) >= 2 and part[0].isalpha() and part[1] == ":":
            raise BackupArchiveError("Caminho de membro recusado.")


def _parse_manifest(raw: bytes, names: set[str]) -> tuple[dict[str, object], dict[str, str]]:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupArchiveError("manifest.json invalido.") from exc
    if not isinstance(parsed, dict):
        raise BackupArchiveError("manifest.json invalido.")
    version = parsed.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != FORMAT_VERSION:
        raise BackupArchiveError("Versao de backup nao suportada.")
    if not isinstance(parsed.get("include_chroma"), bool) or not isinstance(
        parsed.get("include_inbox"), bool
    ):
        raise BackupArchiveError("manifest.json invalido.")
    created = parsed.get("created_at")
    if not isinstance(created, str) or not created:
        raise BackupArchiveError("manifest.json invalido.")
    members = parsed.get("members")
    if not isinstance(members, list):
        raise BackupArchiveError("manifest.json invalido.")
    listed: dict[str, str] = {}
    for item in members:
        if not isinstance(item, dict):
            raise BackupArchiveError("manifest.json invalido.")
        member_path = item.get("path")
        digest = item.get("sha256")
        if (
            not isinstance(member_path, str)
            or not isinstance(digest, str)
            or member_path == MANIFEST_NAME
            or member_path in listed
        ):
            raise BackupArchiveError("manifest.json invalido.")
        listed[member_path] = digest
    if set(listed) != names - {MANIFEST_NAME}:
        raise BackupArchiveError("O manifest nao bate com o pacote.")
    return parsed, listed


def _plan_restore(cfg: AppConfig, env_path: Path, names: list[str]) -> dict[str, Path | None]:
    plan: dict[str, Path | None] = {}
    claimed: dict[Path, str] = {}
    for name in names:
        dest = _destination(cfg, env_path, name)
        plan[name] = dest
        if dest is None:
            continue
        key = dest.resolve()
        previous = claimed.get(key)
        if previous is not None:
            raise BackupArchiveError("Dois membros apontam para o mesmo destino.")
        claimed[key] = name
    return plan


def _destination(cfg: AppConfig, env_path: Path, name: str) -> Path | None:
    if name == MANIFEST_NAME:
        return None
    if name == STATE_MEMBER:
        return Path(cfg.state_db_path)
    if name == ENV_MEMBER:
        return Path(env_path)
    if name.startswith(CHROMA_PREFIX):
        return _contained(Path(cfg.chroma_path), name.removeprefix(CHROMA_PREFIX))
    if name.startswith(INBOX_PREFIX):
        return _contained(Path(cfg.inbox_path), name.removeprefix(INBOX_PREFIX))
    if name.startswith(VAULT_PREFIX):
        relative = name.removeprefix(VAULT_PREFIX)
        top = relative.split("/", 1)[0]
        if top not in VAULT_TOP_LEVEL:
            raise BackupArchiveError("Destino nao permitido.")
        return _contained(Path(cfg.vault_path), relative)
    raise BackupArchiveError("Destino nao permitido.")


def _contained(root: Path, relative: str) -> Path:
    if not relative or relative.startswith("/") or ".." in PurePosixPath(relative).parts:
        raise BackupArchiveError("Caminho de membro recusado.")
    base = Path(root).resolve()
    candidate = (base / relative).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise BackupArchiveError("Caminho de membro recusado.") from exc
    if candidate == base:
        raise BackupArchiveError("Caminho de membro recusado.")
    return candidate


def _install_archive(
    zip_path: Path,
    plan: dict[str, Path | None],
    *,
    env_path: Path,
    force_env: bool,
    observer: ProgressObserver | None,
) -> tuple[bool, bool]:
    env_written = False
    env_kept = False
    env_target = env_path.resolve()
    actionable = [(name, dest) for name, dest in plan.items() if dest is not None]
    actionable.sort(key=lambda item: item[0] != ENV_MEMBER)
    total = len(actionable)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for index, (name, dest) in enumerate(actionable, start=1):
                if (
                    name == ENV_MEMBER
                    and dest.resolve() == env_target
                    and dest.exists()
                    and not force_env
                ):
                    env_kept = True
                    _tick(observer, "gravação", index, total)
                    continue
                try:
                    _install_stream(
                        zf,
                        zf.getinfo(name),
                        dest,
                        restricted=name == ENV_MEMBER,
                        sqlite=name == STATE_MEMBER,
                    )
                except OSError as exc:
                    if name != ENV_MEMBER or (
                        not isinstance(exc, PermissionError)
                        and exc.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}
                    ):
                        raise
                    if force_env:
                        raise BackupArchiveError(
                            "Nao foi possivel gravar o .env: o diretorio de destino nao tem "
                            "permissao de escrita. Em Docker/Coolify, configure os segredos "
                            "pelas variaveis de ambiente."
                        ) from exc
                    logger.warning(
                        "Restore: .env do backup ignorado porque %s nao e gravavel "
                        "(em Docker/Coolify, os segredos vem das variaveis de ambiente).",
                        dest.parent,
                    )
                    _tick(observer, "gravação", index, total)
                    continue
                if name == ENV_MEMBER:
                    env_written = True
                _tick(observer, "gravação", index, total)
    except zipfile.BadZipFile as exc:
        raise BackupArchiveError("O backup nao contem um pacote valido.") from exc
    return env_written, env_kept


def _install_stream(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    path: Path,
    *,
    restricted: bool,
    sqlite: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.zettelbak-partial")
    replaced = False
    try:
        if restricted:
            _stream_restricted(temporary, zf, info)
        else:
            with temporary.open("wb") as handle, zf.open(info, "r") as src:
                while True:
                    block = src.read(_READ_CHUNK)
                    if not block:
                        break
                    handle.write(block)
        if sqlite:
            _discard_sqlite_sidecars(path)
        os.replace(temporary, path)
        replaced = True
    finally:
        if not replaced:
            temporary.unlink(missing_ok=True)
    if restricted:
        _chmod_0600(path)


def _stream_restricted(path: Path, zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if os.name == "nt":
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "wb") as handle, zf.open(info, "r") as src:
        while True:
            block = src.read(_READ_CHUNK)
            if not block:
                break
            handle.write(block)
    _chmod_0600(path)


def _discard_sqlite_sidecars(path: Path) -> None:
    """Drop WAL sidecars so the snapshot just written is the database that opens.

    A checkpoint may remove the file between the existence check and the
    unlink. Absence is the state this function wants.
    """
    for suffix in ("-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def _publish_encrypted(path: Path, source: Path, passphrase: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.partial")
    published = False
    try:
        encrypt_file(source, temporary, passphrase)
        _chmod_0600(temporary)
        os.replace(temporary, path)
        published = True
    finally:
        temporary.unlink(missing_ok=True)
    if published:
        _chmod_0600(path)


def _chmod_0600(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        if os.name == "posix":
            raise
