"""Response headers and the request body limit, as plain ASGI middleware (#315).

Plain ASGI rather than ``BaseHTTPMiddleware``: the headers are added to the
``http.response.start`` message as it passes, and the body limit answers
before the application reads a single byte, so nothing is buffered.
"""

from __future__ import annotations

from typing import Any

# The largest upload (25 MB, ``documents.MAX_UPLOAD_BYTES``) plus room for the
# multipart envelope and the other form fields.
MAX_BODY_BYTES = 26 * 1024 * 1024

# Only ``POST /backup/restaurar`` may exceed that. The cap is the archive's own
# uncompressed ceiling (``zettel.backup.archive.MAX_UNCOMPRESSED_BYTES``). The
# route still counts bytes as it writes and stops at the same number.
RESTORE_UPLOAD_PATH = "/backup/restaurar"
RESTORE_BODY_BYTES = 10 * 1024**3

# Streamable HTTP may send a chunked POST. Only ``/mcp`` is counted, up to 1 MiB.
# Every other route still refuses a body without Content-Length (411).
MCP_BODY_BYTES = 1 * 1024 * 1024

# sqlite-sync payloads are row diffs. The first exchange of a full vault can
# pass 26 MB; 512 MiB is the cap. A chunked body is still refused.
SYNC_PUSH_PATH = "/sync/push"
SYNC_BODY_BYTES = 512 * 1024 * 1024

# No 'unsafe-inline': every script is a file under /static and no template
# carries an event handler or a style attribute (tests/test_web_hardening.py).
# frame-ancestors replaces X-Frame-Options.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS = [
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
]


class SecurityHeaders:
    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(name, value) for name, value in SECURITY_HEADERS if name not in names]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def is_mcp_path(path: str) -> bool:
    """``/mcp`` and everything mounted under it. ``/mcp-outro`` is not."""
    return path == "/mcp" or path.startswith("/mcp/")


class BodyLimit:
    """Refuse a body over ``MAX_BODY_BYTES`` by its Content-Length, unread.

    A chunked body has no length to check up front, and no browser sends one
    for a form, so it is refused (411) rather than counted while parsed.
    ``POST /mcp`` is the exception: the streamable HTTP transport may omit
    Content-Length, and that path counts bytes up to ``MCP_BODY_BYTES``.
    """

    def __init__(self, app: Any, limit: int = MAX_BODY_BYTES):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        path = scope.get("path") or ""
        chunked = b"transfer-encoding" in headers
        mcp = scope.get("method") == "POST" and is_mcp_path(path)
        if chunked and not mcp:
            await _plain(send, 411, "Envie o corpo com Content-Length.")
            return
        limit = _limit_for(self.limit, scope.get("method"), path)
        if chunked:
            await _counted(self.app, scope, receive, send, limit)
            return
        length = headers.get(b"content-length", b"0")
        if not length.isdigit() or int(length) > limit:
            await _plain(send, 413, _too_large(limit))
            return
        await self.app(scope, receive, send)


def _limit_for(default: int, method: str | None, path: str) -> int:
    if is_mcp_path(path):
        return MCP_BODY_BYTES
    if method == "POST" and path == RESTORE_UPLOAD_PATH:
        return RESTORE_BODY_BYTES
    if method == "POST" and (path == SYNC_PUSH_PATH or path.startswith("/sync/blob/")):
        return SYNC_BODY_BYTES
    return default


def _too_large(limit: int) -> str:
    return f"Requisição acima de {limit // (1024 * 1024)} MB."


async def _counted(app, scope, receive, send, limit: int) -> None:
    """Read a chunked body, stop at ``limit``, and replay one message."""
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        body = message.get("body") or b""
        total += len(body)
        if total > limit:
            await _plain(send, 413, _too_large(limit))
            return
        chunks.append(body)
        if not message.get("more_body", False):
            break
    payload = b"".join(chunks)
    sent = False

    async def replay():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": payload, "more_body": False}

    await app(scope, replay, send)


async def _plain(send, status: int, text: str) -> None:
    body = text.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
