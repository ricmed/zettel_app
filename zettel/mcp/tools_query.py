"""Tools pagas do MCP: catálogo, busca semântica e três trabalhos enfileirados.

``catalogar`` e ``buscar_por_significado`` rodam na chamada, com ``zettel.lock``,
e não chamam LLM. ``perguntar``, ``escrever_artigo`` e a nota com modelo só
enfileiram ``ask``, ``article`` e ``manual-ztl-from-lit`` quando ``confirmar``
é verdadeiro. O artigo sai sem pausa de revisão. Sem ``web.mcp_allow_paid``,
nenhuma delas busca nem enfileira.
"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from zettel.mcp.dispatch import TEXT_CAP, ToolFailure, answer, delimited, run_locked, threaded

_STYLES = {"blog", "academic"}
_QUESTION_CAP = 2000


def register_query(server: MCPServer, cfg: Any, application: Any) -> None:
    """As tools pagas. ``application.state.service`` só é lido na hora da chamada."""
    specs = (
        (
            "catalogar",
            "Quais fontes e capítulos tratam o assunto. Embedding na chamada, sem LLM.",
            _bound_catalogar(cfg),
        ),
        (
            "buscar_por_significado",
            "Busca notas permanentes por significado. Embedding na chamada, sem LLM.",
            _bound_significado(cfg),
        ),
        (
            "perguntar",
            "Enfileira uma pergunta ao acervo só com confirmar verdadeiro. Operação ask.",
            _bound_perguntar(cfg, application),
        ),
        (
            "escrever_artigo",
            (
                "Enfileira um artigo só com confirmar verdadeiro. "
                "Operação article, sem pausa de revisão."
            ),
            _bound_artigo(cfg, application),
        ),
        (
            "obter_andamento",
            "Lê o estado, os eventos e o Markdown de um trabalho. Texto longo aponta o job.",
            _bound_andamento(cfg, application),
        ),
    )
    for name, description, fn in specs:
        server.add_tool(
            threaded(server, name, fn),
            name=name,
            description=description,
            structured_output=False,
        )


def nota_com_modelo(cfg: Any, application: Any, chunk_id: str, confirmar: bool):
    """A nota com modelo. A escrita já foi checada por quem chamou."""
    return _enqueue(
        cfg,
        application,
        "manual-ztl-from-lit",
        {"ref": chunk_id, "chunk_id": chunk_id, "use_llm": True},
        phase="connect",
        confirmar=confirmar,
        credential="connect",
    )


def _bound_catalogar(cfg):
    def catalogar(query: str) -> Any:
        return answer(*_catalogar(cfg, query))

    return catalogar


def _bound_significado(cfg):
    def buscar_por_significado(query: str, expandir_grafo: bool = False) -> Any:
        return answer(*_significado(cfg, query, expandir_grafo))

    return buscar_por_significado


def _bound_perguntar(cfg, application):
    def perguntar(question: str, confirmar: bool = False) -> Any:
        return answer(*_perguntar(cfg, application, question, confirmar))

    return perguntar


def _bound_artigo(cfg, application):
    def escrever_artigo(
        topic: str,
        confirmar: bool = False,
        style: str = "blog",
        outline_only: bool = False,
    ) -> Any:
        return answer(*_artigo(cfg, application, topic, confirmar, style, outline_only))

    return escrever_artigo


def _bound_andamento(cfg, application):
    def obter_andamento(job_id: str) -> Any:
        return answer(*_andamento(cfg, application, job_id))

    return obter_andamento


def _paid_on(cfg) -> None:
    from zettel.mcp.dispatch import person_confirmed

    if person_confirmed.get():
        return
    if not cfg.web.mcp_allow_paid:
        raise ToolFailure("As tools pagas do MCP estão desligadas.")


def _text(value: str, label: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ToolFailure(f"{label} é obrigatório.")
    if len(text) > _QUESTION_CAP:
        raise ToolFailure(f"{label} deve ter no máximo {_QUESTION_CAP} caracteres.")
    return text


def _catalogar(cfg, query: str):
    _paid_on(cfg)
    text = _text(query, "O assunto")
    _ready(cfg, "catalog")

    def work():
        return _catalog_locked(cfg, text)

    result = run_locked(cfg, "catalogar", work)
    lines = [f"Assunto: {result.query}"]
    for source in result.sources:
        lines.append(f"- {source.title} ({source.source_id}): {len(source.chapters)} capítulo(s)")
    if len(result.sources) == 0:
        lines.append("Nenhuma fonte passou do piso.")
    body, cut = delimited("\n".join(lines))
    return body, {"sources": len(result.sources), "truncated": cut}


def _catalog_locked(cfg, query: str):
    from zettel.catalog import run_catalog
    from zettel.index import VectorIndex, index_kwargs
    from zettel.state import StateDB

    db = StateDB(cfg.state_db_path)
    idx = VectorIndex(**index_kwargs(cfg))
    try:
        return run_catalog(cfg, db, idx, query)
    finally:
        idx.close()
        db.close()


def _significado(cfg, query: str, expand: bool):
    _paid_on(cfg)
    text = _text(query, "A busca")
    _ready(cfg, "semantic_search")

    def work():
        return _significado_locked(cfg, text, expand)

    hits, below = run_locked(cfg, "buscar_por_significado", work)
    lines = [f"Busca: {text}"]
    for hit in hits:
        thesis = getattr(hit, "thesis", "") or ""
        lines.append(f"- {hit.note_id}: {thesis[:500]}")
    if not hits:
        lines.append("Nenhuma nota passou do piso.")
    body, cut = delimited("\n".join(lines))
    return body, {"hits": len(hits), "below": below, "truncated": cut}


def _significado_locked(cfg, query: str, expand: bool):
    from zettel.index import VectorIndex, index_kwargs
    from zettel.retrieval import Retriever
    from zettel.state import StateDB

    db = StateDB(cfg.state_db_path)
    idx = VectorIndex(**index_kwargs(cfg))
    try:
        result = Retriever(cfg, db, idx).search_notes(
            query, topk=cfg.retrieval.browse_topk, expand_graph=expand
        )
        below = sum(1 for item in result.candidates if not item.passed_floor)
        return result.hits, below
    finally:
        idx.close()
        db.close()


def _perguntar(cfg, application, question: str, confirmar: bool):
    text = _text(question, "A pergunta")
    return _enqueue(
        cfg,
        application,
        "ask",
        {"question": text, "no_graph": False, "show_context": False, "save": False},
        phase="ask",
        confirmar=confirmar,
        credential="ask",
    )


def _artigo(cfg, application, topic: str, confirmar: bool, style: str, outline_only: bool):
    text = _text(topic, "O assunto")
    chosen = (style or "blog").strip().lower()
    if chosen not in _STYLES:
        raise ToolFailure("O estilo é blog ou academic.")
    return _enqueue(
        cfg,
        application,
        "article",
        {
            "topic": text,
            "style": chosen,
            "outline_only": bool(outline_only),
            "review_context": False,
            "review_outline": False,
            "save": False,
        },
        phase="article",
        confirmar=confirmar,
        credential="article",
    )


def _enqueue(cfg, application, operation, payload, *, phase, confirmar, credential):
    _paid_on(cfg)
    reason = _blocker(cfg, credential)
    if not confirmar:
        text = f"Fase {phase}. Nada foi enfileirado."
        if reason:
            text = f"{text} {reason}"
        raise ToolFailure(text)
    if reason:
        raise ToolFailure(f"Fase {phase}. Nada foi enfileirado. {reason}")
    from zettel.mcp.dispatch import person_confirmed

    if not person_confirmed.get():
        denied = application.state.mcp_budget.claim_paid()
        if denied:
            raise ToolFailure(denied)
    job_id = application.state.service.submit(operation, payload)
    if not job_id:
        raise ToolFailure("Já existe um trabalho na fila. Nada novo foi enfileirado.")
    return (
        f"Trabalho `{job_id}` enfileirado ({operation}). Acompanhe em /jobs/{job_id}.",
        {"job_id": job_id, "operation": operation, "phase": phase},
    )


def _andamento(cfg, application, job_id: str):
    _paid_on(cfg)
    from zettel.state import StateDB

    job_id = (job_id or "").strip()
    if not job_id:
        raise ToolFailure("job_id é obrigatório.")
    db = StateDB(cfg.state_db_path)
    try:
        job = db.get_web_job(job_id)
        events = db.list_web_job_events(job_id) if job else []
    finally:
        db.close()
    if job is None:
        raise ToolFailure("Trabalho não encontrado.")
    del application
    lines = [f"Trabalho {job_id}: {job.get('state')} / {job.get('phase') or '-'}."]
    message = job.get("message") or ""
    if message:
        lines.append(message)
    error = job.get("error_message") or ""
    if error:
        lines.append(f"Erro: {error}")
    for event in events[:8]:
        lines.append(f"- {event.get('phase') or '-'}: {event.get('message') or ''}")
    result = job.get("result") or {}
    raw = ""
    if isinstance(result, dict):
        raw = str(result.get("answer") or result.get("markdown") or "")
    if raw:
        quote, _cut = delimited(raw)
        lines.append(quote)
    text = _clip("\n".join(lines), job_id)
    return text, {"job_id": job_id, "state": job.get("state"), "operation": job.get("operation")}


def _clip(text: str, job_id: str) -> str:
    if len(text) <= TEXT_CAP:
        return text
    return f"{text[:TEXT_CAP]}\n\nO resto está no trabalho /jobs/{job_id}."


def _ready(cfg, operation: str) -> None:
    reason = _blocker(cfg, operation)
    if reason:
        raise ToolFailure(reason)


def _blocker(cfg, operation: str) -> str | None:
    from zettel.web.preconditions import blocker

    return blocker(cfg, operation)
