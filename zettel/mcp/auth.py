"""Bearer de ``/mcp``, teto de chamadas e log sem corpo de nota.

O token e ``ZETTEL_MCP_TOKEN``. A comparacao e a de ``password_ok``: bytes,
tempo constante, nada derivado do segredo. Nao e ``SESSION_SECRET``. A trava
de tentativas e outra instancia de ``LoginThrottle``, para um chute no MCP
nao trancar o navegador.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any

logger = logging.getLogger("zettel.mcp")


def _is_mcp(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


CALLS_PER_MINUTE = 60
PAID_JOBS_PER_DAY = 20
_MINUTE = 60.0
_DAY = 86400.0


class McpBudget:
    """Teto no processo: 60 chamadas por minuto e 20 jobs pagos por dia.

    Estourar devolve o texto do erro e nao consome a vaga. O relogio e
    injetavel para o teste nao esperar um minuto.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()
        self._paid: deque[float] = deque()

    def claim_call(self) -> str | None:
        if self._take(self._calls, CALLS_PER_MINUTE, _MINUTE):
            return None
        return f"Limite de {CALLS_PER_MINUTE} chamadas por minuto."

    def claim_paid(self) -> str | None:
        if self._take(self._paid, PAID_JOBS_PER_DAY, _DAY):
            return None
        return f"Limite de {PAID_JOBS_PER_DAY} jobs pagos por dia."

    def _take(self, bucket: deque[float], limit: int, window: float) -> bool:
        now = self._clock()
        with self._lock:
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


def log_tool_result(name: str, *, ok: bool, size: int) -> None:
    """Tool, resultado e tamanho. O corpo da nota nao tem para onde entrar."""
    logger.info("mcp tool=%s result=%s bytes=%s", name, "ok" if ok else "error", size)


class McpAuth:
    """503 sem token, 401 com token errado, 429 na trava. So em ``/mcp``."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not _is_mcp(scope.get("path") or ""):
            await self.app(scope, receive, send)
            return
        from zettel.web.security import mcp_token, mcp_token_ok

        if not mcp_token():
            await _plain(send, 503, "ZETTEL_MCP_TOKEN não está configurado.")
            return
        client = _client(scope)
        throttle = _throttle(scope)
        wait = throttle.retry_after(client)
        if wait:
            await _plain(
                send, 429, f"Muitas tentativas. Tente de novo em {wait} s.", retry_after=wait
            )
            return
        if not mcp_token_ok(_bearer(scope)):
            throttle.failure(client)
            logger.warning("MCP: token recusado para %s", client or "cliente desconhecido")
            await _plain(send, 401, "Token inválido.")
            return
        throttle.success(client)
        await self.app(scope, receive, send)


def _client(scope) -> str:
    client = scope.get("client")
    if not client:
        return ""
    return str(client[0])


def _throttle(scope):
    from zettel.web.security import LoginThrottle

    state = scope["app"].state
    if not hasattr(state, "mcp_throttle"):
        state.mcp_throttle = LoginThrottle()
    return state.mcp_throttle


def _bearer(scope) -> str:
    for key, value in scope.get("headers") or []:
        if key.lower() != b"authorization":
            continue
        text = value.decode("latin-1")
        scheme, _, token = text.partition(" ")
        if scheme.lower() == "bearer":
            return token.strip()
        return ""
    return ""


async def _plain(send, status: int, text: str, *, retry_after: int | None = None) -> None:
    body = text.encode("utf-8")
    headers = [
        (b"content-type", b"text/plain; charset=utf-8"),
        (b"content-length", str(len(body)).encode()),
    ]
    if retry_after is not None:
        headers.append((b"retry-after", str(retry_after).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
