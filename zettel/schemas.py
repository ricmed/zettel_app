"""Pydantic schemas for all Zettelkasten data objects."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

logger = logging.getLogger(__name__)


# ── Enums ──────────────────────────────────────────────────────────────

ChunkStatus = Literal["accepted", "rejected"]
RejectionCategory = Literal["", "structural", "narrative", "promotional", "trivial", "fragmented"]
_REJECTION_CATEGORIES: frozenset[str] = frozenset(
    {"", "structural", "narrative", "promotional", "trivial", "fragmented"}
)


class DedupeDecision(StrEnum):
    CREATE_NEW = "create_new"
    IGNORE = "ignore"
    REFINE_EXISTING = "refine_existing"
    MERGE = "merge"


class RelationType(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    EXTENDS = "extends"
    DEPENDS_ON = "depends_on"
    EXEMPLIFIES = "exemplifies"
    RELATED = "related"
    # Convergencia de AUTORIA: duas fontes distintas afirmam a mesma ideia.
    # Deliberadamente FORA do menu de prompts/permanent_note.md — corroboracao e
    # um fato sobre `source_id`, nao um julgamento sobre conteudo. Exposta ao
    # modelo, ela seria emitida retoricamente ("esta nota tambem concorda") e o
    # sinal se perderia em `supports`. So o codigo escreve esta aresta; um
    # `corroborates` vindo do LLM e rebaixado em
    # connector.links.demote_llm_corroborates.
    CORROBORATES = "corroborates"


# ── LLM Extraction Outputs ────────────────────────────────────────────


# The author's-judgement fields, in the order they are rendered everywhere.
JUDGEMENT_FIELDS: tuple[str, ...] = (
    "decision_rules",
    "anti_patterns",
    "named_frameworks",
)
_MAX_JUDGEMENT_ITEMS = 3

# Kinds of reflection a reading-mode "reflexao" candidate may carry (ADR-069).
REFLECTION_KINDS: tuple[str, ...] = (
    "metafora",
    "pensamento",
    "analogia",
    "questao_filosofica",
    "personagem",
    "cena",
)
_MAX_CHARACTERS = 5


class PermanentNoteCandidate(BaseModel):
    """A single atomic concept extracted from a chunk."""

    chunk_status: str = Field(default="ok", description="Status do chunk")
    rejection_reason: str = Field(default="", description="Motivo da rejeição")
    rejection_category: str = Field(default="", description="Categoria da rejeição")
    thesis: str = Field(description="Tese principal (uma frase declarativa)")
    definition: str = Field(description="Definição/explicação autônoma")
    limits: str = Field(default="", description="Limites ou ressalvas")
    anchor_quote: str = Field(
        default="",
        description="Citação-âncora de 10-25 palavras retirada do texto-fonte",
    )
    source_locator: str = Field(
        default="", description="Localizador na fonte (página, seção, timestamp)"
    )
    tags: list[str] = Field(default_factory=list)
    relevance_score: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Relevancia do candidato (1=trivial, 5=fundamental)",
    )
    relevant_image_ids: list[str] = Field(
        default_factory=list,
        description="IDs de imagens (asset_id) essenciais para entender este conceito",
    )
    # Julgamento do autor: como ele decidiria, nao apenas o que a coisa e. Sempre
    # opcionais -- um trecho que nao enuncia regra alguma continua valido.
    decision_rules: list[str] = Field(
        default_factory=list,
        description="Regras no formato 'Quando X, faca Y, porque Z' enunciadas pelo autor",
    )
    anti_patterns: list[str] = Field(
        default_factory=list,
        description="'O que evitar: ... - por que falha: ...' enunciado pelo autor",
    )
    named_frameworks: list[str] = Field(
        default_factory=list,
        description="Nomes proprios de frameworks/metodos, exatamente como o autor escreve",
    )

    # Leitura reflexiva (Estante, ADR-069): o que o trecho oferece para pensar e os
    # personagens nele. Opcionais como o julgamento do autor: nunca rejeitam.
    reflection_kind: str = Field(
        default="",
        description="metafora | pensamento | analogia | questao_filosofica | personagem | cena",
    )
    characters: list[str] = Field(
        default_factory=list,
        description="Personagens (ou pessoas reais) envolvidos, como a obra os nomeia",
    )

    @field_validator("reflection_kind", mode="after")
    @classmethod
    def _known_reflection_kind(cls, v: str) -> str:
        kind = (v or "").strip()
        return kind if kind in REFLECTION_KINDS else ""

    @field_validator("characters", mode="after")
    @classmethod
    def _clean_characters(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(item.strip() for item in v if item and item.strip()))
        return cleaned[:_MAX_CHARACTERS]

    @field_validator("decision_rules", "anti_patterns", "named_frameworks", mode="after")
    @classmethod
    def _clean_judgement_list(cls, v: list[str]) -> list[str]:
        """Drop blanks and cap at ``_MAX_JUDGEMENT_ITEMS`` — never reject the candidate.

        These fields are a bonus, so a model that returns ten padded rules loses
        the tail instead of failing the whole chunk (which would cost an LLM
        retry over material the note does not depend on).
        """
        cleaned = [item.strip() for item in v if item and item.strip()]
        if len(cleaned) > _MAX_JUDGEMENT_ITEMS:
            logger.warning(
                "candidato com %d itens de julgamento -- truncado para %d",
                len(cleaned),
                _MAX_JUDGEMENT_ITEMS,
            )
            return cleaned[:_MAX_JUDGEMENT_ITEMS]
        return cleaned


_SUMMARY_MAX_CHARS = 280


class LiteratureChunkOutput(BaseModel):
    """Output from Prompt 1 for a single chunk — appended to LIT note."""

    chunk_status: ChunkStatus = Field(description="Status do chunk")
    rejection_reason: str = Field(description="Motivo da rejeição")
    rejection_category: RejectionCategory = Field(description="Categoria da rejeição")
    summary: str = Field(description="Resumo do chunk em PT-BR")
    key_concepts: list[str] = Field(default_factory=list, description="Conceitos-chave extraídos")
    candidates: list[PermanentNoteCandidate] = Field(
        default_factory=list,
        description="Candidatos atômicos a notas permanentes",
    )

    @field_validator("rejection_category", mode="before")
    @classmethod
    def _normalize_unknown_category(cls, v: str) -> str:
        if v not in _REJECTION_CATEGORIES:
            logger.warning("rejection_category desconhecida do LLM: %r -- normalizada para ''", v)
            return ""
        return v

    @field_validator("summary", mode="after")
    @classmethod
    def _truncate_oversized_summary(cls, v: str) -> str:
        # summary is navigation material (filenames, review tables), not a semantic
        # contract -- truncate and warn instead of raising, so an overlong summary
        # never burns an LLM call on the generic retry.
        if len(v) > _SUMMARY_MAX_CHARS:
            logger.warning(
                "summary com %d chars, acima do teto de %d -- truncado",
                len(v),
                _SUMMARY_MAX_CHARS,
            )
            return v[:_SUMMARY_MAX_CHARS].rstrip()
        return v


class DedupeResult(BaseModel):
    """Output from dedupe_decision prompt."""

    decision: DedupeDecision
    target_note_id: str | None = None
    reason: str = ""


_DEDUPE_NEEDS_TARGET = {
    DedupeDecision.IGNORE,
    DedupeDecision.REFINE_EXISTING,
    DedupeDecision.MERGE,
}


def checked_dedupe_result(data: dict, compared_ids: set[str]) -> DedupeResult:
    """Parse a dedupe answer and require a target that was actually compared.

    One repair: if the model wrapped the id, keep the compared id that appears
    inside the string. Still missing or foreign, raise. Production keeps the
    loose ``DedupeResult`` until the #273 contract rule adopts this check.
    """
    result = DedupeResult.model_validate(data)
    if result.decision == DedupeDecision.CREATE_NEW:
        return result.model_copy(update={"target_note_id": None})
    target = (result.target_note_id or "").strip()
    if target not in compared_ids:
        target = next((note_id for note_id in compared_ids if note_id and note_id in target), "")
    if not target:
        raise ValueError("alvo ausente ou fora das notas comparadas")
    return result.model_copy(update={"target_note_id": target})


def resolve_dedupe_result(data: dict, compared_ids: set[str]) -> tuple[DedupeResult, bool]:
    """Strict check, then one fallback: ``create_new`` with a warning flag.

    The bool is true when the answer was replaced. Not the production parser
    until the #273 contract rule says so.
    """
    try:
        return checked_dedupe_result(data, compared_ids), False
    except (ValueError, ValidationError):
        return (
            DedupeResult(
                decision=DedupeDecision.CREATE_NEW,
                target_note_id=None,
                reason="alvo invalido",
            ),
            True,
        )


class RelationshipResult(BaseModel):
    """Typed relation between permanent notes (Prompt 2 / connect)."""

    related_note_id: str
    relation_type: RelationType
    description: str = ""


# ── LLM MOC Output ────────────────────────────────────────────────────


class MOCEntry(BaseModel):
    """One entry note of a MOC and why the reader should start from it (ADR-060)."""

    note_id: str
    orientation: str = ""


class MOCSubsection(BaseModel):
    title: str
    description: str = ""
    entries: list[MOCEntry] = Field(default_factory=list)


class MOCGenerationOutput(BaseModel):
    topic: str = Field(description="Nome/tema do MOC")
    summary: str = Field(description="Resumo do tema em PT-BR")
    subsections: list[MOCSubsection] = Field(default_factory=list)
    subtopic: str = Field(
        default="",
        description="Nome curto do subtema, quando o MOC e um sub-MOC de uma categoria",
    )


# ── MOC Incremental Update ────────────────────────────────────────────


class MOCNotePlacement(BaseModel):
    note_id: str
    subsection: str = Field(description="Titulo da subsecao existente ou 'ignorar'")
    reason: str = ""


class MOCIncrementalOutput(BaseModel):
    placements: list[MOCNotePlacement] = Field(default_factory=list)
    new_subsections: list[MOCSubsection] = Field(default_factory=list)


class MOCSummaryOutput(BaseModel):
    """A MOC summary rewritten after its entry points changed (ADR-060)."""

    summary: str = Field(description="Resumo do MOC em PT-BR, 2-3 frases")


# ── Hub MOC Output ────────────────────────────────────────────────────


class MOCHubGenerationOutput(BaseModel):
    topic: str = Field(description="Tema derivado do hub e vizinhanca")
    summary: str = Field(description="Resumo do tema em PT-BR")
    hub_role: str = Field(
        default="",
        description="Por que a nota-hub e a porta de entrada",
    )
    subsections: list[MOCSubsection] = Field(default_factory=list)


# ── Chapter / source summaries (ADR-047) ──────────────────────────────


class ChapterSummaryOutput(BaseModel):
    """Output of `prompts/chapter_summary.md` for one chapter.

    This is a *routing* artifact, not evidence: it says where to look, and is
    never quoted as support for a claim (ADR-047). `key_topics` feeds both the
    embedded text and the BM25 row, so it carries the vocabulary a reader would
    actually type.
    """

    summary: str = Field(description="Resumo do capitulo em PT-BR")
    key_topics: list[str] = Field(
        default_factory=list,
        description="Termos-chave do capitulo, no vocabulario do autor",
    )


class SourceSummaryOutput(BaseModel):
    """Output of `prompts/source_summary.md` — a reduce over chapter summaries."""

    summary: str = Field(description="Resumo geral do material em PT-BR")
    key_topics: list[str] = Field(
        default_factory=list,
        description="Termos-chave que atravessam o material inteiro",
    )


# ── Article generation ────────────────────────────────────────────────


class ArticleOutlineSection(BaseModel):
    heading: str
    goal: str
    note_ids: list[str] = Field(default_factory=list)
    figure_asset_ids: list[str] = Field(default_factory=list)


class ArticleOutline(BaseModel):
    title: str
    thesis: str = Field(description="Tese / ideia central em 1-2 frases")
    sections: list[ArticleOutlineSection] = Field(default_factory=list)
    style_notes: str = Field(
        default="",
        description="Dicas de tom para a redacao das secoes",
    )


# ── Permanent Note LLM Output ─────────────────────────────────────────


class PermanentNoteLLMOutput(BaseModel):
    """Structured output from Prompt 2 — the permanent note body.

    A rejected concept carries only ``status``/``reason``/``category``: the prompt
    does not ask for a note body that would be thrown away. The body fields are
    therefore optional here and validated by the connector when ``status`` is
    ``accepted``.
    """

    status: str = Field(description="Status da nota")
    reason: str = Field(default="", description="Motivo da rejeição")
    category: str = Field(default="", description="Categoria da rejeição (vazio se aceita)")
    title: str = Field(default="", description="Título declarativo da nota")
    thesis: str = Field(default="", description="Tese principal (blockquote)")
    definition: str = Field(default="", description="Definição/explicação autônoma")
    limits: str = Field(default="", description="Limites e ressalvas")
    connections: list[RelationshipResult] = Field(
        default_factory=list,
        description="Conexões tipadas com notas existentes",
    )
    tags: list[str] = Field(default_factory=list)
    ptbr_guard: bool = Field(
        default=False,
        description="True when the PT-BR guard rewrote the body. Not an LLM field.",
    )
    title_over_limit: bool = Field(
        default=False,
        description="True when the title stayed over 100 characters. Not an LLM field.",
    )


class NoteWriteOutput(BaseModel):
    """Body of a ZTL written from the approved candidate and the source excerpt."""

    title: str = ""
    thesis: str = ""
    definition: str = ""
    limits: str = ""


class NoteLinkOutput(BaseModel):
    """Edges only. The note body is already written."""

    connections: list[RelationshipResult] = Field(default_factory=list)
