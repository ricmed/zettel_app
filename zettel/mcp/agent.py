"""Turno do chat. Lê na hora. Escrita e gasto viram um cartão que o modelo não pula."""

from __future__ import annotations

from typing import Any

from zettel.mcp.chat_log import (
    add_message,
    cancel,
    claim_pending,
    ensure_thread,
    list_messages,
    settle,
)
from zettel.mcp.dispatch import ToolFailure, confirmed_by_person

MESSAGE_CAP = 20
CHAR_CAP = 24_000
ROUND_CAP = 4

_SOURCE_FIELDS = (
    "source_id",
    "version",
    "title",
    "authors",
    "format",
    "status",
    "genres",
    "subjects",
    "nature",
    "reading_mode",
    "summary",
    "impressions",
    "year",
    "isbn",
    "publisher",
    "place",
    "document_type",
    "subtitle",
    "original_title",
    "series",
    "series_number",
    "country",
    "original_language",
    "original_publication_year",
    "page_count",
    "pages",
    "reading_end",
    "edition",
    "translator",
    "doi",
    "journal",
    "volume",
    "issue",
    "url",
    "accessed_at",
    "site_name",
    "published_at",
    "institution",
    "course",
    "discipline",
    "degree",
    "advisor",
    "event_name",
    "report_number",
    "chapter_authors",
    "chapter_title",
    "book_title",
    "book_editors",
)


def _source_parameters(required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {name: {"type": "string"} for name in _SOURCE_FIELDS},
        "required": required,
    }


READ_TOOLS = frozenset(
    {
        "esquema_estante",
        "obter_fonte",
        "obter_nota",
        "obter_literatura",
        "listar_estante",
        "buscar_notas",
        "buscar_obra",
        "obter_andamento",
    }
)
GATED_TOOLS = frozenset(
    {
        "cadastrar_fonte",
        "atualizar_fonte",
        "avaliar_fonte",
        "registrar_leitura",
        "cadastrar_literatura",
        "atualizar_literatura",
        "cadastrar_nota",
        "sugerir_ligacoes",
        "catalogar",
        "buscar_por_significado",
        "perguntar",
        "escrever_artigo",
    }
)

TOOL_SPECS = [
    {
        "name": "buscar_notas",
        "description": "Busca lexical nas notas permanentes.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "esquema_estante",
        "description": "Vocabulário da estante.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "obter_fonte",
        "description": "Ficha de uma fonte.",
        "parameters": {
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
    },
    {
        "name": "obter_nota",
        "description": "Nota permanente pelo note_id.",
        "parameters": {
            "type": "object",
            "properties": {"note_id": {"type": "string"}},
            "required": ["note_id"],
        },
    },
    {
        "name": "obter_literatura",
        "description": "Nota de literatura pelo chunk_id.",
        "parameters": {
            "type": "object",
            "properties": {"chunk_id": {"type": "string"}},
            "required": ["chunk_id"],
        },
    },
    {
        "name": "listar_estante",
        "description": "Lista a estante.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
    {
        "name": "buscar_obra",
        "description": (
            "Pesquisa um título ou ISBN num catálogo. Não grava. "
            "A resposta nomeia a contagem do catálogo."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "provider": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "perguntar",
        "description": "Pede confirmação para enfileirar uma pergunta na fase ask.",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "escrever_artigo",
        "description": "Pede confirmação para enfileirar um artigo na fase article.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "style": {"type": "string"},
            },
            "required": ["topic"],
        },
    },
    {
        "name": "cadastrar_fonte",
        "description": (
            "Pede confirmação para criar uma ficha. "
            "Autores, um nome por linha. Quadrinho é gênero, não tipo."
        ),
        "parameters": _source_parameters(["title"]),
    },
    {
        "name": "atualizar_fonte",
        "description": (
            "Pede confirmação para atualizar uma ficha. "
            "Argumento vazio mantém o valor. Autores, um nome por linha."
        ),
        "parameters": _source_parameters(["source_id", "version"]),
    },
    {
        "name": "cadastrar_nota",
        "description": "Pede confirmação para criar uma nota. Com modelo, a fase é connect.",
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string"},
                "usar_modelo": {"type": "boolean"},
            },
            "required": ["chunk_id"],
        },
    },
    {
        "name": "atualizar_literatura",
        "description": (
            "Pede confirmação para atualizar uma nota de literatura manual pelo chunk_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string"},
                "excerpt": {"type": "string"},
                "page": {"type": "integer"},
                "summary": {"type": "string"},
                "concepts": {"type": "string"},
                "candidate": {"type": "string"},
                "reflection_kind": {"type": "string"},
                "characters": {"type": "string"},
            },
            "required": ["chunk_id"],
        },
    },
    {
        "name": "catalogar",
        "description": "Pede confirmação para um catálogo. Gasta embedding, sem LLM.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "buscar_por_significado",
        "description": "Pede confirmação para buscar por significado. Gasta embedding.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
]


def window(rows: list[dict]) -> list[dict]:
    """As últimas 20 mensagens, e no máximo 24 mil caracteres."""
    chosen = [dict(row) for row in rows[-MESSAGE_CAP:]]
    while len(chosen) > 1 and _chars(chosen) > CHAR_CAP:
        chosen = chosen[1:]
    if chosen and len(chosen[-1].get("body") or "") > CHAR_CAP and len(chosen) == 1:
        chosen[-1]["body"] = chosen[-1]["body"][:CHAR_CAP]
    return chosen


def converse(cfg: Any, application: Any, db: Any, text: str) -> None:
    """Grava a fala e roda no máximo quatro rodadas. Não confirma nada sozinho."""
    thread_id = ensure_thread(db.conn)
    add_message(db.conn, thread_id, role="user", body=text.strip())
    _turn(cfg, application, db.conn, thread_id, _llm(cfg))


def confirm_message(cfg: Any, application: Any, db: Any, message_id: int) -> str | None:
    """Executa o cartão uma vez. ``None`` significa que ele já não estava pendente."""
    row = claim_pending(db.conn, message_id)
    if row is None:
        return None
    try:
        with confirmed_by_person():
            markdown, _data = _gated(cfg, application, row["tool_name"], row["arguments"])
    except ToolFailure as exc:
        settle(db.conn, message_id, status="pending", body=str(exc))
        raise
    settle(db.conn, message_id, status="done", body=markdown)
    return markdown


def cancel_message(db: Any, message_id: int) -> bool:
    return cancel(db.conn, message_id)


def card_text(name: str, args: dict) -> str:
    if name == "perguntar":
        return f"Pergunta na fase ask: {args.get('question') or ''}"
    if name == "escrever_artigo":
        topic = args.get("topic") or ""
        return (
            "Artigo na fase article. O grafo inteiro roda "
            f"(busca, outline, seções, juiz). Tema: {topic}"
        )
    if name == "cadastrar_nota" and args.get("usar_modelo"):
        return f"Nota com modelo na fase connect, a partir de {args.get('chunk_id') or ''}."
    if name == "atualizar_literatura":
        fields = [
            key
            for key in (
                "excerpt",
                "page",
                "summary",
                "concepts",
                "candidate",
                "reflection_kind",
                "characters",
            )
            if args.get(key) not in (None, "", [])
        ]
        suffix = f" ({', '.join(fields)})" if fields else ""
        return f"Atualizar literatura {args.get('chunk_id') or ''}{suffix}"
    if name == "avaliar_fonte":
        return f"Avaliar {args.get('source_id') or ''}: {args.get('ratings') or {}}"
    if name == "catalogar":
        return f"Catálogo, com embedding e sem LLM: {args.get('query') or ''}"
    if name == "buscar_por_significado":
        return f"Busca por significado, com embedding: {args.get('query') or ''}"
    title = args.get("title") or args.get("source_id") or args.get("note_id") or name
    return f"{name}: {title}"


def _turn(cfg, application, conn, thread_id: str, llm) -> None:
    system = _system(cfg)
    for _round in range(ROUND_CAP):
        rows = window(list_messages(conn, thread_id))
        text, calls = complete(llm, _as_messages(system, rows), TOOL_SPECS)
        if not calls:
            add_message(
                conn, thread_id, role="assistant", body=text or "Não tenho o que acrescentar."
            )
            return
        for call in calls:
            name = str(call.get("name") or "")
            args = call.get("args") if isinstance(call.get("args"), dict) else {}
            args.pop("confirmar", None)
            if name in GATED_TOOLS:
                body = card_text(name, args)
                if name in ("cadastrar_fonte", "atualizar_fonte"):
                    from zettel.mcp.tools_write import shelf_preview

                    gaps = shelf_preview(cfg, name, args)
                    listed = ", ".join(gaps) if gaps else "nada"
                    body = f"{body}\nFaltando: {listed}."
                add_message(
                    conn,
                    thread_id,
                    role="card",
                    body=body,
                    tool_name=name,
                    arguments=args,
                    status="pending",
                )
                add_message(
                    conn,
                    thread_id,
                    role="assistant",
                    body="Isso precisa de confirmação na tela. Nada foi feito.",
                )
                return
            try:
                markdown, _data = _read(cfg, application, name, args)
            except ToolFailure as exc:
                markdown = str(exc)
            add_message(
                conn,
                thread_id,
                role="tool",
                body=markdown,
                tool_name=name,
                status="done",
            )
    add_message(conn, thread_id, role="assistant", body="Parei depois de quatro rodadas de tool.")


def complete(llm: Any, messages: list[Any], tools: list[dict]) -> tuple[str, list[dict]]:
    """Uma chamada. Sem tool call, a frase encerra o turno. Sem segundo parser."""
    bound = llm.bind_tools(tools) if hasattr(llm, "bind_tools") else llm
    response = bound.invoke(messages)
    content = getattr(response, "content", "")
    text = content if isinstance(content, str) else ""
    calls = [
        call for call in (getattr(response, "tool_calls", None) or []) if isinstance(call, dict)
    ]
    return text, calls


def _llm(cfg: Any) -> Any:
    from zettel.llm import get_llm

    return get_llm(cfg, "chat")


def _system(cfg: Any) -> str:
    from pathlib import Path

    return (Path(cfg.prompts_path) / "chat.md").read_text(encoding="utf-8")


def _as_messages(system: str, rows: list[dict]) -> list[Any]:
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    out: list[Any] = [SystemMessage(content=system)]
    for row in rows:
        body = row.get("body") or ""
        role = row.get("role")
        if role == "user":
            out.append(HumanMessage(content=body))
        elif role == "assistant":
            out.append(AIMessage(content=body))
        elif role == "tool" or (role == "card" and row.get("status") == "done"):
            name = row.get("tool_name") or "tool"
            out.append(HumanMessage(content=f"Resultado de {name}:\n{body}"))
        elif role == "card" and row.get("status") == "pending":
            name = row.get("tool_name") or "tool"
            out.append(HumanMessage(content=f"Aguardando confirmação de {name}. Nada foi feito."))
        elif role == "card" and row.get("status") == "cancelled":
            out.append(HumanMessage(content="A pessoa cancelou a ação."))
    return out


def _chars(rows: list[dict]) -> int:
    return sum(len(row.get("body") or "") for row in rows)


def _read(cfg, application, name: str, args: dict):
    from zettel.mcp.tools_read import _busca, _esquema, _estante, _fonte, _literatura, _nota

    if name == "esquema_estante":
        return _esquema(cfg)
    if name == "obter_fonte":
        return _fonte(cfg, str(args.get("source_id") or ""))
    if name == "obter_nota":
        return _nota(cfg, str(args.get("note_id") or ""))
    if name == "obter_literatura":
        return _literatura(cfg, str(args.get("chunk_id") or ""))
    if name == "buscar_notas":
        limit = int(args.get("limit") or 20)
        return _busca(cfg, str(args.get("query") or ""), limit)
    if name == "listar_estante":
        filters = dict(args)
        if "format" in filters:
            filters["fmt"] = filters.pop("format")
        return _estante(cfg, **filters)
    if name == "buscar_obra":
        from zettel.mcp.tools_write import _buscar

        return _buscar(cfg, str(args.get("query") or ""), str(args.get("provider") or "google"))
    if name == "obter_andamento":
        from zettel.mcp.tools_query import _andamento

        with confirmed_by_person():
            return _andamento(cfg, application, str(args.get("job_id") or ""))
    raise ToolFailure("Tool desconhecida.")


def _gated(cfg, application, name: str, args: dict):
    if name == "cadastrar_fonte":
        from zettel.mcp.tools_write import _cadastrar

        return _cadastrar(cfg, **args)
    if name == "atualizar_fonte":
        from zettel.mcp.tools_write import _atualizar

        return _atualizar(cfg, **args)
    if name == "avaliar_fonte":
        from zettel.mcp.tools_write import _avaliar

        ratings = args.get("ratings") if isinstance(args.get("ratings"), dict) else {}
        return _avaliar(
            cfg,
            str(args.get("source_id") or ""),
            ratings,
            str(args.get("rating_profile") or ""),
        )
    if name == "registrar_leitura":
        from zettel.mcp.tools_write import _leitura

        return _leitura(
            cfg,
            str(args.get("source_id") or ""),
            str(args.get("action") or ""),
            str(args.get("when") or ""),
        )
    if name == "cadastrar_literatura":
        from zettel.mcp.tools_write import _literatura

        return _literatura(cfg, **args)
    if name == "atualizar_literatura":
        from zettel.mcp.tools_write import _atualizar_literatura

        return _atualizar_literatura(cfg, **args)
    if name == "cadastrar_nota":
        from zettel.mcp.tools_write import _nota

        return _nota(
            cfg,
            application,
            str(args.get("chunk_id") or ""),
            bool(args.get("usar_modelo")),
            True,
        )
    if name == "sugerir_ligacoes":
        from zettel.mcp.tools_write import _sugerir

        return _sugerir(cfg, str(args.get("note_id") or ""))
    if name == "catalogar":
        from zettel.mcp.tools_query import _catalogar

        return _catalogar(cfg, str(args.get("query") or ""))
    if name == "buscar_por_significado":
        from zettel.mcp.tools_query import _significado

        return _significado(cfg, str(args.get("query") or ""), bool(args.get("expandir_grafo")))
    if name == "perguntar":
        from zettel.mcp.tools_query import _perguntar

        return _perguntar(cfg, application, str(args.get("question") or ""), True)
    if name == "escrever_artigo":
        from zettel.mcp.tools_query import _artigo

        return _artigo(
            cfg,
            application,
            str(args.get("topic") or ""),
            True,
            str(args.get("style") or "blog"),
            bool(args.get("outline_only")),
        )
    raise ToolFailure("Tool desconhecida.")
