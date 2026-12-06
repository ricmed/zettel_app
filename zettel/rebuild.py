"""Rebuild derived stores from the durable SQLite state.

Two rebuilders, both LLM-free:

- `run_reindex`  — regenerate ChromaDB collections from SQLite (Fase 2). The vector
  store is a disposable cache; this recreates it from `chunks.text` and the persisted
  note/MOC bodies, so it can be deleted and rebuilt at will.
- `run_rebuild_vault` — recreate missing Obsidian `.md` files from the persisted
  bodies (Fase 5), without reprocessing the LLM. A missing file of any origin is
  written, including manual. An existing manual file is never overwritten, even
  with ``force``.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import Any

from zettel.assets import literature_source_excerpt
from zettel.config import AppConfig
from zettel.extractor import images_for_chunk
from zettel.hashing import (
    compute_embedding_input_hash,
    extract_embeddable_text,
    normalize_text_for_hash,
    sha256_hex,
)
from zettel.index import (
    COL_CHAPTER_SUMMARIES,
    COL_CHUNKS,
    COL_PERMANENT,
    COL_SOURCES,
    VectorIndex,
)
from zettel.retention import path_inside_vault, retained_projects
from zettel.state import StateDB
from zettel.vault import (
    build_literature_chunk_note,
    build_source_note,
    compose_note,
    literature_chunk_filename_for_row,
    literature_index_filename,
    literature_source_dirname,
    note_filename,
    safe_update_managed_blocks,
    source_note_filename,
)

logger = logging.getLogger(__name__)


def _tags_from_frontmatter(frontmatter_json: str | None) -> list[str]:
    if not frontmatter_json:
        return []
    try:
        meta = json.loads(frontmatter_json)
    except (json.JSONDecodeError, TypeError):
        return []
    tags = meta.get("tags", [])
    if isinstance(tags, str):
        return [t.strip() for t in tags.split(",") if t.strip()]
    return [str(t) for t in tags] if isinstance(tags, list) else []


# ── Reindex ChromaDB from SQLite ───────────────────────────────────────

_ALL_COLLECTIONS = [COL_SOURCES, COL_CHUNKS, COL_PERMANENT, COL_CHAPTER_SUMMARIES]


def run_reindex(
    cfg: AppConfig,
    db: StateDB,
    idx: VectorIndex,
    collection: str | None = None,
    force: bool = False,
) -> dict[str, int]:
    """Rebuild ChromaDB collections from the SQLite state (no LLM calls).

    Args:
        collection: rebuild only this collection (one of sources/chunks/
            permanent_notes/mocs/chapter_summaries). None rebuilds all.
        force: reset each target collection before repopulating.

    When the embedding provider/model changes, callers **must** pass
    ``force=True`` (or reset collections first). Without force, sources/chunks
    already present under the old vector space are skipped and the spaces mix.

    The ``chunks`` collection is skipped entirely while
    ``harvest.semantic_duplicate_enabled`` is False — it exists only to serve
    dedupe layer 5, so repopulating it here would silently re-pay the whole
    harvest embedding cost the flag was set to avoid. Turning the flag on and
    running ``zettel reindex --collection chunks`` is what populates it.
    """
    targets = [collection] if collection else _ALL_COLLECTIONS
    attach = getattr(idx, "attach_state", None)
    if attach is not None:
        attach(db)
    for t in targets:
        if t not in _ALL_COLLECTIONS:
            raise ValueError(f"Colecao desconhecida: {t}")

    stats: dict[str, int] = {}
    for t in targets:
        # While layer 5 is off, `chunks` is not touched at all — not even reset.
        # Resetting without repopulating would empty the collection as a side
        # effect of a command whose contract is "rebuild", not "clear".
        if t == COL_CHUNKS and not cfg.harvest.semantic_duplicate_enabled:
            stats[t] = 0
            logger.info(
                "Colecao 'chunks' ignorada: harvest.semantic_duplicate_enabled=false "
                "(dedupe camada 5 desligada; nada consome esta colecao)"
            )
            continue
        pull = getattr(idx, "pull_embeddings_into_state", None)
        if pull is not None:
            pull(t)
        if force:
            idx.reset_collection(t)
        if t == COL_SOURCES:
            stats[t] = _reindex_sources(db, idx)
        elif t == COL_CHUNKS:
            stats[t] = _reindex_chunks(db, idx)
        elif t == COL_PERMANENT:
            stats[t] = _reindex_permanent(cfg, db, idx)
        elif t == COL_CHAPTER_SUMMARIES:
            stats[t] = _reindex_chapter_summaries(db, idx)

    # The FTS5 lexical index is another disposable cache reconstructible from
    # SQLite — rebuild it whenever a full reindex runs (no specific collection).
    if collection is None and getattr(db, "fts_enabled", False):
        fts_counts = db.rebuild_fts()
        stats["fts_notes"] = fts_counts.get("fts_notes", 0)
        stats["fts_chunks"] = fts_counts.get("fts_chunks", 0)
        stats["fts_chapter_summaries"] = fts_counts.get("fts_chapter_summaries", 0)
        stats["topic_terms"] = rebuild_topic_index(db)
    return stats


def rebuild_topic_index(db: StateDB) -> int:
    """Rebuild the MOC topic-index rows.

    Like FTS5, the topic index is a disposable cache derived from state that
    already exists, so a full `reindex` is the natural place to backfill it —
    otherwise a mature vault would only get one after its next `garden`.
    """
    from zettel.gardener_assign import extract_note_ids_from_moc_body
    from zettel.moc_backrefs import _sync_moc_topic_index
    from zettel.topic_index import SCOPE_MOC

    total = 0
    for moc in db.list_mocs():
        _sync_moc_topic_index(
            db, moc["moc_id"], extract_note_ids_from_moc_body(moc.get("body") or "")
        )
        total += len(db.match_topic_index_scope(SCOPE_MOC, moc["moc_id"]))
    return total


def _reindex_sources(db: StateDB, idx: VectorIndex) -> int:
    n = 0
    for src in db.list_sources():
        authors = json.loads(src.get("authors") or "[]")
        summary = f"{src['title']} -- {', '.join(authors)}"
        existing = idx.existing_ids(COL_SOURCES, [src["source_id"]])
        if src["source_id"] in existing:
            continue
        idx.upsert_source(
            src["source_id"],
            summary,
            {
                "citekey": src["citekey"],
                "title": src["title"],
                "origin_type": src["origin_type"],
            },
        )
        n += 1
    return n


def _reindex_chapter_summaries(db: StateDB, idx: VectorIndex) -> int:
    """Repopulate `chapter_summaries` from the summaries already in SQLite.

    Text and metadata come from `summarize`'s own builders, so the reindexed
    document is byte-identical to what `zettel summarize` wrote.
    """
    from zettel.summarize import (
        chapter_summary_document,
        chapter_summary_metadata,
        parse_topics,
    )

    n = 0
    for src in db.list_sources():
        chapters = db.get_chapters_with_summaries(src["source_id"])
        already = idx.existing_ids(COL_CHAPTER_SUMMARIES, [c["chapter_id"] for c in chapters])
        for chapter in chapters:
            if chapter["chapter_id"] in already:
                continue
            idx.upsert_chapter_summary(
                chapter["chapter_id"],
                chapter_summary_document(
                    chapter.get("title") or "",
                    chapter["summary"],
                    parse_topics(chapter.get("summary_topics")),
                ),
                chapter_summary_metadata(chapter, src),
            )
            n += 1
    return n


def _reindex_chunks(db: StateDB, idx: VectorIndex) -> int:
    n = 0
    for src in db.list_sources():
        chunks = db.get_chunks_for_source(src["source_id"])
        ids = [c["chunk_id"] for c in chunks]
        already = idx.existing_ids(COL_CHUNKS, ids)
        for c in chunks:
            if c["chunk_id"] in already:
                continue
            idx.upsert_chunk(
                c["chunk_id"],
                c["text"],
                {
                    "source_id": c["source_id"],
                    "chapter_id": c["chapter_id"],
                    "locator": c.get("locator", ""),
                    "section_path": c.get("section_path", ""),
                },
            )
            n += 1
    return n


def _reindex_permanent(cfg: AppConfig, db: StateDB, idx: VectorIndex) -> int:
    n = 0
    for note in db.list_notes():
        body = note.get("body")
        if not body:
            logger.warning(
                "Nota %s sem corpo persistido (anterior a Fase 0) - pulando no reindex.",
                note["note_id"],
            )
            continue
        embeddable = extract_embeddable_text(body)
        semantic_checksum = sha256_hex(normalize_text_for_hash(embeddable))
        tags = _tags_from_frontmatter(note.get("frontmatter_json"))
        idx.upsert_permanent_note(
            note["note_id"],
            embeddable,
            {
                "title": note.get("title", ""),
                "source_id": note.get("source_id") or "",
                "tags": ", ".join(tags),
                "note_semantic_checksum": semantic_checksum,
            },
        )
        emb_hash = compute_embedding_input_hash(
            semantic_checksum, cfg.embedding.provider, cfg.embedding.model
        )
        db.update_note_embedding(note["note_id"], emb_hash, cfg.embedding.model)
        n += 1
    return n


def run_rebuild_vault(
    cfg: AppConfig,
    db: StateDB,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, int]:
    """Recreate missing vault .md files from the persisted bodies in SQLite.

    Writes a file only if it does not already exist; with `force`, overwrites but
    only for records whose origin is 'pipeline' (never clobbers manual notes).
    When `force` is off, an existing destination is counted as skipped before
    the file is read and before a missing note is assembled.
    A missing granular LIT is the retained ``literature_body`` when that column
    is non-empty, and the ``summary_json`` synthesis only when it is empty. A
    missing SRC is ``card_body`` when that column is non-empty. A missing Mesa
    project is rewritten from its retention row, and only inside the vault; an
    existing project file is left as it is.
    Returns counts per note type plus 'written' and 'skipped'.
    """
    stats = {
        "sources": 0,
        "literature": 0,
        "permanent": 0,
        "mocs": 0,
        "projects": 0,
        "written": 0,
        "skipped": 0,
        "missing_body": 0,
    }

    def _write(path: Path, content: str, origin: str) -> bool:
        if path.exists():
            if not force:
                stats["skipped"] += 1
                return False
            if origin == "manual":
                logger.info("Preservando nota manual (nao sobrescrita): %s", path.name)
                stats["skipped"] += 1
                return False
        if dry_run:
            stats["written"] += 1
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        stats["written"] += 1
        return True

    def _write_source(path: Path, meta: dict, body: str, origin: str, source_id: str) -> bool:
        """Regrava o cabeçalho bibliográfico e devolve as seções que o autor já escreveu."""
        if path.exists():
            if not force:
                stats["skipped"] += 1
                return False
            if origin == "manual":
                logger.info("Preservando nota manual (nao sobrescrita): %s", path.name)
                stats["skipped"] += 1
                return False
        if dry_run:
            stats["written"] += 1
            return True
        from zettel.library.linking import source_notes_lines
        from zettel.library.source_body import write_source_preserving

        write_source_preserving(
            path,
            meta,
            body,
            notes="\n".join(source_notes_lines(db, source_id, vault=cfg.vault_path)),
        )
        stats["written"] += 1
        return True

    # SRC + LIT (both derived from the sources table).
    for src in db.list_sources():
        citekey = src["citekey"]
        title = src["title"]
        authors = json.loads(src.get("authors") or "[]")
        origin = src.get("origin", "pipeline")
        biblio_fields = None
        if src.get("bibliography_json"):
            try:
                raw = json.loads(src["bibliography_json"])
                biblio_fields = {
                    k: v
                    for k, v in raw.items()
                    if k not in ("document_type", "title", "authors", "year", "confidence")
                }
            except (json.JSONDecodeError, TypeError):
                biblio_fields = None

        src_meta, src_body = build_source_note(
            src["source_id"],
            citekey,
            title,
            authors,
            src.get("year"),
            src.get("origin_path", ""),
            src.get("origin_type", "md"),
            src.get("file_checksum", ""),
            origin=origin,
            document_type=src.get("document_type"),
            biblio_fields=biblio_fields,
            abnt_reference=src.get("abnt_reference"),
            total_pages_file=src.get("total_pages_file"),
            total_pages_book=src.get("total_pages_book"),
            page_offset=src.get("page_offset"),
            page_offset_confidence=src.get("page_offset_confidence"),
            content_start_file_page=src.get("content_start_file_page"),
            content_start_book_page=src.get("content_start_book_page"),
            processing_status=src.get("processing_status"),
            total_chunks=src.get("total_chunks"),
            docling_config_hash=src.get("docling_config_hash"),
            cost_usd_total=src.get("cost_usd_total"),
            cost_usd_llm=src.get("cost_usd_llm"),
            cost_usd_embedding=src.get("cost_usd_embedding"),
            tokens_prompt=src.get("tokens_prompt"),
            tokens_completion=src.get("tokens_completion"),
            tokens_embedding=src.get("tokens_embedding"),
            vault_timezone=cfg.vault_timezone,
        )
        src_path = cfg.vault_path / "10_Sources" / source_note_filename(citekey, title)
        card_body = src.get("card_body")
        if not src_path.exists() and card_body:
            if _write(src_path, card_body, origin):
                stats["sources"] += 1
        else:
            if not src_path.exists():
                from zettel.library.source_body import reader_fields_from_row

                src_meta.update(reader_fields_from_row(src))
            if _write_source(src_path, src_meta, src_body, origin, src["source_id"]):
                stats["sources"] += 1

        # Literature index snapshot
        lit_body = src.get("lit_body")
        if lit_body:
            lit_path = cfg.vault_path / "20_Literature" / literature_index_filename(citekey, title)
            if _write(lit_path, lit_body, origin):
                stats["literature"] += 1
        else:
            stats["missing_body"] += 1

        # Granular approved LIT notes from chunk summary_json / path
        for chunk in db.get_chunks_for_source(src["source_id"]):
            if chunk.get("status") not in ("approved", "persisted"):
                continue
            dest = (
                cfg.vault_path
                / "20_Literature"
                / literature_source_dirname(citekey)
                / literature_chunk_filename_for_row(citekey, chunk)
            )
            if not force and dest.exists():
                stats["skipped"] += 1
                continue
            located = path_inside_vault(cfg.vault_path, chunk.get("literature_note_path") or "")
            if located is not None and located.is_file():
                content = located.read_text(encoding="utf-8")
                if _write(dest, content, origin):
                    stats["literature"] += 1
                    if not dry_run and dest.exists():
                        images = images_for_chunk(db, chunk)
                        excerpt = literature_source_excerpt(chunk.get("text") or "", images)
                        safe_update_managed_blocks(
                            dest,
                            {"auto-source-excerpt": excerpt},
                            vault_timezone=cfg.vault_timezone,
                        )
                continue
            # The file is gone. The retained markdown wins over summary synthesis.
            retained = chunk.get("literature_body")
            if retained:
                if _write(dest, retained, origin):
                    stats["literature"] += 1
                continue
            summary_data: dict[str, Any] = {}
            if chunk.get("summary_json"):
                with contextlib.suppress(json.JSONDecodeError):
                    summary_data = json.loads(chunk["summary_json"])
            images = images_for_chunk(db, chunk)
            meta, body = build_literature_chunk_note(
                source_id=src["source_id"],
                citekey=citekey,
                title=title,
                chunk_id=chunk["chunk_id"],
                chunk_index=int(chunk.get("chunk_index") or 0),
                literature_id=chunk.get("literature_id") or chunk["chunk_id"],
                summary=summary_data.get("summary", ""),
                key_concepts=summary_data.get("key_concepts") or [],
                candidates=summary_data.get("candidates") or [],
                images=images,
                section_path=chunk.get("section_path") or "",
                source_text=chunk.get("text") or "",
                page_in_file=chunk.get("page_in_file"),
                page_in_book=chunk.get("page_in_book"),
                page_confidence=chunk.get("page_confidence") or "unknown",
                status="approved",
                review_confidence=chunk.get("review_confidence"),
                origin=origin,
                vault_timezone=cfg.vault_timezone,
            )
            if _write(dest, compose_note(meta, body), origin):
                stats["literature"] += 1

    # ZTL permanent notes.
    for note in db.list_notes():
        body = note.get("body")
        fm_json = note.get("frontmatter_json")
        if not body or not fm_json:
            stats["missing_body"] += 1
            continue
        meta = json.loads(fm_json)
        if not meta.get("title") and note.get("title"):
            meta["title"] = note["title"][:100]
        path_str = note.get("path")
        fallback = (
            cfg.vault_path
            / "30_Permanent"
            / note_filename("ZTL", note["note_id"], note.get("title", ""))
        )
        note_path = path_inside_vault(cfg.vault_path, path_str) if path_str else None
        if note_path is None:
            note_path = fallback
        if _write(note_path, compose_note(meta, body), note.get("origin", "pipeline")):
            stats["permanent"] += 1

    # MOCs.
    for moc in db.list_mocs():
        body = moc.get("body")
        fm_json = moc.get("frontmatter_json")
        if not body or not fm_json:
            stats["missing_body"] += 1
            continue
        meta = json.loads(fm_json)
        path_str = moc.get("path")
        fallback = cfg.vault_path / "40_MOCs" / note_filename("MOC", moc["moc_id"], moc["topic"])
        moc_path = path_inside_vault(cfg.vault_path, path_str) if path_str else None
        if moc_path is None:
            moc_path = fallback
        if _write(moc_path, compose_note(meta, body), moc.get("origin", "pipeline")):
            stats["mocs"] += 1

    _rebuild_projects(cfg, db, stats, dry_run=dry_run)
    return stats


def _rebuild_projects(cfg: AppConfig, db: StateDB, stats: dict[str, int], *, dry_run: bool) -> None:
    """Recreate a missing Mesa file from its retention row. Never overwrites one."""
    for row in retained_projects(db):
        dest = path_inside_vault(cfg.vault_path, row.get("path") or "")
        if dest is None:
            logger.info("Projeto fora do vault, nao recriado: %s", row.get("project_id"))
            stats["skipped"] += 1
            continue
        if dest.exists():
            stats["skipped"] += 1
            continue
        fm_json = row.get("frontmatter_json")
        if not fm_json:
            stats["missing_body"] += 1
            continue
        try:
            meta = json.loads(fm_json)
        except json.JSONDecodeError:
            stats["missing_body"] += 1
            continue
        if not isinstance(meta, dict):
            stats["missing_body"] += 1
            continue
        if dry_run:
            stats["written"] += 1
            stats["projects"] += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(compose_note(meta, row.get("body") or ""), encoding="utf-8", newline="\n")
        stats["written"] += 1
        stats["projects"] += 1
