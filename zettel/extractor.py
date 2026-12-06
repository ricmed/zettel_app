"""The Extractor — LLM processing of chunks into granular literature drafts.

Processes each pending chunk with Prompt 1, writes a draft LIT note under
``00_Inbox/Review/``, and leaves concepts in ``awaiting_review`` until
``zettel review`` approves them. Deduplication against permanent notes runs
only after approval (in review), not here.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from ulid import ULID

from zettel.config import AppConfig, checksum_sampling, llm_phase, thinking_checksum_token
from zettel.decision.shadow import shadow_dedupe
from zettel.hashing import (
    compute_llm_call_checksum,
    fold_for_match,
    normalize_text_for_hash,
    quote_is_grounded,
    sha256_hex,
    short_hash,
)
from zettel.index import VectorIndex
from zettel.library.reading_mode import CONCEPTUAL, REFLECTIVE
from zettel.llm import (
    LLMUnavailableError,
    PromptParts,
    call_llm,
    fill_template,
    get_llm,
    is_llm_unavailable,
    load_prompt_parts,
    parse_llm_json,
)
from zettel.markdown_fences import iter_fenced_spans
from zettel.note_content import note_sections, render_note_content
from zettel.paging import format_source_locator
from zettel.schemas import (
    DedupeDecision,
    DedupeResult,
    LiteratureChunkOutput,
    PermanentNoteCandidate,
)
from zettel.search_terms import PT_STOPWORDS
from zettel.similarity import cosine_from_distance, cosine_similarity
from zettel.state import StateDB
from zettel.stored_path import store_vault
from zettel.vault import (
    best_candidate_thesis,
    build_literature_chunk_note,
    literature_chunk_filename,
    literature_source_dirname,
    safe_write_note,
)

logger = logging.getLogger(__name__)


# ── Public API ─────────────────────────────────────────────────────────


def run_extract(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    *,
    auto_approve: bool = False,
    observer=None,
) -> list[dict]:
    """Process pending chunks into literature drafts. Returns awaiting-review candidates.

    If ``auto_approve`` is True, chunks with ``review_confidence`` >= config limiar
    are immediately approved via ``zettel.review.approve_chunk``.
    """
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
    )

    from zettel.usage import begin_run, finish_pipeline_run, get_tracker, set_source
    from zettel.vault import sync_source_costs_to_vault

    run_id = db.start_run("extract")
    begin_run(run_id)
    run_status = "completed"
    all_candidates: list[dict] = []
    granted: list[str] | None = None

    try:
        from zettel.assets import describe_pending_assets
        from zettel.db_sync.lease import take_lease

        described = describe_pending_assets(cfg, db, observer=observer)
        if described:
            logger.info("Imagens descritas nesta execucao: %d", described)

        pending = db.get_chunks_by_status("pending")
        granted = take_lease(cfg, db, "extract", [row["chunk_id"] for row in pending])
        if granted is not None:
            allowed = set(granted)
            pending = [row for row in pending if row["chunk_id"] in allowed]
            if not pending:
                logger.info("Extract sem chunks reservados")
                return all_candidates

        llm = get_llm(cfg, "extract")
        prompts = Prompt1Set(cfg)
        reading_modes = _reading_modes(cfg, db)
        total = len(pending)
        logger.info("Chunks pendentes para extracao: %d", total)
        from zettel.progress import report

        report(observer, "extract", f"{total} chunk(s) pendente(s).", total_items=total)
        deferred = 0

        with Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]Extract[/bold blue] {task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            transient=True,
        ) as progress:
            task = progress.add_task("chunks", total=total)
            for i, chunk_row in enumerate(pending, 1):
                chunk_id = chunk_row["chunk_id"]
                source_id = chunk_row["source_id"]
                set_source(source_id)
                progress.update(task, description=f"chunk {i}/{total}", advance=1)
                report(
                    observer,
                    "extract",
                    f"Extraindo chunk {i}/{total}.",
                    current_item=chunk_id,
                    current_index=i,
                    total_items=total,
                )

                page_file = chunk_row.get("page_in_file")
                page_book = chunk_row.get("page_in_book")

                if cfg.images.enabled and _chunk_has_pending_image(db, chunk_row):
                    deferred += 1
                    logger.info(
                        "Chunk %s adiado: imagem pendente no mesmo capitulo (pagina +/- 1)",
                        chunk_id,
                    )
                    continue

                prompt_parts, prompt_hash, example_fields = prompts.for_mode(
                    reading_modes.get(source_id, CONCEPTUAL)
                )
                try:
                    candidates, _output = _process_chunk(
                        cfg,
                        db,
                        idx,
                        llm,
                        chunk_row,
                        prompt_parts,
                        prompt_hash,
                        example_fields=example_fields,
                        step=i,
                        total=total,
                    )
                except LLMUnavailableError:
                    run_status = "failed"
                    raise
                all_candidates.extend(candidates)
                page = page_book if page_book is not None else page_file
                page_bit = f"p. {page}" if page is not None else "sem pagina"
                n_cand = len(candidates)
                cand_bit = f"{n_cand} candidato" if n_cand == 1 else f"{n_cand} candidatos"
                from zettel.logfmt import log_step

                log_step(logger, "extract", f"{page_bit} · {cand_bit}")

                db.update_source_paging(
                    source_id,
                    last_chunk_processed=chunk_row.get("chunk_index"),
                )

        if deferred:
            logger.info("Chunks adiados por imagem pendente: %d", deferred)
            report(
                observer,
                "extract",
                f"{deferred} chunk(s) adiado(s): imagem ainda pendente.",
                total_items=total,
            )

        if auto_approve:
            from zettel.review import approve_high_confidence

            n = approve_high_confidence(cfg, db, idx)
            logger.info("Auto-approve: %d chunks persistidos", n)

        logger.info(
            "Extract concluido: %d candidatos aguardando review (status awaiting_review)",
            len(all_candidates),
        )
        return all_candidates
    except LLMUnavailableError:
        run_status = "failed"
        raise
    finally:
        if granted:
            from zettel.db_sync.lease import drop_lease

            drop_lease(cfg, db, "extract", granted)
        set_source(None)
        tracker = get_tracker()
        if tracker:
            for sid in tracker.sources_touched():
                db.add_source_usage(sid, tracker.summary_for_source(sid).as_dict())
                sync_source_costs_to_vault(cfg, db, sid)
        finish_pipeline_run(db, run_id, run_status)


# ── Prompt 1 by reading mode (ADR-069) ────────────────────────────────

# Prompt file and few-shot section for each reading mode of a source's book.
PROMPT1_BY_MODE: dict[str, tuple[str, str]] = {
    CONCEPTUAL: ("literature_note.md", "literature_note"),
    REFLECTIVE: ("literature_note_reflective.md", "literature_note_reflective"),
}


class Prompt1Set:
    """Prompt 1 for each reading mode, loaded on first use.

    A source whose book is read in ``reflexao`` mode gets the reflective prompt;
    every other source, the conceptual one. The prompt file is part of the cache
    key, so the two never share an answer.
    """

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._loaded: dict[str, tuple[PromptParts, str, dict[str, str]]] = {}

    def for_mode(self, mode: str) -> tuple[PromptParts, str, dict[str, str]]:
        mode = mode if mode in PROMPT1_BY_MODE else CONCEPTUAL
        if mode not in self._loaded:
            from zettel.domain_examples import load_domain_examples, render_for_prompt

            filename, section = PROMPT1_BY_MODE[mode]
            parts = load_prompt_parts(self.cfg.prompts_path / filename)
            fields = render_for_prompt(load_domain_examples(self.cfg.domain.examples_path), section)
            self._loaded[mode] = (parts, sha256_hex(parts.full_template), fields)
        return self._loaded[mode]


def _reading_modes(cfg: AppConfig, db: StateDB) -> dict[str, str]:
    """``source_id -> reading mode`` from the bookshelf mirror, refreshed first.

    A broken ``library.yaml`` must not stop extraction: every source then reads
    as conceptual, which is what it was before the bookshelf existed.
    """
    from zettel.library.mirror import refresh
    from zettel.library.schema import LibrarySchemaError

    try:
        refresh(db, cfg)
    except LibrarySchemaError as exc:
        logger.warning("Estante indisponivel, todas as fontes em modo conceito: %s", exc)
        return {}
    return dict.fromkeys(db.list_reflective_source_ids(), REFLECTIVE)


# ── Chunk Processing ──────────────────────────────────────────────────


def prompt1_images_context(db: StateDB, chunk_row: dict) -> str:
    """Image descriptions near the chunk, as Prompt 1 receives them."""
    return _build_images_context(
        db,
        chunk_row["source_id"],
        chunk_row.get("chapter_id", ""),
        page_in_file=chunk_row.get("page_in_file"),
    )


def chunk_forces_extract(chunk_row: dict) -> bool:
    """True when the reviewer already decided this chunk must become a note."""
    raw = chunk_row.get("summary_json")
    if not raw:
        return False
    try:
        summary = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        return False
    return bool(summary.get("force_extract"))


# Appended to the user message only. The prompt file stays put so a normal
# extract keeps its cache key and its selectivity instructions.
FORCE_EXTRACT_INSTRUCTION = (
    "O revisor já decidiu que este trecho vira nota. Ignore os critérios de "
    "rejeição e de trivialidade. Extraia tese, definição e uma citação literal "
    "do trecho. Não devolva chunk_status rejected."
)


def prompt1_call_checksum(
    cfg: AppConfig,
    prompt_hash: str,
    chunk_row: dict,
    images_context: str,
    *,
    force_extract: bool = False,
) -> str:
    """The LLM-cache key of one Prompt 1 call.

    Shared with `scripts/probe_prompt1_variant.py` so an offline experiment computes
    the same key production writes -- which is also how the probe proves it builds the
    exact call `extract` builds. ``force_extract`` is part of the key because that
    call sends a different user message without changing the prompt file.
    """
    images_ctx_checksum = (
        sha256_hex(normalize_text_for_hash(images_context)) if images_context else ""
    )
    spec = llm_phase(cfg, "extract")
    sampling_temp, sampling_top_p = checksum_sampling(cfg, spec)
    return compute_llm_call_checksum(
        prompt_hash,
        chunk_row["chunk_checksum"],
        spec.model,
        sampling_temp,
        cfg.language,
        rag_context_checksum=images_ctx_checksum,
        provider=spec.provider,
        top_p=sampling_top_p,
        thinking=thinking_checksum_token(spec.thinking),
        variant="force_extract" if force_extract else "",
    )


def prompt1_messages(
    cfg: AppConfig,
    db: StateDB,
    chunk_row: dict,
    prompt_parts: PromptParts,
    example_fields: dict[str, str] | None,
    images_context: str,
    *,
    force_extract: bool = False,
) -> tuple[str, str]:
    """System and user text of one Prompt 1 call, exactly as `extract` sends them."""
    source = db.get_source(chunk_row["source_id"])
    source_title = source["title"] if source else "Desconhecido"
    section_path = chunk_row.get("section_path") or chunk_row.get("locator") or ""
    locator = format_source_locator(
        chunk_row.get("page_in_book"),
        section_path,
        chunk_row.get("page_in_file"),
    ) or chunk_row.get("locator", "")

    examples = example_fields or {}
    mapping = {
        "language": cfg.language,
        "domain": cfg.domain.name,
        "source_id": chunk_row["source_id"],
        "source_title": source_title,
        "section_path": section_path,
        "locator": locator,
        "images_context": images_context,
        "chunk_text": chunk_row["text"],
        "relevance_examples": examples.get("relevance_examples", ""),
        "thesis_examples": examples.get("thesis_examples", ""),
        "judgement_examples": examples.get("judgement_examples", ""),
        "tag_examples": examples.get("tag_examples", ""),
        "rejection_examples": examples.get("rejection_examples", ""),
        "accepted_example": examples.get("accepted_example", ""),
    }
    system = fill_template(prompt_parts.system, mapping) if prompt_parts.system else ""
    user = fill_template(prompt_parts.user_template, mapping)
    if force_extract:
        user = f"{user.rstrip()}\n\n{FORCE_EXTRACT_INSTRUCTION}"
    return system, user


def _process_chunk(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    llm: Any,
    chunk_row: dict,
    prompt_parts: PromptParts,
    prompt_hash: str,
    *,
    example_fields: dict[str, str] | None = None,
    step: int | None = None,
    total: int | None = None,
) -> tuple[list[dict], LiteratureChunkOutput | None]:
    """Process a single chunk with Prompt 1. Writes draft; status=awaiting_review."""
    from zettel.usage import clear_progress, set_progress

    chunk_id = chunk_row["chunk_id"]
    source_id = chunk_row["source_id"]
    chunk_text = chunk_row["text"]
    t0 = time.perf_counter()

    if step is not None:
        set_progress(step, total, "chunk")

    images_context = prompt1_images_context(db, chunk_row)
    spec = llm_phase(cfg, "extract")
    force_extract = chunk_forces_extract(chunk_row)
    call_checksum = prompt1_call_checksum(
        cfg, prompt_hash, chunk_row, images_context, force_extract=force_extract
    )
    cached = db.get_cached_llm_response(call_checksum)
    if cached:
        logger.debug("Cache hit para chunk %s", chunk_id)
        from zettel.usage import record_cache_hit

        record_cache_hit(label=f"extract:{chunk_id}", model=spec.model)
        response_text = cached
    else:
        system, user = prompt1_messages(
            cfg,
            db,
            chunk_row,
            prompt_parts,
            example_fields,
            images_context,
            force_extract=force_extract,
        )

        try:
            response_text = call_llm(
                llm,
                user,
                system=system or None,
                label=f"extract:{chunk_id}",
                step=step,
                total=total,
                provider=spec.provider,
                prompt_cache=cfg.llm.prompt_cache,
            )
            logger.info(
                "[SOURCE=%s] [CHUNK=%s] [LLM_CALL model=%s] → resposta recebida",
                source_id,
                chunk_id,
                spec.model,
            )
        except LLMUnavailableError:
            clear_progress()
            raise
        except Exception as e:
            logger.error("Erro no LLM para chunk %s: %s", chunk_id, e)
            db.update_chunk_status(chunk_id, "failed")
            clear_progress()
            return [], None

    try:
        output = _parse_literature_output(response_text)
    except (ValidationError, ValueError) as e:
        # json.JSONDecodeError subclasses ValueError; extract_json's own "no JSON
        # found" error is a plain ValueError. ValidationError is a schema miss.
        # Both get one repair call that sees the expected schema.
        logger.warning(
            "Contrato invalido no output do chunk %s: %s -- tentando reparo",
            chunk_id,
            e,
        )
        _record_parse_failure(
            db,
            chunk_id=chunk_id,
            call_checksum=call_checksum,
            model=spec.model,
            error=str(e),
            raw_response=response_text,
            attempt=1,
        )
        try:
            response_text = call_llm(
                llm,
                _repair_prompt(response_text, str(e)),
                label=f"extract-retry:{chunk_id}",
                step=step,
                total=total,
                provider=spec.provider,
                prompt_cache=False,
            )
            output = _parse_literature_output(response_text)
        except LLMUnavailableError:
            clear_progress()
            raise
        except (ValidationError, ValueError) as retry_error:
            _record_parse_failure(
                db,
                chunk_id=chunk_id,
                call_checksum=call_checksum,
                model=spec.model,
                error=str(retry_error),
                raw_response=response_text,
                attempt=2,
            )
            logger.error("Chunk %s enviado para revisao manual (parse falhou)", chunk_id)
            db.update_chunk_status(chunk_id, "failed")
            clear_progress()
            return [], None
        except Exception:
            logger.error("Chunk %s enviado para revisao manual (parse falhou)", chunk_id)
            db.update_chunk_status(chunk_id, "failed")
            clear_progress()
            return [], None

    # Cache only the response that actually parsed -- reached here means `output`
    # is valid, whether from the first attempt or the repair retry above.
    if not cached:
        db.cache_llm_response(
            call_checksum,
            response_text,
            phase="extract",
            model=spec.model,
            prompt_checksum=prompt_hash,
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    confidence = _score_review_confidence(output, cfg, chunk_text, force=force_extract)

    # Structural locator for candidates
    locator = format_source_locator(
        chunk_row.get("page_in_book"),
        chunk_row.get("section_path") or "",
        chunk_row.get("page_in_file"),
    )
    for cand in output.candidates:
        if locator and (
            not cand.source_locator
            or cand.source_locator.startswith("p.?")
            or len(cand.source_locator) < 3
        ):
            cand.source_locator = locator

    approved_cands, rejected_cands = _filter_candidates(
        output.candidates, cfg, chunk_text, force=force_extract
    )
    if rejected_cands:
        logger.info(
            "Chunk %s: %d candidatos rejeitados pela filtragem de qualidade",
            chunk_id,
            len(rejected_cands),
        )

    literature_id = str(ULID())
    # A forced chunk may come back with chunk_status=rejected and still carry a
    # candidate the reviewer already asked for. The status flag is the lock we
    # were told to ignore; an empty candidate list is not.
    if force_extract:
        has_content = bool(approved_cands)
    else:
        has_content = output.chunk_status != "rejected" and bool(approved_cands)
    draft_path = (
        _write_literature_draft(
            cfg,
            db,
            chunk_row,
            output,
            literature_id,
            confidence,
            elapsed_ms,
            candidates=approved_cands,
            llm_model=spec.model,
        )
        if has_content
        else None
    )

    summary_payload = {
        "summary": output.summary,
        "key_concepts": output.key_concepts,
        "chunk_status": output.chunk_status,
        "rejection_reason": output.rejection_reason,
        "rejection_category": output.rejection_category,
        "candidates": [_audited_candidate(c) for c in approved_cands],
        # `anchor_quote` travels with the dropped candidate so an audit can see
        # what was thrown away without re-running the model (issue #153). Without
        # it, `scripts/calibrate_review_confidence.py` cannot rebuild the
        # integrity term from history — it can count drops but not inspect them.
        "rejected_candidates": [
            {"thesis": cand.thesis, "anchor_quote": cand.anchor_quote, "reason": reason}
            for cand, reason in rejected_cands
        ],
    }
    if any(anchor_trim_original(c) for c in approved_cands):
        summary_payload["anchor_trimmed"] = True
    # `has_content=False` means no draft was written (chunk_status=="rejected" or
    # zero approved candidates survived filtering) -- there is nothing for `zettel
    # review` to show, so the chunk goes straight to its terminal `rejected` state
    # instead of sitting in `awaiting_review` with no file to back it (issue found
    # via `zettel status` reporting drafts that don't exist on disk).
    # A forced extract that still yielded nothing stays `failed` with the flag, so
    # it does not reappear as an extract rejection and a retry calls the model again.
    if has_content:
        final_status = "awaiting_review"
    elif force_extract:
        final_status = "failed"
        summary_payload["force_extract"] = True
        db.delete_llm_cache([call_checksum])
    else:
        final_status = "rejected"
        if output.chunk_status != "rejected":
            # The model accepted the chunk; every candidate fell in the
            # deterministic filter. This category is not in the LLM enum.
            summary_payload["rejection_category"] = "filtered"
            if not str(summary_payload.get("rejection_reason") or "").strip():
                summary_payload["rejection_reason"] = "; ".join(
                    reason for _, reason in rejected_cands
                )
    db.update_chunk_review(
        chunk_id,
        status=final_status,
        literature_note_path=store_vault(draft_path, cfg.vault_path) if draft_path else None,
        literature_id=literature_id,
        review_confidence=confidence,
        summary_json=json.dumps(summary_payload, ensure_ascii=False),
        llm_prompt1_hash=prompt_hash,
        llm_call_checksum=call_checksum,
    )

    logger.info(
        "[SOURCE=%s] [NOTE=%s] status=%s confidence=%.2f",
        source_id,
        draft_path,
        final_status.upper(),
        confidence,
    )

    candidates: list[dict] = []
    for cand in approved_cands:
        from zettel.assets import asset_ids_in_text, drop_contentless_image_ids

        if not cand.relevant_image_ids:
            cand.relevant_image_ids = asset_ids_in_text(db, source_id, chunk_text)
        cand.relevant_image_ids = drop_contentless_image_ids(db, cand.relevant_image_ids)

        concept_id = _compute_concept_id(source_id, chunk_id, cand)
        candidates.append(
            {
                "concept_id": concept_id,
                "source_id": source_id,
                "chunk_id": chunk_id,
                "candidate": cand,
                "literature_id": literature_id,
            }
        )
        anchor_hash = (
            sha256_hex(normalize_text_for_hash(cand.anchor_quote)) if cand.anchor_quote else ""
        )
        thesis_hash = sha256_hex(normalize_text_for_hash(cand.thesis))
        db.upsert_concept(
            concept_id,
            source_id,
            chunk_id,
            anchor_hash,
            thesis_hash,
            candidate_json=cand.model_dump_json(),
            status="awaiting_review",
        )

    clear_progress()
    return candidates, output


def _write_literature_draft(
    cfg: AppConfig,
    db: StateDB,
    chunk_row: dict,
    output: LiteratureChunkOutput,
    literature_id: str,
    confidence: float,
    elapsed_ms: int,
    candidates: list[PermanentNoteCandidate],
    llm_model: str = "",
) -> Path | None:
    source = db.get_source(chunk_row["source_id"])
    if not source:
        return None
    citekey = source["citekey"]
    title = source["title"]
    chunk_index = int(chunk_row.get("chunk_index") or 0)
    section_path = chunk_row.get("section_path") or ""

    candidate_dicts = [c.model_dump() for c in candidates]
    images = images_for_chunk(db, chunk_row)
    meta, body = build_literature_chunk_note(
        source_id=chunk_row["source_id"],
        citekey=citekey,
        title=title,
        chunk_id=chunk_row["chunk_id"],
        chunk_index=chunk_index,
        literature_id=literature_id,
        summary=output.summary,
        key_concepts=output.key_concepts,
        candidates=candidate_dicts,
        images=images,
        section_path=section_path,
        source_text=chunk_row.get("text") or "",
        page_in_file=chunk_row.get("page_in_file"),
        page_in_book=chunk_row.get("page_in_book"),
        page_confidence=chunk_row.get("page_confidence") or "unknown",
        status="awaiting_review",
        review_confidence=confidence,
        llm_model=llm_model,
        processing_time_ms=elapsed_ms,
        vault_timezone=cfg.vault_timezone,
    )

    draft_root = cfg.vault_path / cfg.literature_review.drafts_subdir
    draft_dir = draft_root / literature_source_dirname(citekey)
    draft_dir.mkdir(parents=True, exist_ok=True)
    path = draft_dir / literature_chunk_filename(
        citekey,
        chunk_index=chunk_index,
        page_in_book=chunk_row.get("page_in_book"),
        page_in_file=chunk_row.get("page_in_file"),
        section_path=section_path,
        summary=output.summary,
        thesis=best_candidate_thesis(candidate_dicts),
    )
    safe_write_note(path, meta, body)
    return path


def _chunk_has_pending_image(db: StateDB, chunk_row: dict) -> bool:
    """True when a still-pending image sits in this chunk's neighborhood.

    Same chapter, page +/- 1 — the window Prompt 1 would have described.
    A described or failed image does not hold the chunk back.
    """
    chapter_id = chunk_row.get("chapter_id")
    page = chunk_row.get("page_in_file")
    for asset in db.get_assets_for_source(chunk_row["source_id"]):
        if asset.get("status") != "pending":
            continue
        if chapter_id and asset.get("chapter_id") and asset["chapter_id"] != chapter_id:
            continue
        if page is not None and asset.get("page_in_file") is not None:
            if abs(int(asset["page_in_file"]) - int(page)) > 1:
                continue
        return True
    return False


def images_for_chunk(db: StateDB, chunk_row: dict) -> list[dict[str, Any]]:
    """Assets for this chunk: same chapter, optionally same page."""
    assets = db.get_assets_for_source(chunk_row["source_id"])
    chapter_id = chunk_row.get("chapter_id")
    page = chunk_row.get("page_in_file")
    out: list[dict[str, Any]] = []
    for a in assets:
        if chapter_id and a.get("chapter_id") and a["chapter_id"] != chapter_id:
            continue
        if page is not None and a.get("page_in_file") is not None:
            if abs(int(a["page_in_file"]) - int(page)) > 1:
                continue
        out.append(
            {
                "path": a["path"],
                "description": a.get("description") or "",
                "asset_id": a["asset_id"],
            }
        )
    return out


# Weights of the two review-confidence terms (issue #152; completeness dropped
# when `intuition` was removed and `limits` became strictly conditional).
# Relevance judges the *concept*; integrity reports whether the deterministic
# filter dropped any candidate in the chunk.
_W_RELEVANCE = 0.50
_W_INTEGRITY = 0.50

# Credit a candidate sitting exactly at `min_relevance_score` already earns.
# It passed the filter, and the prompt's own scale calls that level a valid
# technical concept ("útil mas não surpreendente") — not a defect.
_RELEVANCE_FLOOR_CREDIT = 0.6


def _score_review_confidence(
    output: LiteratureChunkOutput,
    cfg: AppConfig,
    chunk_text: str = "",
    *,
    force: bool = False,
) -> float:
    """Heuristic confidence in [0, 1] for auto-approve decisions.

    Optimized for *separation*, not a calibrated probability (there is no
    ground truth to calibrate against). Every term answers one question:
    **is there concrete evidence a human should look at this chunk?** A term
    that cannot name a defect does not belong here.

    Two terms, neither of which is a length:
      - `rel_component`: mean `relevance_score`, normalized over the filter's
        own floor..5 range. The floor maps to `_RELEVANCE_FLOOR_CREDIT`, not
        to 0: a candidate at `min_relevance_score` already cleared the filter,
        and the prompt deliberately compresses the scale (it tells the model
        to pick the *lower* level when in doubt and reserves 5 for rare
        fundamental ideas), so a floor score is "valid but unsurprising",
        not "worthless". Mapping it to 0 is what made the ceiling unreachable.
      - `integrity`: candidates the deterministic filter kept vs. the chunk's
        total. A chunk where the filter dropped candidates is one where the
        model produced junk alongside signal — worth human eyes.

    Every failure therefore has a nameable cause — the filter dropped
    something, or the model itself scored the concept at the floor alongside
    a dropped candidate.
    """
    if output.chunk_status == "rejected" and not force:
        return 0.1
    if not output.candidates:
        return 0.2
    approved, rejected = _filter_candidates(output.candidates, cfg, chunk_text, force=force)
    if not approved:
        return 0.2

    ext = cfg.extraction
    n_total = len(approved) + len(rejected)
    integrity = (len(approved) / n_total) if n_total else 1.0

    rel_span = 5 - ext.min_relevance_score
    avg_rel = sum(c.relevance_score for c in approved) / len(approved)
    if rel_span > 0:
        above_floor = min(1.0, max(0.0, (avg_rel - ext.min_relevance_score) / rel_span))
        rel_component = _RELEVANCE_FLOOR_CREDIT + (1.0 - _RELEVANCE_FLOOR_CREDIT) * above_floor
    else:
        rel_component = 1.0

    confidence = _W_RELEVANCE * rel_component + _W_INTEGRITY * integrity
    return round(min(1.0, max(0.0, confidence)), 3)


def _build_images_context(
    db: StateDB,
    source_id: str,
    chapter_id: str,
    page_in_file: int | None = None,
) -> str:
    assets = db.get_assets_for_source(source_id)
    lines: list[str] = []
    for a in assets:
        if a.get("chapter_id") and chapter_id and a["chapter_id"] != chapter_id:
            continue
        if (
            page_in_file is not None
            and a.get("page_in_file") is not None
            and abs(int(a["page_in_file"]) - int(page_in_file)) > 1
        ):
            continue
        desc = a.get("description")
        if desc:
            lines.append(f"- {a['asset_id']}: {desc}")
    if not lines:
        return ""
    header = (
        "Imagens disponiveis neste trecho (referencie o asset_id em "
        "relevant_image_ids quando a imagem for essencial ao conceito):"
    )
    return header + "\n" + "\n".join(lines)


# ── Candidate Filtering ──────────────────────────────────────────────


def _filter_candidates(
    candidates: list[PermanentNoteCandidate],
    cfg: AppConfig,
    chunk_text: str = "",
    *,
    force: bool = False,
) -> tuple[list[PermanentNoteCandidate], list[tuple[PermanentNoteCandidate, str]]]:
    """Split candidates into approved and (candidate, reason) rejected pairs.

    ``force`` skips the selectivity gates (relevance, length, a candidate the
    model marked rejected). The anchor quote still has to sit in the chunk.
    """
    ext = cfg.extraction
    approved: list[PermanentNoteCandidate] = []
    rejected: list[tuple[PermanentNoteCandidate, str]] = []
    for cand in candidates:
        reason = _check_candidate(cand, ext, chunk_text, force=force)
        if reason:
            logger.debug("Candidato rejeitado (%s): %s", reason, cand.thesis[:60])
            rejected.append((cand, reason))
        else:
            approved.append(cand)
    return approved, rejected


def _anchor_in_fence(anchor: str, chunk_text: str, min_ratio: float) -> bool:
    """True when `anchor` is grounded inside one of the chunk's fenced blocks."""
    return any(
        quote_is_grounded(anchor, chunk_text[start:end], min_ratio)
        for start, end in iter_fenced_spans(chunk_text)
    )


# Original text of an anchor we cut down to the word budget, keyed by the
# candidate object. The LLM schema stays untouched; the audit copy lives in
# summary_json (issue #253).
_ANCHOR_TRIMS: dict[int, str] = {}


def anchor_trim_original(cand: PermanentNoteCandidate) -> str | None:
    """The pre-trim anchor, when this candidate was cut to the word budget."""
    return _ANCHOR_TRIMS.get(id(cand))


def _audited_candidate(cand: PermanentNoteCandidate) -> dict:
    data = cand.model_dump()
    original = anchor_trim_original(cand)
    if original:
        data["anchor_quote_original"] = original
        data["anchor_trimmed"] = True
    return data


def _content_terms(text: str) -> set[str]:
    folded = fold_for_match(text)
    return {tok for tok in folded.split() if tok and tok not in PT_STOPWORDS}


def _trim_anchor_quote(anchor: str, thesis: str, max_words: int) -> str:
    """Contiguous window of ``max_words`` from ``anchor`` closest to ``thesis``.

    Ties keep the leftmost window. The window is a join of the anchor's own
    words, so a quote that was a substring of the chunk stays one.
    """
    words = anchor.split()
    if max_words < 1 or len(words) <= max_words:
        return anchor
    thesis_terms = _content_terms(thesis)
    best_score = -1
    best_start = 0
    last = len(words) - max_words
    for start in range(last + 1):
        window_terms = _content_terms(" ".join(words[start : start + max_words]))
        score = len(window_terms & thesis_terms)
        if score > best_score:
            best_score = score
            best_start = start
    return " ".join(words[best_start : best_start + max_words])


def _check_candidate(
    cand: PermanentNoteCandidate,
    ext: Any,
    chunk_text: str = "",
    *,
    force: bool = False,
) -> str | None:
    if not force:
        if cand.chunk_status == "rejected":
            return (
                f"chunk_status={cand.chunk_status}, "
                f"rejection_reason={cand.rejection_reason}, "
                f"rejection_category={cand.rejection_category}"
            )
        if cand.relevance_score < ext.min_relevance_score:
            return f"relevance_score={cand.relevance_score} < {ext.min_relevance_score}"
        thesis_words = len(cand.thesis.split())
        if thesis_words < ext.min_thesis_words:
            return f"thesis_words={thesis_words} < {ext.min_thesis_words}"
        definition_words = len(cand.definition.split())
        if definition_words < ext.min_definition_words:
            return f"definition_words={definition_words} < {ext.min_definition_words}"
    if ext.require_anchor_quote and not cand.anchor_quote.strip():
        return "anchor_quote vazio"
    if ext.verify_anchor_quote and cand.anchor_quote.strip():
        anchor_words = len(cand.anchor_quote.split())
        # The floor and the ceiling mean different things, so they are enforced
        # differently (issue #153). Under the floor there is no quote to judge:
        # three words ground nothing. Over the ceiling there *is* a quote, just a
        # wordier one than asked for, and the word count is only a proxy for the
        # property `quote_is_grounded` measures directly. Inside the tolerance
        # band the quote is kept whole. Past that band a grounded quote is cut
        # to `anchor_quote_max_words` (issue #253); only an ungrounded one is
        # refused.
        #
        # The floor measures a prose sentence. A quote taken from inside a fenced
        # block is a line of that block — a code comment, a string literal — and
        # the evidence is the block as a whole, so the floor does not apply to it
        # (issue #204). The ceiling and the grounding still do.
        max_words = int(ext.anchor_quote_max_words * ext.anchor_quote_max_words_tolerance)
        if anchor_words < ext.anchor_quote_min_words and not _anchor_in_fence(
            cand.anchor_quote, chunk_text, ext.anchor_quote_min_ratio
        ):
            return f"anchor_quote_words={anchor_words} < {ext.anchor_quote_min_words}"
        if anchor_words > max_words:
            # A grounded quote that merely ran long is cut to the word budget
            # instead of dropping the thesis (issue #253). An ungrounded one
            # is still a paraphrase and stays rejected.
            if not quote_is_grounded(cand.anchor_quote, chunk_text, ext.anchor_quote_min_ratio):
                return "anchor_quote nao encontrada no chunk"
            original = cand.anchor_quote
            trimmed = _trim_anchor_quote(original, cand.thesis, ext.anchor_quote_max_words)
            if not quote_is_grounded(trimmed, chunk_text, ext.anchor_quote_min_ratio):
                return "anchor_quote recortada nao encontrada no chunk"
            cand.anchor_quote = trimmed
            _ANCHOR_TRIMS[id(cand)] = original
            anchor_words = len(trimmed.split())
        elif anchor_words > ext.anchor_quote_max_words:
            logger.debug(
                "anchor_quote com %d palavras, acima de %d mas dentro da tolerancia: %s",
                anchor_words,
                ext.anchor_quote_max_words,
                cand.thesis[:60],
            )
        if not quote_is_grounded(cand.anchor_quote, chunk_text, ext.anchor_quote_min_ratio):
            return "anchor_quote nao encontrada no chunk"
    return None


# ── Deduplication (used by review after approval) ─────────────────────

_INTRA_BATCH_PAIRWISE_MAX = 60


def _approved_without_notes(db: StateDB, candidates: list[dict]) -> list[dict]:
    """Approved concepts of these sources that connect has not written yet.

    They are comparison targets only. A later approval of the same thesis
    becomes ``dedupe_pending`` against them instead of a second note (#271).
    """
    source_ids = {c.get("source_id") for c in candidates}
    batch_ids = {c["concept_id"] for c in candidates}
    anchors: list[dict] = []
    for row in db.get_concepts_by_status("approved", without_notes=True):
        if row["concept_id"] in batch_ids or row.get("source_id") not in source_ids:
            continue
        raw = row.get("candidate_json")
        if not raw:
            continue
        try:
            cand = PermanentNoteCandidate(**json.loads(raw))
        except (json.JSONDecodeError, ValidationError):
            continue
        anchors.append(
            {
                "concept_id": row["concept_id"],
                "source_id": row["source_id"],
                "chunk_id": row["chunk_id"],
                "candidate": cand,
            }
        )
    return anchors


def _intra_batch_dedupe(
    cfg: AppConfig,
    idx: VectorIndex,
    candidates: list[dict],
    anchors: list[dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Reconcile duplicate candidates within the same approval batch.

    Two chunks that say the same thing both pass the against-existing-notes
    check while neither has a permanent note yet (`chunk_overlap` repeats
    text between neighboring chunks, and a long section becomes several
    chunks about the same subject). This runs *before* that pass so it
    receives fewer candidates. No LLM call: cheap hash equality first,
    then a single batch embedding call compared pairwise at the same
    `dedupe_threshold` already used against existing notes.

    Returns (kept, duplicates) -- `duplicates` entries carry `duplicate_of`
    (the concept_id of the candidate that won) and `dedupe_reason`.
    """
    anchors = [
        anchor
        for anchor in (anchors or [])
        if anchor["concept_id"] not in {c["concept_id"] for c in candidates}
    ]
    if len(candidates) < 2 and not anchors:
        return candidates, []

    duplicates: list[dict] = []

    def _thesis_hash(cd: dict) -> str:
        return sha256_hex(normalize_text_for_hash(cd["candidate"].thesis))

    # An approved concept that has not become a note yet is a target, never a
    # loser: two approvals of the same thesis before connect must meet here.
    anchor_by_hash: dict[str, dict] = {}
    for anchor in anchors:
        anchor_by_hash.setdefault(_thesis_hash(anchor), anchor)

    # Cheap pass: identical thesis is an exact duplicate regardless of batch size.
    by_hash: dict[str, list[dict]] = {}
    pending_candidates: list[dict] = []
    for cd in candidates:
        anchor = anchor_by_hash.get(_thesis_hash(cd))
        if anchor and anchor.get("source_id") == cd.get("source_id"):
            cd["duplicate_of"] = anchor["concept_id"]
            cd["dedupe_reason"] = "Tese identica a um conceito aprovado ainda sem nota"
            duplicates.append(cd)
            continue
        pending_candidates.append(cd)
    for cd in pending_candidates:
        h = sha256_hex(normalize_text_for_hash(cd["candidate"].thesis))
        by_hash.setdefault(h, []).append(cd)

    survivors: list[dict] = []
    for group in by_hash.values():
        if len(group) == 1:
            survivors.append(group[0])
            continue
        group.sort(key=lambda cd: cd["candidate"].relevance_score, reverse=True)
        winner, *losers = group
        survivors.append(winner)
        for loser in losers:
            loser["duplicate_of"] = winner["concept_id"]
            loser["dedupe_reason"] = "Tese identica a outro candidato do mesmo lote"
            logger.info(
                "Candidato duplicado no lote (tese identica): %s",
                loser["candidate"].thesis[:60],
            )
            duplicates.append(loser)

    # Above the pairwise cap, skip the quadratic embedding comparison --
    # the hash pass above still caught exact duplicates. Anchors (approved
    # concepts with no note yet) stay in the comparison so a later approval
    # of the same idea is not invisible (#271).
    if not survivors or len(survivors) + len(anchors) > _INTRA_BATCH_PAIRWISE_MAX:
        return survivors, duplicates
    if len(survivors) < 2 and not anchors:
        return survivors, duplicates

    texts = [f"{cd['candidate'].thesis} {cd['candidate'].definition}" for cd in survivors]
    anchor_texts = [f"{cd['candidate'].thesis} {cd['candidate'].definition}" for cd in anchors]
    vectors = idx.embed_texts(texts + anchor_texts, label="dedupe-intra-lote")

    threshold = cfg.linking.dedupe_threshold
    anchor_vectors = vectors[len(survivors) :]
    survivor_vectors = vectors[: len(survivors)]
    still: list[tuple[dict, list[float]]] = []
    for survivor, vector in zip(survivors, survivor_vectors, strict=True):
        absorbed_anchor = False
        for anchor, anchor_vector in zip(anchors, anchor_vectors, strict=True):
            if anchor.get("source_id") != survivor.get("source_id"):
                continue
            if cosine_similarity(vector, anchor_vector) < threshold:
                continue
            survivor["duplicate_of"] = anchor["concept_id"]
            survivor["dedupe_reason"] = "Semanticamente igual a um conceito aprovado ainda sem nota"
            duplicates.append(survivor)
            absorbed_anchor = True
            break
        if not absorbed_anchor:
            still.append((survivor, vector))
    if len(still) < 2:
        return [item[0] for item in still], duplicates
    survivors = [item[0] for item in still]
    vectors = [item[1] for item in still]
    order = sorted(
        range(len(survivors)),
        key=lambda i: survivors[i]["candidate"].relevance_score,
        reverse=True,
    )
    absorbed: set[int] = set()
    kept: list[dict] = []
    for i in order:
        if i in absorbed:
            continue
        kept.append(survivors[i])
        for j in order:
            if j == i or j in absorbed:
                continue
            if cosine_similarity(vectors[i], vectors[j]) >= threshold:
                absorbed.add(j)
                survivors[j]["duplicate_of"] = survivors[i]["concept_id"]
                survivors[j]["dedupe_reason"] = "Semanticamente igual a outro candidato do lote"
                logger.info(
                    "Candidato duplicado no lote (semantico): %s",
                    survivors[j]["candidate"].thesis[:60],
                )
                duplicates.append(survivors[j])

    return kept, duplicates


def deduplicate_candidates(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    llm: Any,
    candidates: list[dict],
) -> list[dict]:
    """Deduplicate within the batch first, then against existing permanent notes
    **from the same source**. The intra-batch pass runs first so the (more
    expensive, LLM-backed) existing-notes pass sees fewer candidates.

    Dedupe *proposes*, the reviewer decides: a candidate judged redundant (LLM
    ``ignore`` or absorbed inside the batch) is never dropped here. It becomes
    ``dedupe_pending`` with the reason and target in ``concepts.dedupe_json``,
    stays out of ``connect`` and waits for ``zettel review``. A candidate the
    reviewer already chose to keep (``dedupe_override``) skips every check.

    Dedupe is scoped to one source by design. A chunk repeated inside a book is
    still noise, and an author expanding a concept as the book advances is what
    ``refine_existing`` is for. But two *different* authors stating the same idea
    is the product of research, not a duplicate: those candidates never reach the
    LLM here (they can never be dropped), and ``connect`` links the resulting
    notes with a ``corroborates`` edge. Skipping that call is also where the
    cost saving comes from — the cross-source case used to pay for a decision
    whose only correct answer was already known.
    """
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
    )

    if not candidates:
        return []

    approved: list[dict] = [c for c in candidates if c.get("dedupe_override")]
    pending: list[dict] = []
    to_check = [c for c in candidates if not c.get("dedupe_override")]

    survivors, intra_batch_duplicates = _intra_batch_dedupe(
        cfg, idx, to_check, _approved_without_notes(db, to_check)
    )
    pending.extend(intra_batch_duplicates)
    if intra_batch_duplicates:
        logger.info(
            "Dedupe intra-lote: %d / %d candidatos descartados por duplicata no proprio lote",
            len(intra_batch_duplicates),
            len(candidates),
        )

    spec = llm_phase(cfg, "review")
    parse_failures = 0
    dedupe_parts = load_prompt_parts(cfg.prompts_path / "dedupe_decision.md")
    total = len(survivors)

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]Dedupe[/bold blue] {task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        transient=True,
    ) as progress:
        task = progress.add_task("candidatos", total=total)
        for i, cand_dict in enumerate(survivors, 1):
            cand: PermanentNoteCandidate = cand_dict["candidate"]
            progress.update(task, description=f"candidato {i}/{total}", advance=1)
            logger.info("Deduplicando candidato %d/%d: %s", i, total, cand.thesis[:50])
            query_text = f"{cand.thesis} {cand.definition}"
            source_id = cand_dict.get("source_id") or ""
            similar = idx.query_similar_notes(
                query_text,
                n_results=cfg.linking.topk,
                purpose="dedupe",
                where={"source_id": source_id} if source_id else None,
            )
            # Only notes from this same source can make the candidate redundant.
            # A hit from another source is corroboration, resolved by `connect`.
            same_source = _same_source_notes(db, similar, cand_dict.get("source_id") or "")

            if not same_source:
                approved.append(cand_dict)
                continue

            closest_distance = same_source[0].get("distance", 999)
            space = same_source[0].get("distance_space")
            if not isinstance(space, str):
                space = getattr(idx, "distance_space", "cosine")
            if not isinstance(space, str):
                space = "cosine"
            closest_cosine = cosine_from_distance(float(closest_distance), space)
            if closest_cosine < cfg.linking.dedupe_threshold:
                approved.append(cand_dict)
                continue

            existing = existing_note_contents(db, same_source, cfg.linking.dedupe_note_chars)
            existing_notes_text = format_existing_notes(existing)
            mapping = {
                "new_thesis": cand.thesis,
                "new_definition": cand.definition,
                "existing_notes": existing_notes_text,
            }
            system = fill_template(dedupe_parts.system, mapping) if dedupe_parts.system else ""
            user = fill_template(dedupe_parts.user_template, mapping)

            try:
                if llm is None:
                    llm = get_llm(cfg, "review")
                response = call_llm(
                    llm,
                    user,
                    system=system or None,
                    provider=spec.provider,
                    prompt_cache=cfg.llm.prompt_cache,
                )
                result = _parse_dedupe_result(response)
            except LLMUnavailableError:
                raise
            except Exception as e:
                if is_llm_unavailable(e):
                    raise LLMUnavailableError(str(e), phase="review") from e
                logger.warning(
                    "Erro de parse na deduplicacao; conceito %s permanece extracted: %s",
                    cand_dict["concept_id"],
                    e,
                )
                parse_failures += 1
                continue

            shadow_dedupe(
                cfg,
                db,
                concept_id=cand_dict["concept_id"],
                thesis=cand.thesis,
                definition=cand.definition,
                existing=existing,
                llm_decision=result.decision.value,
                llm_target=result.target_note_id,
            )
            if result.decision == DedupeDecision.CREATE_NEW:
                approved.append(cand_dict)
            elif result.decision == DedupeDecision.IGNORE:
                logger.info("Possivel duplicata, aguardando decisao: %s", cand.thesis[:60])
                cand_dict["target_note_id"] = result.target_note_id
                # What the LLM compared against, so the reviewer sees the notes even
                # when the model names no target.
                cand_dict["compared_note_ids"] = [n.get("id") for n in same_source]
                cand_dict["dedupe_reason"] = result.reason
                pending.append(cand_dict)
            elif result.decision in (
                DedupeDecision.REFINE_EXISTING,
                DedupeDecision.MERGE,
            ):
                cand_dict["refines_note_id"] = result.target_note_id
                cand_dict["refine_reason"] = result.reason
                approved.append(cand_dict)

    for cand_dict in approved:
        # A refinement carries its target across the review/connect boundary, where
        # it becomes an `extends` edge; `None` keeps any stored reviewer override.
        refine = (
            {
                "refines_note_id": cand_dict["refines_note_id"],
                "reason": cand_dict.get("refine_reason") or "",
            }
            if cand_dict.get("refines_note_id")
            else None
        )
        db.set_concept_dedupe(cand_dict["concept_id"], "approved", refine)
    for cand_dict in pending:
        db.set_concept_dedupe(
            cand_dict["concept_id"],
            "dedupe_pending",
            {
                "reason": cand_dict.get("dedupe_reason") or "",
                "target_note_id": cand_dict.get("target_note_id"),
                "duplicate_of": cand_dict.get("duplicate_of"),
                "compared_note_ids": cand_dict.get("compared_note_ids") or [],
            },
        )

    if parse_failures:
        logger.warning(
            "Dedupe: %d conceito(s) permaneceram extracted por erro de parse",
            parse_failures,
        )
    return approved


def _compute_concept_id(source_id: str, chunk_id: str, cand: PermanentNoteCandidate) -> str:
    if cand.anchor_quote:
        anchor_hash = sha256_hex(normalize_text_for_hash(cand.anchor_quote))
        concept_key = sha256_hex(f"{source_id}|{chunk_id}|{anchor_hash}")
    else:
        thesis_hash = sha256_hex(normalize_text_for_hash(cand.thesis))
        concept_key = sha256_hex(f"{source_id}|{chunk_id}|{thesis_hash}")
    # The 8-hex suffix is only unique inside one chunk. Scoping the prefix to
    # the source let two chunks with the same anchor collide (issue #263).
    return f"{chunk_id}::concept::{short_hash(concept_key)}"


def _output_schema_text() -> str:
    return json.dumps(LiteratureChunkOutput.model_json_schema(), ensure_ascii=False)


def _repair_prompt(response_text: str, error: str) -> str:
    """Ask for a contract-shaped JSON, with the schema the first call did not see."""
    return (
        "O JSON abaixo nao satisfaz o contrato esperado. Corrija e retorne "
        "APENAS o JSON valido.\n\n"
        f"Esquema esperado:\n{_output_schema_text()}\n\n"
        f"Erro:\n{error}\n\n"
        f"JSON:\n{response_text}"
    )


def _record_parse_failure(
    db: StateDB,
    *,
    chunk_id: str,
    call_checksum: str,
    model: str,
    error: str,
    raw_response: str,
    attempt: int,
) -> None:
    db.record_llm_failure(
        "extract",
        error,
        raw_response,
        subject_id=chunk_id,
        call_checksum=call_checksum,
        model=model,
        attempt=attempt,
    )


def _parse_literature_output(text: str) -> LiteratureChunkOutput:
    data = parse_llm_json(text)
    return LiteratureChunkOutput(**data)


def _parse_dedupe_result(text: str) -> DedupeResult:
    data = parse_llm_json(text)
    return DedupeResult(**data)


def _same_source_notes(db: StateDB, notes: list[dict], source_id: str) -> list[dict]:
    """Keep only the hits that belong to ``source_id``, preserving rank order.

    ``query_similar_notes`` searches the whole ``permanent_notes`` collection, so
    the raw hits mix sources. Deduplication only applies within one source (see
    :func:`deduplicate_candidates`); the rest is corroboration.
    """
    if not source_id:
        return []
    kept: list[dict] = []
    for note in notes:
        row = db.get_note(note.get("id") or "")
        if row and (row.get("source_id") or "") == source_id:
            kept.append(note)
    return kept


def existing_note_contents(db: StateDB, notes: list[dict], max_chars: int) -> list[dict[str, str]]:
    """Same-source hits -> ``{id, title, text}`` with each note's full content (#209).

    The text is what the note claims -- thesis, definition, limits -- read
    from SQLite, not the embedding document: it never carries managed blocks or
    ``## Conexões``. ``max_chars`` is a prompt-budget ceiling
    (``linking.dedupe_note_chars``) set above any real note, not an excerpt. Until
    #209 the LLM saw the first 200 characters, often not even the whole thesis.
    """
    contents: list[dict[str, str]] = []
    for n in notes:
        note_id = n.get("id") or ""
        row = db.get_note(note_id) or {}
        title = row.get("title") or (n.get("metadata") or {}).get("title") or ""
        if row.get("body"):
            text = render_note_content(note_sections(title, row["body"]), max_chars)
        else:
            text = (n.get("document") or "")[:max_chars]
        contents.append({"id": note_id, "title": title, "text": text})
    return contents


def format_existing_notes(notes: list[dict[str, str]]) -> str:
    """The ``{existing_notes}`` block of ``prompts/dedupe_decision.md``."""
    return "\n\n".join(
        f"- **{n['id']}** ({n['title'] or 'Sem titulo'}):\n{n['text']}" for n in notes
    )
