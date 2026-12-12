"""Obsidian vault I/O — frontmatter, managed blocks, safe edits."""

from __future__ import annotations

import datetime
import json
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from zettel.schemas import JUDGEMENT_FIELDS
from zettel.time import now_vault_iso

logger = logging.getLogger(__name__)


# ── Frontmatter ────────────────────────────────────────────────────────


def parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter from Markdown. Returns (metadata, body)."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    body = parts[2].lstrip("\n")
    return meta, body


class MalformedFrontmatter(ValueError):
    """A note opens a frontmatter block that cannot be read as a YAML mapping."""


def parse_frontmatter_strict(content: str) -> tuple[dict[str, Any], str]:
    """Like ``parse_frontmatter``, but an unreadable frontmatter raises instead of reading ``{}``.

    A caller that may rewrite the note (``sync-manual``) must not mistake a typo in
    the YAML for an empty frontmatter: writing ``{}`` plus an id back would erase
    every property the author wrote (#342). A note with no frontmatter at all is
    fine and reads as ``{}``.
    """
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        raise MalformedFrontmatter("frontmatter aberto com '---' e nunca fechado")
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or exc.__class__.__name__
        mark = getattr(exc, "problem_mark", None)
        where = f" (linha {mark.line + 1})" if mark is not None else ""
        raise MalformedFrontmatter(f"YAML invalido no frontmatter: {problem}{where}") from exc
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise MalformedFrontmatter("frontmatter nao e um mapa de propriedades 'chave: valor'")
    return meta, parts[2].lstrip("\n")


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def frontmatter_json(meta: dict[str, Any]) -> str:
    """Serialize frontmatter for SQLite; YAML dates (Obsidian's ``2026-11-03``) become ISO text."""
    return json.dumps(meta, ensure_ascii=False, default=_json_default)


def render_frontmatter(metadata: dict[str, Any]) -> str:
    """Render a dict as YAML frontmatter block."""
    dumped = yaml.dump(metadata, default_flow_style=False, allow_unicode=True, sort_keys=False)
    return f"---\n{dumped}---\n"


def compose_note(metadata: dict[str, Any], body: str) -> str:
    """Combine frontmatter and body into a full Markdown document."""
    return render_frontmatter(metadata) + "\n" + body


_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
# Crockford base32 ULID (no I, L, O, U), 26 chars — same alphabet as sync/article.
_NOTE_ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_ZTL_PREFIX_RE = re.compile(r"^(?:ZTL\s*-\s*)+", re.IGNORECASE)
# ``[[ZTL - ULID]]`` or ``[[ZTL - ZTL - ULID]]`` with no slug after the id.
_BARE_PERMANENT_WIKILINK_RE = re.compile(r"\[\[(?:ZTL\s*-\s*)+([0-9A-HJKMNP-TV-Z]{26})\]\]")

# The note id a link to a permanent note points at, in every form Obsidian writes
# (#347): ``[[ZTL - ID - slug]]``, ``[[ZTL - ID]]``, with ``|alias`` or
# ``#heading``, and with a doubled ``ZTL -`` prefix. Sync edges and MOC backrefs
# read links through this one pattern.
ZTL_LINK_RE = re.compile(r"\[\[(?:ZTL\s*-\s*)+([^\s|#\]]+)(?:\s*-[^\]|#]*)?(?:[|#][^\]]*)?\]\]")


def _wikilink_target_matches(target: str, link_targets: set[str]) -> bool:
    norm = target.replace("\\", "/").strip()
    if norm in link_targets:
        return True
    base = norm.rsplit("/", 1)[-1]
    return base in link_targets


def strip_matching_wikilinks(text: str, link_targets: set[str]) -> str:
    """Remove ``[[wikilinks]]`` whose target matches any entry in ``link_targets``.

    Targets may be bare stems or path-qualified (``Citekey/LIT - ...``).
    Cleans empty list bullets left behind. Safe to run on managed blocks.
    """
    if not link_targets or not text:
        return text

    def repl(match: re.Match[str]) -> str:
        if _wikilink_target_matches(match.group(1), link_targets):
            return ""
        return match.group(0)

    cleaned = _WIKILINK_RE.sub(repl, text)
    lines: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if stripped in ("-", "- ()", "←", "← "):
            continue
        if re.match(r"^-\s*Ref\. literatura:\s*$", stripped):
            line = re.sub(
                r"Ref\. literatura:\s*$",
                "Ref. literatura: _fonte removida_",
                line,
            )
        lines.append(line.rstrip())
    return "\n".join(lines)


# ── Managed Blocks ─────────────────────────────────────────────────────


_MARKER_RE = re.compile(r"<!-- zettel:([\w-]+):(start|end) -->")
_SYNC_CONFLICT_RE = re.compile(
    r"<<<<<<< local\n(.*?)=======\n(.*?)>>>>>>> remoto\n?",
    re.DOTALL,
)


class MalformedManagedBlock(ValueError):
    """A note's markers for one block are not exactly one start followed by one end.

    Rewriting such a note would mean guessing where the block ends, and a wrong
    guess erases the author's text (#321). Fences are deliberately not consulted:
    an unclosed fence in a source excerpt would hide every later marker and make
    each run append a new block instead of refusing.
    """

    def __init__(self, block_name: str, reason: str):
        super().__init__(f"bloco gerenciado {block_name!r} malformado: {reason}")
        self.block_name = block_name
        self.reason = reason


def _block_pattern(name: str) -> tuple[str, str]:
    return (
        f"<!-- zettel:{name}:start -->",
        f"<!-- zettel:{name}:end -->",
    )


def _marker_reason(starts: int, ends: int, start_first: bool) -> str | None:
    """Why a block's markers are malformed, or None when they are a valid pair."""
    if starts == ends == 0 or (starts == ends == 1 and start_first):
        return None
    if starts == ends == 1:
        return "end antes do start"
    return f"{starts} start(s) e {ends} end(s)"


def _managed_block_span(content: str, block_name: str) -> tuple[int, int] | None:
    """(start of the start marker, end of the end marker), or None when absent."""
    start_tag, end_tag = _block_pattern(block_name)
    starts = content.count(start_tag)
    ends = content.count(end_tag)
    start_idx = content.find(start_tag)
    end_idx = content.find(end_tag)
    reason = _marker_reason(starts, ends, start_idx < end_idx)
    if reason:
        raise MalformedManagedBlock(block_name, reason)
    if start_idx == -1:
        return None
    return start_idx, end_idx + len(end_tag)


def choose_sync_conflict_side(local: str, remote: str) -> str:
    """One side of a clash that contains a managed block.

    A well-formed side wins over a broken one. Two well-formed sides keep the
    longer text, which is the index that already lists more notes. Prose with
    no managed marker is not decided here.
    """
    local_bad = bool(malformed_managed_blocks(local))
    remote_bad = bool(malformed_managed_blocks(remote))
    if local_bad and not remote_bad:
        return remote
    if remote_bad and not local_bad:
        return local
    if len(remote) > len(local):
        return remote
    return local


def unwrap_sync_conflict_blocks(content: str) -> str:
    """Remove clash markers only when keeping both sides duplicates a block.

    A marker on only one side stays inside the clash, so the other side's edit
    remains. Two copies of the same block become one side: the well-formed one,
    or the longer one when both are well-formed.
    """

    def replace(match: re.Match[str]) -> str:
        local, remote = match.group(1), match.group(2)
        if not malformed_managed_blocks(local + remote):
            return match.group(0)
        return choose_sync_conflict_side(local, remote)

    current = content
    for _ in range(5):
        updated = _SYNC_CONFLICT_RE.sub(replace, current)
        if updated == current:
            return current
        current = updated
    return current


def malformed_managed_blocks(content: str) -> list[str]:
    """Names of the managed blocks in ``content`` whose markers are malformed, sorted."""
    seen: dict[str, list[str]] = {}
    for match in _MARKER_RE.finditer(content):
        seen.setdefault(match.group(1), []).append(match.group(2))
    broken: list[str] = []
    for name, kinds in seen.items():
        # One caption per figure, inside the excerpt. Pairs stay start/end/start/end.
        # Upsert of this name is not how the caption is rewritten.
        if name == "auto-image-caption" and _caption_pairs_well_formed(kinds):
            continue
        if _marker_reason(kinds.count("start"), kinds.count("end"), kinds[0] == "start"):
            broken.append(name)
    return sorted(broken)


def _caption_pairs_well_formed(kinds: list[str]) -> bool:
    """True when every ``auto-image-caption`` start is closed before the next one."""
    if not kinds or len(kinds) % 2:
        return False
    return all(kinds[i] == "start" and kinds[i + 1] == "end" for i in range(0, len(kinds), 2))


def vault_notes_with_malformed_blocks(vault_path: Path) -> list[tuple[Path, list[str]]]:
    """Every Markdown note under ``vault_path`` with malformed managed blocks."""
    if not vault_path.is_dir():
        return []
    found = []
    for path in sorted(vault_path.rglob("*.md")):
        if not path.is_file() or is_sync_artifact(path):
            continue
        rel = path.relative_to(vault_path)
        if any(part.startswith(".") for part in rel.parts):
            continue
        names = malformed_managed_blocks(path.read_text(encoding="utf-8", errors="replace"))
        if names:
            found.append((path, names))
    return found


def read_managed_block(content: str, block_name: str) -> str | None:
    """Extract the content of a managed block, or None if absent or malformed."""
    content = unwrap_sync_conflict_blocks(content)
    try:
        span = _managed_block_span(content, block_name)
    except MalformedManagedBlock:
        return None
    if span is None:
        return None
    start_tag, end_tag = _block_pattern(block_name)
    return content[span[0] + len(start_tag) : span[1] - len(end_tag)].strip()


def upsert_managed_block(content: str, block_name: str, new_inner: str) -> str:
    """Insert or replace a managed block. Preserves content outside the block.

    Raises :class:`MalformedManagedBlock` instead of writing when the block's
    markers are not exactly one start followed by one end. A sync clash that
    duplicated the block is unwrapped first: that copy is the merge's own text,
    and the new inner replaces the one block that remains.
    """
    content = unwrap_sync_conflict_blocks(content)
    start_tag, end_tag = _block_pattern(block_name)
    block_text = f"{start_tag}\n{new_inner}\n{end_tag}"

    span = _managed_block_span(content, block_name)
    if span is None:
        if not content.endswith("\n"):
            content += "\n"
        return content + "\n" + block_text + "\n"
    return content[: span[0]] + block_text + content[span[1] :]


# ── Safe File I/O ──────────────────────────────────────────────────────


def write_auto_connections(
    path: Path,
    lines: list[str],
    *,
    vault_timezone: str,
) -> None:
    """Replace the ``auto-connections`` managed block. Suggestions, not edges."""
    safe_update_managed_blocks(
        path,
        {"auto-connections": "\n".join(lines)},
        vault_timezone=vault_timezone,
    )


def format_suggestion_line(
    wiki: str,
    *,
    relation_type: str = "",
    description: str = "",
) -> str:
    """One auto-connections bullet. Wikilinks here never become graph edges."""
    line = f"- {wiki}"
    if relation_type:
        line += f" ({relation_type})"
    if description:
        line += f" -- {description}"
    return line


def safe_write_note(path: Path, metadata: dict[str, Any], body: str) -> None:
    """Write a note file, creating directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = compose_note(metadata, body)
    path.write_text(content, encoding="utf-8", newline="\n")
    logger.debug("Nota salva: %s", path)


def safe_update_managed_blocks(
    path: Path,
    blocks: dict[str, str],
    *,
    vault_timezone: str = "America/Sao_Paulo",
) -> bool:
    """Update only the managed blocks in an existing note, preserving manual edits.

    When the file content actually changes, bumps ``updated_at`` in frontmatter
    (if present). Idempotent upserts that leave the body unchanged are a no-op.
    Returns whether the file was written.
    """
    if not path.exists():
        logger.warning("Arquivo não encontrado para atualização: %s", path)
        return False

    original = path.read_text(encoding="utf-8")
    content = original
    try:
        for block_name, inner in blocks.items():
            content = upsert_managed_block(content, block_name, inner)
    except MalformedManagedBlock as e:
        # One broken note must not stop a batch; `zettel doctor` lists it.
        logger.warning("%s em %s; nota nao atualizada, corrija os marcadores", e, path)
        return False
    if content == original:
        return False

    meta, body = parse_frontmatter(content)
    if meta:
        meta["updated_at"] = now_vault_iso(vault_timezone)
        content = compose_note(meta, body)
    path.write_text(content, encoding="utf-8", newline="\n")
    logger.debug("Blocos gerenciados atualizados em: %s", path)
    return True


# ── Vault Structure ───────────────────────────────────────────────────


VAULT_DIRS = [
    "00_Inbox",
    "00_Inbox/Review",
    "10_Sources",
    "20_Literature",
    "30_Permanent",
    "40_MOCs",
    "50_Projetos",
    "90_Assets",
]


# Origins of notes the pipeline (or the hub garden) wrote; any other note is the user's.
PIPELINE_ORIGINS = frozenset({"pipeline", "hub_pipeline"})

# Obsidian templates and their script (#344); generated files, not notes.
TEMPLATES_DIR = "99_Templates"
# Writing projects (Mesa, ADR-067): the author's, kept by ``init --reset``.
PROJECTS_DIR = "50_Projetos"


def init_vault(vault_path: Path) -> None:
    """Create the vault folders that are missing. Never deletes anything (#341)."""
    for d in VAULT_DIRS:
        (vault_path / d).mkdir(parents=True, exist_ok=True)
    logger.info("Vault inicializado em: %s", vault_path)


def partition_vault_notes(vault_path: Path) -> tuple[list[Path], list[Path]]:
    """Split the vault's notes into ``(pipeline, kept)`` by frontmatter ``origin``.

    A note is the pipeline's only when its frontmatter says so. A note with no
    ``origin``, an unreadable frontmatter or any other origin (``manual``,
    ``ask``, ``article``) belongs to the user. Hidden folders (``.obsidian``,
    ``.trash``, ``.claude``) and the templates folder are not notes.
    """
    pipeline: list[Path] = []
    kept: list[Path] = []
    if not vault_path.is_dir():
        return pipeline, kept
    for path in sorted(vault_path.rglob("*.md")):
        rel = path.relative_to(vault_path)
        if rel.parts[0] == TEMPLATES_DIR or not path.is_file():
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        if is_sync_artifact(path):
            kept.append(path)
            continue
        meta, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        # A source note keeps the reader's fields. Reset drops the database;
        # the file is what the shelf is rebuilt from, whichever origin wrote it.
        if isinstance(meta, dict) and meta.get("type") == "source":
            kept.append(path)
            continue
        is_pipeline = isinstance(meta, dict) and str(meta.get("origin") or "") in PIPELINE_ORIGINS
        (pipeline if is_pipeline else kept).append(path)
    return pipeline, kept


def remove_pipeline_notes(vault_path: Path, notes: list[Path]) -> int:
    """Delete ``notes`` and the citekey folders they leave empty; return how many went.

    The top-level vault folders stay even when empty: ``init_vault`` owns them.
    """
    keep_dirs = {vault_path / d for d in VAULT_DIRS} | {vault_path}
    for path in notes:
        path.unlink(missing_ok=True)
    for parent in sorted({p.parent for p in notes}, key=lambda d: len(d.parts), reverse=True):
        if parent not in keep_dirs and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    logger.info("Vault: %d nota(s) do pipeline removida(s)", len(notes))
    return len(notes)


_AUTHOR_YEAR = re.compile(r"^([^\W\d_]+\d{4})")
_GENERIC_SECTION_TOPICS = frozenset({"documento completo", ""})
_TOPIC_SLUG_MAX = 40


def safe_vault_component(value: str) -> str:
    """One path segment. Strips separators and ``..`` so document data cannot escape the vault."""
    text = str(value or "").replace("\\", "/")
    kept = [part for part in text.split("/") if part not in {"", ".", ".."}]
    cleaned = "-".join(kept).replace("..", "")
    cleaned = cleaned.strip().strip(".")
    return cleaned or "nota"


def _slug(text: str, max_len: int = 100) -> str:
    """Create a URL-safe slug from text."""
    s = text.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    return s[:max_len].rstrip("-")


def author_year_label(citekey: str) -> str:
    """Short display key used in SRC/LIT filenames.

    Inverse of harvester ``_generate_citekey``: ``{surname}{year}{TitleSlug}``
    becomes ``{surname}{year}``. Citekeys without that prefix are returned
    unchanged (after stripping a leading ``@``).
    """
    key = safe_vault_component(citekey.lstrip("@"))
    match = _AUTHOR_YEAR.match(key)
    return match.group(1) if match else key


def literature_source_dirname(citekey: str) -> str:
    """Per-source folder under ``20_Literature/`` or ``00_Inbox/Review/`` (no ``@``)."""
    return safe_vault_component(citekey.lstrip("@"))


def source_note_filename(citekey: str, title: str) -> str:
    return note_filename("SRC", author_year_label(citekey), title)


def source_note_stem(citekey: str, title: str) -> str:
    return source_note_filename(citekey, title).removesuffix(".md")


def literature_index_filename(citekey: str, title: str = "") -> str:
    """Filename for the per-source literature index note."""
    slug = _slug(title) if title else "index"
    return f"LIT - {author_year_label(citekey)} - {slug}.md"


def literature_index_stem(citekey: str, title: str = "") -> str:
    """Wikilink stem (no .md) for the literature index."""
    return literature_index_filename(citekey, title).removesuffix(".md")


def _page_token(
    page_in_book: int | None,
    page_in_file: int | None,
    chunk_index: int,
) -> str:
    page = page_in_book if page_in_book is not None else page_in_file
    if page is not None:
        return f"p{int(page):03d}"
    return f"c{int(chunk_index):04d}"


def _section_topic(section_path: str | None) -> str:
    if not section_path:
        return ""
    last = section_path.split(">")[-1].strip()
    if last.lower() in _GENERIC_SECTION_TOPICS:
        return ""
    return last


def best_candidate_thesis(candidates: list[dict[str, Any]] | None) -> str:
    """Thesis of the approved candidate with the highest `relevance_score`.

    Ties keep the first candidate in the list (``max`` only updates on a
    strictly greater score). Empty/missing input returns "".
    """
    if not candidates:
        return ""
    best = max(candidates, key=lambda c: c.get("relevance_score") or 0)
    return str(best.get("thesis") or "").strip()


def literature_chunk_topic(
    section_path: str | None = None,
    summary: str | None = None,
    thesis: str | None = None,
) -> str:
    """Human topic for H1 headings and index link aliases.

    Precedence: the candidate's own thesis (an assertion, not a topic) beats
    the auto-generated summary, which beats the section heading, which beats
    the literal fallback "nota".
    """
    if thesis and thesis.strip():
        return thesis.strip()
    if summary and summary.strip():
        words = summary.strip().split()
        return " ".join(words[:8]) if words else "nota"
    topic = _section_topic(section_path)
    if topic:
        return topic
    return "nota"


def _topic_slug(section_path: str | None, summary: str | None, thesis: str | None = None) -> str:
    if thesis and thesis.strip():
        slug = _slug(thesis, max_len=_TOPIC_SLUG_MAX)
        if slug:
            return slug
    if summary and summary.strip():
        slug = _slug(summary, max_len=_TOPIC_SLUG_MAX)
        if slug:
            return slug
    topic = _section_topic(section_path)
    if topic:
        slug = _slug(topic, max_len=_TOPIC_SLUG_MAX)
        if slug:
            return slug
    return "nota"


def literature_chunk_filename(
    citekey: str,
    *,
    chunk_index: int,
    page_in_book: int | None = None,
    page_in_file: int | None = None,
    section_path: str | None = None,
    summary: str | None = None,
    thesis: str | None = None,
) -> str:
    """Basename for a granular LIT (same name in Review and 20_Literature)."""
    label = author_year_label(citekey)
    page = _page_token(page_in_book, page_in_file, chunk_index)
    topic = _topic_slug(section_path, summary, thesis)
    return f"LIT - {label} - {page} - {topic}-{int(chunk_index):04d}.md"


def _summary_from_chunk(chunk: dict[str, Any]) -> str:
    raw = chunk.get("summary_json")
    if not raw:
        return ""
    if isinstance(raw, dict):
        return str(raw.get("summary") or "")
    try:
        data = json.loads(raw)
        return str(data.get("summary") or "")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return ""


def _candidates_from_chunk(chunk: dict[str, Any]) -> list[dict[str, Any]]:
    raw = chunk.get("summary_json")
    if not raw:
        return []
    if isinstance(raw, dict):
        return raw.get("candidates") or []
    try:
        data = json.loads(raw)
        return data.get("candidates") or []
    except (json.JSONDecodeError, TypeError, AttributeError):
        return []


def literature_chunk_filename_for_row(citekey: str, chunk: dict[str, Any]) -> str:
    return literature_chunk_filename(
        citekey,
        chunk_index=int(chunk.get("chunk_index") or 0),
        page_in_book=chunk.get("page_in_book"),
        page_in_file=chunk.get("page_in_file"),
        section_path=chunk.get("section_path") or "",
        summary=_summary_from_chunk(chunk),
        thesis=best_candidate_thesis(_candidates_from_chunk(chunk)),
    )


def literature_chunk_wikilink(
    citekey: str,
    *,
    chunk_index: int,
    page_in_book: int | None = None,
    page_in_file: int | None = None,
    section_path: str | None = None,
    summary: str | None = None,
    thesis: str | None = None,
    alias: str | None = None,
) -> str:
    """Path-qualified wikilink to a granular LIT (unique even if stems collide)."""
    dirname = literature_source_dirname(citekey)
    stem = literature_chunk_filename(
        citekey,
        chunk_index=chunk_index,
        page_in_book=page_in_book,
        page_in_file=page_in_file,
        section_path=section_path,
        summary=summary,
        thesis=thesis,
    ).removesuffix(".md")
    target = f"{dirname}/{stem}"
    if alias:
        return f"[[{target}|{alias}]]"
    return f"[[{target}]]"


def literature_index_link_label(
    *,
    page_in_book: int | None = None,
    page_in_file: int | None = None,
    section_path: str | None = None,
    summary: str | None = None,
    thesis: str | None = None,
) -> str:
    page = page_in_book if page_in_book is not None else page_in_file
    topic = literature_chunk_topic(section_path, summary, thesis)
    if page is not None:
        return f"p. {page} — {topic}"
    return topic


def literature_chunk_wikilink_for_row(
    citekey: str,
    chunk: dict[str, Any],
    *,
    with_alias: bool = False,
    vault: Path | None = None,
) -> str:
    """Wikilink to a granular LIT, preferring the file that is actually on disk.

    Recomputing the stem from the row only matches for notes the pipeline named;
    a hand-written or hand-renamed note would get a link to a file that does not
    exist. ``literature_note_path`` is authoritative whenever it still resolves.
    """
    summary = _summary_from_chunk(chunk)
    section_path = chunk.get("section_path") or ""
    thesis = best_candidate_thesis(_candidates_from_chunk(chunk))
    alias = None
    if with_alias:
        alias = literature_index_link_label(
            page_in_book=chunk.get("page_in_book"),
            page_in_file=chunk.get("page_in_file"),
            section_path=section_path,
            summary=summary,
            thesis=thesis,
        )
    on_disk = chunk.get("literature_note_path")
    if on_disk:
        path = Path(on_disk)
        if vault is not None and not path.is_absolute():
            from zettel.stored_path import StoredPathError, resolve_stored

            try:
                path = resolve_stored(str(on_disk), vault)
            except StoredPathError:
                path = Path(on_disk)
        if path.is_file():
            target = f"{path.parent.name}/{path.stem}"
            return f"[[{target}|{alias}]]" if alias else f"[[{target}]]"
    return literature_chunk_wikilink(
        citekey,
        chunk_index=int(chunk.get("chunk_index") or 0),
        page_in_book=chunk.get("page_in_book"),
        page_in_file=chunk.get("page_in_file"),
        section_path=section_path,
        summary=summary,
        thesis=thesis,
        alias=alias,
    )


# ── Note Builders ─────────────────────────────────────────────────────


def build_source_note(
    source_id: str,
    citekey: str,
    title: str,
    authors: list[str],
    year: int | None,
    origin_path: str,
    origin_type: str,
    checksum: str,
    origin: str = "pipeline",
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
    cost_usd_total: float | None = None,
    cost_usd_llm: float | None = None,
    cost_usd_embedding: float | None = None,
    tokens_prompt: int | None = None,
    tokens_completion: int | None = None,
    tokens_embedding: int | None = None,
    *,
    vault_timezone: str = "America/Sao_Paulo",
) -> tuple[dict[str, Any], str]:
    """Build frontmatter and body for a Source (SRC) note.

    Bibliographic fields appear both separately in the frontmatter and grouped
    as `abnt_reference` for easy citation copy-paste. Links to the literature
    *index* (not a monolithic LIT).
    """
    now = now_vault_iso(vault_timezone)
    meta: dict[str, Any] = {
        "type": "source",
        "source_id": source_id,
        "citekey": citekey,
        "title": title,
        "author": authors,
        "year": year,
        "origin_path": origin_path,
        "origin_type": origin_type,
        "checksum": checksum,
        "origin": origin,
        "created_at": now,
        "updated_at": now,
    }
    if document_type:
        meta["document_type"] = document_type
    if biblio_fields:
        for key, value in biblio_fields.items():
            if value is None:
                continue
            if isinstance(value, list) and not value:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            meta[key] = value
    if abnt_reference:
        meta["abnt_reference"] = abnt_reference
    if total_pages_file is not None:
        meta["total_pages_file"] = total_pages_file
    if total_pages_book is not None:
        meta["total_pages_book"] = total_pages_book
    if page_offset is not None:
        meta["page_offset"] = page_offset
    if page_offset_confidence:
        meta["page_offset_confidence"] = page_offset_confidence
    if content_start_file_page is not None:
        meta["content_start_file_page"] = content_start_file_page
    if content_start_book_page is not None:
        meta["content_start_book_page"] = content_start_book_page
    if processing_status:
        meta["processing_status"] = processing_status
    if total_chunks is not None:
        meta["total_chunks"] = total_chunks
    if docling_config_hash:
        meta["docling_config_hash"] = docling_config_hash
    if cost_usd_total is not None:
        meta["cost_usd_total"] = round(float(cost_usd_total), 6)
    if cost_usd_llm is not None:
        meta["cost_usd_llm"] = round(float(cost_usd_llm), 6)
    if cost_usd_embedding is not None:
        meta["cost_usd_embedding"] = round(float(cost_usd_embedding), 6)
    if tokens_prompt is not None:
        meta["tokens_prompt"] = int(tokens_prompt)
    if tokens_completion is not None:
        meta["tokens_completion"] = int(tokens_completion)
    if tokens_embedding is not None:
        meta["tokens_embedding"] = int(tokens_embedding)

    index_stem = literature_index_stem(citekey, title)
    lit_link = f"[[{index_stem}]]"
    body = f"# {title}\n\n"
    body += f"**Autores**: {', '.join(authors) if authors else 'Desconhecido'}\n"
    body += f"**Ano**: {year or 'N/A'}\n"
    if document_type:
        body += f"**Tipo documental**: {document_type}\n"
    body += f"**Tipo de arquivo**: {origin_type}\n"
    if total_pages_file is not None:
        body += f"**Paginas (arquivo)**: {total_pages_file}\n"
    if content_start_file_page is not None:
        body += f"**Inicio do conteudo (arquivo)**: p. {content_start_file_page}"
        if content_start_book_page is not None:
            body += f" = p. impressa {content_start_book_page}"
        if page_offset_confidence:
            body += f" ({page_offset_confidence})"
        body += "\n"
    elif page_offset is not None:
        body += f"**Offset pagina**: {page_offset}"
        if page_offset_confidence:
            body += f" ({page_offset_confidence})"
        body += "\n"
    body += "\n"
    if abnt_reference:
        body += f"## Referencia ABNT\n\n{abnt_reference}\n\n"
    body += f"## Indice de Literatura\n\n{lit_link}\n"
    return meta, body


def sync_source_costs_to_vault(cfg: Any, db: Any, source_id: str) -> bool:
    """Copy accumulated cost fields from SQLite onto the SRC note frontmatter."""
    row = db.get_source(source_id)
    if not row:
        return False
    citekey = row.get("citekey") or source_id.lstrip("@")
    title = row.get("title") or citekey
    src_name = source_note_filename(citekey, title)
    path = cfg.vault_path / "10_Sources" / src_name
    if not path.exists():
        # Fallback: scan for source_id in frontmatter
        sources_dir = cfg.vault_path / "10_Sources"
        if not sources_dir.exists():
            return False
        path = None
        for candidate in sources_dir.glob("SRC - *.md"):
            if is_sync_artifact(candidate):
                continue
            meta, _ = parse_frontmatter(candidate.read_text(encoding="utf-8"))
            if meta.get("source_id") == source_id:
                path = candidate
                break
        if path is None:
            return False

    content = path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(content)
    meta["cost_usd_total"] = round(float(row.get("cost_usd_total") or 0), 6)
    meta["cost_usd_llm"] = round(float(row.get("cost_usd_llm") or 0), 6)
    meta["cost_usd_embedding"] = round(float(row.get("cost_usd_embedding") or 0), 6)
    meta["tokens_prompt"] = int(row.get("tokens_prompt") or 0)
    meta["tokens_completion"] = int(row.get("tokens_completion") or 0)
    meta["tokens_embedding"] = int(row.get("tokens_embedding") or 0)
    meta["updated_at"] = now_vault_iso(cfg.vault_timezone)
    path.write_text(render_frontmatter(meta) + "\n" + body, encoding="utf-8")
    return True


def build_literature_index_note(
    source_id: str,
    citekey: str,
    title: str,
    origin: str = "pipeline",
    *,
    vault_timezone: str = "America/Sao_Paulo",
) -> tuple[dict[str, Any], str]:
    """Build the per-source literature index (replaces the old monolithic LIT).

    Only the header: approved LIT notes are listed once, per chapter, in the
    ``auto-chapter-map`` block that :mod:`zettel.summarize` owns.
    """
    now = now_vault_iso(vault_timezone)
    meta = {
        "type": "literature_index",
        "source_id": source_id,
        "citekey": citekey,
        "literature_id": f"{source_id}::index",
        "language": "pt-BR",
        "origin": origin,
        "created_at": now,
        "updated_at": now,
    }
    body = f"# {title} — Indice de Literatura\n\n"
    body += f"← [[{source_note_stem(citekey, title)}]]\n"
    return meta, body


_JUDGEMENT_HEADINGS: dict[str, str] = {
    "decision_rules": "Regras de decisão",
    "anti_patterns": "Anti-padrões",
    "named_frameworks": "Frameworks nomeados",
}


def judgement_frontmatter(candidate: Any) -> dict[str, list[str]]:
    """Frontmatter keys for a permanent note's author-judgement fields.

    Only non-empty lists are returned, so a note whose chunk stated no rule keeps
    the frontmatter it always had.
    """
    out: dict[str, list[str]] = {}
    for key in JUDGEMENT_FIELDS:
        values = getattr(candidate, key, None) or []
        if values:
            out[key] = list(values)
    return out


def reflection_frontmatter(candidate: Any) -> dict[str, Any]:
    """Frontmatter of a reflective permanent note (Estante, ADR-069), copied from the candidate.

    Empty for a conceptual note, so its frontmatter stays as it always was.
    """
    kind = str(getattr(candidate, "reflection_kind", "") or "")
    characters = list(getattr(candidate, "characters", None) or [])
    if not kind and not characters:
        return {}
    out: dict[str, Any] = {"reading_mode": "reflexao"}
    if kind:
        out["reflection_kind"] = kind
    if characters:
        out["characters"] = characters
    return out


def render_decision_block(candidates: list[dict[str, Any]]) -> str:
    """Render the author's judgement captured across ``candidates``.

    Returns an empty string when no candidate carries any of the three fields, so
    the caller can skip the managed block entirely instead of writing an empty
    heading into every literature note.
    """
    body_parts: list[str] = []
    for key in JUDGEMENT_FIELDS:
        seen: dict[str, None] = {}
        for cand in candidates:
            for item in cand.get(key) or []:
                text = str(item).strip()
                if text:
                    seen.setdefault(text, None)
        if seen:
            bullets = "\n".join(f"- {item}" for item in seen)
            body_parts.append(f"**{_JUDGEMENT_HEADINGS[key]}**\n\n{bullets}")
    if not body_parts:
        return ""
    return "\n\n".join(body_parts)


def render_literature_candidates_section(candidates: list[dict[str, Any]]) -> str:
    """The ``## Candidatos a Nota Permanente`` section, including anchor quotes.

    Review reuses this when a chunk is approved in part, so the permanent LIT
    lists only the candidates the reviewer kept (#269).
    """
    if not candidates:
        return "## Candidatos a Nota Permanente\n\n_Nenhum candidato._\n\n"
    lines = ["## Candidatos a Nota Permanente\n"]
    for cand in candidates:
        thesis = cand.get("thesis") or cand.get("definition") or "?"
        relevance = cand.get("relevance_score")
        locator = str(cand.get("source_locator") or "").strip()
        meta_bits = []
        if relevance is not None:
            meta_bits.append(f"relevancia {relevance}/5")
        if locator:
            meta_bits.append(locator)
        suffix = f" <sub>{' · '.join(meta_bits)}</sub>" if meta_bits else ""
        lines.append(f"- [ ] **{thesis}**{suffix}")
    section = "\n".join(lines) + "\n\n"
    quotes = "\n".join(
        f"{i}. > {str(cand.get('anchor_quote') or '').strip() or '_(sem citação-âncora)_'}"
        for i, cand in enumerate(candidates, start=1)
    )
    section = upsert_managed_block(
        section,
        "auto-candidate-quotes",
        f"**Citações-âncora** (conferência humana — não entram na busca semântica):\n\n{quotes}",
    )
    if not section.endswith("\n"):
        section += "\n"
    return section + "\n"


def replace_literature_candidates(body: str, candidates: list[dict[str, Any]]) -> str:
    """Rewrite the candidates section, leaving the rest of the note alone."""
    heading = "## Candidatos a Nota Permanente"
    start = body.find(heading)
    if start < 0:
        return body.rstrip() + "\n\n" + render_literature_candidates_section(candidates)
    rest = body[start + len(heading) :]
    next_h2 = rest.find("\n## ")
    end = len(body) if next_h2 < 0 else start + len(heading) + next_h2
    section = render_literature_candidates_section(candidates).rstrip()
    return body[:start] + section + "\n" + body[end:]


def build_literature_chunk_note(
    *,
    source_id: str,
    citekey: str,
    title: str,
    chunk_id: str,
    chunk_index: int,
    literature_id: str,
    summary: str,
    key_concepts: list[str],
    candidates: list[dict[str, Any]],
    images: list[dict[str, Any]] | None = None,
    section_path: str = "",
    source_text: str = "",
    page_in_file: int | None = None,
    page_in_book: int | None = None,
    page_confidence: str = "unknown",
    status: str = "awaiting_review",
    review_confidence: float | None = None,
    llm_model: str = "",
    processing_time_ms: int | None = None,
    origin: str = "pipeline",
    vault_timezone: str = "America/Sao_Paulo",
) -> tuple[dict[str, Any], str]:
    """Build a granular literature note for one chunk (draft or approved)."""
    now = now_vault_iso(vault_timezone)
    page_label = page_in_book if page_in_book is not None else page_in_file
    page_str = f"p. {page_label}" if page_label is not None else "p. ?"
    meta: dict[str, Any] = {
        "type": "literature",
        "source_id": source_id,
        "citekey": citekey,
        "chunk_id": chunk_id,
        "chunk_index": chunk_index,
        "literature_id": literature_id,
        "page_in_file": page_in_file,
        "page_in_book": page_in_book,
        "page_confidence": page_confidence,
        "status": status,
        "language": "pt-BR",
        "origin": origin,
        "created_at": now,
        "updated_at": now,
    }
    if review_confidence is not None:
        meta["review_confidence"] = review_confidence
    if llm_model:
        meta["llm_model"] = llm_model
    if processing_time_ms is not None:
        meta["processing_time_ms"] = processing_time_ms
    if section_path:
        meta["section_path"] = section_path

    index_stem = literature_index_stem(citekey, title)
    note_thesis = best_candidate_thesis(candidates)
    topic = literature_chunk_topic(section_path, summary, note_thesis)
    body = f"# {topic} ({page_str})\n\n"
    body += "## Resumo\n\n"
    body += f"{summary.strip() or '_Sem resumo._'}\n\n"
    body += "## Conceitos-chave\n\n"
    if key_concepts:
        body += (
            " ".join(f"#{c.lstrip('#')}" if not c.startswith("#") else c for c in key_concepts)
            + "\n\n"
        )
    else:
        body += "_Nenhum._\n\n"
    body += render_literature_candidates_section(candidates)
    decision_inner = render_decision_block(candidates)
    if decision_inner:
        body += "## Julgamento do autor\n"
        body = upsert_managed_block(body, "auto-decision", decision_inner)
        body += "\n"
    from zettel.assets import excerpt_image_paths, literature_source_excerpt, visible_image_caption

    raw_excerpt = (source_text or "").strip()
    excerpt = literature_source_excerpt(raw_excerpt, images)
    in_excerpt = excerpt_image_paths(raw_excerpt)
    body += "## Trecho da fonte\n\n"
    body += "<!-- zettel:auto-source-excerpt:start -->\n"
    body += f"{excerpt}\n"
    body += "<!-- zettel:auto-source-excerpt:end -->\n\n"
    body += "## Imagens Relacionadas\n\n"
    related: list[str] = []
    for img in images or []:
        path = str(img.get("path") or "").replace("\\", "/")
        if path in in_excerpt:
            continue
        desc = visible_image_caption(img.get("description") or "")
        line = f"- ![[{path}]]"
        if desc:
            line += f" — {desc}"
        related.append(line)
    if related:
        body += "\n".join(related) + "\n\n"
    else:
        body += "_Nenhuma._\n\n"
    body += f"## Backlink\n\n← [[{index_stem}]]\n"
    return meta, body


def render_evidence_block(citation: str, anchor_quote: str) -> str:
    """Inner text of the ZTL `auto-evidence` block; empty when there is nothing to cite."""
    lines: list[str] = []
    if citation:
        lines.append(f"- Citação: {citation}")
    quote = (anchor_quote or "").strip()
    if quote:
        suffix = f" {citation}" if citation else ""
        lines.append(f'\n- Trecho literal:\n\n> "{quote}"{suffix}\n')
    return "\n".join(lines)


def build_permanent_note_body(
    thesis: str,
    definition: str,
    limits: str = "",
    connections: list[dict] | None = None,
    literature_ref: str = "",
    source_ref: str = "",
    source_locator: str = "",
    page: int | None = None,
    images: list[dict] | None = None,
    citation: str = "",
    anchor_quote: str = "",
) -> str:
    """Build the Markdown body for a Permanent (ZTL) note.

    `definition` sits directly below `> **Tese**:` as fluid prose (no heading),
    followed optionally by `## Limites` and `## Figuras`.

    `## Conexões` precedes `## Fonte` so the reader can traverse to related
    notes before scrolling through provenance metadata.

    `images` is a list of {"path": ..., "description": ...} for figures deemed
    essential to the concept; rendered as a "## Figuras" section with embeds.

    `page` is the printed page (``chunks.page_in_book``) — structural data read
    from the chunk row, not the LLM-authored `source_locator`. It is None for
    native Markdown, which has no pages (ADR-013), and the field is then omitted.

    `citation` / `anchor_quote` go into the `auto-evidence` managed block
    (ADR-051): the ready ABNT citation and the verbatim passage the thesis rests
    on. Being a managed block, it never reaches the embedding, so the note stays
    conceptual for retrieval.
    """
    parts: list[str] = []
    parts.append(f"> **Tese**: {thesis}\n")
    parts.append(f"{definition}\n")
    if limits:
        parts.append(f"## Limites\n\n{limits}\n")
    if images:
        from zettel.assets import visible_image_caption

        fig_lines: list[str] = []
        for img in images:
            embed = f"![[{img['path']}]]"
            desc = visible_image_caption(img.get("description") or "")
            fig_lines.append(f"{embed}\n\n{desc}\n" if desc else f"{embed}\n")
        parts.append("## Figuras\n\n" + "\n".join(fig_lines))
    if connections:
        conn_lines: list[str] = []
        for c in connections:
            link = c.get("wiki_link", c.get("related_note_id", "?"))
            rtype = c.get("relation_type", "related")
            # RelationType is a str Enum — f"{enum}" renders "RelationType.X", not "x".
            if hasattr(rtype, "value"):
                rtype = rtype.value
            rtype = str(rtype)
            desc = c.get("description", "")
            line = f"- {link} ({rtype})"
            if desc:
                line += f" -- {desc}"
            conn_lines.append(line)
        parts.append("## Conexões\n\n" + "\n".join(conn_lines) + "\n")
    source_lines = ["## Fonte\n"]
    if literature_ref:
        source_lines.append(f"- Ref. literatura: {literature_ref}")
    if source_ref:
        source_lines.append(f"- Fonte (SRC): {source_ref}")
    if page is not None:
        source_lines.append(f"- Página: {page}")
    if source_locator:
        source_lines.append(f"- Localizador: {source_locator}")
    evidence = render_evidence_block(citation, anchor_quote)
    if evidence:
        source_lines.append("")
        source_lines.append(upsert_managed_block("", "auto-evidence", evidence).strip())
    parts.append("\n".join(source_lines))
    parts.append("")
    return "\n".join(parts)


_MANUAL_CONNECTIONS_PLACEHOLDER = "_Sincronize com sync-manual para sugestoes automaticas._"


def scaffold_permanent_note_body(
    thesis: str,
    definition: str = "",
    limits: str = "",
    *,
    literature_ref: str = "",
    source_ref: str = "",
    source_locator: str = "",
    page: int | None = None,
    images: list[dict] | None = None,
    citation: str = "",
    anchor_quote: str = "",
    connections: list[dict] | None = None,
) -> str:
    """Pipeline ZTL skeleton for a hand-written note.

    Same sections as ``build_permanent_note_body`` (placeholders where the author
    has not filled a field yet) plus ``auto-connections`` with no extra heading,
    matching ``write_auto_connections``. Does not invent an empty ``auto-backlinks``.
    """
    body = build_permanent_note_body(
        thesis=thesis or "_Preencha a tese._",
        definition=definition or "_Preencha a definicao._",
        limits=limits or "_Preencha os limites._",
        connections=connections,
        literature_ref=literature_ref,
        source_ref=source_ref,
        source_locator=source_locator,
        page=page,
        images=images,
        citation=citation,
        anchor_quote=anchor_quote,
    )
    return upsert_managed_block(body, "auto-connections", _MANUAL_CONNECTIONS_PLACEHOLDER)


def append_figure_embeds(body: str, paths: list[str]) -> str:
    """Insert ``![[path]]`` under ``## Figuras``, skipping a path already embedded.

    A note the connector already wrote keeps its section order: figures stay
    before ``## Conexões`` and ``## Fonte``. A second call with the same paths
    is a no-op.
    """
    fresh: list[str] = []
    for raw in paths:
        path = str(raw or "").replace("\\", "/").strip()
        if path and f"![[{path}]]" not in body:
            fresh.append(path)
    if not fresh:
        return body
    block = "\n".join(f"![[{path}]]\n" for path in fresh)
    existing = re.search(r"^##[ \t]+Figuras[ \t]*$", body, re.MULTILINE)
    if existing:
        rest_at = existing.end()
        nxt = re.search(r"^##[ \t]+", body[rest_at:], re.MULTILINE)
        insert_at = rest_at + nxt.start() if nxt else len(body)
        suffix = body[insert_at:]
        if suffix and not suffix.startswith("\n"):
            suffix = "\n" + suffix
        return body[:insert_at].rstrip() + "\n\n" + block + suffix
    after = re.search(r"^##[ \t]+(?:Conexões|Fonte)[ \t]*$", body, re.MULTILINE)
    insertion = f"## Figuras\n\n{block}\n"
    if after:
        return body[: after.start()] + insertion + body[after.start() :]
    return body.rstrip() + "\n\n" + insertion


# One path component. ext4 counts bytes; NTFS counts 255 UTF-16 units, so the
# byte ceiling is the one a Portuguese slug hits first.
_NAME_MAX_BYTES = 255


def _fit_filename_slug(slug: str, *, budget: int) -> str:
    """The longest hyphen-separated prefix of ``slug`` that fits in ``budget`` bytes.

    A token longer than the budget is cut on a code point. The result never ends
    on a dangling hyphen.
    """
    if budget < 1 or not slug:
        return "nota"
    if len(slug.encode("utf-8")) <= budget:
        return slug
    kept: list[str] = []
    for part in slug.split("-"):
        candidate = "-".join([*kept, part])
        if len(candidate.encode("utf-8")) > budget:
            break
        kept.append(part)
    if kept:
        return "-".join(kept)
    raw = slug.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip("-")
    return raw or "nota"


def note_filename(prefix: str, identifier: str, title: str, *, slug_max: int = 100) -> str:
    """Build a standardized filename: PREFIX - ID - slug.md.

    ``slug_max`` is 100 for a title that already fits. A longer title is slugged
    up to ``slug_max``, then shortened on a hyphen so the whole filename stays
    within one filesystem component. The frontmatter title is not this string.
    """
    ident = safe_vault_component(identifier)
    slug = _slug(title, max_len=slug_max) or "nota"
    reserved = len(f"{prefix} - {ident} - .md".encode())
    slug = _fit_filename_slug(slug, budget=_NAME_MAX_BYTES - reserved)
    return f"{prefix} - {ident} - {slug}.md"


def normalize_note_id(raw: str) -> str | None:
    """Extract a canonical note_id from LLM / wikilink noise.

    Accepts a bare ULID, ``ZTL - ULID``, ``ZTL - ULID - slug``, ``[[...]]``,
    and a repeated ``ZTL -`` prefix. If no ULID is present, returns the token
    after stripping those wrappers (so short test/legacy ids still resolve).
    Returns None when nothing usable remains.
    """
    if not raw:
        return None
    token = str(raw).strip()
    if token.startswith("[[") and "]]" in token:
        token = token[2 : token.index("]]")]
    token = token.split("|", 1)[0].strip()
    if not token:
        return None

    match = _NOTE_ULID_RE.search(token)
    if match:
        return match.group(0)

    stripped = _ZTL_PREFIX_RE.sub("", token).strip()
    if not stripped:
        return None
    head = stripped.split(" - ", 1)[0].strip()
    if head and " " not in head and "/" not in head:
        return head
    return None


def rewrite_bare_permanent_wikilinks(
    text: str,
    lookup_path: Any,
) -> str:
    """Rewrite ``[[ZTL - ULID]]`` / ``[[ZTL - ZTL - ULID]]`` to the file stem.

    ``lookup_path(note_id)`` returns a filesystem path (or None). Links whose
    target is missing are left unchanged.
    """
    if not text:
        return text

    def repl(match: re.Match[str]) -> str:
        note_id = match.group(1)
        path = lookup_path(note_id)
        if not path:
            return match.group(0)
        return permanent_wikilink(note_id, path=path)

    return _BARE_PERMANENT_WIKILINK_RE.sub(repl, text)


def permanent_wikilink(
    note_id: str,
    title: str = "",
    *,
    path: str | Path | None = None,
) -> str:
    """Build a ZTL wikilink that matches the note file on disk when path is known."""
    if path:
        stem = Path(path).stem
        if stem:
            return f"[[{stem}]]"
    if title:
        return f"[[ZTL - {note_id} - {_slug(title)}]]"
    return f"[[ZTL - {note_id}]]"


_SYNCTHING_CONFLICT_RE = re.compile(
    r"\.sync-conflict-\d{8}-\d{6}-[A-Z0-9]+(?:\.[^.]+)?$",
    re.IGNORECASE,
)


def is_sync_artifact(path: Path) -> bool:
    """True for Syncthing temporary or conflict files that must not be adopted as notes."""
    name = path.name
    return name.startswith((".syncthing.", "~syncthing~")) or bool(
        _SYNCTHING_CONFLICT_RE.search(name)
    )


_SYNC_IGNORE_DIRS = frozenset({".stversions", ".stfolder", ".trash"})


def find_sync_conflicts(vault_path: Path) -> list[Path]:
    """Return all Syncthing conflict files across the vault, skipping archive/cache dirs."""
    if not vault_path.is_dir():
        return []
    conflicts: list[Path] = []
    for path in sorted(vault_path.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(vault_path)
        dirs = rel.parts[:-1]
        if any(part in _SYNC_IGNORE_DIRS for part in dirs):
            continue
        if ".obsidian" in dirs and "cache" in dirs:
            continue
        if _SYNCTHING_CONFLICT_RE.search(path.name):
            conflicts.append(path)
    return conflicts


_UPDATED_AT_LINE = re.compile(r"^updated_at:.*(?:\n|$)", re.MULTILINE)


def conflict_canonical_path(path: Path) -> Path | None:
    """The sibling a Syncthing conflict copy was made from, or ``None``."""
    match = _SYNCTHING_CONFLICT_RE.search(path.name)
    if match is None:
        return None
    return path.with_name(path.name[: match.start()] + path.suffix)


def _conflict_compare_text(path: Path) -> str | None:
    """File text with folded newlines and ``updated_at`` removed. ``None`` if unreadable."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    text = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").decode("utf-8", errors="replace")
    return _UPDATED_AT_LINE.sub("", text)


def discard_identical_sync_conflicts(vault_path: Path) -> dict[str, list[Path]]:
    """Delete conflict copies that repeat the canonical file.

    A copy goes when its sibling exists and the text matches after folding
    CRLF and dropping ``updated_at``. A copy under ``.obsidian/`` goes whenever
    the canonical file exists: that tree is per-device state. A copy with any
    other difference, or with no sibling, stays. ``init --reset`` does not call
    this.

    Returns ``removed`` and ``kept`` paths, both sorted.
    """
    removed: list[Path] = []
    kept: list[Path] = []
    root = Path(vault_path)
    for path in find_sync_conflicts(root):
        canonical = conflict_canonical_path(path)
        if canonical is None or not canonical.is_file():
            kept.append(path)
            continue
        in_obsidian = ".obsidian" in path.relative_to(root).parts
        if not in_obsidian:
            copy_text = _conflict_compare_text(path)
            original_text = _conflict_compare_text(canonical)
            if copy_text is None or original_text is None or copy_text != original_text:
                kept.append(path)
                continue
        try:
            path.unlink()
        except OSError:
            kept.append(path)
            continue
        removed.append(path)
    return {"removed": removed, "kept": kept}
