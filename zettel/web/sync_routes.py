"""Hub endpoints for sqlite-sync payloads. Bearer ``ZETTEL_SYNC_TOKEN``."""

from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response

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


@router.post("/sync/push")
def sync_push(request: Request, payload: bytes = Body(default=b"")) -> Response:
    """Apply one replica payload and return what the hub has that the replica lacks."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync import export_payload, import_payload, prepare

    cfg = request.app.state.service.cfg
    db = request.app.state.service.db()
    try:
        prepare(db.conn)
        import_payload(db.conn, payload)
        outgoing = export_payload(db.conn) or b""
        epoch = _epoch(db)
    finally:
        db.close()
    return Response(
        content=outgoing,
        media_type="application/octet-stream",
        headers={"X-Sync-Epoch": epoch, "X-Sync-Role": cfg.sync.role},
    )


@router.get("/sync/pull")
def sync_pull(request: Request) -> Response:
    """The hub's payload. A different ``X-Sync-Epoch`` is refused: no rebase."""
    refused = _refuse(request)
    if refused is not None:
        return refused
    from zettel.db_sync import export_payload, prepare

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
        outgoing = export_payload(db.conn) or b""
    finally:
        db.close()
    return Response(
        content=outgoing,
        media_type="application/octet-stream",
        headers={"X-Sync-Epoch": epoch, "X-Sync-Role": cfg.sync.role},
    )
