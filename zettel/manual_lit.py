"""Adoption of hand-written granular literature notes into the pipeline stores.

A LIT note the user wrote by hand in Obsidian has no ``chunks`` row, so before this
module it was invisible to SQLite, to the source's literature index and to
``connect``. Adoption synthesizes that row (plus a
per-source ``Manual`` chapter, required by the NOT NULL FK on ``chunks.chapter_id``)
and then reuses the exact same downstream steps as ``review.approve_chunk``.

Manual notes are the user's own content, so they never pass through the confidence
gate: they land as ``persisted`` on first sight.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from zettel.config import AppConfig
from zettel.hashing import (
    SCAFFOLD_PLACEHOLDERS,
    normalize_text_for_hash,
    sha256_hex,
    short_hash,
)
from zettel.index import VectorIndex
from zettel.markdown_fences import (
    _H2_RE,
    h2_section,
    headings_outside_fences,
    iter_fenced_spans,
    offset_is_fenced,
    unclosed_fence,
)
from zettel.note_content import thesis_from_permanent_note
from zettel.schemas import PermanentNoteCandidate
from zettel.state import StateDB
from zettel.stored_path import open_stored, store_vault
from zettel.time import now_vault_iso
from zettel.vault import (
    MalformedManagedBlock,
    compose_note,
    frontmatter_json,
    malformed_managed_blocks,
    parse_frontmatter_strict,
    read_managed_block,
    safe_write_note,
    upsert_managed_block,
)

logger = logging.getLogger(__name__)

# Not "::ch000": a PDF harvested later into the same source (#392) writes its first
# chapter there and would replace the hand-written chunks.
MANUAL_CHAPTER_SUFFIX = "::manual"
MANUAL_CHAPTER_TITLE = "Manual"


def _ztl_llm_rejected_message(reason: str) -> str:
    """Web/CLI copy when Prompt 2 declines a LIT→ZTL candidate."""
    reason = (reason or "").strip()
    head = "O modelo recusou gerar a nota permanente"
    head = f"{head}: {reason}" if reason else f"{head}."
    return f"{head} Enriqueça o resumo ou a tese da LIT e tente de novo, ou crie a ZTL sem o LLM."


_PLACEHOLDERS = SCAFFOLD_PLACEHOLDERS | {
    "_trecho nao disponivel._",
    "_sem resumo._",
    "_nenhum._",
    "_nenhum candidato._",
    "_nenhuma._",
}


def ensure_manual_chapter(db: StateDB, source_id: str) -> str:
    """Create (idempotently) the synthetic chapter that holds manual chunks."""
    chapter_id = f"{source_id}{MANUAL_CHAPTER_SUFFIX}"
    db.upsert_chapter(
        chapter_id=chapter_id,
        source_id=source_id,
        title=MANUAL_CHAPTER_TITLE,
        chapter_checksum=sha256_hex(chapter_id),
        locator="",
    )
    return chapter_id


# -- Body parsing -------------------------------------------------------


def _section(body: str, heading: str) -> str:
    """Return the text under a `## heading`, empty when absent or a placeholder."""
    text = h2_section(body, heading)
    return "" if text.lower() in _PLACEHOLDERS else text


def _excerpt(content: str) -> str:
    """Source excerpt from the auto-source-excerpt managed block.

    The ``auto-image-caption`` block is the reader's explanation, not source text.
    """
    from zettel.assets import strip_image_captions

    block = read_managed_block(content, "auto-source-excerpt")
    text = strip_image_captions(block or "").strip()
    return "" if text.lower() in _PLACEHOLDERS else text


def _key_concepts(body: str) -> list[str]:
    raw = _section(body, "Conceitos-chave")
    return [tag.lstrip("#") for tag in re.findall(r"#([\w/-]+)", raw)]


_SUB_SUFFIX_RE = re.compile(r"\s*<sub>.*?</sub>\s*$")


def _candidate_theses(body: str) -> list[str]:
    """Thesis text of each checklist line under 'Candidatos a Nota Permanente'.

    Tolerates the pipeline's own rendering (``- [ ] **thesis** <sub>relevancia
    N/5 . locator</sub>``) by stripping the trailing metadata `<sub>` and
    surrounding `**` bold markers, so a note that started as a pipeline draft
    and was later hand-edited into ``origin: manual`` still adopts a clean
    thesis rather than one polluted with markdown/metadata.
    """
    raw = _section(body, "Candidatos a Nota Permanente")
    theses = []
    for match in _checklist_matches_outside_fences(raw):
        line = _SUB_SUFFIX_RE.sub("", match.group(2)).strip().strip("*").strip()
        if line:
            theses.append(line)
    return theses


def summary_payload(body: str, content: str) -> dict[str, Any]:
    """Rebuild the `chunks.summary_json` payload from a hand-written LIT body."""
    excerpt = _excerpt(content)
    return {
        "summary": _section(body, "Resumo"),
        "key_concepts": _key_concepts(body),
        "chunk_status": "ok",
        "candidates": [
            {"thesis": thesis, "definition": "", "anchor_quote": excerpt}
            for thesis in _candidate_theses(body)
        ],
    }


# Lines the bookshelf writes under "Conceitos-chave" of a reflective reading note;
# they describe the note, they are not tags.
_REFLECTION_LABELS = ("Tipo:", "Personagem:")


def build_candidate_from_literature(
    meta: dict[str, Any],
    body: str,
    content: str,
    *,
    thesis_override: str | None = None,
) -> PermanentNoteCandidate:
    """Derive a permanent-note candidate from a literature note the user wrote."""
    from zettel.paging import format_source_locator

    summary = _section(body, "Resumo")
    theses = _candidate_theses(body)
    thesis = thesis_override or (theses[0] if theses else "")
    if not thesis and summary:
        thesis = summary.split("\n\n")[0].strip()
    if not thesis:
        raise ValueError(
            "Nao foi possivel derivar uma tese da nota de literatura: preencha "
            "'## Resumo' ou '## Candidatos a Nota Permanente', ou informe --thesis."
        )
    return PermanentNoteCandidate(
        thesis=thesis,
        definition=summary or thesis,
        anchor_quote=_excerpt(content),
        source_locator=format_source_locator(
            meta.get("page_in_book"),
            str(meta.get("section_path") or ""),
            meta.get("page_in_file"),
        ),
        tags=[t for t in _key_concepts(body) if not t.startswith(_REFLECTION_LABELS)],
        relevance_score=5,
        # A reading note written on the bookshelf in "reflexao" mode (ADR-069).
        reflection_kind=str(meta.get("reflection_kind") or ""),
        characters=[str(c) for c in meta.get("characters") or [] if str(c).strip()],
    )


def concept_id_for(source_id: str, chunk_id: str, thesis: str) -> str:
    """Deterministic concept id for a manually authored candidate."""
    digest = sha256_hex(f"{source_id}|{chunk_id}|{normalize_text_for_hash(thesis)}")
    return f"{chunk_id}::concept::{short_hash(digest)}"


_WIKILINK_TARGET = re.compile(r"\[\[([^\]|#]+)")


def wikilink_target(ref: str) -> str:
    """Strip ``[[...]]`` / alias from a wikilink, leaving the path target."""
    match = _WIKILINK_TARGET.search(ref or "")
    return (match.group(1) if match else (ref or "")).strip()


def _chunk_ref_targets(chunk: dict[str, Any] | None) -> set[str]:
    """Identifiers a ``literature_ref`` may use to point at this chunk's LIT."""
    targets: set[str] = set()
    if not chunk:
        return targets
    on_disk = chunk.get("literature_note_path")
    if on_disk:
        path = Path(on_disk)
        targets.add(f"{path.parent.name}/{path.stem}")
        targets.add(path.stem)
    lit_id = chunk.get("literature_id")
    if lit_id:
        targets.add(str(lit_id))
    return targets


def _lit_ref_covers_chunk(lit_ref: str, chunk: dict[str, Any] | None) -> bool:
    if not lit_ref or not chunk:
        return False
    targets = _chunk_ref_targets(chunk)
    if lit_ref in targets:
        return True
    stem = lit_ref.rsplit("/", 1)[-1]
    return any(t == stem or t.rsplit("/", 1)[-1] == stem for t in targets)


def claim_concepts_for_note(
    db: StateDB,
    note_id: str,
    meta: dict[str, Any],
    body: str,
) -> int:
    """Mark unnoted concepts covered by this permanent note as ``noted``.

    Matching is structural, not semantic: same ``thesis_hash``, or a manual note
    whose ``literature_ref`` points at the concept's chunk. Does not write the
    note file and does not change ``origin``.
    """
    source_id = str(meta.get("source_id") or "")
    if not note_id or not source_id:
        return 0
    origin = str(meta.get("origin") or "manual")
    thesis = thesis_from_permanent_note(meta, body)
    thesis_hash = sha256_hex(normalize_text_for_hash(thesis)) if thesis else ""
    lit_ref = wikilink_target(str(meta.get("literature_ref") or ""))
    claimed = 0
    for concept in db.get_concepts_for_source(source_id, without_notes=True):
        matched = bool(thesis_hash and concept.get("thesis_hash") == thesis_hash)
        if not matched and origin == "manual" and lit_ref:
            chunk = db.get_chunk(concept["chunk_id"])
            matched = _lit_ref_covers_chunk(lit_ref, chunk)
        if not matched:
            continue
        db.upsert_concept(
            concept["concept_id"],
            concept["source_id"],
            concept["chunk_id"],
            note_id=note_id,
            status="noted",
        )
        claimed += 1
        logger.info(
            "Conceito %s coberto pela nota %s; marcado noted",
            concept["concept_id"],
            note_id,
        )
    return claimed


def find_covering_note_id(
    db: StateDB,
    *,
    source_id: str,
    chunk_id: str,
    thesis: str,
) -> str | None:
    """Return an existing permanent note that already covers this candidate."""
    thesis_hash = sha256_hex(normalize_text_for_hash(thesis)) if thesis else ""
    chunk = db.get_chunk(chunk_id) if chunk_id else None

    if chunk_id:
        for concept in db.get_concepts_for_chunk(chunk_id):
            nid = concept.get("note_id")
            if not nid or not thesis_hash:
                continue
            if concept.get("thesis_hash") == thesis_hash and db.get_note(nid):
                return nid

    if not source_id:
        return None
    for note in db.get_notes_for_source(source_id):
        try:
            meta = json.loads(note.get("frontmatter_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            meta = {}
        origin = str(note.get("origin") or meta.get("origin") or "")
        note_thesis = thesis_from_permanent_note(meta, note.get("body") or "")
        if thesis_hash and note_thesis:
            if sha256_hex(normalize_text_for_hash(note_thesis)) == thesis_hash:
                return note["note_id"]
        lit_ref = wikilink_target(str(meta.get("literature_ref") or ""))
        if origin == "manual" and _lit_ref_covers_chunk(lit_ref, chunk):
            return note["note_id"]
    return None


# -- Adoption -----------------------------------------------------------


def adopt_manual_literature(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    file_path: Path,
    meta: dict[str, Any],
    body: str,
) -> str:
    """Register a hand-written granular LIT note in SQLite and the source index.

    Returns 'new', 'updated' or 'skipped'. Idempotent: a note whose excerpt and body
    are unchanged since the last adoption is skipped without redoing the work.
    LIT notes are not embedded — see the note in :func:`review.approve_chunk`.
    """
    from zettel.assets import adopt_vault_images
    from zettel.review import _refresh_literature_index

    chunk_id = str(meta.get("chunk_id") or "")
    source_id = str(meta.get("source_id") or "")
    if not chunk_id or not source_id:
        return "skipped"

    source = db.get_source(source_id)
    if not source:
        return "skipped"

    chapter_id = ensure_manual_chapter(db, source_id)

    # Images the author pasted into the note: copy into 90_Assets, rewrite refs.
    new_body, adopted = adopt_vault_images(
        cfg,
        db,
        source_id,
        chapter_id,
        file_path,
        body,
        page_in_file=meta.get("page_in_file"),
    )
    if adopted and new_body != body:
        file_path.write_text(compose_note(meta, new_body), encoding="utf-8")
        body = new_body

    content = file_path.read_text(encoding="utf-8")
    excerpt = _excerpt(content)
    chunk_checksum = sha256_hex(normalize_text_for_hash(f"{excerpt}\n{body}"))

    existing = db.get_chunk(chunk_id)
    if (
        existing
        and existing.get("chunk_checksum") == chunk_checksum
        and existing.get("page_in_book") == meta.get("page_in_book")
    ):
        return "skipped"

    literature_id = meta.get("literature_id") or chunk_id
    db.upsert_chunk(
        chunk_id=chunk_id,
        source_id=source_id,
        chapter_id=chapter_id,
        text=excerpt,
        chunk_checksum=chunk_checksum,
        locator=str(meta.get("section_path") or ""),
        status="persisted",
        section_path=str(meta.get("section_path") or ""),
        chunk_index=meta.get("chunk_index"),
        page_in_file=meta.get("page_in_file"),
        page_in_book=meta.get("page_in_book"),
        page_confidence=str(meta.get("page_confidence") or "unknown"),
        literature_note_path=store_vault(file_path, cfg.vault_path),
        literature_id=literature_id,
    )
    # upsert_chunk COALESCEs summary_json, so an edited body needs an explicit update.
    db.update_chunk_review(
        chunk_id,
        status="persisted",
        literature_note_path=store_vault(file_path, cfg.vault_path),
        literature_id=literature_id,
        summary_json=json.dumps(summary_payload(body, content), ensure_ascii=False),
    )

    _refresh_literature_index(cfg, db, source_id)
    logger.info("[NOTE=%s] LIT manual adotada -> chunks", file_path.name)
    return "updated" if existing else "new"


# -- Literature note -> permanent note ----------------------------------


def resolve_literature_note(
    db: StateDB, ref: str, *, vault: Path | None = None
) -> tuple[Path, dict[str, Any], str, str]:
    """Resolve a LIT note from a file path or a chunk_id.

    Returns ``(path, frontmatter, body, raw_content)``.
    """
    from zettel.vault import parse_frontmatter

    path = Path(ref)
    if not path.is_file():
        chunk = db.get_chunk(ref)
        raw = (chunk or {}).get("literature_note_path")
        if raw:
            located = open_stored(raw, vault)
            path = located if located is not None else Path(raw)
    if not path.is_file():
        raise FileNotFoundError(
            f"Nota de literatura nao encontrada: {ref!r} "
            "(informe o caminho do arquivo ou um chunk_id ja indexado)."
        )
    content = path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(content)
    if str(meta.get("type") or "") != "literature" or not meta.get("chunk_id"):
        raise ValueError(
            f"{path.name} nao e uma nota de literatura granular "
            "(precisa de type: literature e chunk_id no frontmatter)."
        )
    return path, meta, body, content


def _figure_dicts(cfg: AppConfig, images: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Canonical ``90_Assets`` paths from an upload payload. Anything else is dropped."""
    from zettel.assets import canonical_asset_paths

    raw = [str(img.get("path") or "") for img in (images or []) if isinstance(img, dict)]
    return [{"path": path} for path in canonical_asset_paths(cfg.vault_path, raw)]


def _merged_figures(
    cfg: AppConfig, lit_body: str, images: list[dict[str, Any]] | None
) -> list[dict[str, str]]:
    """LIT embeds first, then form uploads, without duplicating a path."""
    from zettel.assets import embedded_asset_paths

    merged = [{"path": path} for path in embedded_asset_paths(cfg.vault_path, lit_body)]
    seen = {img["path"] for img in merged}
    for img in _figure_dicts(cfg, images):
        if img["path"] not in seen:
            merged.append(img)
            seen.add(img["path"])
    return merged


def _attach_uploaded_figures(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex | None,
    note_path: Path,
    images: list[dict[str, str]],
    source_id: str,
) -> None:
    """Add uploaded figures to a note the connector already wrote, then register them.

    The file and the SQLite body stay in step. The embedding is refreshed only when
    the embeddable text actually changed, which it does: ``## Figuras`` is not a
    managed block.
    """
    from zettel.assets import register_note_images
    from zettel.hashing import compute_embedding_input_hash, extract_embeddable_text
    from zettel.vault import append_figure_embeds, compose_note, parse_frontmatter

    if not images or not note_path.is_file():
        return
    meta, body = parse_frontmatter(note_path.read_text(encoding="utf-8"))
    new_body = append_figure_embeds(body, [img["path"] for img in images])
    if new_body != body:
        meta["updated_at"] = now_vault_iso(cfg.vault_timezone)
        note_path.write_text(compose_note(meta, new_body), encoding="utf-8")
        note_id = str(meta.get("note_id") or "")
        row = db.get_note(note_id) if note_id else None
        if row:
            embeddable = extract_embeddable_text(new_body)
            semantic = sha256_hex(normalize_text_for_hash(embeddable))
            db.upsert_note(
                note_id=note_id,
                source_id=row.get("source_id"),
                path=store_vault(note_path, cfg.vault_path),
                title=row.get("title") or str(meta.get("title") or ""),
                note_semantic_checksum=semantic,
                embedding_model=row.get("embedding_model"),
                body=new_body,
                frontmatter_json=frontmatter_json(meta),
                origin=row.get("origin") or "manual",
                provenance_json=row.get("provenance_json"),
            )
            emb_hash = compute_embedding_input_hash(
                semantic, cfg.embedding.provider, cfg.embedding.model
            )
            if idx is not None and row.get("embedding_input_hash") != emb_hash:
                tags = meta.get("tags") or []
                if isinstance(tags, str):
                    tags = [tags]
                idx.upsert_permanent_note(
                    note_id,
                    embeddable,
                    {
                        "title": row.get("title") or "",
                        "source_id": source_id or "",
                        "tags": ", ".join(str(tag) for tag in tags),
                    },
                )
                db.update_note_embedding(note_id, emb_hash, cfg.embedding.model)
    register_note_images(cfg, db, source_id, note_path)


def create_permanent_from_literature(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    ref: str,
    *,
    use_llm: bool = False,
    thesis: str | None = None,
    force: bool = False,
    images: list[dict[str, Any]] | None = None,
) -> tuple[Path, bool]:
    """Create a permanent note from a literature note. Returns (path, used_llm).

    With ``use_llm`` the candidate goes through the connector's Prompt 2 — same RAG,
    same relation typing, same backlink maintenance as the pipeline — but stamped
    ``origin: manual``. Without it, a pre-filled scaffold is written for the user to
    complete and adopt later with ``sync-manual``. Neither path needs approval.
    """
    from zettel.citation import citation_frontmatter, resolve_citation
    from zettel.connector import ConnectRejected, literature_ref_for_chunk, run_connect
    from zettel.new_note import resolve_src_in_vault, source_wikilink
    from zettel.vault import (
        judgement_frontmatter,
        note_filename,
        reflection_frontmatter,
        safe_write_note,
        scaffold_permanent_note_body,
    )

    path, meta, body, content = resolve_literature_note(db, ref, vault=cfg.vault_path)
    chunk_id = str(meta["chunk_id"])
    source_id = str(meta.get("source_id") or "")
    figures = _merged_figures(cfg, body, images)

    if db.get_chunk(chunk_id) is None:
        adopt_manual_literature(cfg, db, idx, path, meta, body)

    candidate = build_candidate_from_literature(
        meta,
        body,
        content,
        thesis_override=thesis,
    )
    source = db.get_source(source_id)
    citekey = source["citekey"] if source else str(meta.get("citekey") or "")
    title_src = source["title"] if source else ""
    chunk_row = db.get_chunk(chunk_id)
    literature_ref = literature_ref_for_chunk(citekey, title_src, chunk_row, vault=cfg.vault_path)

    if use_llm:
        concept_id = concept_id_for(source_id, chunk_id, candidate.thesis)
        db.upsert_concept(
            concept_id,
            source_id,
            chunk_id,
            anchor_hash=sha256_hex(normalize_text_for_hash(candidate.anchor_quote)),
            thesis_hash=sha256_hex(normalize_text_for_hash(candidate.thesis)),
            candidate_json=candidate.model_dump_json(),
            status="approved",
        )
        try:
            outcome = run_connect(
                cfg,
                db,
                idx,
                [
                    {
                        "concept_id": concept_id,
                        "source_id": source_id,
                        "chunk_id": chunk_id,
                        "candidate": candidate,
                    }
                ],
                origin="manual",
            )
        except ConnectRejected as exc:
            raise ConnectRejected(
                _ztl_llm_rejected_message(exc.reason),
                reason=exc.reason,
            ) from exc
        note_ids = outcome.note_ids
        if not note_ids:
            # The concept row survives with status=approved, so a later connect
            # retries it without re-deriving anything.
            errors = list(getattr(outcome, "errors", None) or [])
            if errors:
                raise ConnectRejected(errors[0])
            raise ConnectRejected(_ztl_llm_rejected_message(""))
        row = db.get_note(note_ids[0]) or {}
        note_path = open_stored(row.get("path") or "", cfg.vault_path) or Path(
            row.get("path") or ""
        )
        if figures:
            _attach_uploaded_figures(cfg, db, idx, note_path, figures, source_id)
        return note_path, True

    # Manual path: a pre-filled scaffold, indexed later by `sync-manual`.
    from ulid import ULID

    note_id = str(ULID())
    title = candidate.thesis[:100]
    src_path, _ = resolve_src_in_vault(cfg, source_id) if source_id else (None, None)
    source_ref = source_wikilink(citekey, path=src_path, title=title_src) if citekey else ""
    definition = candidate.definition if candidate.definition != candidate.thesis else ""
    citation = resolve_citation(source, chunk_row, candidate.anchor_quote)
    note_body = scaffold_permanent_note_body(
        thesis=candidate.thesis,
        definition=definition,
        limits=candidate.limits,
        literature_ref=literature_ref,
        source_ref=source_ref,
        source_locator=candidate.source_locator,
        page=citation.page,
        citation=citation.cite,
        anchor_quote=candidate.anchor_quote,
        images=figures or None,
    )

    now = now_vault_iso(cfg.vault_timezone)
    note_meta = {
        "type": "permanent",
        "note_id": note_id,
        "title": title,
        "source_id": source_id,
        # Kept on a manual note: it is the structural link claim_concepts_for_note
        # and find_covering_note_id use to tie the note back to its chunk.
        "literature_ref": literature_ref,
        "chunk_id": chunk_id,
        "tags": candidate.tags,
        "origin": "manual",
        "created_at": now,
        "updated_at": now,
    }
    note_meta.update(citation_frontmatter(citation))
    note_meta.update(judgement_frontmatter(candidate))
    note_meta.update(reflection_frontmatter(candidate))
    note_path = cfg.vault_path / "30_Permanent" / note_filename("ZTL", note_id, title)
    if note_path.exists() and not force:
        raise FileExistsError(f"Arquivo ja existe: {note_path}")
    safe_write_note(note_path, note_meta, note_body)
    if figures:
        from zettel.assets import register_note_images

        register_note_images(cfg, db, source_id, note_path)
    # Consume extract/review concepts that this scaffold already covers, so a
    # later `zettel connect` cannot mint a duplicate pipeline note.
    claim_concepts_for_note(db, note_id, note_meta, note_body)
    return note_path, False


_TESE_RE = re.compile(r"^>\s*\*\*Tese\*\*:\s*(.+)$", re.MULTILINE)


def query_from_permanent_body(body: str) -> str:
    """Thesis + definition from a ZTL body — the query connect would use."""
    from zettel.note_content import note_sections

    sections = note_sections("", body or "")
    thesis = sections["thesis"]
    definition = sections["definition"] or _section(body, "Definicao")
    return f"{thesis} {definition}".strip()


def suggest_connections_for_permanent(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    ref: str,
) -> int:
    """Write retrieval suggestions into ``auto-connections``. Does not rewrite the note.

    The note must already be indexed (``sync-manual``). Distant analogies use
    the same local floor as connect. Nothing is persisted as a graph edge.
    """
    from zettel.connector import load_connect_taxonomy, search_distant_analogies
    from zettel.retrieval import Retriever
    from zettel.vault import (
        format_suggestion_line,
        parse_frontmatter,
        permanent_wikilink,
        write_auto_connections,
    )

    path = Path(ref)
    if not path.is_file():
        row = db.get_note(ref)
        if row and row.get("path"):
            path = open_stored(row["path"], cfg.vault_path) or Path(row["path"])
    if not path.is_file():
        raise FileNotFoundError(
            f"Nota permanente nao encontrada: {ref!r} "
            "(informe o caminho do .md ou um note_id ja indexado)."
        )
    meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    if str(meta.get("type") or "") != "permanent":
        raise ValueError(f"{path.name} nao e uma nota permanente (type: permanent).")
    note_id = str(meta.get("note_id") or "")
    if not note_id or db.get_note(note_id) is None:
        raise ValueError(f"{path.name} ainda nao esta indexada. Rode: zettel sync-manual")

    query = query_from_permanent_body(body)
    if not query:
        raise ValueError(
            f"{path.name} sem tese/definicao — preencha o corpo antes de sugerir conexoes."
        )

    retriever = Retriever(cfg, db, idx)
    similar = retriever.search_notes(query, topk=cfg.linking.topk, exclude_id=note_id).hits
    taxonomy = load_connect_taxonomy(cfg, idx)
    distant = search_distant_analogies(cfg, idx, retriever, query, note_id, similar, taxonomy)

    lines: list[str] = []
    for n in similar:
        row = db.get_note(n.note_id)
        wiki = permanent_wikilink(
            n.note_id,
            n.title or (row or {}).get("title") or "",
            path=(row or {}).get("path"),
        )
        kind = "grafo" if n.hop >= 1 else "embedding"
        lines.append(format_suggestion_line(wiki, description=kind))
    for n in distant:
        row = db.get_note(n.note_id)
        wiki = permanent_wikilink(
            n.note_id,
            n.title or (row or {}).get("title") or "",
            path=(row or {}).get("path"),
        )
        lines.append(format_suggestion_line(wiki, description="analogia distante"))

    write_auto_connections(path, lines, vault_timezone=cfg.vault_timezone)
    return len(lines)


# -- Updating an existing manual literature note ------------------------


def _replace_h2_section(
    body: str,
    heading: str,
    text: str,
    *,
    before: tuple[str, ...] = ("Backlink",),
) -> str:
    """Replace ``## heading`` up to the next H2 outside fences, or insert before ``before``."""
    text = text.strip("\n")
    marker = unclosed_fence(text)
    if marker:
        text = f"{text}\n{marker}"
    matches = headings_outside_fences(_H2_RE, body)
    for i, match in enumerate(matches):
        if match.group(1) == heading:
            end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
            tail = body[end:].lstrip("\n")
            if tail:
                return body[: match.end()] + f"\n\n{text}\n\n" + tail
            return body[: match.end()] + f"\n\n{text}\n"
    block = f"## {heading}\n\n{text}\n\n"
    anchor = next((m for m in matches if m.group(1) in before), None)
    if anchor is not None:
        return body[: anchor.start()] + block + body[anchor.start() :]
    base = body.rstrip("\n")
    return f"{base}\n\n{block}" if base else block


_CHECKLIST_LINE_RE = re.compile(r"^(\s*-\s*\[[ xX]\]\s*)(.+)$", re.MULTILINE)


def _checklist_matches_outside_fences(text: str) -> list[re.Match[str]]:
    """Checklist line matches in ``text`` outside CommonMark fenced code blocks."""
    spans = iter_fenced_spans(text)
    if not spans:
        return list(_CHECKLIST_LINE_RE.finditer(text))
    return [m for m in _CHECKLIST_LINE_RE.finditer(text) if not offset_is_fenced(m.start(), spans)]


def _replace_first_candidate(body: str, candidate: str) -> str:
    """Replace only the first checklist thesis in ``## Candidatos a Nota Permanente``."""
    clean = " ".join(candidate.split())
    matches = headings_outside_fences(_H2_RE, body)
    for i, match in enumerate(matches):
        if match.group(1) != "Candidatos a Nota Permanente":
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        section_raw = body[match.end() : end]
        checklist_matches = _checklist_matches_outside_fences(section_raw)
        if checklist_matches:
            first = checklist_matches[0]
            updated_section = (
                section_raw[: first.start()]
                + f"{first.group(1)}**{clean}**"
                + section_raw[first.end() :]
            )
            return body[: match.end()] + updated_section + body[end:]
        stripped = section_raw.strip()
        tail = body[end:].lstrip("\n")
        if not stripped or stripped.lower() in _PLACEHOLDERS:
            inner = f"\n\n- [ ] **{clean}**\n\n" if tail else f"\n\n- [ ] **{clean}**\n"
            return body[: match.end()] + inner + tail
        inner = f"\n\n- [ ] **{clean}**\n\n{stripped}\n\n"
        return body[: match.end()] + inner + tail
    return _replace_h2_section(
        body,
        "Candidatos a Nota Permanente",
        f"- [ ] **{clean}**",
        before=("Trecho da fonte", "Backlink"),
    )


def linked_note_ids_for_chunk(db: StateDB, chunk_id: str, source_id: str) -> list[str]:
    """Permanent note ids already tied to ``chunk_id`` via concepts or manual frontmatter."""
    seen: dict[str, None] = {}
    for row in db.get_notes_for_chunk(chunk_id):
        nid = str(row.get("note_id") or "")
        if nid:
            seen.setdefault(nid, None)
    if source_id:
        chunk = db.get_chunk(chunk_id)
        for note in db.get_notes_for_source(source_id):
            nid = str(note.get("note_id") or "")
            if not nid or nid in seen:
                continue
            try:
                note_meta = json.loads(note.get("frontmatter_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                note_meta = {}
            if not isinstance(note_meta, dict):
                note_meta = {}
            lit_ref = wikilink_target(str(note_meta.get("literature_ref") or ""))
            if str(note_meta.get("chunk_id") or "") == chunk_id or _lit_ref_covers_chunk(
                lit_ref, chunk
            ):
                seen.setdefault(nid, None)
    return list(seen)


def update_manual_literature(
    cfg: AppConfig,
    db: StateDB,
    chunk_id: str,
    *,
    excerpt: str = "",
    page: int | None = None,
    summary: str = "",
    concepts: list[str] | None = None,
    candidate: str = "",
    reflection_kind: str = "",
    characters: list[str] | None = None,
) -> dict[str, Any]:
    """Partially update a hand-written granular LIT note and re-adopt it into SQLite.

    Omitted or empty fields keep existing content untouched. Never modifies existing
    permanent notes linked to the chunk. Refuses non-manual or malformed notes without
    touching the file on disk.
    """
    from zettel.library.reading_mode import REFLECTIVE
    from zettel.library.reading_notes import REFLECTION_KINDS, ReadingNoteError

    chunk = db.get_chunk(chunk_id)
    if chunk is None:
        raise FileNotFoundError("Literatura não encontrada.")
    raw_path = chunk.get("literature_note_path")
    if not raw_path:
        raise FileNotFoundError("Literatura não encontrada.")
    path = open_stored(raw_path, cfg.vault_path) or Path(raw_path)
    if not path.is_file():
        raise FileNotFoundError("Literatura não encontrada.")

    content = path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter_strict(content)
    file_chunk_id = str(meta.get("chunk_id") or "")
    if str(meta.get("type") or "") != "literature" or not file_chunk_id:
        raise ValueError("O arquivo não é uma nota de literatura granular.")
    if file_chunk_id != chunk_id:
        raise ValueError("O chunk_id do arquivo não corresponde ao chunk_id informado.")
    if str(meta.get("origin") or "").strip() != "manual":
        raise ValueError(
            "Apenas notas de literatura manuais (origin: manual) podem ser atualizadas."
        )
    broken = malformed_managed_blocks(content)
    if broken:
        raise MalformedManagedBlock(broken[0], "marcadores malformados")

    file_source_id = str(meta.get("source_id") or "").strip()
    chunk_source_id = str(chunk.get("source_id") or "").strip()
    if not file_source_id or file_source_id != chunk_source_id:
        raise ValueError("O source_id do arquivo não corresponde à fonte do chunk.")
    source_id = file_source_id
    source = db.get_source(source_id) if source_id else None
    if source is None:
        raise ValueError("A fonte desta nota de literatura não está no acervo.")

    kind = (reflection_kind or "").strip()
    if kind and kind not in REFLECTION_KINDS:
        raise ReadingNoteError("Tipo de reflexão desconhecido.")

    updated: list[str] = []
    ignored: list[str] = []

    summary_clean = (summary or "").strip()
    if summary_clean:
        body = _replace_h2_section(
            body,
            "Resumo",
            summary_clean,
            before=(
                "Conceitos-chave",
                "Candidatos a Nota Permanente",
                "Trecho da fonte",
                "Backlink",
            ),
        )
        updated.append("summary")

    concept_list = [str(c).strip() for c in (concepts or []) if str(c).strip()]
    if concept_list:
        tags = " ".join(f"#{c.lstrip('#')}" for c in concept_list)
        body = _replace_h2_section(
            body,
            "Conceitos-chave",
            tags,
            before=("Candidatos a Nota Permanente", "Trecho da fonte", "Backlink"),
        )
        updated.append("concepts")

    candidate_clean = (candidate or "").strip()
    if candidate_clean:
        body = _replace_first_candidate(body, candidate_clean)
        updated.append("candidate")

    excerpt_clean = (excerpt or "").strip()
    if excerpt_clean:
        marker = unclosed_fence(excerpt_clean)
        if marker:
            excerpt_clean = f"{excerpt_clean}\n{marker}"
        # Raises MalformedManagedBlock before any write if markers are broken (ADR-064).
        body = upsert_managed_block(body, "auto-source-excerpt", excerpt_clean)
        updated.append("excerpt")

    if page is not None:
        meta["page_in_book"] = page
        updated.append("page")

    reflective = source.get("reading_mode") == REFLECTIVE
    char_list = [str(c).strip() for c in (characters or []) if str(c).strip()]
    if kind:
        if reflective:
            meta["reading_mode"] = REFLECTIVE
            meta["reflection_kind"] = kind
            updated.append("reflection_kind")
        else:
            ignored.append("reflection_kind")
    if char_list:
        if reflective:
            meta["reading_mode"] = REFLECTIVE
            meta["characters"] = char_list
            updated.append("characters")
        else:
            ignored.append("characters")

    if updated:
        broken_after = malformed_managed_blocks(body)
        if broken_after:
            raise MalformedManagedBlock(broken_after[0], "marcadores malformados")
        meta["updated_at"] = now_vault_iso(cfg.vault_timezone)
        safe_write_note(path, meta, body)
        adopt_manual_literature(cfg, db, None, path, meta, body)

    note_ids = linked_note_ids_for_chunk(db, chunk_id, source_id)
    return {
        "chunk_id": chunk_id,
        "path_name": path.name,
        "updated": updated,
        "ignored": ignored,
        "note_ids": note_ids,
    }
