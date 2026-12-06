"""Security headers, the request body limit and CSP-safe templates (#315)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from zettel.web import create_app
from zettel.web.hardening import (
    MAX_BODY_BYTES,
    MCP_BODY_BYTES,
    RESTORE_BODY_BYTES,
    RESTORE_UPLOAD_PATH,
    SYNC_BODY_BYTES,
    SYNC_PUSH_PATH,
    BodyLimit,
)

_TEMPLATES = Path(__file__).resolve().parent.parent / "zettel" / "templates"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {tmp_path / 'vault'}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                f"prompts_path: {Path('prompts').resolve()}",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SESSION_SECRET", "web-test-secret")
    with TestClient(create_app(config)) as test_client:
        yield test_client


@pytest.mark.parametrize("path", ["/login", "/", "/static/app.css", "/nao-existe"])
def test_every_response_carries_the_security_headers(client, path):
    response = client.get(path, follow_redirects=False)
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"


@pytest.mark.parametrize("template", sorted(p.name for p in _TEMPLATES.glob("*.html")))
def test_templates_need_no_unsafe_inline(template):
    """CSP without 'unsafe-inline' blocks inline scripts, handlers and style attributes."""
    text = (_TEMPLATES / template).read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text), "inline <script>"
    assert not re.search(r"\son[a-z]+\s*=", text), "inline event handler"
    assert not re.search(r"\sstyle\s*=", text), "style attribute"
    assert "<style" not in text


def _call(app, headers, body=b"", path="/documents/upload"):
    """Drive one ASGI request; return the status sent and how often body was read."""
    reads = []
    sent = {}

    async def receive():
        reads.append(1)
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            sent["status"] = message["status"]

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
    }
    asyncio.run(app(scope, receive, send))
    return sent.get("status"), len(reads)


def test_body_over_the_limit_is_refused_before_it_is_read():
    async def app(scope, receive, send):  # would read the body if reached
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    limited = BodyLimit(app)
    status, reads = _call(limited, {"content-length": str(MAX_BODY_BYTES + 1)})
    assert (status, reads) == (413, 0)
    assert _call(limited, {"content-length": "10"}, b"0123456789") == (200, 1)
    assert _call(limited, {"transfer-encoding": "chunked"})[0] == 411


def test_restore_upload_is_the_only_route_above_26_mb():
    """A body over 26 MB is refused except restore (10 GiB) and /sync/push (512 MiB)."""
    from zettel.backup.archive import MAX_UNCOMPRESSED_BYTES

    assert RESTORE_BODY_BYTES == MAX_UNCOMPRESSED_BYTES

    async def app(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    limited = BodyLimit(app)
    over = {"content-length": str(MAX_BODY_BYTES + 1)}
    assert _call(limited, over) == (413, 0)
    assert _call(limited, over, path=RESTORE_UPLOAD_PATH) == (200, 1)
    assert _call(limited, over, path=SYNC_PUSH_PATH) == (200, 1)
    assert _call(limited, over, path="/sync/blob/" + ("a" * 64)) == (200, 1)
    assert _call(limited, {"content-length": str(SYNC_BODY_BYTES + 1)}, path=SYNC_PUSH_PATH) == (
        413,
        0,
    )
    huge = {"content-length": str(RESTORE_BODY_BYTES + 1)}
    assert _call(limited, huge, path=RESTORE_UPLOAD_PATH) == (413, 0)
    assert _call(limited, {"transfer-encoding": "chunked"}, path=RESTORE_UPLOAD_PATH)[0] == 411
    assert _call(limited, {"content-length": str(MCP_BODY_BYTES + 1)}, path="/mcp") == (413, 0)
    assert _call(limited, {"content-length": str(2 * 1024 * 1024)}, path="/mcp/") == (413, 0)


def test_only_mcp_counts_a_chunked_body_and_stops_at_one_mebibyte():
    """A chunked POST is 411 everywhere except /mcp, which replays up to 1 MiB."""
    seen: dict[str, bytes] = {}

    async def app(scope, receive, send):
        message = await receive()
        seen["body"] = message.get("body", b"")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    limited = BodyLimit(app)
    small = b"nota"
    assert _chunks(limited, [small]) == 200
    assert seen["body"] == small
    assert _chunks(limited, [b"a" * (MCP_BODY_BYTES + 1)]) == 413
    assert _chunks(limited, [b"a" * 10, b"b" * 10]) == 200
    assert seen["body"] == b"a" * 10 + b"b" * 10
    assert _chunks(limited, [b"a" * 10], path="/documents/upload") == 411


def _chunks(app, chunks: list[bytes], path: str = "/mcp") -> int:
    index = {"i": 0}

    async def receive():
        i = index["i"]
        index["i"] += 1
        if i < len(chunks):
            return {
                "type": "http.request",
                "body": chunks[i],
                "more_body": i < len(chunks) - 1,
            }
        return {"type": "http.disconnect"}

    sent: dict[str, int] = {}

    async def send(message):
        if message["type"] == "http.response.start":
            sent["status"] = message["status"]

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(b"transfer-encoding", b"chunked")],
    }
    asyncio.run(app(scope, receive, send))
    return sent["status"]


def test_upload_over_the_limit_never_reaches_the_inbox(client, tmp_path):
    page = client.get("/login")
    token = re.search(r'name="login_csrf" value="([^"]+)"', page.text).group(1)
    client.post(
        "/login",
        data={"instance_secret": "web-test-secret", "login_csrf": token},
        follow_redirects=False,
    )
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/").text).group(1)
    big = b"x" * (MAX_BODY_BYTES + 1)
    response = client.post(
        "/documents/upload",
        data={"csrf": csrf},
        files={"file": ("grande.md", big, "text/markdown")},
    )
    assert response.status_code == 413
    assert not (tmp_path / "inbox" / "grande.md").exists()
