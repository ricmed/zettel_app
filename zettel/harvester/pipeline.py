"""Harvest pipeline orchestration: file processing, chunking, and persistence."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zettel.code_fence_repair import repair_docling_code_fences
from zettel.config import AppConfig
from zettel.hashing import (
    compute_pipeline_signature,
    file_sha256,
    normalize_text_for_hash,
    sha256_hex,
)
from zettel.index import VectorIndex
from zettel.library.source_body import write_source_preserving
from zettel.llm import LLMUnavailableError, is_llm_unavailable
from zettel.paging import (
    ContentPaging,
    assemble_printed_pages,
    compute_docling_config_hash,
    max_printed_page,
    resolve_content_paging,
)
from zettel.state import StateDB
from zettel.stored_path import store_inbox, store_origin
from zettel.vault import build_source_note, parse_frontmatter, safe_write_note

from . import biblio_dedupe, chunking, duplicates, extract
from .biblio_hitl import resolve_bibliography
from .citekey import generate_citekey
from .duplicates import HarvestAborted

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".md", ".markdown", ".txt"}


def _stored_inbox(cfg: AppConfig, file_path: Path) -> str:
    return store_inbox(file_path, cfg.inbox_path)


def _stored_origin(cfg: AppConfig, file_path: Path) -> str:
    return store_origin(file_path, cfg.vault_path, cfg.inbox_path)


@dataclass(frozen=True)
class HarvestSkip:
    """A file that did not become a new source, with the reason to show the operator.

    ``source_id`` is the existing source a duplicate was matched to, if any.
    """

    path: Path
    reason: str
    message: str
    source_id: str | None = None


# Declined because the file already is a source: the operator has nothing to fix.
REUSED_REASONS = frozenset({"unchanged", "duplicate_file", "duplicate_content", "duplicate_id"})


class HarvestDeclined(Exception):
    """``_process_file`` created no source, by a decision rather than a failure.

    A duplicate (reused or skipped, with its layer), incomplete bibliography,
    or a modified file kept as it was. The message names the file and why (#316).
    """

    def __init__(
        self,
        reason: str,
        message: str,
        source_id: str | None = None,
        *,
        embedding_pending: bool = False,
    ):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.source_id = source_id
        self.embedding_pending = embedding_pending


@dataclass
class HarvestOutcome:
    """What one harvest run produced.

    ``skipped`` are failures (the CLI exits 1); ``declined`` are files that did
    not become a new source by a decision, each with its reason. ``library``
    says which books the bookshelf created or linked for these sources.
    """

    source_ids: list[str] = field(default_factory=list)
    skipped: list[HarvestSkip] = field(default_factory=list)
    declined: list[HarvestSkip] = field(default_factory=list)
    # Sources whose card vector was not written (embedding outage). The next
    # harvest that reaches the index writes it without re-chunking.
    embedding_pending: list[str] = field(default_factory=list)
    # Bookshelf counters (books created/linked) from ``library.linking`` (ADR-068).
    library: dict[str, Any] = field(default_factory=dict)


# ── Public API ─────────────────────────────────────────────────────


def run_harvest(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    interactive: bool = True,
    duplicate_action: str | None = None,
    skip_biblio: bool = False,
    content_start_file: int | None = None,
    content_start_book: int | None = None,
    skip_paging: bool = False,
    dump_dir: Path | None = None,
    extraction_dump_dir: Path | None = None,
    selected_file: Path | None = None,
    observer=None,
    prepared: dict[str, Any] | None = None,
) -> HarvestOutcome:
    """Scan inbox, extract text, create SRC + LIT index, chunk.

    One unusable file does not stop the batch: extraction failures are collected
    in ``HarvestOutcome.skipped`` and the remaining inbox files are processed.
    A bibliography LLM outage is systemic: the current file is not persisted,
    the rest of the inbox is left untouched, and ``LLMUnavailableError`` is
    raised. The source-card embedding is the exception (ADR-059): an outage
    still writes the chunks and lists the source in ``embedding_pending``.
    """
    outcome = HarvestOutcome()
    inbox = cfg.inbox_path

    signature = compute_pipeline_signature(
        {
            "chunking": cfg.chunking.model_dump(),
            "harvest": cfg.harvest.model_dump(),
            "images": cfg.images.model_dump(),
            "docling_config_hash": compute_docling_config_hash(cfg),
        }
    )
    run_id = db.start_run(signature)
    from zettel.usage import begin_run, finish_pipeline_run

    begin_run(run_id)
    run_status = "completed"
    unavailable: LLMUnavailableError | None = None

    try:
        if not inbox.exists():
            logger.warning("Inbox nao encontrado: %s", inbox)
            return outcome

        if selected_file is not None:
            selected_file = selected_file.resolve()
            try:
                selected_file.relative_to(inbox.resolve())
            except ValueError as exc:
                raise ValueError("O arquivo selecionado deve estar dentro do inbox") from exc
            files = [selected_file] if selected_file.is_file() else []
            if prepared is not None and len(files) != 1:
                raise ValueError("O arquivo preparado não está mais disponível.")
        elif prepared is not None:
            raise ValueError("Uma preparação só pode ser usada com um arquivo selecionado.")
        else:
            files = [
                f
                for f in inbox.rglob("*")
                if f.suffix.lower() in SUPPORTED_EXTENSIONS and f.is_file()
            ]
        logger.info("Encontrados %d arquivos no inbox", len(files))
        from zettel.progress import report

        report(
            observer,
            "harvest",
            f"{len(files)} arquivo(s) encontrado(s).",
            total_items=len(files),
        )

        total_stats = {"text_len": 0, "chapters": 0, "chunks": 0}
        try:
            for item_index, file_path in enumerate(files, 1):
                report(
                    observer,
                    "harvest",
                    f"Processando {file_path.name}.",
                    current_item=file_path.name,
                    current_index=item_index,
                    total_items=len(files),
                )
                try:
                    sid, stats = _process_file(
                        cfg,
                        db,
                        idx,
                        file_path,
                        run_id,
                        interactive,
                        duplicate_action,
                        skip_biblio=skip_biblio,
                        content_start_file=content_start_file,
                        content_start_book=content_start_book,
                        skip_paging=skip_paging,
                        extraction_dump_dir=extraction_dump_dir,
                        prepared=prepared,
                    )
                except extract.PdfExtractionError as e:
                    reason = (
                        "empty_text_layer"
                        if isinstance(e, extract.EmptyTextLayerError)
                        else "extraction_failed"
                    )
                    logger.warning("Arquivo ignorado (%s): %s", reason, e)
                    outcome.skipped.append(HarvestSkip(file_path, reason, str(e)))
                    report(observer, "harvest", str(e), current_item=file_path.name)
                    continue
                except HarvestDeclined as e:
                    outcome.declined.append(
                        HarvestSkip(file_path, e.reason, e.message, e.source_id)
                    )
                    if e.embedding_pending and e.source_id:
                        outcome.embedding_pending.append(e.source_id)
                    report(observer, "harvest", e.message, current_item=file_path.name)
                    continue
                except LLMUnavailableError as e:
                    logger.error("LLM indisponivel no harvest de %s: %s", file_path.name, e)
                    outcome.skipped.append(HarvestSkip(file_path, "llm_unavailable", str(e)))
                    report(observer, "harvest", str(e), current_item=file_path.name)
                    run_status = "failed"
                    unavailable = e
                    break
                if sid:
                    outcome.source_ids.append(sid)
                    if stats.get("embedding_pending") and sid not in outcome.embedding_pending:
                        outcome.embedding_pending.append(sid)
                    total_stats["text_len"] += stats.get("text_len", 0)
                    total_stats["chapters"] += stats.get("chapters", 0)
                    total_stats["chunks"] += stats.get("chunks", 0)
                    _maybe_dump_chunks(cfg, db, sid, dump_dir)
        except HarvestAborted as e:
            logger.warning("Harvest abortado pelo usuario: %s", e)
            run_status = "aborted"

        if outcome.source_ids:
            from zettel.library.linking import safe_sync_library

            # A book harvested here gets its LIV on the bookshelf (ADR-068).
            outcome.library = safe_sync_library(cfg, db, outcome.source_ids)
            logger.info(
                "Harvest concluido: %d fontes, %d caracteres, %d capitulos, %d chunks",
                len(outcome.source_ids),
                total_stats["text_len"],
                total_stats["chapters"],
                total_stats["chunks"],
            )

        if unavailable is not None:
            raise unavailable
        return outcome
    finally:
        finish_pipeline_run(db, run_id, run_status)


def run_rechunk(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    source_id: str | None = None,
    dump_dir: Path | None = None,
) -> dict[str, int]:
    """Re-chunk sources from their persisted extracted_text, without touching files."""
    if source_id:
        sources = [db.get_source(source_id)] if db.get_source(source_id) else []
    else:
        sources = db.list_sources()

    stats = {"sources": 0, "chunks": 0, "skipped": 0}
    for src in sources:
        if not src:
            continue
        sid = src["source_id"]
        text = src.get("extracted_text")
        if not text:
            logger.warning(
                "Fonte %s nao tem texto extraido persistido (anterior a Fase 0). "
                "Reprocesse o arquivo original via harvest.",
                sid,
            )
            stats["skipped"] += 1
            continue
        repaired = repair_docling_code_fences(text)
        if repaired != text:
            text = repaired
            db.update_source_texts(
                sid,
                extracted_text=text,
                extraction_checksum=sha256_hex(normalize_text_for_hash(text)),
            )
        chapters = chunking.split_into_chapters(text, src["origin_type"])
        paging = _paging_from_source(db, src)
        page_map = extract.page_map_for_source(src)
        db.update_source_paging(sid, processing_status="in_progress")
        n = chunking.chunk_and_persist(
            cfg,
            db,
            idx,
            sid,
            chapters,
            page_map=page_map,
            paging=paging,
            origin_type=src.get("origin_type") or "",
        )
        _finalize_source_chunking(db, idx, sid, chapters)
        db.update_source_paging(sid, processing_status="completed", total_chunks=n)
        _maybe_dump_chunks(cfg, db, sid, dump_dir)
        stats["sources"] += 1
        stats["chunks"] += n
        logger.info("Rechunk %s: %d chunks (%d capitulos)", sid, n, len(chapters))
    return stats


def source_chunking_incomplete(db: StateDB, source_id: str) -> bool:
    """True when this source still needs a chunk pass.

    A finished pass sets ``processing_status='completed'`` only after every
    chapter's chunks have been committed. ``in_progress`` (a crash, or a
    Chroma embed that failed after SQLite committed) is incomplete even when
    every chapter row already exists — the checksum alone used to hide the
    missing chunks. Missing chapter ids are incomplete too.
    """
    src = db.get_source(source_id)
    if not src or not src.get("extracted_text"):
        return False
    if (src.get("processing_status") or "completed") != "completed":
        return True
    chapters = chunking.split_into_chapters(src["extracted_text"], src["origin_type"])
    return not _chapters_fully_persisted(db, source_id, chapters)


def list_incomplete_sources(db: StateDB) -> list[str]:
    """Return source_ids whose chapter coverage is incomplete vs extracted_text."""
    return [
        src["source_id"]
        for src in db.list_sources()
        if src.get("extracted_text") and source_chunking_incomplete(db, src["source_id"])
    ]


# ── File Processing ────────────────────────────────────────────────────


def _process_file(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    file_path: Path,
    run_id: int,
    interactive: bool = True,
    duplicate_action: str | None = None,
    skip_biblio: bool = False,
    content_start_file: int | None = None,
    content_start_book: int | None = None,
    skip_paging: bool = False,
    extraction_dump_dir: Path | None = None,
    prepared: dict[str, Any] | None = None,
) -> tuple[str | None, dict[str, int]]:
    """Process a single file: extract, chunk, persist. Returns (source_id, stats) or (None, {})."""
    empty_stats: dict[str, int] = {}
    checksum = file_sha256(file_path)
    if prepared is not None and checksum != prepared["checksum"]:
        raise ValueError("O arquivo mudou após a revisão bibliográfica. Prepare-o novamente.")
    if prepared is not None and prepared.get("config_hash") != compute_docling_config_hash(cfg):
        raise ValueError(
            "A configuração de extração mudou após a revisão. Prepare o documento novamente."
        )
    existing = db.get_file(_stored_inbox(cfg, file_path))
    config_hash = compute_docling_config_hash(cfg)

    def check_reviewed_source(source_id: str) -> None:
        """A reused source must already contain the exact confirmed bibliography."""
        if prepared is None:
            return
        from zettel.bibliography import BibliographicMetadata, bibliography_dict

        source = db.get_source(source_id)
        reviewed = bibliography_dict(BibliographicMetadata.model_validate(prepared["biblio"]))
        saved = json.loads(source["bibliography_json"] or "{}") if source else {}
        if saved != reviewed or (source.get("abnt_reference") or "") != prepared["abnt_reference"]:
            raise ValueError(
                "Este documento já pertence a uma fonte com bibliografia diferente. "
                "A revisão não foi aplicada: edite a fonte existente antes de tentar novamente."
            )

    if existing and existing["file_checksum"] == checksum:
        sid = existing.get("source_id")
        if sid:
            check_reviewed_source(sid)
            src = db.get_source(sid)
            if src and src.get("docling_config_hash") and src["docling_config_hash"] != config_hash:
                logger.warning(
                    "Fonte %s: docling_config_hash mudou (%s -> %s). "
                    "Use `zettel rechunk --source-id %s` para reaplicar chunking.",
                    sid,
                    src["docling_config_hash"],
                    config_hash,
                    sid,
                )
            if source_chunking_incomplete(db, sid):
                return _complete_incomplete_source(cfg, db, idx, sid)
        logger.debug("Arquivo inalterado, pulando: %s", file_path.name)
        if sid:
            raise HarvestDeclined(
                "unchanged",
                f"'{file_path.name}' já foi ingerido como {sid} e não mudou.",
                sid,
                embedding_pending=_source_embedding_still_pending(db, idx, sid),
            )
        return None, empty_stats

    updating_source_id: str | None = None
    if existing and existing.get("source_id") and existing["file_checksum"] != checksum:
        action = duplicates.resolve_modified_file(
            file_path,
            existing["source_id"],
            interactive,
            cfg,
        )
        if action == "skip":
            raise HarvestDeclined(
                "modified_kept",
                f"'{file_path.name}' mudou desde que foi ingerido como "
                f"{existing['source_id']}; a fonte foi mantida como estava "
                "(harvest.modified_file_action: skip).",
                existing["source_id"],
            )
        if action == "update":
            updating_source_id = existing["source_id"]

    renamed_from = db.get_file_by_checksum(checksum, exclude_path=_stored_inbox(cfg, file_path))
    if renamed_from and renamed_from.get("source_id"):
        check_reviewed_source(renamed_from["source_id"])
        logger.info(
            "Arquivo '%s' e uma copia identica de '%s' (mesmo hash de arquivo). "
            "Associando ao mesmo source_id (%s) em vez de reprocessar.",
            file_path.name,
            Path(renamed_from["path"]).name,
            renamed_from["source_id"],
        )
        sid = renamed_from["source_id"]
        db.upsert_file(
            _stored_inbox(cfg, file_path), checksum, file_path.suffix.lower().lstrip("."), sid
        )
        db.record_duplicate(run_id, "file")
        if source_chunking_incomplete(db, sid):
            return _complete_incomplete_source(cfg, db, idx, sid)
        raise HarvestDeclined(
            "duplicate_file",
            f"'{file_path.name}' é cópia idêntica de '{Path(renamed_from['path']).name}' "
            f"(camada 1, hash do arquivo): associado à fonte {sid}, nada novo criado.",
            sid,
        )

    ext = file_path.suffix.lower()
    origin_type = "pdf" if ext == ".pdf" else "md"

    if prepared is not None:
        text, metadata = prepared["text"], prepared["metadata"]
    else:
        text, metadata = extract.extract_text(cfg, file_path, origin_type)
    if not text.strip():
        raise extract.EmptyTextLayerError(
            f"Arquivo '{file_path.name}' nao produziu texto apos a extracao. Se for um "
            "PDF escaneado, rode OCR (ex.: 'ocrmypdf entrada.pdf saida.pdf') e tente de novo."
        )

    extraction_checksum = sha256_hex(normalize_text_for_hash(text))

    cross_format_source = db.get_source_by_extraction_checksum(extraction_checksum)
    if cross_format_source and cross_format_source["source_id"] == updating_source_id:
        logger.info(
            "Arquivo '%s' mudou no caminho de %s e o corpo extraido e o mesmo. "
            "Segue como atualizacao da bibliografia, sem tratar como duplicata.",
            file_path.name,
            updating_source_id,
        )
    elif cross_format_source:
        check_reviewed_source(cross_format_source["source_id"])
        sid = cross_format_source["source_id"]
        logger.info(
            "Conteudo de '%s' e identico (apos normalizacao) a fonte existente %s "
            "(%s). Reaproveitando fonte, sem gerar novo citekey/SRC/LIT/chunks.",
            file_path.name,
            sid,
            cross_format_source["citekey"],
        )
        db.upsert_file(_stored_inbox(cfg, file_path), checksum, origin_type, sid)
        db.record_duplicate(run_id, "content")
        if source_chunking_incomplete(db, sid):
            return _complete_incomplete_source(cfg, db, idx, sid)
        raise HarvestDeclined(
            "duplicate_content",
            f"'{file_path.name}' tem o mesmo texto extraído da fonte {sid} "
            "(camada 2, conteúdo): fonte reaproveitada, nada novo criado.",
            sid,
        )

    from zettel.bibliography import (
        bibliography_dict,
        build_bibliographic_metadata,
        format_abnt,
        frontmatter_biblio_fields,
        primary_authors,
        primary_title,
    )

    if prepared is not None:
        from zettel.bibliography import BibliographicMetadata

        biblio = BibliographicMetadata.model_validate(prepared["biblio"])
    else:
        biblio = build_bibliographic_metadata(cfg, db, metadata, text, file_path.name)
        biblio = resolve_bibliography(
            file_path,
            biblio,
            interactive,
            skip_biblio,
            cfg,
        )
    if biblio is None:
        logger.warning(
            "Arquivo '%s' pulado: metadados bibliograficos incompletos "
            "(use --skip-biblio no modo nao-interativo para forcar).",
            file_path.name,
        )
        raise HarvestDeclined(
            "biblio_incomplete",
            f"'{file_path.name}' tem metadados bibliográficos incompletos. Revise a "
            "bibliografia antes do harvest ou permita bibliografia incompleta.",
        )

    title = primary_title(biblio, fallback=metadata.get("title", file_path.stem))
    authors = primary_authors(biblio) or list(metadata.get("authors") or [])
    year = biblio.year if biblio.year is not None else metadata.get("year")
    abnt_reference = (
        prepared["abnt_reference"]
        if prepared is not None
        else format_abnt(biblio)
        if biblio.document_type
        else ""
    )
    biblio_json = json.dumps(bibliography_dict(biblio), ensure_ascii=False)
    biblio_fm = frontmatter_biblio_fields(biblio)

    doi = biblio_dedupe.normalize_doi(biblio.doi)
    isbn = biblio_dedupe.normalize_isbn(biblio.isbn)

    # Layer 3 — DOI is an identity (reuse without asking). ISBN is an edition:
    # a chapter PDF often carries the book's ISBN, so that match asks unless
    # the normalized titles agree and neither record is a chapter or paper.
    # Runs before generate_citekey so a duplicate never burns a disambiguated
    # citekey (Silva2020Obra -> Silva2020Obraa) on the way to being rejected.
    exact = biblio_dedupe.find_exact_bibliographic_match(db, doi=doi, isbn=isbn)
    if exact:
        matched, key_kind = exact
        if updating_source_id and matched["source_id"] == updating_source_id:
            logger.info(
                "Arquivo '%s' mudou no caminho de %s e o %s e o da propria fonte. "
                "Segue como atualizacao, nao como duplicata.",
                file_path.name,
                updating_source_id,
                key_kind.upper(),
            )
            exact = None
        ask_isbn = (
            exact is not None
            and key_kind == "isbn"
            and biblio_dedupe.isbn_requires_confirmation(biblio.document_type, matched, title)
        )
        if ask_isbn:
            decision = biblio_dedupe.resolve_isbn_decision(file_path, matched, interactive)
            db.record_duplicate(run_id, "biblio")
            if decision == "abort":
                raise HarvestAborted(f"Usuario abortou o harvest ao processar {file_path.name}")
            if decision == "skip":
                logger.warning(
                    "Arquivo '%s' pulado: ISBN compartilhado com %s, sem identidade de obra.",
                    file_path.name,
                    matched.get("citekey"),
                )
                raise HarvestDeclined(
                    "duplicate_skipped",
                    f"'{file_path.name}' tem o ISBN de {matched.get('citekey')} "
                    "(camada 3, ISBN) e foi pulado.",
                    matched["source_id"],
                )
            logger.info(
                "Arquivo '%s' segue como nova fonte apesar do ISBN de %s.",
                file_path.name,
                matched.get("citekey"),
            )
        elif exact is not None and not matched.get("extracted_text"):
            # A source with no text (a manual SRC from the bookshelf, #392): this
            # file is its text, extracted into the same citekey.
            logger.info(
                "Arquivo '%s' tem o mesmo %s da fonte %s, que nao tem texto: "
                "extraindo para dentro dela.",
                file_path.name,
                key_kind.upper(),
                matched["source_id"],
            )
            updating_source_id = matched["source_id"]
            exact = None
        elif exact is not None:
            check_reviewed_source(matched["source_id"])
            sid = matched["source_id"]
            logger.info(
                "Arquivo '%s' tem o mesmo %s da fonte %s (%s). Reaproveitando fonte, "
                "sem gerar novo citekey/SRC/LIT/chunks.",
                file_path.name,
                key_kind.upper(),
                sid,
                matched["citekey"],
            )
            db.upsert_file(_stored_inbox(cfg, file_path), checksum, origin_type, sid)
            db.record_duplicate(run_id, "biblio")
            if source_chunking_incomplete(db, sid):
                return _complete_incomplete_source(cfg, db, idx, sid)
            raise HarvestDeclined(
                "duplicate_id",
                f"'{file_path.name}' tem o mesmo {key_kind.upper()} da fonte {sid} "
                f"(camada 3, {key_kind.upper()}): fonte reaproveitada, nada novo criado.",
                sid,
            )

    # Layer 4 — title + author. A heuristic, so it asks and never merges alone.
    title_matches = biblio_dedupe.find_title_author_candidates(
        db, title=title, authors=authors, year=year
    )
    if updating_source_id:
        title_matches = [row for row in title_matches if row["source_id"] != updating_source_id]
    if title_matches:
        decision = biblio_dedupe.resolve_title_author_decision(
            file_path, title_matches, interactive
        )
        if decision == "abort":
            raise HarvestAborted(f"Usuario abortou o harvest ao processar {file_path.name}")
        db.record_duplicate(run_id, "biblio")
        if decision == "skip":
            names = ", ".join(c["citekey"] for c in title_matches)
            logger.warning(
                "Arquivo '%s' pulado: titulo e autor ja cadastrados (candidatos: %s).",
                file_path.name,
                names,
            )
            raise HarvestDeclined(
                "duplicate_skipped",
                f"'{file_path.name}' tem título e autor já cadastrados em {names} "
                "(camada 4, título e autor) e foi pulado.",
                title_matches[0]["source_id"],
            )

    survived = None
    if not updating_source_id:
        from zettel.library.sources import find_surviving_source

        # Depois de um reset o SQLite está vazio e o SRC continua no vault.
        # O mesmo PDF (checksum) ou a mesma edição (ISBN) reusa esse source_id.
        # A linha que já existe fica com a camada 3: um capítulo com o mesmo
        # ISBN não entra no livro só porque o arquivo da estante sobreviveu.
        found = find_surviving_source(cfg.vault_path, checksum=checksum, isbn=isbn or "")
        if found and not db.get_source(found["source_id"]):
            survived = found

    stored = db.get_source(updating_source_id) if updating_source_id else None
    if updating_source_id and stored is None:
        logger.warning(
            "Caminho de '%s' apontava para %s, que nao existe mais. Seguindo como nova fonte.",
            file_path.name,
            updating_source_id,
        )
        updating_source_id = None
    if updating_source_id and stored is not None:
        citekey = stored["citekey"]
        source_id = updating_source_id
    elif survived:
        citekey = survived["citekey"]
        source_id = survived["source_id"]
        logger.info(
            "Arquivo '%s' reaproveita o SRC %s que ja esta no vault.",
            file_path.name,
            source_id,
        )
    else:
        citekey = generate_citekey(db, authors, year, title)
        source_id = f"@{citekey}"

    from zettel.usage import get_tracker, set_source

    set_source(source_id)

    chapters = chunking.split_into_chapters(text, origin_type)

    # Layer 5 — gated by the same flag as the chunk embeddings it queries. The
    # two are never separated: querying an index the pipeline stopped populating
    # yields a silent false negative, not an error.
    dup_candidates = (
        duplicates.find_semantic_duplicate_candidates(cfg, db, idx, chapters)
        if cfg.harvest.semantic_duplicate_enabled
        else []
    )
    if updating_source_id:
        dup_candidates = [row for row in dup_candidates if row["source_id"] != updating_source_id]
    if dup_candidates:
        decision = duplicates.resolve_duplicate_decision(
            file_path,
            dup_candidates,
            interactive,
            duplicate_action,
            cfg,
        )
        if decision == "abort":
            set_source(None)
            raise HarvestAborted(f"Usuario abortou o harvest ao processar {file_path.name}")
        db.record_duplicate(run_id, "semantic")
        if decision == "skip":
            names = ", ".join(c["citekey"] for c in dup_candidates)
            logger.warning(
                "Arquivo '%s' pulado por suspeita de duplicidade semantica (candidatos: %s).",
                file_path.name,
                names,
            )
            set_source(None)
            raise HarvestDeclined(
                "duplicate_skipped",
                f"'{file_path.name}' tem trechos quase idênticos aos de {names} "
                "(camada 5, semântica) e foi pulado.",
                dup_candidates[0]["source_id"],
            )
        logger.info(
            "Arquivo '%s' segue como nova fonte apesar da suspeita de duplicidade semantica.",
            file_path.name,
        )

    total_pages_file = metadata.get("total_pages_file")
    page_map = metadata.get("_page_map") or []
    if origin_type == "md":
        page_map = []

    paging = resolve_content_paging(
        page_map,
        interactive=interactive,
        content_start_file=content_start_file,
        content_start_book=content_start_book,
        skip_paging=skip_paging or origin_type == "md",
        biblio_pages=getattr(biblio, "pages", None),
        page_labels=metadata.get("_page_labels"),
    )
    paging = _paging_with_printed(paging, metadata.get("_printed_candidates") or [])
    logger.info(
        "[SOURCE=%s] Paginacao: arquivo p.%d = impressa p.%d (offset derivado=%d, %s)",
        source_id,
        paging.content_start_file_page,
        paging.content_start_book_page,
        paging.page_offset,
        paging.confidence,
    )

    if prepared is not None and file_sha256(file_path) != checksum:
        raise ValueError("O arquivo mudou após a revisão bibliográfica. Prepare-o novamente.")
    if prepared is not None and prepared.get("review_id"):
        from zettel.harvester.prepared import promote_staged_assets

        promote_staged_assets(cfg, prepared["review_id"])
    db.upsert_file(_stored_inbox(cfg, file_path), checksum, origin_type, source_id)
    db.upsert_source(
        source_id=source_id,
        citekey=citekey,
        title=title,
        authors=authors,
        year=year,
        file_checksum=checksum,
        origin_path=_stored_origin(cfg, file_path),
        origin_type=origin_type,
        extraction_checksum=extraction_checksum,
        document_type=biblio.document_type,
        bibliography_json=biblio_json,
        # Normalizados, para que o lookup da camada 3 seja uma igualdade simples.
        doi=doi or None,
        isbn=isbn or None,
        abnt_reference=abnt_reference or None,
        total_pages_file=total_pages_file,
        page_offset=paging.page_offset,
        page_offset_confidence=paging.confidence,
        content_start_file_page=paging.content_start_file_page,
        content_start_book_page=paging.content_start_book_page,
        processing_status="in_progress",
        docling_config_hash=config_hash,
    )
    db.update_source_texts(source_id, extracted_text=text)
    if paging.printed_pages:
        db.save_printed_pages(source_id, list(paging.printed_pages))
    else:
        db.delete_printed_pages(source_id)
    _maybe_dump_extraction(cfg, db, source_id, extraction_dump_dir)

    logger.info(
        "[SOURCE=%s] Gravando nota SRC e indice LIT no vault (antes dos embeddings)",
        source_id,
    )
    _create_vault_notes(
        cfg,
        source_id,
        citekey,
        title,
        authors,
        year,
        _stored_origin(cfg, file_path),
        origin_type,
        checksum,
        document_type=biblio.document_type,
        biblio_fields=biblio_fm,
        abnt_reference=abnt_reference or None,
        total_pages_file=total_pages_file,
        page_offset=paging.page_offset,
        page_offset_confidence=paging.confidence,
        content_start_file_page=paging.content_start_file_page,
        content_start_book_page=paging.content_start_book_page,
        processing_status="in_progress",
        docling_config_hash=config_hash,
        db=db,
    )
    source_embedded = _embed_source_open(idx, source_id, citekey, title, authors, origin_type)

    images = metadata.get("_images") or []
    if images:
        from zettel.assets import register_assets

        logger.info(
            "[SOURCE=%s] Registrando %d imagens extraidas...",
            source_id,
            len(images),
        )
        register_assets(db, source_id, chapters, images)
    else:
        logger.info("[SOURCE=%s] Nenhuma imagem para registrar", source_id)

    logger.info(
        "[SOURCE=%s] Iniciando chunking estrutural (%d capitulos) "
        "e indexacao vetorial dos chunks...",
        source_id,
        len(chapters),
    )
    chunk_count = chunking.chunk_and_persist(
        cfg,
        db,
        idx,
        source_id,
        chapters,
        page_map=page_map,
        paging=paging,
        origin_type=origin_type,
    )
    _finalize_source_chunking(db, idx, source_id, chapters)

    total_pages_book = _total_pages_book(paging, total_pages_file)

    db.update_source_paging(
        source_id,
        total_pages_file=total_pages_file,
        total_pages_book=total_pages_book,
        page_offset=paging.page_offset,
        page_offset_confidence=paging.confidence,
        content_start_file_page=paging.content_start_file_page,
        content_start_book_page=paging.content_start_book_page,
        processing_status="completed",
        last_chunk_processed=-1,
        total_chunks=chunk_count,
        docling_config_hash=config_hash,
    )

    tracker = get_tracker()
    if tracker:
        delta = tracker.summary_for_source(source_id).as_dict()
        db.add_source_usage(source_id, delta)

    _create_vault_notes(
        cfg,
        source_id,
        citekey,
        title,
        authors,
        year,
        _stored_origin(cfg, file_path),
        origin_type,
        checksum,
        document_type=biblio.document_type,
        biblio_fields=biblio_fm,
        abnt_reference=abnt_reference or None,
        total_pages_file=total_pages_file,
        total_pages_book=total_pages_book,
        page_offset=paging.page_offset,
        page_offset_confidence=paging.confidence,
        content_start_file_page=paging.content_start_file_page,
        content_start_book_page=paging.content_start_book_page,
        processing_status="completed",
        total_chunks=chunk_count,
        docling_config_hash=config_hash,
        db=db,
    )
    set_source(None)

    stats = {
        "text_len": len(text),
        "chapters": len(chapters),
        "chunks": chunk_count,
        "embedding_pending": 0 if source_embedded else 1,
    }
    logger.info(
        "Fonte processada: %s (%d capitulos, %d chunks, %d caracteres)",
        source_id,
        len(chapters),
        chunk_count,
        len(text),
    )
    return source_id, stats


# ── Helpers ────────────────────────────────────────────────────────


def _expected_chapter_ids(source_id: str, chapters: list[dict[str, str]]) -> set[str]:
    return {f"{source_id}::ch{i:03d}" for i in range(len(chapters))}


def _chapters_fully_persisted(db: StateDB, source_id: str, chapters: list[dict[str, str]]) -> bool:
    expected = _expected_chapter_ids(source_id, chapters)
    if not expected:
        return True
    actual = {c["chapter_id"] for c in db.get_chapters_for_source(source_id)}
    return expected <= actual


def _maybe_dump_chunks(
    cfg: AppConfig,
    db: StateDB,
    source_id: str,
    dump_dir: Path | None,
) -> None:
    """Write a markdown chunk dump when ``dump_dir`` is set (harvest/rechunk opt-in)."""
    if dump_dir is None:
        return
    from zettel.chunk_dump import dump_source_chunks

    dump_source_chunks(cfg, db, source_id, dump_dir)


def _maybe_dump_extraction(
    cfg: AppConfig,
    db: StateDB,
    source_id: str,
    dump_dir: Path | None,
) -> None:
    """Write extraction Markdown when ``dump_dir`` is set (harvest opt-in)."""
    if dump_dir is None:
        return
    from zettel.extraction_dump import dump_source_extraction

    dump_source_extraction(cfg, db, source_id, dump_dir)


def _paging_with_printed(
    paging: ContentPaging, candidates: list[list[int]] | None
) -> ContentPaging:
    """Attach a locked text-layer map. An empty reading leaves the offset in charge."""
    printed = assemble_printed_pages(candidates or [])
    if max_printed_page(printed) is None:
        if candidates:
            logger.info(
                "Nenhuma serie de pagina impressa na camada de texto; o offset linear vale."
            )
        return paging
    mapped = sum(page is not None for page in printed)
    logger.info(
        "Pagina impressa lida na camada de texto: %d paginas, maior p.%s.",
        mapped,
        max_printed_page(printed),
    )
    start = paging.content_start_file_page
    missing = sum(
        1 for index, page in enumerate(printed, start=1) if index >= start and page is None
    )
    if missing:
        logger.info(
            "%d paginas a partir do inicio do conteudo sem leitura; essas citacoes usam o offset.",
            missing,
        )
    return ContentPaging(
        paging.content_start_file_page,
        paging.content_start_book_page,
        paging.confidence,
        tuple(printed),
    )


def _paging_from_source(db: StateDB, src: dict[str, Any]) -> ContentPaging:
    """Content-start stored on the source, plus its printed-page map when one was saved."""
    pages = db.get_printed_pages(src["source_id"])
    return ContentPaging(
        content_start_file_page=int(src.get("content_start_file_page") or 1),
        content_start_book_page=int(src.get("content_start_book_page") or 1),
        confidence=src.get("page_offset_confidence") or "skipped",
        printed_pages=tuple(pages) if pages else None,
    )


def _total_pages_book(paging: ContentPaging, total_pages_file: int | None) -> int | None:
    """Largest printed number read, else the linear offset on the last file page."""
    read = max_printed_page(paging.printed_pages)
    if read is not None:
        return read
    if total_pages_file is None:
        return None
    return max(
        1,
        int(total_pages_file) - paging.content_start_file_page + paging.content_start_book_page,
    )


def _finalize_source_chunking(
    db: StateDB,
    idx: VectorIndex,
    source_id: str,
    chapters: list[dict[str, str]],
) -> None:
    """Prune orphan chapters, re-resolve asset chapter_ids after a full chunk pass."""
    keep = _expected_chapter_ids(source_id, chapters)
    _prune_orphan_chapters(db, idx, source_id, keep)
    from zettel.assets import reresolve_asset_chapters

    reresolve_asset_chapters(db, source_id, chapters)


def _prune_orphan_chapters(
    db: StateDB, idx: VectorIndex, source_id: str, keep_ids: set[str]
) -> None:
    from zettel.manual_lit import MANUAL_CHAPTER_SUFFIX

    # The hand-written LITs' chapter is never an orphan of the extracted text.
    keep_ids = keep_ids | {f"{source_id}{MANUAL_CHAPTER_SUFFIX}"}
    removed_chunks: list[str] = []
    for ch in db.get_chapters_for_source(source_id):
        if ch["chapter_id"] not in keep_ids:
            removed_chunks.extend(db.delete_chapter(ch["chapter_id"]))
            logger.info("Capitulo orfao removido: %s", ch["chapter_id"])
    if removed_chunks:
        idx.delete_chunks(removed_chunks)


def _author_names(authors: Any) -> list[str]:
    if isinstance(authors, str):
        try:
            parsed = json.loads(authors or "[]")
        except json.JSONDecodeError:
            return []
        authors = parsed
    if not isinstance(authors, list):
        return []
    return [str(name) for name in authors if name is not None]


def _embed_source_open(
    idx: VectorIndex,
    source_id: str,
    citekey: str,
    title: str,
    authors: Any,
    origin_type: str,
    *,
    only_if_missing: bool = False,
) -> bool:
    """Write the source-card vector. An outage returns False and harvest continues.

    ``only_if_missing`` skips the provider when the id is already in ``sources``
    (a later pass of an unchanged file). An error that is not an outage still
    propagates (ADR-059, same boundary as sync-manual).
    """
    summary = f"{title} -- {', '.join(_author_names(authors))}"
    metadata = {"citekey": citekey, "title": title, "origin_type": origin_type}
    try:
        if only_if_missing and source_id in idx.existing_ids("sources", [source_id]):
            return True
        idx.upsert_source(source_id, summary, metadata)
    except Exception as exc:
        if not is_llm_unavailable(exc):
            raise
        logger.warning(
            "[SOURCE=%s] Embedding da fonte adiado (%s). O harvest segue; "
            "o próximo passe com índice grava o vetor.",
            source_id,
            exc,
        )
        return False
    return True


def _source_embedding_still_pending(db: StateDB, idx: VectorIndex, source_id: str) -> bool:
    """Retry the source vector when a later pass finds the file unchanged."""
    src = db.get_source(source_id)
    if not src:
        return False
    return not _embed_source_open(
        idx,
        source_id,
        src.get("citekey") or "",
        src.get("title") or "",
        src.get("authors"),
        src.get("origin_type") or "",
        only_if_missing=True,
    )


def _complete_incomplete_source(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    source_id: str,
) -> tuple[str | None, dict[str, int]]:
    """Resume chunking for a source whose extracted_text was not fully persisted."""
    src = db.get_source(source_id)
    if not src or not src.get("extracted_text"):
        return None, {}

    chapters = chunking.split_into_chapters(src["extracted_text"], src["origin_type"])
    paging = _paging_from_source(db, src)
    page_map = extract.page_map_for_source(src)

    logger.info(
        "[SOURCE=%s] Completando chunking incompleto (%d capitulos)...",
        source_id,
        len(chapters),
    )
    chunk_count = chunking.chunk_and_persist(
        cfg,
        db,
        idx,
        source_id,
        chapters,
        page_map=page_map,
        paging=paging,
        origin_type=src.get("origin_type") or "",
    )
    _finalize_source_chunking(db, idx, source_id, chapters)

    total_pages_file = src.get("total_pages_file")
    total_pages_book = _total_pages_book(paging, total_pages_file)

    db.update_source_paging(
        source_id,
        total_pages_file=total_pages_file,
        total_pages_book=total_pages_book,
        page_offset=paging.page_offset,
        page_offset_confidence=paging.confidence,
        processing_status="completed",
        total_chunks=chunk_count,
    )
    embedded = _embed_source_open(
        idx,
        source_id,
        src.get("citekey") or "",
        src.get("title") or "",
        src.get("authors"),
        src.get("origin_type") or "",
        only_if_missing=True,
    )
    return source_id, {
        "text_len": len(src.get("extracted_text") or ""),
        "chapters": len(chapters),
        "chunks": chunk_count,
        "embedding_pending": 0 if embedded else 1,
    }


def _existing_note(default: Path, note_type: str, source_id: str) -> Path:
    """``default``, or the note of this type and source already in that folder.

    A source first written by hand (a bookshelf book, #392) may carry another
    title in its file name; its PDF harvested later rewrites that note instead of
    leaving a second SRC or literature index beside it.
    """
    if default.exists() or not default.parent.is_dir():
        return default
    for path in sorted(default.parent.glob("*.md")):
        meta, _ = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        if meta.get("type") == note_type and meta.get("source_id") == source_id:
            return path
    return default


def _create_vault_notes(
    cfg: AppConfig,
    source_id: str,
    citekey: str,
    title: str,
    authors: list[str],
    year: int | None,
    origin_path: str,
    origin_type: str,
    file_checksum: str,
    document_type: str | None = None,
    biblio_fields: dict[str, Any] | None = None,
    abnt_reference: str | None = None,
    total_pages_file: int | None = None,
    total_pages_book: int | None = None,
    page_offset: int | None = None,
    page_offset_confidence: str | None = None,
    content_start_file_page: int | None = None,
    content_start_book_page: int | None = None,
    processing_status: str | None = None,
    total_chunks: int | None = None,
    docling_config_hash: str | None = None,
    db: StateDB | None = None,
) -> None:
    """Write SRC and LIT index notes to the vault."""
    from zettel.vault import (
        build_literature_index_note,
        literature_index_filename,
        source_note_filename,
        sync_source_costs_to_vault,
    )

    # Write SRC note
    src_meta, src_body = build_source_note(
        source_id,
        citekey,
        title,
        authors,
        year,
        origin_path,
        origin_type,
        file_checksum,
        document_type=document_type,
        biblio_fields=biblio_fields,
        abnt_reference=abnt_reference,
        total_pages_file=total_pages_file,
        total_pages_book=total_pages_book,
        page_offset=page_offset,
        page_offset_confidence=page_offset_confidence,
        content_start_file_page=content_start_file_page,
        content_start_book_page=content_start_book_page,
        processing_status=processing_status,
        total_chunks=total_chunks,
        docling_config_hash=docling_config_hash,
        vault_timezone=cfg.vault_timezone,
    )
    src_path = _existing_note(
        cfg.vault_path / "10_Sources" / source_note_filename(citekey, title), "source", source_id
    )
    src_path.parent.mkdir(parents=True, exist_ok=True)
    notes = None
    if db is not None:
        from zettel.library.linking import source_notes_lines

        notes = "\n".join(source_notes_lines(db, source_id, vault=cfg.vault_path))
    write_source_preserving(src_path, src_meta, src_body, notes=notes)

    # Write LIT index note. Flat, title-slugged path: this is where every generated
    # wikilink points and where review/rebuild/purge look for it.
    lit_meta, lit_body = build_literature_index_note(
        source_id, citekey, title, vault_timezone=cfg.vault_timezone
    )
    lit_path = _existing_note(
        cfg.vault_path / "20_Literature" / literature_index_filename(citekey, title),
        "literature_index",
        source_id,
    )
    lit_path.parent.mkdir(parents=True, exist_ok=True)
    if not lit_path.exists():
        safe_write_note(lit_path, lit_meta, lit_body)

    # Sync costs accumulated in SQLite onto the SRC frontmatter
    if db:
        sync_source_costs_to_vault(cfg, db, source_id)
