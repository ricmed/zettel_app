"""Hub endpoints for sqlite-sync payloads. Bearer ``ZETTEL_SYNC_TOKEN``."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from zettel.web.security import sync_token, sync_token_ok

router = APIRouter()


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def _refuse(request: Request) -> Response | None:
    if not sync_token():
        return Response("ZETTEL_SYNC_TOKEN nao esta configurado.", status_code=503)
    if not sync_token_ok(_bearer(request)):
        return Response("token invalido", status_code=401)
    cfg = request.app.state.service.cfg
    if cfg.sync.role != "hub":
        return Response("esta instancia nao e hub de sync", status_code=409)
    return None


def _epoch(db) -> str:
    from zettel.sync_epoch import ensure_sync_identity

    return ensure_sync_identity(db)[1]


def _ack_applied(request: Request, db) -> None:
    """Move the export cursor only through a version the peer says it applied."""
    raw = request.headers.get("x-sync-ack-version", "").strip()
    if not raw.isdigit():
        return
    from zettel.db_sync import ack_export

    ack_export(db.conn, int(raw))


def _outgoing(db) -> tuple[bytes, str | None]:
    from zettel.db_sync import export_payload, offered_db_version

    blob = export_payload(db.conn) or b""
    if not blob:
        return b"", None
    return blob, str(offered_db_version(db.conn))


@router.post("/sync/push")
def sync_push(request: Request, payload: bytes = Body(default=b"")) -> Response:
    """Apply one replica payload and return what the hub has that the replica lacks."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync import import_payload, prepare

    cfg = request.app.state.service.cfg
    db = request.app.state.service.db()
    try:
        prepare(db.conn)
        import_payload(db.conn, payload)
        from zettel.db_sync.cascade import ack_tombstones, enforce_tombstones
        from zettel.db_sync.files import capture_files, materialize_files

        enforce_tombstones(db)
        written = materialize_files(cfg, db)
        capture_files(cfg, db)
        from zettel.db_sync.blobs import capture_vault_files, materialize_vault_files

        written |= materialize_vault_files(cfg, db)
        capture_vault_files(cfg, db)
        request.app.state.service.note_vault_writes(written)
        if request.headers.get("x-sync-applied") == "1":
            ack_tombstones(db)
        _ack_applied(request, db)
        outgoing, db_version = _outgoing(db)
        epoch = _epoch(db)
    finally:
        db.close()
    headers = {"X-Sync-Epoch": epoch, "X-Sync-Role": cfg.sync.role}
    if db_version is not None:
        headers["X-Sync-Db-Version"] = db_version
    return Response(
        content=outgoing,
        media_type="application/octet-stream",
        headers=headers,
    )


@router.get("/sync/bootstrap")
def sync_bootstrap(request: Request) -> Response:
    """The hub's database, Chroma and vault. The epoch is the one already stored."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync.bootstrap import (
        BootstrapError,
        build_bootstrap,
        package_destination,
        package_sha256,
    )
    from zettel.oplock import LockBusy, OperationLock, lock_path

    cfg = request.app.state.service.cfg
    lock = OperationLock(lock_path(cfg))
    try:
        lock.acquire("bootstrap", "web")
    except LockBusy as exc:
        return Response(str(exc), status_code=409)
    db = request.app.state.service.db()
    dest = package_destination(cfg.cache_path)
    try:
        try:
            epoch = build_bootstrap(cfg, db, dest)
        except BootstrapError as exc:
            dest.unlink(missing_ok=True)
            return Response(str(exc), status_code=409)
        digest = package_sha256(dest)
    finally:
        db.close()
        lock.release()
    return FileResponse(
        dest,
        media_type="application/zip",
        filename="bootstrap.zip",
        headers={"X-Sync-Epoch": epoch, "X-Sync-Sha256": digest},
        background=BackgroundTask(dest.unlink, missing_ok=True),
    )


@router.get("/sync/pull")
def sync_pull(request: Request) -> Response:
    """The hub's payload. A different ``X-Sync-Epoch`` is refused: no rebase."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync import prepare

    cfg = request.app.state.service.cfg
    db = request.app.state.service.db()
    try:
        epoch = _epoch(db)
        client_epoch = request.headers.get("x-sync-epoch", "")
        if client_epoch and client_epoch != epoch:
            return JSONResponse(
                {"detail": "epoca diferente", "sync_epoch": epoch},
                status_code=409,
                headers={"X-Sync-Epoch": epoch},
            )
        prepare(db.conn)
        _ack_applied(request, db)
        outgoing, db_version = _outgoing(db)
    finally:
        db.close()
    headers = {"X-Sync-Epoch": epoch, "X-Sync-Role": cfg.sync.role}
    if db_version is not None:
        headers["X-Sync-Db-Version"] = db_version
    return Response(
        content=outgoing,
        media_type="application/octet-stream",
        headers=headers,
    )


class LeaseBody(BaseModel):
    """Ids a replica wants to consume, or to give back."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["extract", "connect", "garden", "summarize"]
    ids: list[str] = Field(default_factory=list, max_length=10000)
    holder: str = Field(min_length=1, max_length=80)
    release: bool = False


@router.post("/sync/lease")
def sync_lease(request: Request, body: LeaseBody) -> Response:
    """Reserve queue ids on the hub. The same holder renews; anyone else waits."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync.lease import LeaseError, grant_lease, release_lease

    cfg = request.app.state.service.cfg
    db = request.app.state.service.db()
    try:
        if body.release:
            release_lease(db, body.phase, body.ids, body.holder)
            return JSONResponse({"released": body.ids})
        try:
            granted, expires = grant_lease(
                db,
                body.phase,
                body.ids,
                body.holder,
                ttl_seconds=cfg.sync.lease_seconds,
            )
        except LeaseError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        return JSONResponse({"granted": granted, "expires_at": expires})
    finally:
        db.close()


@router.post("/sync/blob/{sha256}")
def sync_blob_put(sha256: str, request: Request, payload: bytes = Body(default=b"")) -> Response:
    """Store one content-addressed file. The hash has to match the bytes."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync.blobs import store_blob_bytes

    cfg = request.app.state.service.cfg
    if not store_blob_bytes(cfg, sha256, payload):
        return Response("hash nao confere", status_code=400)
    return Response(status_code=204)


@router.get("/sync/blob/{sha256}")
def sync_blob_get(sha256: str, request: Request) -> Response:
    """The bytes for one hash. 404 when this hub has not stored them."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync.blobs import read_blob

    data = read_blob(request.app.state.service.cfg, sha256)
    if data is None:
        return Response("blob ausente", status_code=404)
    return Response(content=data, media_type="application/octet-stream")
