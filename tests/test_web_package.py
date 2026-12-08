"""Contract tests for the web package (ADR-022, ADR-039).

Everything here is offline and cheap: no LLM, no embedding, no vault I/O
beyond importing the package. What is locked:

* **the route surface** — paths and registration order, so a split or a later
  reshuffle cannot silently drop ``/notes/new`` behind ``/notes/{note_id}``;
* **the package's structural invariants** — the anti-cycle seam, the
  no-route-module-imports-a-route-module rule, lazy domain imports, and the
  ``.parent.parent`` resolution of templates and static files.
"""

from __future__ import annotations

import ast
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute
from zettel.web import ROUTERS, app, create_app
from zettel.web.rendering import templates

WEB_PKG = Path(__file__).resolve().parents[1] / "zettel" / "web"
ZETTEL_ROOT = WEB_PKG.parent

# Paths in registration order. Detail routes are last on purpose: `/notes/new`
# would 404 if `/notes/{note_id}` were registered first.
EXPECTED_ROUTES = [
    ("GET", "/favicon.ico"),
    ("GET", "/login"),
    ("POST", "/login"),
    ("POST", "/logout"),
    ("GET", "/"),
    ("GET", "/documents"),
    ("POST", "/documents/upload"),
    ("POST", "/documents/harvest"),
    ("GET", "/documents/review/{review_id}"),
    ("POST", "/documents/review/{review_id}/preview"),
    ("POST", "/documents/review/{review_id}"),
    ("POST", "/documents/run-all"),
    ("GET", "/pipeline"),
    ("POST", "/pipeline/{operation}"),
    ("GET", "/review"),
    ("POST", "/review/action"),
    ("POST", "/review/links/batch"),
    ("POST", "/review/links"),
    ("GET", "/notes"),
    ("POST", "/notes/semantica"),
    ("GET", "/notes/new"),
    ("POST", "/notes/new/biblio-preview"),
    ("POST", "/notes/new"),
    ("GET", "/studio"),
    ("POST", "/studio/catalog"),
    ("POST", "/studio/ask"),
    ("POST", "/studio/summarize"),
    ("POST", "/studio/skill"),
    ("POST", "/studio/article"),
    ("GET", "/chat"),
    ("POST", "/chat"),
    ("POST", "/chat/confirmar"),
    ("POST", "/chat/cancelar"),
    ("GET", "/api/pickers/sources"),
    ("GET", "/api/pickers/literature"),
    ("GET", "/runs"),
    ("GET", "/jobs/{job_id}"),
    ("POST", "/jobs/{job_id}/resume"),
    ("GET", "/api/jobs/{job_id}"),
    ("GET", "/settings"),
    ("GET", "/backup"),
    ("POST", "/backup"),
    ("POST", "/backup/restaurar"),
    ("GET", "/backup/arquivo/{job_id}"),
    ("POST", "/sync/push"),
    ("GET", "/sync/bootstrap"),
    ("GET", "/sync/pull"),
    ("POST", "/sync/lease"),
    ("POST", "/sync/blob/{sha256}"),
    ("GET", "/sync/blob/{sha256}"),
    ("GET", "/assets/{name}"),
    ("GET", "/projetos"),
    ("POST", "/projetos"),
    ("POST", "/projetos/adicionar"),
    ("POST", "/projetos/{project_id}"),
    ("GET", "/projetos/{project_id}"),
    ("POST", "/projetos/{project_id}/buscar"),
    ("POST", "/projetos/{project_id}/busca/fechar"),
    ("GET", "/projetos/{project_id}/manuscrito"),
    ("GET", "/projetos/{project_id}/exportar"),
    ("POST", "/projetos/{project_id}/canvas"),
    ("GET", "/books"),
    ("GET", "/books/dashboard"),
    ("GET", "/books/new"),
    ("GET", "/books/lookup/cover"),
    ("POST", "/books"),
    ("GET", "/books/{source_id}"),
    ("POST", "/books/{source_id}"),
    ("POST", "/books/{source_id}/reading-notes"),
    ("POST", "/books/{source_id}/permanent"),
    ("GET", "/notes/{note_id}/markdown"),
    ("GET", "/mocs/{moc_id}/markdown"),
    ("POST", "/mocs/{moc_id}/adopt"),
    ("GET", "/sources/{source_id}"),
    ("GET", "/notes/{note_id}"),
    ("GET", "/mocs/{moc_id}"),
]

_SKIP_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
_ALLOWLIST = {"zettel.web_app", "zettel.markdown", "zettel.hashing"}


def _top_level_imports(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
    return names


def _is_route_module(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "router":
                return True
    return False


def _user_api_routes(application: FastAPI) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for route in application.routes:
        inners = []
        router = getattr(route, "original_router", None)
        if router is not None:
            inners = list(router.routes)
        elif isinstance(route, APIRoute):
            inners = [route]
        for inner in inners:
            if not isinstance(inner, APIRoute):
                continue
            if inner.path in _SKIP_PATHS or inner.path.startswith("/static"):
                continue
            for method in sorted(inner.methods - {"HEAD"}):
                found.append((method, inner.path))
    return found


def test_every_route_is_registered_in_order():
    assert _user_api_routes(app) == EXPECTED_ROUTES


def test_parametric_detail_routes_are_registered_last():
    """`/notes/new` must win over `/notes/{note_id}`. This is a correction, not style."""
    paths = [path for _method, path in _user_api_routes(app)]
    assert paths.index("/notes/new") < paths.index("/notes/{note_id}")
    last_three = [path for _method, path in _user_api_routes(app)[-3:]]
    assert last_three == ["/sources/{source_id}", "/notes/{note_id}", "/mocs/{moc_id}"]


def test_server_module_imports_nothing_from_the_package():
    offenders = [
        name for name in _top_level_imports(WEB_PKG / "server.py") if name.startswith("zettel.web.")
    ]
    assert not offenders, (
        f"zettel/web/server.py importa {offenders}; ele nao pode importar nada do pacote."
    )


def test_no_route_module_imports_another_route_module():
    problems: list[str] = []
    route_stems = {
        path.stem
        for path in WEB_PKG.glob("*.py")
        if path.name != "__init__.py" and _is_route_module(path)
    }
    for path in WEB_PKG.glob("*.py"):
        if path.name == "__init__.py" or not _is_route_module(path):
            continue
        for name in _top_level_imports(path):
            if not name.startswith("zettel.web."):
                continue
            sibling = name.split(".")[2]
            if sibling in route_stems:
                problems.append(f"{path.name} -> {sibling}")
    assert not problems, f"modulo de rota importando outro: {problems}"


def test_domain_modules_are_imported_lazily():
    offenders: list[str] = []
    for path in WEB_PKG.glob("*.py"):
        if path.name == "__init__.py":
            continue
        for name in _top_level_imports(path):
            if not name.startswith("zettel."):
                continue
            if name.startswith("zettel.web"):
                continue
            if name in _ALLOWLIST:
                continue
            offenders.append(f"{path.name}: {name}")
    assert not offenders, (
        f"import de modulo de dominio no topo: {offenders}. Allowlist: {_ALLOWLIST}."
    )


def _is_route_decorator(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "router"
    )


def test_route_handlers_run_in_the_threadpool():
    """Every handler does blocking I/O: SQLite, YAML, Chroma, a provider call.

    FastAPI runs an ``async def`` handler on the event loop, so one slow page
    stalls every other request on the single Uvicorn worker (#304). A plain
    ``def`` runs in the threadpool. Form bodies come from the async
    ``read_form`` dependency, never from an ``await`` in the handler.
    """
    offenders = [
        f"{path.name}:{node.name}"
        for path in WEB_PKG.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.AsyncFunctionDef)
        and any(_is_route_decorator(d) for d in node.decorator_list)
    ]
    assert not offenders, f"handlers async def: {offenders}"


def test_route_modules_tuple_covers_the_package():
    from zettel.web import ROUTE_MODULES

    bound = {module.__name__.split(".")[-1] for module in ROUTE_MODULES}
    found = {
        path.stem
        for path in WEB_PKG.glob("*.py")
        if path.name != "__init__.py" and _is_route_module(path)
    }
    assert bound == found
    assert len(ROUTERS) == len(ROUTE_MODULES)


def test_create_app_builds_independent_apps():
    one = create_app()
    two = create_app()
    assert one is not two
    assert id(one) != id(two)
    assert _user_api_routes(one) == _user_api_routes(two) == EXPECTED_ROUTES


def test_package_exposes_the_asgi_app():
    import zettel.web as package

    assert isinstance(package.app, FastAPI)


def test_templates_and_static_resolve_from_the_package():
    search = Path(templates.env.loader.searchpath[0]).resolve()
    assert search == (ZETTEL_ROOT / "templates").resolve()
    mounts = [route for route in app.routes if getattr(route, "name", None) == "static"]
    assert mounts
    directory = Path(mounts[0].app.directory).resolve()
    assert directory == (ZETTEL_ROOT / "static").resolve()


def _submitted_operations() -> set[str]:
    """Every operation name a route passes to ``post_job`` as a literal."""
    names = set()
    for path in WEB_PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", None) == "post_job"
                and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)
            ):
                names.add(node.args[1].value)
    return names


def test_every_operation_a_route_submits_has_a_worker_handler():
    """The routes and the worker share one enumerable registry (#318)."""
    from zettel.web.preconditions import PIPELINE_OPERATIONS
    from zettel.web_app import OPERATIONS

    submitted = _submitted_operations()
    assert {"adopt_moc", "ask", "article", "prepare_harvest", "review", "run_all"} <= submitted
    pipeline = {"garden" if op == "garden_hubs" else op for op in PIPELINE_OPERATIONS}
    # A confirmed review queues `harvest` in SQL (queue_web_harvest_review).
    assert submitted | pipeline | {"harvest"} <= set(OPERATIONS)


def test_no_function_is_copied_between_web_modules():
    """A copy drifts (index_kwargs once lost `dimensions` in the web copy): share it (#318)."""
    from collections import defaultdict

    bodies: dict[str, list[str]] = defaultdict(list)
    for path in sorted(WEB_PKG.glob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef):
                body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
                bodies[body].append(f"{path.name}:{node.name}")
    assert [names for names in bodies.values() if len(names) > 1] == []
