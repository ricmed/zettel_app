"""Corpo do SRC: cabeçalho bibliográfico, seções do autor e notas de leitura.

A colheita e o rebuild regravam o arquivo inteiro e, com isso, apagavam a análise.
Os dois passam a trocar só o cabeçalho (metadados, Referência ABNT, Índice de
Literatura) e a recolocar os H2 que o autor já tinha escrito, na ordem em que
estavam. O bloco de notas é refeito das LIT e ZTL da fonte.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from zettel.markdown_fences import headings_outside_fences

NOTES_HEADING = "Notas de leitura"
NOTES_BLOCK = "auto-book-notes"
BIBLIOGRAPHIC_HEADINGS = frozenset({"Referencia ABNT", "Indice de Literatura"})

# Campos de leitor. Título, autores, ISBN e a bibliografia não estão aqui:
# continuam uma vez só, nas chaves que o SRC já tinha.
READER_FIELDS = (
    "code_number",
    "code",
    "original_title",
    "series",
    "series_number",
    "country",
    "original_language",
    "original_publication_year",
    "genres",
    "subjects",
    "nature",
    "reading_mode",
    "format",
    "status",
    "readings",
    "cover",
    "ratings",
    "rating_profile",
    "score",
    "favorite",
    "page_count",
    "work_id",
)
LIST_FIELDS = frozenset({"genres", "subjects", "readings"})

_H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_NOTES = re.compile(
    rf"<!--\s*zettel:{NOTES_BLOCK}:start\s*-->(.*?)<!--\s*zettel:{NOTES_BLOCK}:end\s*-->",
    re.DOTALL,
)


def reader_fields_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """Campos de leitor que o espelho guarda, no formato do frontmatter.

    O rebuild de um SRC que sumiu do disco não tem arquivo antigo para fundir.
    Sem isto, a próxima leitura do espelho gravaria vazio por cima da linha.
    """
    import json

    def parsed(key: str, kind: type) -> Any:
        try:
            value = json.loads(row.get(key) or "")
        except (json.JSONDecodeError, TypeError):
            return None
        return value if isinstance(value, kind) else None

    fields: dict[str, Any] = {}
    for key in (
        "code",
        "format",
        "status",
        "original_title",
        "series",
        "country",
        "original_language",
        "nature",
        "reading_mode",
        "cover",
        "rating_profile",
        "work_id",
    ):
        text = str(row.get(key) or "").strip()
        if text:
            fields[key] = text
    for key in ("code_number", "series_number", "original_publication_year", "page_count"):
        value = row.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            fields[key] = value
    if row.get("score") is not None:
        fields["score"] = row["score"]
    if row.get("favorite"):
        fields["favorite"] = True
    for key, column, kind in (
        ("genres", "genres_json", list),
        ("subjects", "subjects_json", list),
        ("readings", "readings_json", list),
        ("ratings", "ratings_json", dict),
    ):
        value = parsed(column, kind)
        if value:
            fields[key] = value
    return fields


def blank(value: Any) -> bool:
    """Vazio para um campo de leitor: ausente, texto em branco, lista ou mapa vazio."""
    return value is None or value in ("", [], {})


def author_sections(body: str) -> list[tuple[str, str]]:
    """H2 do autor fora de fences, na ordem do arquivo: ``(título, bloco)``.

    O bloco inclui o marcador ``##``. Ficam de fora o cabeçalho bibliográfico
    e a seção de notas de leitura, que o código regrava.
    """
    matches = headings_outside_fences(_H2, body or "")
    found: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        title = match.group(1).strip()
        if title in BIBLIOGRAPHIC_HEADINGS or title == NOTES_HEADING:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        found.append((title, body[match.start() : end].strip()))
    return found


def section_body(block: str) -> str:
    """O texto sob o H2, sem o marcador."""
    lines = (block or "").split("\n", 1)
    return lines[1].strip() if len(lines) > 1 else ""


def notes_inner(body: str) -> str | None:
    """O miolo do bloco de notas, se a seção existir."""
    match = _NOTES.search(body or "")
    return match.group(1).strip("\n") if match else None


def render_notes(inner: str) -> str:
    text = (inner or "").strip("\n")
    return (
        f"## {NOTES_HEADING}\n\n"
        f"<!-- zettel:{NOTES_BLOCK}:start -->\n"
        f"{text}\n"
        f"<!-- zettel:{NOTES_BLOCK}:end -->\n"
    )


def assemble_body(
    header: str,
    sections: list[tuple[str, str]],
    notes: str | None,
) -> str:
    """Cabeçalho, seções do autor e, se houver, a seção de notas já renderizada."""
    parts = [header.strip()]
    parts.extend(block.strip() for _title, block in sections if block.strip())
    if notes:
        parts.append(notes.strip())
    return "\n\n".join(part for part in parts if part) + "\n"


def promote_page_count(meta: dict[str, Any]) -> None:
    """Inteiro em ``pages`` vira ``page_count``. Texto permanece o intervalo.

    Quem regrava o SRC classifica o valor uma vez. O leitor não consulta ``pages``.
    """
    pages = meta.get("pages")
    if isinstance(pages, bool) or not isinstance(pages, int):
        return
    if blank(meta.get("page_count")):
        meta["page_count"] = pages
    meta.pop("pages", None)


def merge_frontmatter(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """O cabeçalho novo por cima do antigo, sem apagar leitura nem ``created_at``.

    Uma chave de leitor que o cabeçalho novo traz vazia não apaga a que já
    estava no arquivo. ``book_id`` não entra. Um ``pages`` inteiro vira
    ``page_count`` antes da fusão, para o intervalo novo ocupar a chave.
    """
    merged = {key: value for key, value in old.items() if key != "book_id"}
    promote_page_count(merged)
    for key, value in new.items():
        if key == "book_id":
            continue
        if key == "created_at" and old.get("created_at"):
            continue
        if key in READER_FIELDS and blank(value) and not blank(old.get(key)):
            continue
        merged[key] = value
    merged["type"] = "source"
    return merged


def merge_body(new_header: str, old_body: str, *, notes: str | None) -> str:
    """Cabeçalho bibliográfico novo, seções do autor antigas, notas refeitas.

    ``notes is None`` recoloca a seção de notas que já estava no arquivo, quando
    houver. Uma string (mesmo vazia) regrava a seção a partir das notas da fonte.
    """
    kept = author_sections(old_body)
    if notes is None:
        previous = _notes_block(old_body)
        rendered = previous
    else:
        rendered = render_notes(notes)
    return assemble_body(new_header, kept, rendered)


def _notes_block(body: str) -> str | None:
    matches = headings_outside_fences(_H2, body or "")
    for index, match in enumerate(matches):
        if match.group(1).strip() != NOTES_HEADING:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        return body[match.start() : end].strip()
    return None


def write_source_preserving(
    path: Path,
    meta: dict[str, Any],
    body: str,
    *,
    notes: str | None = None,
) -> None:
    """Grava o SRC. Se o arquivo existe, preserva leitura e seções do autor."""
    from zettel.vault import parse_frontmatter, safe_write_note

    if path.is_file():
        old_meta, old_body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if isinstance(old_meta, dict) and old_meta:
            meta = merge_frontmatter(old_meta, meta)
            body = merge_body(body, old_body, notes=notes)
        elif notes is not None:
            body = assemble_body(body, [], render_notes(notes))
    elif notes is not None:
        body = assemble_body(body, [], render_notes(notes))
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_write_note(path, meta, body)


_HEADER_PASSTHROUGH = (
    "total_pages_file",
    "total_pages_book",
    "page_offset",
    "page_offset_confidence",
    "content_start_file_page",
    "content_start_book_page",
    "processing_status",
    "total_chunks",
    "docling_config_hash",
    "cost_usd_total",
    "cost_usd_llm",
    "cost_usd_embedding",
    "tokens_prompt",
    "tokens_completion",
    "tokens_embedding",
)

_GAP_LABELS = {
    "authors": "autor",
    "title": "título",
    "place": "local",
    "publisher": "editora",
    "year": "ano",
    "subtitle": "subtítulo",
    "original_title": "título original",
    "series": "série",
    "country": "país",
    "original_language": "idioma",
    "original_publication_year": "ano da primeira publicação",
    "pages": "páginas",
    "page_count": "páginas",
    "edition": "edição",
    "translator": "tradutor",
    "isbn": "ISBN",
    "series_number": "número na série",
    "institution": "instituição",
    "degree": "grau",
    "journal": "periódico",
    "chapter_authors": "autores do capítulo",
    "chapter_title": "título do capítulo",
    "book_title": "título do livro",
    "url": "URL",
    "accessed_at": "data de acesso",
    "event_name": "evento",
}
_SHELF_EXTRAS = (
    "subtitle",
    "original_title",
    "series",
    "country",
    "original_language",
    "original_publication_year",
    "page_count",
    "edition",
    "translator",
)


def refresh_source_header(book: Any, *, vault_timezone: str) -> None:
    """Regrava cabeçalho e ABNT a partir da ficha, sem apagar resumo nem impressões.

    Paginação, custo e a bibliografia que o formulário não editou voltam do meta
    atual. Um ``pages`` inteiro vira ``page_count`` e não entra na ABNT.
    """
    from zettel.bibliography import (
        bibliographic_metadata_from_shelf,
        format_abnt,
        frontmatter_biblio_fields,
    )
    from zettel.vault import build_source_note

    meta = book.meta
    promote_page_count(meta)
    source_id = str(getattr(book, "source_id", "") or meta.get("source_id") or "")
    citekey = str(meta.get("citekey") or "").strip() or source_id.lstrip("@")
    authors = [str(item).strip() for item in book.authors if str(item).strip()]
    year = meta.get("year")
    if isinstance(year, str) and year.isdecimal():
        year = int(year)
    if isinstance(year, bool) or not isinstance(year, int):
        year = None
    biblio = bibliographic_metadata_from_shelf(meta)
    reference = format_abnt(biblio).strip()
    passed = {
        key: meta[key] for key in _HEADER_PASSTHROUGH if key in meta and meta[key] not in (None, "")
    }
    new_meta, new_body = build_source_note(
        source_id,
        citekey,
        str(meta.get("title") or ""),
        authors,
        year,
        str(meta.get("origin_path") or ""),
        str(meta.get("origin_type") or "md"),
        str(meta.get("checksum") or ""),
        origin=str(meta.get("origin") or "manual"),
        document_type=biblio.document_type,
        biblio_fields=frontmatter_biblio_fields(biblio) or None,
        abnt_reference=reference or None,
        vault_timezone=vault_timezone,
        **passed,
    )
    book.meta = merge_frontmatter(dict(meta), new_meta)
    book.body = merge_body(new_body, book.body or "", notes=None)


def _gap_blank(meta: dict[str, Any], field: str) -> bool:
    if field == "authors":
        raw = meta.get("author")
        if raw in (None, "", []):
            raw = meta.get("authors")
        if isinstance(raw, str):
            raw = [raw]
        return not [item for item in (raw or []) if str(item).strip()]
    if field == "page_count":
        value = meta.get("page_count")
        return isinstance(value, bool) or not isinstance(value, int)
    if field == "pages":
        value = meta.get("pages")
        if (
            meta.get("document_type") == "capitulo_livro"
            and isinstance(value, int)
            and not isinstance(value, bool)
        ):
            return True
        return blank(value)
    if field in ("year", "original_publication_year", "series_number"):
        value = meta.get(field)
        return isinstance(value, bool) or not isinstance(value, int)
    value = meta.get(field)
    if isinstance(value, str):
        return not value.strip()
    return blank(value)


def shelf_gaps(meta: dict[str, Any]) -> list[str]:
    """O que a ficha ainda não tem. A lista informa; não recusa a gravação.

    Os obrigatórios da ABNT entram pelo tipo. Subtítulo, país e o restante da
    obra entram em qualquer tipo. Formato, status e tipo preenchidos pelo padrão
    ficam de fora. Periódico não aparece como falta de um livro.
    """
    from zettel.bibliography import DOCUMENT_TYPES, REQUIRED_FIELDS

    document_type = str(meta.get("document_type") or "livro")
    if document_type not in DOCUMENT_TYPES:
        document_type = "livro"
    labels: list[str] = []
    seen: set[str] = set()

    def add(field: str) -> None:
        if field in seen:
            return
        seen.add(field)
        if _gap_blank(meta, field):
            labels.append(_GAP_LABELS[field])

    for field in REQUIRED_FIELDS[document_type]:
        add(field)
    for field in _SHELF_EXTRAS:
        add(field)
    if not _gap_blank(meta, "series") and _gap_blank(meta, "series_number"):
        add("series_number")
    if document_type in ("livro", "capitulo_livro"):
        add("isbn")
    readings = meta.get("readings") if isinstance(meta.get("readings"), list) else []
    finished = any(isinstance(item, dict) and item.get("end") for item in readings)
    if meta.get("status") == "lido" and not finished:
        labels.append("término da leitura")
    return labels
