"""One approved candidate -> one permanent (ZTL) note.

``process_candidate`` is the orchestrator; each step below it does one thing:
decide the target note, gather context, run Prompt 2, assemble connections,
write the note (vault + SQLite + Chroma), link it into the graph.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ulid import ULID

from zettel.citation import NoteCitation, citation_frontmatter, note_provenance, resolve_citation
from zettel.config import AppConfig
from zettel.connector import context, links
from zettel.connector.prompt import (
    TITLE_MAX_CHARS,
    ConnectCandidateFailed,
    ConnectRejected,
    Prompt2Payload,
    generate_permanent_note,
    generate_split_note,
    permanent_note_messages,
)
from zettel.decision.shadow import shadow_corroborates
from zettel.hashing import (
    compute_embedding_input_hash,
    extract_embeddable_text,
    normalize_text_for_hash,
    sha256_hex,
)
from zettel.index import VectorIndex
from zettel.llm import LLMUnavailableError, PromptParts, llm_call_checksum
from zettel.retrieval import Retriever
from zettel.schemas import PermanentNoteCandidate, PermanentNoteLLMOutput, RelationType
from zettel.state import StateDB
from zettel.stored_path import store_vault
from zettel.time import now_vault_iso
from zettel.usage import clear_progress, get_tracker, set_progress
from zettel.vault import (
    build_permanent_note_body,
    format_suggestion_line,
    judgement_frontmatter,
    literature_chunk_wikilink_for_row,
    literature_index_stem,
    note_filename,
    parse_frontmatter,
    reflection_frontmatter,
    safe_write_note,
    write_auto_connections,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConnectSession:
    """What stays fixed across every candidate of one connect run."""

    cfg: AppConfig
    db: StateDB
    idx: VectorIndex
    llm: Any
    prompt_parts: PromptParts
    retriever: Retriever
    example_fields: dict[str, str]
    taxonomy: context.Taxonomy
    origin: str = "pipeline"
    run_id: int | None = None
    prompt_checksum: str = ""
    model: str = ""
    # Sources read in "reflexao" mode (Estante, ADR-069) and their Prompt 2.
    reflective_source_ids: frozenset[str] = frozenset()
    reflective_parts: PromptParts | None = None
    reflective_example_fields: dict[str, str] = field(default_factory=dict)

    def prompt_for(self, source_id: str) -> tuple[PromptParts, dict[str, str], str]:
        """``(parts, few-shots, prompt checksum)`` of the Prompt 2 this source uses."""
        if self.reflective_parts is not None and source_id in self.reflective_source_ids:
            parts = self.reflective_parts
            return parts, self.reflective_example_fields, sha256_hex(parts.full_template)
        return self.prompt_parts, self.example_fields, self.prompt_checksum


def candidate_query_text(cand: PermanentNoteCandidate) -> str:
    """What the connect searches embed for a candidate: its thesis and definition."""
    return f"{cand.thesis} {cand.definition}"


def literature_ref_for_chunk(
    citekey: str,
    title_src: str,
    chunk: dict[str, Any] | None,
    *,
    vault: Path | None = None,
) -> str:
    """Wikilink to the approved granular LIT for this chunk (fallback: index).

    The alias carries the printed page, so the reader sees ``p. 42 — Topico``
    instead of a bare filename.
    """
    if chunk and chunk.get("status") in ("approved", "persisted"):
        return literature_chunk_wikilink_for_row(citekey, chunk, with_alias=True, vault=vault)
    return f"[[{literature_index_stem(citekey, title_src)}]]"


def process_candidate(
    session: ConnectSession,
    cand_dict: dict,
    *,
    step: int | None = None,
    total: int | None = None,
) -> str | None:
    """Write the permanent note for one candidate. Returns its note_id, or None.

    ``None`` means nothing was written because another note already covers the
    concept (it is marked ``noted``). ``ConnectCandidateFailed`` is a recoverable
    Prompt 2 / client error (logged; the concept stays ``approved``).
    ``ConnectRejected``, ``LLMUnavailableError`` and an embedding outage
    propagate to ``run_connect``. A concept left ``connecting`` is resumed on
    the same ``note_id``.
    """
    if step is not None:
        set_progress(step, total, "nota")
    try:
        prepared = prepare_candidate(session, cand_dict)
        if prepared is None:
            return None
        return finish_candidate(session, prepared, step=step, total=total)
    finally:
        clear_progress()


@dataclass(frozen=True)
class PreparedNote:
    """One candidate with its target note and Prompt 2 context, before the call.

    ``system`` / ``user`` are the filled combined Prompt 2 (empty in ``split``
    mode, whose two calls stay sequential). ``checksum`` is their ``llm_cache``
    key, so a caller can tell a cache hit from a call that has to go out.
    """

    cand_dict: dict
    note_id: str
    chunk_row: dict | None
    literature_ref: str
    citation: NoteCitation
    similar: list
    distant: list
    payload: Prompt2Payload
    system: str = ""
    user: str = ""
    checksum: str = ""
    prompt_parts: PromptParts | None = None
    prompt_checksum: str = ""


def prepare_candidate(session: ConnectSession, cand_dict: dict) -> PreparedNote | None:
    """Decide the target note and gather the Prompt 2 context. No LLM call.

    Reads SQLite and the vector index (the RAG search embeds the query), so it
    runs on the thread that owns them. ``None``: the concept was already refused,
    or another note covers it.
    """
    cfg, db = session.cfg, session.db
    cand: PermanentNoteCandidate = cand_dict["candidate"]
    source_id = cand_dict["source_id"]
    concept_id = cand_dict["concept_id"]
    chunk_id = cand_dict.get("chunk_id") or ""
    if (db.get_concept(concept_id) or {}).get("status") == "connect_rejected":
        logger.info("Conceito %s ja recusado pelo connect; nao sera perguntado de novo", concept_id)
        return None

    note_id = _target_note_id(db, cand_dict)
    if note_id is None:
        return None

    source = db.get_source(source_id)
    chunk_row = db.get_chunk(chunk_id) if chunk_id else None
    literature_ref = literature_ref_for_chunk(
        source["citekey"] if source else "unknown",
        source["title"] if source else "",
        chunk_row,
        vault=cfg.vault_path,
    )
    # Structural page and citation, derived by code from the chunk row and the
    # grounded anchor quote — never from the LLM-authored locator (ADR-051).
    citation = resolve_citation(source, chunk_row, cand.anchor_quote)

    # Prefer LLM-provided image ids; fall back to paths embedded in the source chunk.
    # ``Conteudo: nenhum`` is dropped either way, including an id Prompt 1 listed.
    from zettel.assets import drop_contentless_image_ids

    if not cand.relevant_image_ids:
        cand.relevant_image_ids = context.fallback_image_ids(db, source_id, chunk_row)
    cand.relevant_image_ids = drop_contentless_image_ids(db, cand.relevant_image_ids)

    query_text = candidate_query_text(cand)
    similar = session.retriever.search_notes(
        query_text,
        topk=cfg.linking.topk,
        exclude_id=note_id,
        source_id=source_id,
        graph=cfg.linking.graph_expansion,
        record_neighbours=True,
    ).hits
    distant = context.search_distant_analogies(
        cfg, session.idx, session.retriever, query_text, note_id, similar, session.taxonomy
    )
    parts, examples, prompt_checksum = session.prompt_for(source_id)
    payload = Prompt2Payload(
        source_id=source_id,
        literature_ref=literature_ref,
        rag_context=context.build_rag_context(
            db, similar, distant, note_chars=cfg.linking.rag_note_chars
        ),
        images_context=context.images_context(db, cand.relevant_image_ids),
        examples=examples,
    )
    system = user = checksum = ""
    if cfg.linking.prompt2_mode != "split":
        system, user = permanent_note_messages(
            cfg,
            parts,
            cand,
            payload,
            force=bool(cand_dict.get("force_connect")),
        )
        checksum = llm_call_checksum(cfg, "connect", parts.full_template, system, user)
    return PreparedNote(
        cand_dict=cand_dict,
        note_id=note_id,
        chunk_row=chunk_row,
        literature_ref=literature_ref,
        citation=citation,
        similar=similar,
        distant=distant,
        payload=payload,
        system=system,
        user=user,
        checksum=checksum,
        prompt_parts=parts,
        prompt_checksum=prompt_checksum,
    )


def finish_candidate(
    session: ConnectSession,
    prepared: PreparedNote,
    *,
    step: int | None,
    total: int | None,
    call: Callable[..., str] | None = None,
) -> str:
    """Run Prompt 2 and write the note, its edges and the concept status.

    ``call`` replaces the model call: the parallel connect passes the answer a
    worker thread already fetched, so this step does no network round trip for
    the LLM and the cache, parsing and writes stay on the main thread.
    """
    cfg, db = session.cfg, session.db
    cand_dict = prepared.cand_dict
    cand: PermanentNoteCandidate = cand_dict["candidate"]
    source_id = cand_dict["source_id"]
    concept_id = cand_dict["concept_id"]
    chunk_id = cand_dict.get("chunk_id") or ""
    note_id = prepared.note_id
    similar, distant = prepared.similar, prepared.distant

    tracker = get_tracker()
    usage_before = tracker.snapshot() if tracker else {}
    thesis_similarity: float | None = None
    try:
        if cfg.linking.prompt2_mode == "split":
            note_output, cache_hit, thesis_similarity = generate_split_note(
                cfg,
                db,
                session.llm,
                cand,
                prepared.payload,
                source_text=(prepared.chunk_row or {}).get("text") or "",
                anchor_quote=cand.anchor_quote or "",
                step=step,
                total=total,
                subject_id=concept_id,
            )
        else:
            note_output, cache_hit = generate_permanent_note(
                cfg,
                db,
                session.llm,
                prepared.prompt_parts or session.prompt_parts,
                cand,
                prepared.payload,
                label=f"connect:{concept_id}",
                step=step,
                total=total,
                force=bool(cand_dict.get("force_connect")),
                subject_id=concept_id,
                call=call,
            )
    except (ConnectRejected, LLMUnavailableError, ConnectCandidateFailed):
        raise
    except Exception as e:
        logger.error("Erro ao gerar nota permanente para conceito %s: %s", concept_id, e)
        raise ConnectCandidateFailed(str(e), concept_id=concept_id) from e
    usage_after = tracker.snapshot() if tracker else {}

    connections = links.assemble_connections(
        cfg,
        db,
        note_output.connections,
        similar=similar,
        source_id=source_id,
        note_id=note_id,
        refines_note_id=cand_dict.get("refines_note_id"),
        refine_reason=cand_dict.get("refine_reason") or "",
    )
    shadow_corroborates(
        cfg,
        db,
        note_id=note_id,
        source_id=source_id,
        thesis=note_output.thesis,
        definition=note_output.definition,
        similar=similar,
        corroborated={
            c.related_note_id for c in connections if c.relation_type == RelationType.CORROBORATES
        },
    )
    # Distant analogies are suggestions (auto-connections), never graph edges (ADR-043).
    distant_ids = {n.note_id for n in distant}
    context_ids = {hit.note_id for hit in similar} | {hit.note_id for hit in distant}
    if cand_dict.get("refines_note_id"):
        context_ids.add(cand_dict["refines_note_id"])
    resolved = links.resolve_connections(
        db, connections, allowed_ids=context_ids, vault=cfg.vault_path
    )
    edges = [c for c in resolved if c["related_note_id"] not in distant_ids]
    suggestions = [c for c in resolved if c["related_note_id"] in distant_ids]
    hard, proposed = links.split_for_review(
        cfg, edges, refines_note_id=cand_dict.get("refines_note_id")
    )

    _write_note(
        session,
        cand_dict,
        note_id=note_id,
        note_output=note_output,
        edges=hard,
        suggestions=suggestions + proposed,
        literature_ref=prepared.literature_ref,
        citation=prepared.citation,
        provenance_extra={
            **_usage_delta(usage_before, usage_after),
            "llm_cache_hit": cache_hit,
            **_thesis_review(cfg, thesis_similarity),
            **({"ptbr_guard": True} if note_output.ptbr_guard else {}),
            **({"title_over_limit": True} if note_output.title_over_limit else {}),
        },
    )
    links.persist_and_backlink(
        cfg,
        db,
        note_id,
        hard + proposed,
        provenance={
            "prompt_checksum": prepared.prompt_checksum or session.prompt_checksum,
            "model": session.model,
            "run_id": session.run_id,
        },
    )
    db.upsert_concept(
        concept_id,
        source_id,
        chunk_id,
        note_id=note_id,
        status="noted",
    )
    return note_id


def _target_note_id(db: StateDB, cand_dict: dict) -> str | None:
    """The note this concept writes to, or None when another note already covers it.

    A concept that already has a note is rewritten in place — this is how a
    ``connecting`` resume (#282) reuses the same file. A manual note is never
    overwritten. A concept without one first checks whether a note written from
    the same chunk/thesis already covers it (``find_covering_note_id``, ADR-030);
    either covered case marks the concept ``noted``.
    """
    concept_id = cand_dict["concept_id"]
    existing_note_id = (db.get_concept(concept_id) or {}).get("note_id")
    if existing_note_id:
        note = db.get_note(existing_note_id)
        if not note or str(note.get("origin") or "") != "manual":
            logger.debug("Conceito %s ja tem nota %s, atualizando", concept_id, existing_note_id)
            return existing_note_id
        covering = existing_note_id
        logger.info("Conceito %s ja coberto pela nota manual %s, pulando", concept_id, covering)
    else:
        from zettel.manual_lit import find_covering_note_id

        covering = find_covering_note_id(
            db,
            source_id=cand_dict["source_id"],
            chunk_id=cand_dict.get("chunk_id") or "",
            thesis=cand_dict["candidate"].thesis,
        )
        if not covering:
            return str(ULID())
        logger.info("Conceito %s ja coberto pela nota %s, pulando geracao", concept_id, covering)

    db.upsert_concept(
        concept_id,
        cand_dict["source_id"],
        cand_dict["chunk_id"],
        note_id=covering,
        status="noted",
    )
    return None


def _usage_delta(before: dict, after: dict) -> dict[str, Any]:
    """LLM cost and tokens spent between two ``CostTracker`` snapshots."""

    def diff(key: str) -> float:
        return float(after.get(key) or 0) - float(before.get(key) or 0)

    return {
        "llm_cost_usd": round(diff("cost_usd_llm"), 6),
        "llm_tokens_prompt": int(diff("tokens_prompt")),
        "llm_tokens_completion": int(diff("tokens_completion")),
        "llm_latency_ms": int(diff("llm_latency_ms")),
    }


def _thesis_review(cfg: AppConfig, similarity: float | None) -> dict[str, Any]:
    """Record the written thesis against the approved one. Never drops the note.

    The floor stays 0 until #288 measures it, so the default records nothing.
    """
    if similarity is None or cfg.linking.thesis_drift_min_similarity <= 0:
        return {}
    record: dict[str, Any] = {"thesis_similarity": round(similarity, 4)}
    if similarity < cfg.linking.thesis_drift_min_similarity:
        record["needs_thesis_review"] = True
    return record


def _write_note(
    session: ConnectSession,
    cand_dict: dict,
    *,
    note_id: str,
    note_output: PermanentNoteLLMOutput,
    edges: list[dict],
    suggestions: list[dict],
    literature_ref: str,
    citation: NoteCitation,
    provenance_extra: dict[str, Any],
) -> None:
    """Write the ZTL file, persist it in SQLite and (re-)embed it when it changed."""
    cfg, db = session.cfg, session.db
    cand: PermanentNoteCandidate = cand_dict["candidate"]
    source_id = cand_dict["source_id"]

    body = build_permanent_note_body(
        thesis=note_output.thesis,
        definition=note_output.definition,
        limits=note_output.limits,
        connections=edges,
        literature_ref=literature_ref,
        source_locator=cand.source_locator or "",
        page=citation.page,
        images=context.resolve_images(db, cand.relevant_image_ids),
        citation=citation.cite,
        anchor_quote=cand.anchor_quote,
    )

    now = now_vault_iso(cfg.vault_timezone)
    tags = note_output.tags or cand.tags
    # Never sliced. A title the rewrite could not fit is stored whole. The
    # filename slug skips the 100-character cap and stops on a hyphen inside
    # the 255-byte path-component limit, so the write itself cannot fail.
    title = (note_output.title or "").strip() or (cand.thesis or "").strip() or "nota"
    slug_max = TITLE_MAX_CHARS if len(title) <= TITLE_MAX_CHARS else len(title)
    meta = {
        "type": "permanent",
        "note_id": note_id,
        "title": title,
        "source_id": source_id,
        "chunk_id": cand_dict.get("chunk_id") or "",
        "tags": tags,
        "origin": session.origin,
        "created_at": now,
        "updated_at": now,
    }
    # The page comes from code, not the LLM (ADR-051); omitted rather than null
    # for native Markdown.
    meta.update(citation_frontmatter(citation))
    # The author's judgement travels verbatim from the candidate, not through the
    # LLM: the export (`zettel skill`) reads it from here instead of re-parsing the
    # LIT draft. Absent keys mean the chunk stated none — noise-free by default.
    meta.update(judgement_frontmatter(cand))
    meta.update(reflection_frontmatter(cand))

    note_path = (
        cfg.vault_path / "30_Permanent" / note_filename("ZTL", note_id, title, slug_max=slug_max)
    )
    # The concept becomes resumable before the file exists, so a crash after the
    # write reuses this note_id instead of minting another ULID.
    db.upsert_concept(
        cand_dict["concept_id"],
        source_id,
        cand_dict["chunk_id"],
        note_id=note_id,
        status="connecting",
    )
    safe_write_note(note_path, meta, body)
    if suggestions:
        write_auto_connections(
            note_path,
            [
                format_suggestion_line(
                    c.get("wiki_link") or c["related_note_id"],
                    relation_type=c.get("relation_type") or "",
                    description=c.get("description") or "",
                )
                for c in suggestions
            ],
            vault_timezone=cfg.vault_timezone,
        )
        # Mirror the file as it now sits on disk: suggestions block and bumped
        # `updated_at` included, so SQLite is written once and stays faithful.
        meta, body = parse_frontmatter(note_path.read_text(encoding="utf-8"))

    # Managed blocks are stripped here, so the suggestions never reach the embedding.
    embeddable = extract_embeddable_text(body)
    semantic_checksum = sha256_hex(normalize_text_for_hash(embeddable))

    # Retencao: persiste o corpo completo e o frontmatter da ZTL no SQLite, permitindo
    # reconstruir o arquivo .md byte-a-byte sem reprocessar o LLM (ver `zettel rebuild`).
    db.upsert_note(
        note_id=note_id,
        source_id=source_id,
        path=store_vault(note_path, cfg.vault_path),
        title=title,
        note_semantic_checksum=semantic_checksum,
        embedding_model=cfg.embedding.model,
        body=body,
        frontmatter_json=json.dumps(meta, ensure_ascii=False),
        origin=session.origin,
        provenance_json=json.dumps(
            note_provenance(
                citation,
                anchor_quote=cand.anchor_quote,
                literature_ref=literature_ref,
                source_locator=cand.source_locator or "",
                **provenance_extra,
            ),
            ensure_ascii=False,
        ),
    )

    # Skip re-embedding when the note's semantic content and embedding model are unchanged.
    # ``noted`` is set only after the vector and the edges land (see ``_process``).
    emb_hash = compute_embedding_input_hash(
        semantic_checksum, cfg.embedding.provider, cfg.embedding.model
    )
    if (db.get_note(note_id) or {}).get("embedding_input_hash") != emb_hash:
        try:
            session.idx.upsert_permanent_note(
                note_id,
                embeddable,
                {
                    "title": title,
                    "source_id": source_id,
                    "tags": ", ".join(tags),
                    "note_semantic_checksum": semantic_checksum,
                },
            )
        except Exception as exc:
            from zettel.llm import _raise_unavailable, is_llm_unavailable

            if is_llm_unavailable(exc):
                _raise_unavailable(exc, phase="embedding")
            raise
        db.update_note_embedding(note_id, emb_hash, cfg.embedding.model)
