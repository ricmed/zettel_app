"""The FastAPI factory and lifespan. Imports nothing from the rest of this package.

``uvicorn zettel.web:app`` resolves the ``app`` attribute of the package, which
``zettel/web/__init__.py`` builds after the routers exist. This module is named
``server.py`` rather than ``app.py`` because a submodule ``zettel.web.app`` would
silently replace the FastAPI instance on the package (the same collision
ADR-029 and ADR-032 avoided by renaming).
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from zettel.web_app import WebApplication


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The worker thread runs Docling and friends in-process: a native crash there
    # takes the whole server down, so it must leave a stack behind.
    from zettel.crashlog import enable_crash_log

    enable_crash_log()
    service = WebApplication(
        getattr(app.state, "config_path", None) or os.environ.get("ZETTEL_CONFIG")
    )
    app.state.service = service
    service.start()
    mcp = getattr(app.state, "mcp_server", None)
    try:
        if mcp is None:
            yield
        else:
            # O lifespan do sub-app montado nao roda. A sessao do streamable HTTP
            # tem de entrar aqui (ADR-073).
            async with mcp.session_manager.run():
                yield
    finally:
        service.stop()


def create_app(config_path: str | Path | None = None, routers=None) -> FastAPI:
    # ZETTEL_CONFIG is the multi-instance seam (tests, local dual replica). Lifespan
    # already read it; without this, ``import zettel.web`` built /mcp from the
    # default YAML while the worker used the alternate tree (#535).
    if config_path is None:
        config_path = os.environ.get("ZETTEL_CONFIG")
    application = FastAPI(title="Zettelkasten", lifespan=lifespan)
    if config_path:
        application.state.config_path = str(config_path)
    root = Path(__file__).resolve().parent.parent
    application.mount("/static", StaticFiles(directory=str(root / "static")), name="static")
    if routers is None:
        from zettel.web import ROUTERS

        routers = ROUTERS
    for router in routers:
        application.include_router(router)
    from zettel.web import errors
    from zettel.web.hardening import BodyLimit, SecurityHeaders

    errors.install(application)
    _mount_mcp(application, config_path)

    # Outermost last: security headers, then the body limit, then the bearer
    # on /mcp, then the app. A 413 and a 401 still carry the headers.
    from zettel.mcp.auth import McpAuth

    application.add_middleware(McpAuth)
    application.add_middleware(BodyLimit)
    application.add_middleware(SecurityHeaders)
    return application


class _McpExact:
    """ASGI adapter so ``/mcp`` (no trailing slash) reaches ``mcp_app`` without 307.

    Starlette's ``Mount('/mcp', ...)`` redirects exact ``/mcp`` to ``/mcp/``;
    behind a TLS-terminating proxy without ``--proxy-headers`` that 307 points
    to ``http://`` and makes HTTP clients strip ``Authorization``.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        root = scope.get("root_path", "") + "/mcp"
        await self.app(
            {**scope, "path": "/", "raw_path": b"/", "root_path": root},
            receive,
            send,
        )


def _mount_mcp(application: FastAPI, config_path: str | Path | None) -> None:
    """Build /mcp from the config this app will serve. Import stays local."""
    from starlette.routing import Route

    from zettel.config import load_config
    from zettel.mcp.server import build_mcp, http_app

    cfg = load_config(config_path)
    server = build_mcp(cfg, application)
    application.state.mcp_server = server
    application.state.mcp_budget = server.budget
    mcp_app = http_app(server, cfg)
    application.router.routes.append(
        Route("/mcp", endpoint=_McpExact(mcp_app), include_in_schema=False)
    )
    application.mount("/mcp", mcp_app)
