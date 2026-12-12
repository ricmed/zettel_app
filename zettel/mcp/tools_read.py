"""Leitura do acervo: esquema, ficha, nota, literatura, estante e FTS.

Sem Chroma, sem LLM e sem ``zettel.lock``. O texto do vault sai num bloco
delimitado. ``obter_nota`` é ZTL (``note_id``); literatura é ``chunk_id``.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server import MCPServer
from zettel.mcp.dispatch import (
    HITS_DEFAULT,
    HITS_MAX,
    SNIPPET_CAP,
    ToolFailure,
    answer,
    delimited,
    threaded,
    threaded_text,
)


def register_read(server: MCPServer, cfg: Any) -> None:
    """As seis tools e os quatro resources. O cfg é o da subida do processo."""
    _add(
        server,
        "esquema_estante",
        "Gêneros, formatos, status, naturezas, modos, escala e perfis da estante.",
        _bound_esquema(cfg),
    )
    _add(
        server,
        "obter_fonte",
        "Ficha da estante por source_id: bibliografia, avaliação, leituras, "
        "resumo, impressões, capítulos, contagens e versão.",
        _bound_fonte(cfg),
    )
    _add(
        server,
        "obter_nota",
        "Nota permanente (ZTL) por note_id: tese, definição, fonte e página.",
        _bound_nota(cfg),
    )
    _add(
        server,
        "obter_literatura",
        (
            "Nota de literatura granular por chunk_id. Trecho, resumo, conceitos e "
            "candidato voltam em blocos separados, nos dois modos de leitura."
        ),
        _bound_literatura(cfg),
    )
    _add(
        server,
        "listar_estante",
        "Lista a estante com os mesmos filtros da página: status, gênero, "
        "natureza, formato, país, modo, ano, nota mínima, texto, favorito e tipo.",
        _bound_estante(cfg),
    )
    _add(
        server,
        "buscar_notas",
        "Busca lexical (FTS) nas notas permanentes. Não usa embedding.",
        _bound_busca(cfg),
    )
    for uri, name, fn in (
        ("zettel://estante/esquema", "esquema_estante", lambda: _esquema_markdown(cfg)),
        (
            "zettel://fonte/{source_id}",
            "fonte",
            lambda source_id: _markdown_of(fonte(cfg, source_id)),
        ),
        ("zettel://nota/{note_id}", "nota", lambda note_id: _markdown_of(nota(cfg, note_id))),
        (
            "zettel://literatura/{chunk_id}",
            "literatura",
            lambda chunk_id: _markdown_of(literatura(cfg, chunk_id)),
        ),
    ):
        server.resource(uri, name=name, mime_type="text/markdown")(threaded_text(server, name, fn))


def _add(server: MCPServer, name: str, description: str, fn) -> None:
    server.add_tool(
        threaded(server, name, fn),
        name=name,
        description=description,
        structured_output=False,
    )


def _bound_esquema(cfg):
    def esquema_estante() -> Any:
        return answer(*_esquema(cfg))

    return esquema_estante


def _bound_fonte(cfg):
    def obter_fonte(source_id: str) -> Any:
        return fonte(cfg, source_id)

    return obter_fonte


def _bound_nota(cfg):
    def obter_nota(note_id: str) -> Any:
        return nota(cfg, note_id)

    return obter_nota


def _bound_literatura(cfg):
    def obter_literatura(chunk_id: str) -> Any:
        return literatura(cfg, chunk_id)

    return obter_literatura


def _bound_estante(cfg):
    def listar_estante(
        status: str = "",
        genre: str = "",
        nature: str = "",
        format: str = "",
        country: str = "",
        reading_mode: str = "",
        year: int | None = None,
        min_score: float | None = None,
        query: str = "",
        favorite: bool = False,
        document_type: str = "",
        sort: str = "code",
        limit: int = HITS_DEFAULT,
    ) -> Any:
        return answer(
            *_estante(
                cfg,
                status=status,
                genre=genre,
                nature=nature,
                fmt=format,
                country=country,
                reading_mode=reading_mode,
                year=year,
                min_score=min_score,
                query=query,
                favorite=favorite,
                document_type=document_type,
                sort=sort,
                limit=limit,
            )
        )

    return listar_estante


def _bound_busca(cfg):
    def buscar_notas(query: str, limit: int = HITS_DEFAULT) -> Any:
        return answer(*_busca(cfg, query, limit))

    return buscar_notas


def _clip(value: str, cap: int = 200) -> str:
    return " ".join(str(value or "").split())[:cap]


def _hits(limit: int) -> int:
    try:
        number = int(limit)
    except (TypeError, ValueError) as exc:
        raise ToolFailure("limit precisa ser um inteiro.") from exc
    return min(max(number, 1), HITS_MAX)


def _require_id(value: str, label: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 200:
        raise ToolFailure(f"{label} ausente ou longo demais.")
    return text


def _open(cfg):
    from zettel.state import StateDB

    return StateDB(cfg.state_db_path)


def _schema(cfg):
    from zettel.library.schema import LibrarySchemaError, schema_for

    try:
        return schema_for(cfg)
    except LibrarySchemaError as exc:
        raise ToolFailure("O vocabulário da estante não pôde ser lido.") from exc


def _esquema(cfg) -> tuple[str, dict[str, Any]]:
    from zettel.library.book_file import (
        FORMAT_LABELS,
        NATURE_LABELS,
        READING_MODE_LABELS,
        STATUS_LABELS,
    )

    schema = _schema(cfg)
    profiles = [
        {
            "name": profile.name,
            "label": profile.label or profile.name,
            "when": {
                "genres_any": list(profile.when.genres_any),
                "nature": profile.when.nature,
                "translated": profile.when.translated,
            },
            "weights": dict(profile.weights),
        }
        for profile in schema.profiles
    ]
    data = {
        "genres": [
            {
                "name": name,
                "group": spec.group,
                "nature": spec.nature,
                "reflective": spec.reflective,
            }
            for name, spec in schema.genres.items()
        ],
        "genre_groups": dict(schema.genre_groups),
        "subjects": list(schema.subjects),
        "formats": FORMAT_LABELS,
        "statuses": STATUS_LABELS,
        "natures": NATURE_LABELS,
        "reading_modes": READING_MODE_LABELS,
        "scale": {"min": schema.scale.min, "max": schema.scale.max, "step": schema.scale.step},
        "criteria": {key: spec.label for key, spec in schema.criteria.items()},
        "profiles": profiles,
    }
    lines = [
        "# Esquema da estante",
        "",
        f"Escala: {schema.scale.min:g} a {schema.scale.max:g}.",
        "",
        "## Perfis",
    ]
    for profile in profiles:
        weights = ", ".join(f"{key} ({weight:g})" for key, weight in profile["weights"].items())
        lines.append(f"- {profile['label']}: {weights}")
    return "\n".join(lines), data


def _esquema_markdown(cfg) -> str:
    markdown, _data = _esquema(cfg)
    return markdown


def fonte(cfg, source_id: str) -> Any:
    return answer(*_fonte(cfg, source_id))


def _fonte(cfg, source_id: str) -> tuple[str, dict[str, Any]]:
    from zettel.library import book_file as bf
    from zettel.library.linking import note_groups, work_note_totals
    from zettel.library.mirror import refresh
    from zettel.library.rating import rate
    from zettel.library.reading_mode import effective_nature, effective_reading_mode

    source_id = _require_id(source_id, "source_id")
    try:
        book = bf.load_book(cfg, source_id)
    except bf.BookNotFound as exc:
        raise ToolFailure("Fonte não encontrada.") from exc
    schema = _schema(cfg)
    db = _open(cfg)
    try:
        refresh(db, cfg)
        row = db.get_source(source_id) or {}
        chapters = db.get_chapters_for_source(source_id) if row else []
        lit_count, ztl_count = work_note_totals(note_groups(db, source_id))
    finally:
        db.close()
    rating = rate(schema, book.meta)
    from zettel.bibliography import bibliographic_metadata_from_shelf, format_abnt
    from zettel.library.source_body import shelf_gaps

    reference = format_abnt(bibliographic_metadata_from_shelf(book.meta)).strip()
    gaps = shelf_gaps(book.meta)
    chapter_lines = [
        f"- {chapter['chapter_id']} {chapter['locator']} — {chapter['title']}"
        for chapter in chapters
    ]
    prose, cut = delimited(
        "\n".join(
            [
                f"Título: {book.title}",
                f"Autores: {', '.join(book.authors)}",
                f"Editora: {book.meta.get('publisher') or ''}",
                f"Local: {book.meta.get('place') or ''}",
                f"Edição: {book.meta.get('edition') or ''}",
                f"Tradutor: {book.meta.get('translator') or ''}",
                f"Ano da edição: {book.meta.get('year') or ''}",
                f"Ano da primeira publicação: {book.meta.get('original_publication_year') or ''}",
                f"Referência: {reference or row.get('abnt_reference') or ''}",
                f"Faltando: {', '.join(gaps) if gaps else 'nada'}",
                "Capítulos:",
                "\n".join(chapter_lines) or "—",
                "Resumo:",
                bf.section_text(book.body, bf.SUMMARY_HEADING),
                "Impressões:",
                bf.section_text(book.body, bf.IMPRESSIONS_HEADING),
            ]
        )
    )
    data = {
        "source_id": book.source_id,
        "version": book.version,
        "code": book.code,
        "bibliography": {
            "year": book.meta.get("year"),
            "isbn": book.meta.get("isbn") or "",
            "doi": book.meta.get("doi") or "",
            "document_type": book.meta.get("document_type") or "",
            "edition": book.meta.get("edition") or "",
            "translator": book.meta.get("translator") or "",
            "publisher": book.meta.get("publisher") or "",
            "place": book.meta.get("place") or "",
            "original_publication_year": book.meta.get("original_publication_year") or "",
        },
        "genres": book.genres,
        "nature": effective_nature(book.meta, schema),
        "reading_mode": effective_reading_mode(book.meta, schema),
        "status": book.status,
        "format": book.format,
        "rating": {
            "profile": rating.profile.name if rating.profile else "",
            "score": rating.score,
            "complete": rating.complete,
            "lines": [
                {"key": line.key, "label": line.label, "weight": line.weight, "value": line.value}
                for line in rating.lines
            ],
        },
        "readings": [{"start": item.start, "end": item.end} for item in book.readings],
        "faltando": gaps,
        "chapters": [
            {"chapter_id": chapter["chapter_id"], "locator": chapter["locator"]}
            for chapter in chapters
        ],
        "lit_count": lit_count,
        "ztl_count": ztl_count,
        "truncated": cut,
    }
    markdown = "\n".join(
        [
            f"Fonte `{book.source_id}`",
            f"Versão: {book.version}",
            f"Código: {book.code}",
            f"Status: {book.status} · Formato: {book.format}",
            f"LIT: {lit_count} · ZTL: {ztl_count}",
            "",
            prose,
        ]
    )
    return markdown, data


def nota(cfg, note_id: str) -> Any:
    return answer(*_nota(cfg, note_id))


def _nota(cfg, note_id: str) -> tuple[str, dict[str, Any]]:
    from zettel.note_content import note_sections

    note_id = _require_id(note_id, "note_id")
    db = _open(cfg)
    try:
        row = db.get_note(note_id)
        source = db.get_source(row["source_id"]) if row and row.get("source_id") else None
    finally:
        db.close()
    if row is None:
        raise ToolFailure("Nota não encontrada.")
    front = _json_object(row.get("frontmatter_json"))
    sections = note_sections(row.get("title") or "", row.get("body") or "")
    block, cut = delimited(
        "\n".join(
            [
                f"Título: {row.get('title') or ''}",
                f"Fonte: {(source or {}).get('title') or ''}",
                f"Tese: {sections['thesis']}",
                f"Definição: {sections['definition']}",
                f"Limites: {sections['limits']}",
            ]
        )
    )
    page = front.get("page")
    data = {
        "note_id": note_id,
        "source_id": row.get("source_id") or "",
        "page": page,
        "truncated": cut,
    }
    page_label = page if page is not None else "—"
    markdown = "\n".join(
        [
            f"Nota `{note_id}`",
            f"Fonte: `{data['source_id']}`",
            f"Página: {page_label}",
            "",
            block,
        ]
    )
    return markdown, data


def literatura(cfg, chunk_id: str) -> Any:
    return answer(*_literatura(cfg, chunk_id))


def _literatura(cfg, chunk_id: str) -> tuple[str, dict[str, Any]]:
    from zettel.markdown_fences import h2_section

    chunk_id = _require_id(chunk_id, "chunk_id")
    db = _open(cfg)
    try:
        row = db.get_chunk(chunk_id)
    finally:
        db.close()
    if row is None:
        raise ToolFailure("Literatura não encontrada.")
    summary = _json_object(row.get("summary_json"))
    body = row.get("literature_body") or ""
    if body:
        resumo = h2_section(body, "Resumo")
        conceitos = h2_section(body, "Conceitos-chave")
    else:
        resumo = str(summary.get("summary") or "")
        tags = [str(tag).strip() for tag in summary.get("key_concepts") or [] if str(tag).strip()]
        conceitos = " ".join(tag if tag.startswith("#") else f"#{tag.lstrip('#')}" for tag in tags)
    candidate_lines = []
    for candidate in summary.get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("thesis"):
            continue
        thesis = str(candidate.get("thesis"))[:SNIPPET_CAP]
        definition = str(candidate.get("definition") or "")[:SNIPPET_CAP]
        candidate_lines.append(f"- {thesis}" + (f" — {definition}" if definition else ""))
    block, cut = delimited(
        "\n".join(
            [
                f"Trecho:\n{row.get('text') or ''}",
                f"Resumo:\n{resumo}",
                "Conceitos:",
                conceitos or "—",
                "Candidato:",
                "\n".join(candidate_lines) or "—",
            ]
        )
    )
    page = row.get("page_in_book")
    data = {
        "chunk_id": chunk_id,
        "source_id": row.get("source_id") or "",
        "page": page,
        "truncated": cut,
    }
    page_label = page if page is not None else "—"
    markdown = "\n".join(
        [
            f"Literatura `{chunk_id}`",
            f"Fonte: `{data['source_id']}`",
            f"Página: {page_label}",
            "",
            block,
        ]
    )
    return markdown, data


def _estante(cfg, **filters) -> tuple[str, dict[str, Any]]:
    from zettel.library.mirror import refresh
    from zettel.state.books import SHELF_SORTS

    limit = _hits(filters.get("limit", HITS_DEFAULT))
    sort = filters.get("sort") or "code"
    if sort not in SHELF_SORTS:
        sort = "code"
    year = _optional_int(filters.get("year"), "year")
    min_score = _optional_float(filters.get("min_score"), "min_score")
    db = _open(cfg)
    try:
        refresh(db, cfg)
        rows = db.list_shelf_rows(
            list(cfg.library.document_types),
            status=_clip(filters.get("status") or "", 40),
            genre=_clip(filters.get("genre") or "", 80),
            nature=_clip(filters.get("nature") or "", 40),
            format=_clip(filters.get("fmt") or "", 40),
            country=_clip(filters.get("country") or "", 80),
            reading_mode=_clip(filters.get("reading_mode") or "", 40),
            document_type=_clip(filters.get("document_type") or "", 40),
            year=year,
            min_score=min_score,
            query=_clip(filters.get("query") or "", 200),
            favorite=bool(filters.get("favorite")),
            sort=sort,
        )
    finally:
        db.close()
    shown = rows[:limit]
    items = [
        {
            "source_id": row["source_id"],
            "status": row["status"],
            "format": row["format"],
            "nature": row["nature"],
            "score": row["score"],
            "code": row["code"],
        }
        for row in shown
    ]
    shelf_lines = []
    for row in shown:
        authors = ", ".join(_json_list(row.get("authors_json")))
        shelf_lines.append(f"- `{row['source_id']}` {row['code']} — {row['title']} — {authors}")
    block, cut = delimited("\n".join(shelf_lines))
    return (
        f"# Estante ({len(rows)})\n\n{block}",
        {"total": len(rows), "items": items, "truncated": len(rows) > limit or cut},
    )


def _busca(cfg, query: str, limit: int = HITS_DEFAULT) -> tuple[str, dict[str, Any]]:
    from zettel.note_content import note_sections

    query = _clip(query, 200)
    if not query:
        raise ToolFailure("A busca precisa de um texto.")
    limit = _hits(limit)
    db = _open(cfg)
    try:
        hits = db.search_notes_fts(query, limit)
        notes = db.get_notes_by_ids([hit["note_id"] for hit in hits])
    finally:
        db.close()
    items = []
    blocks = []
    for hit in hits:
        row = notes.get(hit["note_id"])
        if row is None:
            continue
        title = row.get("title") or ""
        thesis = note_sections(title, row.get("body") or "")["thesis"]
        snippet, cut = delimited(f"Título: {title}\nTese: {thesis}", cap=SNIPPET_CAP)
        items.append(
            {
                "note_id": hit["note_id"],
                "source_id": row.get("source_id") or "",
                "rank": hit["rank"],
                "truncated": cut,
            }
        )
        blocks.append(snippet)
    lines = [f"# Notas ({len(items)})", ""]
    for item, snippet in zip(items, blocks, strict=True):
        lines.extend([f"## `{item['note_id']}`", snippet, ""])
    text = "\n".join(lines).rstrip()
    return text + ("\n" if text else ""), {"items": items}


def _optional_int(value: Any, label: str) -> int | None:
    if value in ("", None):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ToolFailure(f"{label} precisa ser um inteiro.") from exc


def _optional_float(value: Any, label: str) -> float | None:
    if value in ("", None):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ToolFailure(f"{label} precisa ser um número.") from exc


def _markdown_of(result) -> str:
    markdown = result.content[0].text if result.content else ""
    if result.is_error:
        raise ToolFailure(markdown or "Não encontrado.")
    return markdown


def _json_object(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item]
