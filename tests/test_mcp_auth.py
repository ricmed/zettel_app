"""Bearer, host allowlist, call budget and the stateless MCP transport (ADR-073)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from zettel.config import WebConfig
from zettel.credentials import mcp_checks, mcp_host_is_loopback
from zettel.mcp.auth import CALLS_PER_MINUTE, PAID_JOBS_PER_DAY, McpBudget, log_tool_result
from zettel.mcp.server import STATELESS_HTTP
from zettel.web import create_app

TOKEN = "m" * 32
LOGIN = "web-test-secret"


def _config(tmp_path: Path) -> Path:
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
    return config


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SESSION_SECRET", LOGIN)
    monkeypatch.setenv("ZETTEL_MCP_TOKEN", TOKEN)
    with TestClient(create_app(_config(tmp_path)), base_url="http://127.0.0.1") as test_client:
        yield test_client


def _rpc(client, method: str, *, token: str | None = TOKEN, extra=None):
    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
    }
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {}},
        headers=headers,
    )


def test_stateless_mode_is_the_one_the_sdk_mounted():
    assert STATELESS_HTTP is True


def test_missing_token_is_503_and_the_session_secret_is_not_a_bearer(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", LOGIN)
    monkeypatch.delenv("ZETTEL_MCP_TOKEN", raising=False)
    with TestClient(create_app(_config(tmp_path)), base_url="http://127.0.0.1") as client:
        missing = client.post("/mcp")
        assert missing.status_code == 503
        assert "content-security-policy" in missing.headers
        assert "ZETTEL_MCP_TOKEN" in missing.text
        posed_as_bearer = client.post("/mcp", headers={"authorization": f"Bearer {LOGIN}"})
        assert posed_as_bearer.status_code == 503


def test_wrong_token_is_401_and_does_not_lock_the_browser(client):
    for _ in range(5):
        refused = client.post("/mcp", headers={"authorization": "Bearer chute"})
        assert refused.status_code == 401
        assert TOKEN not in refused.text
        assert LOGIN not in refused.text
    locked = client.post("/mcp", headers={"authorization": "Bearer chute"})
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) >= 1

    page = client.get("/login")
    token = re.search(r'name="login_csrf" value="([^"]+)"', page.text).group(1)
    posed = client.post("/login", data={"instance_secret": TOKEN, "login_csrf": token})
    assert posed.status_code == 401
    token = re.search(r'name="login_csrf" value="([^"]+)"', posed.text).group(1)
    logged = client.post(
        "/login",
        data={"instance_secret": LOGIN, "login_csrf": token},
        follow_redirects=False,
    )
    assert logged.status_code == 303


def test_session_secret_is_rejected_as_the_mcp_bearer(client):
    response = _rpc(client, "tools/list", token=LOGIN)
    assert response.status_code == 401


def test_stateless_tool_list_needs_no_session(client):
    """One POST per call. The client does not store Mcp-Session-Id."""
    first = _rpc(client, "tools/list")
    assert first.status_code == 200, first.text
    assert "mcp-session-id" not in {name.lower() for name in first.headers}
    names = {tool["name"] for tool in first.json()["result"]["tools"]}
    assert {
        "esquema_estante",
        "obter_fonte",
        "obter_nota",
        "obter_literatura",
        "listar_estante",
        "buscar_notas",
    } <= names
    second = _rpc(client, "tools/list")
    assert second.status_code == 200
    assert {tool["name"] for tool in second.json()["result"]["tools"]} == names


def test_mcp_accepts_exact_and_trailing_slash_without_redirect(client):
    """Exact /mcp must not 307-redirect to /mcp/, which drops Authorization over http://."""
    headers = {
        "authorization": f"Bearer {TOKEN}",
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
    }
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    for path in ("/mcp", "/mcp/"):
        resp = client.post(path, json=payload, headers=headers, follow_redirects=False)
        assert resp.status_code == 200, (path, resp.status_code, resp.headers.get("location"))
        assert "tools" in resp.json()["result"]

    unauth = client.post("/mcp", json=payload, follow_redirects=False)
    assert unauth.status_code == 401


def test_host_allowlist_uses_the_host_header_only(client, tmp_path, monkeypatch):
    """httpx drops Authorization when Host disagrees with the URL, so the
    disallowed host is the URL host. X-Forwarded-Host does not override it."""
    forwarded = _rpc(client, "tools/list", extra={"x-forwarded-host": "evil.example"})
    assert forwarded.status_code == 200
    monkeypatch.setenv("SESSION_SECRET", LOGIN)
    monkeypatch.setenv("ZETTEL_MCP_TOKEN", TOKEN)
    evil = TestClient(create_app(_config(tmp_path)), base_url="http://evil.example")
    with evil as spoofed_client:
        spoofed = _rpc(
            spoofed_client,
            "tools/list",
            extra={"x-forwarded-host": "127.0.0.1"},
        )
    assert spoofed.status_code == 421


def test_call_and_paid_budgets_stop_without_consuming_past_the_ceiling():
    now = {"t": 0.0}
    budget = McpBudget(clock=lambda: now["t"])
    for _ in range(CALLS_PER_MINUTE):
        assert budget.claim_call() is None
    assert "60" in (budget.claim_call() or "")
    now["t"] = 60.0
    assert budget.claim_call() is None

    now["t"] = 0.0
    paid = McpBudget(clock=lambda: now["t"])
    for _ in range(PAID_JOBS_PER_DAY):
        assert paid.claim_paid() is None
    assert "20" in (paid.claim_paid() or "")
    now["t"] = 86400.0
    assert paid.claim_paid() is None


def test_tool_log_records_the_outcome_and_not_a_note_body(caplog):
    from zettel.mcp.auth import _bearer, _client

    note = "texto secreto da nota que nao pode ir para o log"
    with caplog.at_level(logging.INFO, logger="zettel.mcp"):
        log_tool_result("obter_nota", ok=True, size=len(note))
        log_tool_result("obter_nota", ok=False, size=0)
    assert "obter_nota" in caplog.text
    assert "result=ok" in caplog.text
    assert "result=error" in caplog.text
    assert str(len(note)) in caplog.text
    assert note not in caplog.text
    assert _client({}) == ""
    assert _bearer({"headers": [(b"authorization", b"Basic abc")]}) == ""
    assert _bearer({"headers": []}) == ""


def test_switches_default_off_and_the_app_keeps_one_budget(client):
    from zettel.config import load_config

    assert WebConfig().mcp_allow_write is False
    assert WebConfig().mcp_allow_paid is False
    cfg = load_config()
    assert cfg.web.mcp_allow_write is False
    assert cfg.web.mcp_allow_paid is False
    assert "127.0.0.1" in cfg.web.mcp_allowed_hosts
    assert client.app.state.mcp_budget is client.app.state.mcp_server.budget


def test_doctor_reports_token_allowlist_and_switches(monkeypatch):
    import inspect

    from zettel.cli.diagnostics import doctor

    assert "mcp_checks" in inspect.getsource(doctor)
    monkeypatch.delenv("ZETTEL_MCP_TOKEN", raising=False)
    absent = {
        name: (ok, detail) for name, ok, detail in mcp_checks(SimpleNamespace(web=WebConfig()))
    }
    assert absent["MCP token"][0] is False
    assert "503" in absent["MCP token"][1]
    empty = WebConfig(mcp_allowed_hosts=[])
    empty_rows = {name: (ok, detail) for name, ok, detail in mcp_checks(SimpleNamespace(web=empty))}
    assert empty_rows["MCP allowlist"][0] is False
    assert absent["MCP allowlist"] == (True, "loopback")
    assert absent["MCP escrita"][1] == "desligada"
    assert absent["MCP tools pagas"][1] == "desligada"

    monkeypatch.setenv("ZETTEL_MCP_TOKEN", "curto")
    short = {
        name: (ok, detail) for name, ok, detail in mcp_checks(SimpleNamespace(web=WebConfig()))
    }
    assert short["MCP token"][0] is False
    assert "curto" in short["MCP token"][1]

    monkeypatch.setenv("ZETTEL_MCP_TOKEN", TOKEN)
    public = WebConfig(mcp_allowed_hosts=["127.0.0.1", "acervo.example", "acervo.example:*"])
    rows = {name: (ok, detail) for name, ok, detail in mcp_checks(SimpleNamespace(web=public))}
    assert rows["MCP token"] == (True, "ok")
    assert rows["MCP allowlist"][0] is True
    assert "TLS" in rows["MCP allowlist"][1]
    assert rows["MCP escrita"][1] == "desligada"
    on = WebConfig(mcp_allow_write=True, mcp_allow_paid=True)
    on_rows = {name: (ok, detail) for name, ok, detail in mcp_checks(SimpleNamespace(web=on))}
    assert on_rows["MCP escrita"] == (True, "ligada")
    assert on_rows["MCP tools pagas"] == (True, "ligada")


@pytest.mark.parametrize(
    ("entry", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.0.0.1:*", True),
        ("localhost:5000", True),
        ("[::1]:*", True),
        ("acervo.example", False),
        ("acervo.example:*", False),
    ],
)
def test_loopback_host_entries(entry, loopback):
    assert mcp_host_is_loopback(entry) is loopback
