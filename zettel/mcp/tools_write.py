"""Cadastro pelo MCP: obra, ficha, avaliação, leitura, literatura e nota sem modelo.

``buscar_obra`` é leitura de rede e não olha os interruptores. As outras exigem
``web.mcp_allow_write``. ``sugerir_ligacoes`` também exige ``web.mcp_allow_paid``,
porque escreve o arquivo e abre o índice. Quem escreve pega ``zettel.lock``.
"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from zettel.mcp.dispatch import ToolFailure, answer, delimited, run_locked, threaded

_PROVIDERS = {
    "google": "google_books",
    "google_books": "google_books",
    "open_library": "open_library",
}


def register_write(server: MCPServer, cfg: Any, application: Any = None) -> None:
    """As tools de cadastro. O cfg é o da subida do processo."""
    specs = (
        (
            "buscar_obra",
            (
                "Pesquisa um ISBN ou título num catálogo (google ou open_library) "
                "e no Wikidata. O texto nomeia a contagem do catálogo. "
                "Não grava e não aceita URL."
            ),
            _bound_buscar(cfg),
        ),
        (
            "cadastrar_fonte",
            (
                "Cria a ficha. Título obrigatório. Tipos: livro, capitulo_livro, "
                "artigo_periodico, artigo_internet, material_curso, tese, anais_evento, "
                "relatorio. Quadrinho é gênero, não tipo. Autores, um nome por linha. "
                "page_count é a contagem; pages é o intervalo. "
                "Capítulo de livro grava e a estante não o lista."
            ),
            _bound_cadastrar(cfg),
        ),
        (
            "atualizar_fonte",
            (
                "Grava obra, edição e leitura se a versão ainda for a lida. "
                "Argumento vazio mantém o valor. Versão velha pede para reler. "
                "Autores, um nome por linha."
            ),
            _bound_atualizar(cfg),
        ),
        (
            "avaliar_fonte",
            (
                "Grava só os critérios com peso no perfil, na escala 1-5. "
                "O resto volta em ignored e não entra na média."
            ),
            _bound_avaliar(cfg),
        ),
        (
            "registrar_leitura",
            "Abre ou fecha uma leitura da ficha. action: start ou finish.",
            _bound_leitura(cfg),
        ),
        (
            "cadastrar_literatura",
            (
                "Cria uma nota de leitura granular e adota na hora. A fonte precisa existir. "
                "Resumo, conceitos separados por vírgula e candidato são campos diferentes "
                "e valem nos dois modos de leitura."
            ),
            _bound_literatura(cfg),
        ),
        (
            "atualizar_literatura",
            (
                "Atualiza campos de uma nota de literatura granular manual já existente "
                "e readota. Não toca ZTLs."
            ),
            _bound_atualizar_literatura(cfg),
        ),
        (
            "cadastrar_nota",
            (
                "Com usar_modelo falso, escreve o scaffold da ZTL e sincroniza, sem LLM. "
                "Com usar_modelo verdadeiro, só enfileira se confirmar for verdadeiro."
            ),
            _bound_nota(cfg, application),
        ),
        (
            "sugerir_ligacoes",
            "Escreve sugestões em auto-connections. Exige escrita e tool paga ligadas.",
            _bound_sugerir(cfg),
        ),
    )
    for name, description, fn in specs:
        server.add_tool(
            threaded(server, name, fn),
            name=name,
            description=description,
            structured_output=False,
        )


def _bound_buscar(cfg):
    def buscar_obra(query: str, provider: str = "google") -> Any:
        return answer(*_buscar(cfg, query, provider))

    return buscar_obra


def _bound_cadastrar(cfg):
    def cadastrar_fonte(
        title: str,
        format: str = "fisico",
        authors: str = "",
        status: str = "",
        genres: str = "",
        subjects: str = "",
        nature: str = "",
        reading_mode: str = "",
        summary: str = "",
        impressions: str = "",
        year: str = "",
        isbn: str = "",
        publisher: str = "",
        place: str = "",
        document_type: str = "livro",
        cover_ref: str = "",
        subtitle: str = "",
        original_title: str = "",
        series: str = "",
        series_number: str = "",
        country: str = "",
        original_language: str = "",
        original_publication_year: str = "",
        page_count: str = "",
        pages: str = "",
        reading_end: str = "",
        edition: str = "",
        translator: str = "",
        doi: str = "",
        journal: str = "",
        volume: str = "",
        issue: str = "",
        url: str = "",
        accessed_at: str = "",
        site_name: str = "",
        published_at: str = "",
        institution: str = "",
        course: str = "",
        discipline: str = "",
        degree: str = "",
        advisor: str = "",
        event_name: str = "",
        report_number: str = "",
        chapter_authors: str = "",
        chapter_title: str = "",
        book_title: str = "",
        book_editors: str = "",
    ) -> Any:
        payload = {key: value for key, value in locals().items() if key != "cfg"}
        return answer(*_cadastrar(cfg, **payload))

    return cadastrar_fonte


def _bound_atualizar(cfg):
    def atualizar_fonte(
        source_id: str,
        version: str,
        title: str = "",
        format: str = "",
        authors: str = "",
        status: str = "",
        genres: str = "",
        subjects: str = "",
        nature: str = "",
        reading_mode: str = "",
        summary: str = "",
        impressions: str = "",
        year: str = "",
        isbn: str = "",
        publisher: str = "",
        place: str = "",
        document_type: str = "",
        subtitle: str = "",
        original_title: str = "",
        series: str = "",
        series_number: str = "",
        country: str = "",
        original_language: str = "",
        original_publication_year: str = "",
        page_count: str = "",
        pages: str = "",
        reading_end: str = "",
        edition: str = "",
        translator: str = "",
        doi: str = "",
        journal: str = "",
        volume: str = "",
        issue: str = "",
        url: str = "",
        accessed_at: str = "",
        site_name: str = "",
        published_at: str = "",
        institution: str = "",
        course: str = "",
        discipline: str = "",
        degree: str = "",
        advisor: str = "",
        event_name: str = "",
        report_number: str = "",
        chapter_authors: str = "",
        chapter_title: str = "",
        book_title: str = "",
        book_editors: str = "",
    ) -> Any:
        payload = {key: value for key, value in locals().items() if key != "cfg"}
        return answer(*_atualizar(cfg, **payload))

    return atualizar_fonte


def _bound_avaliar(cfg):
    def avaliar_fonte(
        source_id: str,
        ratings: dict[str, float] | None = None,
        rating_profile: str = "",
    ) -> Any:
        return answer(*_avaliar(cfg, source_id, ratings or {}, rating_profile))

    return avaliar_fonte


def _bound_leitura(cfg):
    def registrar_leitura(source_id: str, action: str, date: str = "") -> Any:
        return answer(*_leitura(cfg, source_id, action, date))

    return registrar_leitura


def _bound_literatura(cfg):
    def cadastrar_literatura(
        source_id: str,
        topic: str,
        excerpt: str = "",
        page: int | None = None,
        summary: str = "",
        concepts: str = "",
        candidate: str = "",
        reflection_kind: str = "",
        characters: str = "",
    ) -> Any:
        return answer(
            *_literatura(
                cfg,
                source_id=source_id,
                topic=topic,
                excerpt=excerpt,
                page=page,
                summary=summary,
                concepts=concepts,
                candidate=candidate,
                reflection_kind=reflection_kind,
                characters=characters,
            )
        )

    return cadastrar_literatura


def _bound_atualizar_literatura(cfg):
    def atualizar_literatura(
        chunk_id: str,
        excerpt: str = "",
        page: int | None = None,
        summary: str = "",
        concepts: str = "",
        candidate: str = "",
        reflection_kind: str = "",
        characters: str = "",
    ) -> Any:
        return answer(
            *_atualizar_literatura(
                cfg,
                chunk_id=chunk_id,
                excerpt=excerpt,
                page=page,
                summary=summary,
                concepts=concepts,
                candidate=candidate,
                reflection_kind=reflection_kind,
                characters=characters,
            )
        )

    return atualizar_literatura


def _bound_nota(cfg, application):
    def cadastrar_nota(chunk_id: str, usar_modelo: bool = False, confirmar: bool = False) -> Any:
        return answer(*_nota(cfg, application, chunk_id, usar_modelo, confirmar))

    return cadastrar_nota


def _bound_sugerir(cfg):
    def sugerir_ligacoes(note_id: str) -> Any:
        return answer(*_sugerir(cfg, note_id))

    return sugerir_ligacoes


def _write_on(cfg) -> None:
    from zettel.mcp.dispatch import person_confirmed

    if person_confirmed.get():
        return
    if not cfg.web.mcp_allow_write:
        raise ToolFailure("A escrita pelo MCP está desligada.")


def _both_on(cfg) -> None:
    from zettel.mcp.dispatch import person_confirmed

    _write_on(cfg)
    if person_confirmed.get():
        return
    if not cfg.web.mcp_allow_paid:
        raise ToolFailure("As tools pagas do MCP estão desligadas.")


def _public(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    if "http://" in text or "https://" in text or ":\\" in text or text.startswith("/"):
        return "A operação não pôde ser concluída."
    return text[:500]


def _names(value: str) -> list[str]:
    """Um nome por linha. Vírgula não separa: "Tolkien, J. R. R." é uma pessoa."""
    return [item.strip() for item in str(value or "").splitlines() if item.strip()][:40]


def _items(value: str) -> list[str]:
    parts = str(value or "").replace("\n", ",").split(",")
    return [item.strip() for item in parts if item.strip()][:40]


def _clip(value: str, cap: int = 20_000) -> str:
    return str(value or "").replace("\r\n", "\n")[:cap]


def _require(value: str, label: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 200:
        raise ToolFailure(f"{label} ausente ou longo demais.")
    return text


def _open(cfg):
    from zettel.state import StateDB

    return StateDB(cfg.state_db_path)


def _finish(cfg, db, book) -> Any:
    from zettel.library.mirror import refresh
    from zettel.sync import sync_source_note

    sync_source_note(cfg, db, book.path)
    refresh(db, cfg)
    return book


def _form(book, **overlay) -> dict[str, Any]:
    meta = book.meta
    current = {
        "title": book.title,
        "authors": "\n".join(book.authors),
        "format": book.format or "fisico",
        "status": book.status or "quero_ler",
        "genres": list(book.genres),
        "subjects": list(meta.get("subjects") or []),
        "nature": meta.get("nature") or "",
        "reading_mode": meta.get("reading_mode") or "",
        "favorite": "1" if meta.get("favorite") else "",
        "code_number": str(meta.get("code_number") or ""),
        "original_title": meta.get("original_title") or "",
        "series": meta.get("series") or "",
        "country": meta.get("country") or "",
        "original_language": meta.get("original_language") or "",
        "isbn": meta.get("isbn") or "",
        "series_number": ""
        if meta.get("series_number") is None
        else str(meta.get("series_number")),
        "original_publication_year": (
            ""
            if meta.get("original_publication_year") is None
            else str(meta.get("original_publication_year"))
        ),
        "page_count": ("" if meta.get("page_count") in (None, "") else str(meta.get("page_count"))),
    }
    for key, value in overlay.items():
        if value not in ("", None, []):
            current[key] = value
    return current


def _save(cfg, book, change) -> Any:
    from zettel.library.book_file import BookConflict, save_book

    change(book)
    try:
        saved = save_book(cfg, book, expected_version=book.version)
    except BookConflict as exc:
        raise ToolFailure("A ficha mudou. Releia com obter_fonte.") from exc
    return saved


def _buscar(cfg, query: str, provider: str) -> tuple[str, dict[str, Any]]:
    from zettel.library.lookup import BookLookupError, search_books
    from zettel.library.wikidata import work_facts

    del cfg
    query = " ".join(str(query or "").split())[:200]
    if not query:
        raise ToolFailure("A pesquisa precisa de um ISBN ou de um título.")
    if "://" in query or query.lower().startswith("http"):
        raise ToolFailure("A pesquisa não aceita URL.")
    mapped = _PROVIDERS.get(str(provider or "google").strip())
    if mapped is None:
        raise ToolFailure("Provedor desconhecido. Use google ou open_library.")
    try:
        found = search_books(query, mapped)
    except BookLookupError as exc:
        raise ToolFailure(_public(exc)) from exc
    notice = ""
    facts = None
    if found and found[0].authors:
        try:
            facts = work_facts(found[0].title, found[0].authors)
        except BookLookupError:
            notice = "O Wikidata não respondeu. O catálogo veio assim mesmo."
    candidates = [_candidate(item) for item in found]
    work = _facts(facts) if facts is not None else {}
    block, _cut = delimited(_catalog_text(found, facts))
    lines = ["# Obras", ""]
    if notice:
        lines.append(notice)
    lines.append(block)
    return "\n".join(lines), {"candidates": candidates, "work": work, "notice": notice}


def _candidate(item) -> dict[str, Any]:
    cover = item.cover_ref if str(item.cover_ref).startswith(("ol:", "gb:")) else ""
    return {
        "provider": item.provider,
        "isbn": item.isbn,
        "year": item.year,
        "page_count": item.pages,
        "cover_ref": cover,
    }


def _facts(facts) -> dict[str, Any]:
    return {"year": facts.first_year, "match": facts.match}


def _catalog_text(found, facts) -> str:
    rows = []
    for item in found:
        cover = item.cover_ref if str(item.cover_ref).startswith(("ol:", "gb:")) else ""
        rows.append(
            "\n".join(
                [
                    f"Título: {item.title}",
                    f"Autores: {', '.join(item.authors)}",
                    f"Editora: {item.publisher}",
                    f"Local: {item.place}",
                    f"Categorias: {', '.join(item.categories)}",
                    f"ISBN: {item.isbn}",
                    f"Contagem do catálogo: {item.pages or ''}",
                    f"Capa: {cover}",
                ]
            )
        )
    if facts is not None:
        rows.append(
            "\n".join(
                [
                    f"Título original: {facts.original_title or ''}",
                    f"Língua: {facts.original_language or ''}",
                    f"País: {facts.country or ''}",
                ]
            )
        )
    return "\n\n".join(rows)


_TOOL_BIBLIO = (
    "subtitle",
    "edition",
    "translator",
    "publisher",
    "place",
    "isbn",
    "pages",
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
    "chapter_title",
    "book_title",
    "journal",
    "volume",
    "issue",
    "doi",
)


def _document_type(raw: str, *, default: str) -> str:
    from zettel.bibliography import DOCUMENT_TYPES

    text = str(raw or "").strip() or default
    if not text:
        return ""
    if text == "quadrinho":
        raise ToolFailure(
            "Quadrinho é um gênero, não um tipo. Use o gênero Quadrinho e o tipo livro."
        )
    if text not in DOCUMENT_TYPES:
        raise ToolFailure("Tipo de documento desconhecido.")
    return text


def _accessed(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    from zettel.library.book_file import as_date

    if as_date(text) == text:
        return text
    parts = text.replace(".", "/").split("/")
    if len(parts) == 3 and all(part.isdecimal() for part in parts) and len(parts[2]) == 4:
        day, month = int(parts[0]), int(parts[1])
        if 1 <= day <= 31 and 1 <= month <= 12:
            return text
    raise ToolFailure("Data de acesso inválida.")


def _reading_end_text(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    from zettel.library.book_file import as_date

    if as_date(text) != text:
        raise ToolFailure(f"Data inválida: {text!r} (use AAAA-MM-DD).")
    return text


def _guard_source_fields(fields: dict[str, Any], *, updating: bool) -> str:
    dtype = _document_type(
        str(fields.get("document_type") or ""),
        default="" if updating else "livro",
    )
    if fields.get("accessed_at"):
        _accessed(str(fields["accessed_at"]))
    if fields.get("reading_end"):
        _reading_end_text(str(fields["reading_end"]))
    year = str(fields.get("year") or "").strip()
    if year and not (year.isdecimal() and len(year) == 4):
        raise ToolFailure("Ano inválido.")
    return dtype


def _reader_overlay(fields: dict[str, Any]) -> dict[str, Any]:
    names = _names(fields.get("authors") or "")
    return {
        "title": fields.get("title") or "",
        "authors": "\n".join(names) if fields.get("authors") else "",
        "format": fields.get("format") or "",
        "status": fields.get("status") or "",
        "genres": _items(fields.get("genres") or "") if fields.get("genres") else "",
        "subjects": _items(fields.get("subjects") or "") if fields.get("subjects") else "",
        "nature": fields.get("nature") or "",
        "reading_mode": fields.get("reading_mode") or "",
        "original_title": fields.get("original_title") or "",
        "series": fields.get("series") or "",
        "country": fields.get("country") or "",
        "original_language": fields.get("original_language") or "",
        "isbn": fields.get("isbn") or "",
        "series_number": fields.get("series_number") or "",
        "original_publication_year": fields.get("original_publication_year") or "",
        "page_count": fields.get("page_count") or "",
    }


def _write_biblio(book: Any, fields: dict[str, Any], *, document_type: str) -> None:
    from zettel.library.sources import update_source

    updates: dict[str, Any] = {}
    for key in _TOOL_BIBLIO:
        raw = fields.get(key)
        if raw in ("", None):
            continue
        updates[key] = (
            _accessed(str(raw)) if key == "accessed_at" else " ".join(str(raw).split())[:300]
        )
    for key in ("chapter_authors", "book_editors"):
        if fields.get(key):
            names = _names(str(fields[key]))
            if names:
                updates[key] = names
    year = str(fields.get("year") or "").strip()
    if year:
        updates["year"] = int(year)
    if document_type:
        updates["document_type"] = document_type
    if updates:
        update_source(None, None, book, updates)


def _finish_header(cfg, book, fields: dict[str, Any]) -> None:
    from zettel.library.editing import apply_reading_end
    from zettel.library.source_body import refresh_source_header

    end = _reading_end_text(str(fields.get("reading_end") or ""))
    if end:
        apply_reading_end(book, end)
    refresh_source_header(book, vault_timezone=cfg.vault_timezone)


def shelf_preview(cfg: Any, name: str, args: dict[str, Any]) -> list[str]:
    """A lista ``faltando`` do cartão, antes de gravar."""
    from zettel.library.book_file import BookNotFound, load_book
    from zettel.library.source_body import shelf_gaps

    meta: dict[str, Any] = {}
    if name == "atualizar_fonte" and args.get("source_id"):
        try:
            meta = dict(load_book(cfg, str(args["source_id"])).meta)
        except BookNotFound:
            meta = {}
    else:
        meta = {
            "document_type": "livro",
            "format": "fisico",
            "status": cfg.library.initial_status,
        }
    if args.get("title"):
        meta["title"] = args["title"]
    if args.get("authors"):
        meta["author"] = _names(str(args["authors"]))
    if args.get("document_type"):
        meta["document_type"] = args["document_type"]
    if args.get("status"):
        meta["status"] = args["status"]
    count = str(args.get("page_count") or "").strip()
    if count.isdecimal():
        meta["page_count"] = int(count)
    if args.get("pages"):
        meta["pages"] = " ".join(str(args["pages"]).split())[:80]
    for key in (
        "publisher",
        "place",
        "subtitle",
        "country",
        "institution",
        "degree",
        "edition",
        "translator",
        "isbn",
        "series",
        "original_title",
        "original_language",
        "journal",
    ):
        if args.get(key):
            meta[key] = args[key]
    for key in ("year", "original_publication_year", "series_number"):
        raw = str(args.get(key) or "").strip()
        if raw.isdecimal():
            meta[key] = int(raw)
    if args.get("reading_end"):
        meta["status"] = "lido"
        meta["readings"] = [{"start": None, "end": str(args["reading_end"])}]
    return shelf_gaps(meta)


def _cadastrar(cfg, **fields) -> tuple[str, dict[str, Any]]:
    _write_on(cfg)
    cover = _cover(fields.get("cover_ref") or "")

    def work():
        return _cadastrar_locked(cfg, cover, **fields)

    book = run_locked(cfg, "cadastrar_fonte", work)
    note = ""
    if book.meta.get("document_type") == "capitulo_livro":
        note = "A estante não lista capítulo de livro."
    return _saved("Fonte cadastrada.", book, note=note)


def _cover(cover_ref: str) -> tuple[bytes, str] | None:
    from zettel.library.covers import CoverError, fetch_cover_ref
    from zettel.library.lookup import COVER_REF_RE

    ref = str(cover_ref or "").strip()
    if not ref:
        return None
    if not COVER_REF_RE.match(ref):
        raise ToolFailure("A capa é uma referência ol: ou gb:, não uma URL.")
    try:
        return fetch_cover_ref(ref, large=True)
    except CoverError as exc:
        raise ToolFailure("A capa não foi baixada.") from exc


def _cadastrar_locked(cfg, cover: tuple[bytes, str] | None, **fields) -> Any:
    from zettel.library.book_file import create_book
    from zettel.library.covers import store_cover
    from zettel.library.editing import BookEditError, apply_metadata, set_cover, set_texts
    from zettel.library.schema import schema_for

    title = " ".join(str(fields.get("title") or "").split())[:300]
    if not title:
        raise ToolFailure("O livro precisa de um título.")
    document_type = _guard_source_fields(fields, updating=False)
    db = _open(cfg)
    book = None
    try:
        try:
            book = create_book(
                cfg,
                {
                    "title": title,
                    "citekey_seed_authors": _names(fields.get("authors") or ""),
                    "format": fields.get("format") or "fisico",
                    "status": fields.get("status") or cfg.library.initial_status,
                    "document_type": document_type,
                    "isbn": fields.get("isbn") or None,
                    "year": fields.get("year") or None,
                },
                db=db,
            )
            schema = schema_for(cfg)
            apply_metadata(book, _form(book, **_reader_overlay(fields)), schema)
            set_texts(
                book,
                _clip(fields.get("summary") or ""),
                _clip(fields.get("impressions") or ""),
            )
            _write_biblio(book, fields, document_type=document_type)
            if cover is not None:
                set_cover(book, store_cover(cfg.vault_path, *cover, db=db))
            _finish_header(cfg, book, fields)
            book = _save(cfg, book, lambda current: None)
            return _finish(cfg, db, book)
        except ToolFailure:
            if book is not None:
                book.path.unlink(missing_ok=True)
            raise
        except BookEditError as exc:
            if book is not None:
                book.path.unlink(missing_ok=True)
            raise ToolFailure(_public(exc)) from exc
    finally:
        db.close()


def _atualizar(cfg, **fields) -> tuple[str, dict[str, Any]]:
    _write_on(cfg)
    source_id = _require(fields.get("source_id") or "", "source_id")
    version = _require(fields.get("version") or "", "version")

    def work():
        return _atualizar_locked(cfg, source_id, version, fields)

    book = run_locked(cfg, "atualizar_fonte", work)
    note = ""
    if book.meta.get("document_type") == "capitulo_livro":
        note = "A estante não lista capítulo de livro."
    return _saved("Fonte atualizada.", book, note=note)


def _atualizar_locked(cfg, source_id: str, version: str, fields: dict[str, Any]):
    from zettel.library.book_file import BookNotFound, load_book
    from zettel.library.editing import BookEditError, apply_metadata, set_texts
    from zettel.library.schema import schema_for

    try:
        book = load_book(cfg, source_id)
    except BookNotFound as exc:
        raise ToolFailure("Fonte não encontrada.") from exc
    if book.version != version:
        raise ToolFailure("A ficha mudou. Releia com obter_fonte.")
    document_type = _guard_source_fields(fields, updating=True)
    try:
        apply_metadata(book, _form(book, **_reader_overlay(fields)), schema_for(cfg))
        if fields.get("summary") or fields.get("impressions"):
            from zettel.library.book_file import section_text

            summary = fields.get("summary") or section_text(book.body, "Resumo")
            impressions = fields.get("impressions") or section_text(book.body, "Impressões")
            set_texts(book, _clip(summary), _clip(impressions))
        _write_biblio(book, fields, document_type=document_type)
        _finish_header(cfg, book, fields)
        book = _save(cfg, book, lambda current: None)
    except BookEditError as exc:
        raise ToolFailure(_public(exc)) from exc
    db = _open(cfg)
    try:
        return _finish(cfg, db, book)
    finally:
        db.close()


def _avaliar(cfg, source_id: str, ratings: dict[str, float], rating_profile: str):
    _write_on(cfg)
    source_id = _require(source_id, "source_id")

    def work():
        return _avaliar_locked(cfg, source_id, ratings, rating_profile)

    saved, ignored = run_locked(cfg, "avaliar_fonte", work)
    markdown, data = _saved("Avaliação gravada.", saved)
    data["ignored"] = ignored
    return markdown, data


def _avaliar_locked(cfg, source_id: str, ratings: dict[str, float], rating_profile: str):
    from zettel.library.book_file import BookNotFound, load_book
    from zettel.library.editing import BookEditError, set_ratings
    from zettel.library.rating import profile_for
    from zettel.library.schema import schema_for

    try:
        book = load_book(cfg, source_id)
    except BookNotFound as exc:
        raise ToolFailure("Fonte não encontrada.") from exc
    schema = schema_for(cfg)
    if rating_profile:
        book.meta["rating_profile"] = rating_profile
    elif "rating_profile" in book.meta and not book.meta.get("rating_profile"):
        book.meta["rating_profile"] = None
    profile = profile_for(schema, book.meta)
    if profile is None:
        raise ToolFailure("Nenhum perfil de avaliação casa com esta ficha.")
    kept: dict[str, float] = {}
    ignored: dict[str, Any] = {}
    lo, hi = schema.scale.min, schema.scale.max
    for key, raw in ratings.items():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            ignored[str(key)] = raw
            continue
        if key not in profile.weights or not lo <= value <= hi:
            ignored[str(key)] = value
            continue
        kept[key] = value
    form = {f"rating_{key}": value for key, value in kept.items()}
    if rating_profile:
        form["rating_profile"] = rating_profile
    try:
        set_ratings(book, form, schema)
    except BookEditError as exc:
        raise ToolFailure(_public(exc)) from exc
    book = _save(cfg, book, lambda current: None)
    db = _open(cfg)
    try:
        return _finish(cfg, db, book), ignored
    finally:
        db.close()


def _leitura(cfg, source_id: str, action: str, when: str):
    _write_on(cfg)
    source_id = _require(source_id, "source_id")
    if action not in ("start", "finish"):
        raise ToolFailure("action é start ou finish.")

    def work():
        return _leitura_locked(cfg, source_id, action, when)

    book = run_locked(cfg, "registrar_leitura", work)
    return _saved("Leitura registrada.", book)


def _leitura_locked(cfg, source_id: str, action: str, when: str):
    import datetime
    from zoneinfo import ZoneInfo

    from zettel.library.book_file import BookNotFound, load_book
    from zettel.library.editing import BookEditError, finish_reading, start_reading

    try:
        book = load_book(cfg, source_id)
    except BookNotFound as exc:
        raise ToolFailure("Fonte não encontrada.") from exc
    today = datetime.datetime.now(ZoneInfo(cfg.vault_timezone)).date()
    try:
        if action == "start":
            start_reading(book, when, today)
        else:
            finish_reading(book, when, today)
    except BookEditError as exc:
        raise ToolFailure(_public(exc)) from exc
    book = _save(cfg, book, lambda current: None)
    db = _open(cfg)
    try:
        return _finish(cfg, db, book)
    finally:
        db.close()


def _literatura(cfg, **fields):
    _write_on(cfg)
    source_id = _require(fields.get("source_id") or "", "source_id")

    def work():
        return _literatura_locked(cfg, source_id, fields)

    path, chunk_id = run_locked(cfg, "cadastrar_literatura", work)
    return (
        f"Literatura `{chunk_id}` criada.",
        {"chunk_id": chunk_id, "path_name": path.name},
    )


def _literatura_locked(cfg, source_id: str, fields: dict[str, Any]):
    from zettel.library.book_file import BookNotFound, load_book
    from zettel.library.reading_notes import ReadingNote, ReadingNoteError, create_reading_note

    try:
        book = load_book(cfg, source_id)
    except BookNotFound as exc:
        raise ToolFailure("Fonte não encontrada. Cadastre a fonte antes.") from exc
    try:
        note = ReadingNote.from_form(
            {
                "topic": fields.get("topic") or "",
                "page": "" if fields.get("page") is None else str(fields.get("page")),
                "excerpt": _clip(fields.get("excerpt") or ""),
                "summary": _clip(fields.get("summary") or ""),
                "concepts": fields.get("concepts") or "",
                "candidate": _clip(fields.get("candidate") or ""),
                "reflection_kind": fields.get("reflection_kind") or "",
                "characters": fields.get("characters") or "",
            }
        )
    except ReadingNoteError as exc:
        raise ToolFailure(_public(exc)) from exc
    db = _open(cfg)
    try:
        try:
            path = create_reading_note(cfg, db, book, note)
        except ReadingNoteError as exc:
            raise ToolFailure(_public(exc)) from exc
        row = db.conn.execute(
            "SELECT chunk_id FROM chunks WHERE literature_note_path LIKE ? "
            "ORDER BY rowid DESC LIMIT 1",
            (f"%{path.name}",),
        ).fetchone()
    finally:
        db.close()
    if row is None:
        raise ToolFailure("A nota de leitura foi escrita, mas o chunk não apareceu.")
    return path, row["chunk_id"]


def _parse_optional_page(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ToolFailure("page precisa ser um inteiro.")
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise ToolFailure("page precisa ser um inteiro.") from exc


def _atualizar_literatura(cfg, **fields) -> tuple[str, dict[str, Any]]:
    _write_on(cfg)
    chunk_id = _require(fields.get("chunk_id") or "", "chunk_id")
    page = _parse_optional_page(fields.get("page"))

    def work():
        return _atualizar_literatura_locked(cfg, chunk_id, page, fields)

    result = run_locked(cfg, "atualizar_literatura", work)
    updated = result["updated"]
    ignored = result["ignored"]
    note_ids = result["note_ids"]
    data: dict[str, Any] = {
        "chunk_id": result["chunk_id"],
        "path_name": result["path_name"],
        "updated": updated,
        "note_ids": note_ids,
    }
    if ignored:
        data["ignored"] = ignored
    lines = [
        (
            f"Literatura `{result['chunk_id']}` atualizada ({', '.join(updated)})."
            if updated
            else f"Literatura `{result['chunk_id']}` sem campos para gravar."
        )
    ]
    if ignored:
        lines.append(f"Campos ignorados (fonte em modo conceito): {', '.join(ignored)}.")
    if note_ids:
        joined = ", ".join(f"`{nid}`" for nid in note_ids)
        lines.append(f"Notas permanentes já ligadas ao chunk (não reescritas): {joined}.")
    else:
        lines.append(
            "Nenhuma nota permanente ligada ao chunk; `cadastrar_nota` pode criar a primeira ZTL."
        )
    return "\n".join(lines), data


def _atualizar_literatura_locked(cfg, chunk_id: str, page: int | None, fields: dict[str, Any]):
    from zettel.library.reading_notes import ReadingNoteError
    from zettel.manual_lit import update_manual_literature
    from zettel.vault import MalformedFrontmatter, MalformedManagedBlock

    db = _open(cfg)
    try:
        try:
            return update_manual_literature(
                cfg,
                db,
                chunk_id,
                excerpt=_clip(fields.get("excerpt") or ""),
                page=page,
                summary=_clip(fields.get("summary") or ""),
                concepts=_items(fields.get("concepts") or ""),
                candidate=_clip(fields.get("candidate") or ""),
                reflection_kind=str(fields.get("reflection_kind") or "").strip(),
                characters=_items(fields.get("characters") or ""),
            )
        except (
            FileNotFoundError,
            ValueError,
            ReadingNoteError,
            MalformedManagedBlock,
            MalformedFrontmatter,
        ) as exc:
            raise ToolFailure(_public(exc)) from exc
    finally:
        db.close()


def _nota(cfg, application, chunk_id: str, usar_modelo: bool, confirmar: bool):
    _write_on(cfg)
    chunk_id = _require(chunk_id, "chunk_id")
    if usar_modelo:
        from zettel.mcp.tools_query import nota_com_modelo

        return nota_com_modelo(cfg, application, chunk_id, confirmar)

    def work():
        return _nota_locked(cfg, chunk_id)

    note_id, pending = run_locked(cfg, "cadastrar_nota", work)
    return (
        f"Nota `{note_id}` criada sem modelo.",
        {"note_id": note_id, "embedding_pending": pending, "usar_modelo": False},
    )


def _nota_locked(cfg, chunk_id: str):
    from zettel.manual_lit import create_permanent_from_literature
    from zettel.sync import run_sync_manual

    db = _open(cfg)
    try:
        if db.get_chunk(chunk_id) is None:
            raise ToolFailure("Literatura não encontrada.")
        path, used_llm = create_permanent_from_literature(cfg, db, None, chunk_id, use_llm=False)
        if used_llm:
            raise ToolFailure("A nota sem modelo não chama o modelo.")
        stats = run_sync_manual(cfg, db, None)
        from zettel.vault import parse_frontmatter

        meta, _body = parse_frontmatter(path.read_text(encoding="utf-8"))
    finally:
        db.close()
    return str(meta.get("note_id") or ""), int(stats.get("embedding_pending") or 0)


def _sugerir(cfg, note_id: str):
    _both_on(cfg)
    note_id = _require(note_id, "note_id")

    def work():
        from zettel.manual_lit import suggest_connections_for_permanent

        db = _open(cfg)
        try:
            from zettel.index import VectorIndex, index_kwargs

            idx = VectorIndex(**index_kwargs(cfg))
            try:
                count = suggest_connections_for_permanent(cfg, db, idx, note_id)
            finally:
                idx.close()
        finally:
            db.close()
        return count

    count = run_locked(cfg, "sugerir_ligacoes", work)
    return (f"{count} sugestões gravadas.", {"note_id": note_id, "suggestions": count})


def _saved(label: str, book, *, note: str = "") -> tuple[str, dict[str, Any]]:
    from zettel.library.source_body import shelf_gaps

    gaps = shelf_gaps(book.meta)
    listed = ", ".join(gaps) if gaps else "nada"
    text = f"{label} `{book.source_id}` versão {book.version}. Faltando: {listed}."
    if note:
        text += " " + note
    return (
        text,
        {
            "source_id": book.source_id,
            "version": book.version,
            "path_name": book.path.name,
            "faltando": gaps,
        },
    )
