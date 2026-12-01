"""Chat da interface. A sessão de login é a de sempre; o bearer do MCP não entra."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from zettel.markdown import render_markdown
from zettel.web.rendering import render, service
from zettel.web.security import authenticated, csrf_ok, redirect_login

router = APIRouter()

_MESSAGE_CAP = 4000


@router.get("/chat", response_class=HTMLResponse)
def chat_page(request: Request, aviso: str = ""):
    if not authenticated(request):
        return redirect_login()
    message = "Essa confirmação já foi decidida." if aviso == "decidida" else None
    return _page(request, message=message)


@router.post("/chat", response_class=HTMLResponse)
def chat_send(request: Request, csrf: str = Form(""), message: str = Form("")):
    if not authenticated(request):
        return redirect_login()
    if not csrf_ok(request, csrf):
        return _page(request, status_code=403, error="CSRF inválido")
    text = message.strip()
    if not text:
        return _page(request, status_code=400, error="Escreva uma mensagem.")
    if len(text) > _MESSAGE_CAP:
        return _page(
            request, status_code=400, error="A mensagem deve ter no máximo 4000 caracteres."
        )
    cfg = service(request).cfg
    from zettel.web.preconditions import blocker

    reason = blocker(cfg, "chat")
    if reason:
        return _page(request, status_code=409, error=reason)
    from zettel.llm import LLMUnavailableError
    from zettel.mcp.agent import converse

    db = service(request).db()
    try:
        converse(cfg, request.app, db, text)
    except LLMUnavailableError:
        return _page(request, status_code=503, error="O modelo do chat não respondeu.")
    finally:
        db.close()
    return RedirectResponse("/chat", status_code=303)


@router.post("/chat/confirmar", response_class=HTMLResponse)
def chat_confirm(request: Request, csrf: str = Form(""), message_id: str = Form("")):
    if not authenticated(request):
        return redirect_login()
    if not csrf_ok(request, csrf):
        return _page(request, status_code=403, error="CSRF inválido")
    try:
        number = int(message_id)
    except ValueError:
        return _page(request, status_code=400, error="Confirmação desconhecida.")
    from zettel.mcp.agent import confirm_message
    from zettel.mcp.dispatch import ToolFailure

    db = service(request).db()
    try:
        try:
            done = confirm_message(service(request).cfg, request.app, db, number)
        except ToolFailure as exc:
            return _page(request, status_code=400, error=str(exc))
    finally:
        db.close()
    aviso = "" if done is not None else "?aviso=decidida"
    return RedirectResponse(f"/chat{aviso}", status_code=303)


@router.post("/chat/cancelar", response_class=HTMLResponse)
def chat_cancel(request: Request, csrf: str = Form(""), message_id: str = Form("")):
    if not authenticated(request):
        return redirect_login()
    if not csrf_ok(request, csrf):
        return _page(request, status_code=403, error="CSRF inválido")
    try:
        number = int(message_id)
    except ValueError:
        return _page(request, status_code=400, error="Confirmação desconhecida.")
    from zettel.mcp.agent import cancel_message

    db = service(request).db()
    try:
        cancel_message(db, number)
    finally:
        db.close()
    return RedirectResponse("/chat", status_code=303)


def _page(
    request: Request,
    *,
    status_code: int = 200,
    error: str | None = None,
    message: str | None = None,
):
    return render(
        request,
        "chat.html",
        status_code=status_code,
        page="chat",
        error=error,
        message=message,
        messages=_messages(request),
    )


def _messages(request: Request) -> list[dict]:
    from zettel.mcp.chat_log import ensure_thread, list_messages

    db = service(request).db()
    try:
        rows = list_messages(db.conn, ensure_thread(db.conn))
    finally:
        db.close()
    shown = []
    for row in rows:
        item = dict(row)
        if row["role"] != "user" and row["status"] != "pending":
            item["html"] = render_markdown(row["body"])
        else:
            item["html"] = ""
        shown.append(item)
    return shown
