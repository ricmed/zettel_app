"""Replica loop. A replica never promotes itself when the hub is down."""

from __future__ import annotations

from urllib.request import Request, urlopen

from zettel.config import AppConfig
from zettel.db_sync import ack_export, export_payload, import_payload, offered_db_version, prepare
from zettel.state import StateDB
from zettel.sync_epoch import ensure_sync_identity, meta_get, meta_set

_PEER_ACK = "sync_ack_db_version"


def effective_interval_seconds(cfg: AppConfig) -> float:
    """``sync.interval_seconds`` when set, otherwise the vault watcher interval."""
    chosen = cfg.sync.interval_seconds
    if chosen is not None:
        return float(chosen)
    return float(cfg.web.auto_sync_interval_seconds)


def doctor_rows(cfg: AppConfig) -> list[tuple[str, bool, str]]:
    """Rows for ``zettel doctor``. A replica without an upstream is a failure."""
    from zettel.db_sync.extension import extension_file
    from zettel.web.security import sync_token

    role = cfg.sync.role
    rows: list[tuple[str, bool, str]] = [("Sync papel", True, role)]
    upstream = (cfg.sync.upstream_url or "").strip()
    if role == "replica" and not upstream.startswith(("http://", "https://")):
        rows.append(("Sync upstream", False, "replica sem sync.upstream_url"))
    else:
        rows.append(("Sync upstream", True, upstream or "sem upstream"))
    token = sync_token()
    if role == "hub" and not token:
        rows.append(("Sync token", False, "ZETTEL_SYNC_TOKEN ausente: /sync responde 503"))
    elif role == "hub":
        rows.append(("Sync token", True, "configurado"))
    else:
        rows.append(("Sync token", True, "so o hub exige"))
    present = extension_file().is_file()
    rows.append(
        (
            "Sync extensao",
            present,
            extension_file().name if present else f"ausente: {extension_file()}",
        )
    )
    rows.append(
        (
            "Sync intervalo",
            True,
            f"{effective_interval_seconds(cfg):g} s",
        )
    )
    return rows


def replicate_once(cfg: AppConfig, db: StateDB, *, opener=urlopen) -> str:
    """Pull and push against the hub. The role is never changed here.

    ``opener`` is ``urlopen`` or a test double ``(request, timeout) -> response``.
    A network error leaves the replica as a replica.
    """
    if cfg.sync.role != "replica":
        return "papel nao e replica"
    upstream = (cfg.sync.upstream_url or "").strip().rstrip("/")
    if not upstream.startswith(("http://", "https://")):
        return "sem upstream"
    from zettel.web.security import sync_token

    token = sync_token()
    from zettel.db_sync.blobs import (
        capture_vault_files,
        fetch_blobs,
        materialize_vault_files,
        publish_blobs,
    )

    capture_vault_files(cfg, db)
    published = publish_blobs(cfg, db, opener=opener)
    if published:
        return published
    _device, epoch = ensure_sync_identity(db)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Sync-Epoch": epoch,
    }
    pending_ack = meta_get(db, _PEER_ACK)
    if pending_ack:
        headers["X-Sync-Ack-Version"] = pending_ack
    try:
        request = Request(  # noqa: S310
            f"{upstream}/sync/pull", headers=headers, method="GET"
        )
        with opener(request, timeout=30) as response:
            status = getattr(response, "status", 200)
            body = response.read()
            response_headers = {k.lower(): v for k, v in getattr(response, "headers", {}).items()}
    except OSError as exc:
        return f"hub indisponivel ({exc})"
    if status == 409:
        return "epoca diferente; rode db-sync --from-hub. O papel continua replica."
    if status != 200:
        return f"hub respondeu {status}"
    if response_headers.get("x-sync-epoch") and response_headers["x-sync-epoch"] != epoch:
        return "epoca diferente; rode db-sync --from-hub. O papel continua replica."
    prepare(db.conn)
    import_payload(db.conn, body)
    pulled_version = response_headers.get("x-sync-db-version", "").strip()
    if pulled_version.isdigit():
        meta_set(db, _PEER_ACK, pulled_version)
        headers["X-Sync-Ack-Version"] = pulled_version
    from zettel.db_sync.cascade import ack_tombstones, enforce_tombstones
    from zettel.db_sync.files import capture_files, materialize_files

    missed = fetch_blobs(cfg, db, opener=opener)
    if missed:
        return missed
    materialize_vault_files(cfg, db)
    enforce_tombstones(db)
    materialize_files(cfg, db)
    capture_files(cfg, db)
    outgoing = export_payload(db.conn) or b""
    offered = offered_db_version(db.conn)
    try:
        push = Request(  # noqa: S310
            f"{upstream}/sync/push",
            data=outgoing,
            headers={
                **headers,
                "Content-Type": "application/octet-stream",
                "X-Sync-Applied": "1",
            },
            method="POST",
        )
        with opener(push, timeout=30) as response:
            status = getattr(response, "status", 200)
            incoming = response.read()
            push_headers = {k.lower(): v for k, v in getattr(response, "headers", {}).items()}
    except OSError as exc:
        return f"hub indisponivel ({exc})"
    if status == 409:
        return "epoca diferente; rode db-sync --from-hub. O papel continua replica."
    if status != 200:
        return f"hub respondeu {status}"
    if outgoing:
        ack_export(db.conn, offered)
    import_payload(db.conn, incoming)
    pushed_version = push_headers.get("x-sync-db-version", "").strip()
    if pushed_version.isdigit():
        meta_set(db, _PEER_ACK, pushed_version)
    fetch_blobs(cfg, db, opener=opener)
    materialize_vault_files(cfg, db)
    enforce_tombstones(db)
    materialize_files(cfg, db)
    ack_tombstones(db)
    return "sincronizado"
