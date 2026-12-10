"""Schema Pydantic e loader da configuracao.

Fonte operacional: config/config.yaml. Este modulo define tipos/validators e
os Field defaults usados como fallback (YAML ausente, chave omitida, testes).
"""

from __future__ import annotations

import logging
import math
import os
import re
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

_PACKAGE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _PACKAGE_DIR.parent
_DEFAULT_CONFIG_PATH = _REPO_ROOT / "config" / "config.yaml"

_TOP_LEVEL_PATH_KEYS = (
    "vault_path",
    "inbox_path",
    "chroma_path",
    "state_db_path",
    "cache_path",
    "prompts_path",
)


def _project_root_for_config(config_path: Path) -> Path:
    """Directory that ``./vault``, ``./data/…`` in config.yaml are relative to."""
    resolved = config_path.resolve()
    if resolved.parent.name == "config":
        return resolved.parent.parent
    return resolved.parent


def _anchor_path_value(value: Any, base: Path) -> Any:
    if value is None:
        return value
    path = Path(value)
    if path.is_absolute():
        return str(path)
    return str((base / path).resolve())


def _anchor_relative_paths(data: dict[str, Any], base: Path) -> dict[str, Any]:
    """Resolve config path strings against the repo root, not the process cwd."""
    out = dict(data)
    for key in _TOP_LEVEL_PATH_KEYS:
        if key in out:
            out[key] = _anchor_path_value(out[key], base)

    gardener = out.get("gardener")
    if isinstance(gardener, dict) and "topics_path" in gardener:
        gardener = dict(gardener)
        gardener["topics_path"] = _anchor_path_value(gardener["topics_path"], base)
        out["gardener"] = gardener

    domain = out.get("domain")
    if isinstance(domain, dict) and "examples_path" in domain:
        domain = dict(domain)
        domain["examples_path"] = _anchor_path_value(domain["examples_path"], base)
        out["domain"] = domain

    library = out.get("library")
    if isinstance(library, dict) and "rating_path" in library:
        library = dict(library)
        library["rating_path"] = _anchor_path_value(library["rating_path"], base)
        out["library"] = library

    manuscript = out.get("manuscript")
    if isinstance(manuscript, dict) and manuscript.get("docx_reference_path"):
        manuscript = dict(manuscript)
        manuscript["docx_reference_path"] = _anchor_path_value(
            manuscript["docx_reference_path"], base
        )
        out["manuscript"] = manuscript

    retrieval = out.get("retrieval")
    if isinstance(retrieval, dict):
        article = retrieval.get("article")
        if isinstance(article, dict) and "personalities_path" in article:
            retrieval = dict(retrieval)
            article = dict(article)
            article["personalities_path"] = _anchor_path_value(article["personalities_path"], base)
            retrieval["article"] = article
            out["retrieval"] = retrieval

    return out


def _default_app_config(project_root: Path) -> AppConfig:
    """Factory defaults anchored to ``project_root`` (YAML missing)."""
    return AppConfig(
        vault_path=project_root / "vault",
        inbox_path=project_root / "data" / "inbox",
        chroma_path=project_root / "data" / "chroma",
        state_db_path=project_root / "data" / "state.db",
        cache_path=project_root / "data" / "cache",
        prompts_path=project_root / "prompts",
    )


LLM_PHASES: tuple[str, ...] = (
    "harvest",
    "extract",
    "review",
    "connect",
    "garden",
    "ask",
    "chat",
    "article",
    "images",
    "summarize",
)


THINKING_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high")

ThinkingValue = bool | Literal["minimal", "low", "medium", "high"] | int | None


class LLMPhaseConfig(BaseModel):
    """Identidade de um consumidor de LLM. Knobs de amostragem ficam em LLMConfig."""

    model_config = ConfigDict(extra="forbid")

    provider: str = "openai"
    model: str = "gpt-4o-mini"
    base_url: str | None = None  # gateways OpenAI-compatible / Ollama; None = default do provider
    temperature: float | None = None  # None = herda llm.temperature; override so desta fase
    thinking: ThinkingValue = None  # None = default do vendor; false/0/none = off; nivel ou budget

    @field_validator("thinking", mode="before")
    @classmethod
    def _thinking_value(cls, v: object) -> ThinkingValue:
        if v is None or isinstance(v, bool):
            return v
        if isinstance(v, int):
            if int(v) < 0:
                raise ValueError("llm.<fase>.thinking inteiro deve ser >= 0 (ou null)")
            return int(v)
        # "none" e o vocabulario da API; o desligamento no resto do codigo e False.
        if isinstance(v, str) and v == "none":
            return False
        if isinstance(v, str) and v in THINKING_LEVELS:
            return v
        raise ValueError(
            "llm.<fase>.thinking deve ser null, true, false, none, "
            "minimal|low|medium|high, ou um inteiro >= 0"
        )

    @model_validator(mode="after")
    def _gemini_has_no_budget(self) -> LLMPhaseConfig:
        # Gemini 3+ only takes thinking_level; a budget is rejected by the next models.
        budget = self.thinking
        if (
            self.provider.strip().lower() == "gemini"
            and isinstance(budget, int)
            and not isinstance(budget, bool)
            and budget > 0
        ):
            raise ValueError(
                "llm.<fase>.thinking com provider gemini nao aceita orcamento em tokens; "
                "use um nivel (minimal|low|medium|high), false ou null"
            )
        return self


class LLMConfig(BaseModel):
    """Fallback de fabrica. Valores operacionais: config/config.yaml -> llm.

    Amostragem e retries sao globais. Cada fase declara provider + model + base_url
    e thinking (null = default do vendor).
    """

    model_config = ConfigDict(extra="forbid")

    temperature: float = 0
    top_p: float = 1  # nucleus sampling; encaminhado em get_llm
    max_retries: int = 2  # extras da mesma chamada; esgotadas => fail-fast da fase
    prompt_cache: bool = True  # prefix cache do provedor; ≠ llm_cache SQLite
    harvest: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    extract: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    review: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    connect: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    garden: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    ask: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    chat: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    article: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    images: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)
    summarize: LLMPhaseConfig = Field(default_factory=LLMPhaseConfig)


class EmbeddingConfig(BaseModel):
    """Fallback de fabrica. Valores operacionais: config/config.yaml -> embedding."""

    # Registro em zettel/index.py (_EF_BUILDERS); tests/test_config.py pina os dois.
    provider: Literal["openai", "sentence-transformers", "ollama", "gemini"] = "openai"
    model: str = "text-embedding-3-small"
    # ollama: host nativo (http://localhost:11434); sufixo /v1 legado e removido.
    # gemini: ignorado (API do Google via GOOGLE_API_KEY / GEMINI_API_KEY).
    base_url: str | None = None
    allow_fallback: bool = False  # False = erro se faltar key (evita Chroma 384-d)
    # MRL: ollama (langchain_ollama), openai text-embedding-3-* (EF Chroma) e
    # gemini-embedding-001 (768/1536/3072; vetores re-normalizados no adaptador).
    # null = dimensao nativa do modelo. Trocar exige reindex --force.
    dimensions: int | None = None

    @field_validator("dimensions")
    @classmethod
    def _dimensions_positive(cls, v: int | None) -> int | None:
        if v is None:
            return None
        if int(v) < 1:
            raise ValueError("embedding.dimensions deve ser >= 1 (ou null)")
        return int(v)


class ChunkingConfig(BaseModel):
    chunk_size: int = 2500  # caracteres (nao tokens)
    chunk_overlap: int = 400
    min_section_chars: int = 200  # secoes menores sao fundidas com a seguinte
    min_chunk_chars: int = 200  # pedacos menores sao fundidos no anterior
    # Secao com fence cujo total cabe em chunk_size * slack fica inteira num
    # chunk, em vez de ser cortada nas bordas do fence (prosa e codigo juntos).
    fence_section_slack: float = 1.5


class LinkingConfig(BaseModel):
    """Knobs do connect (e da dedupe do review). Catalogo: config.yaml -> linking.

    `graph_expansion` aqui e o bloco do connect, nao o do ask
    (``retrieval.graph_expansion``). Os numeros copiam o ask ate a regra #285.
    """

    model_config = ConfigDict(extra="forbid")

    topk: int = 5
    # Cosseno real nas duas passadas da dedupe (ADR-058). O 0.85 ja era o corte
    # declarado; antes da correcao o filtro efetivo era cos >= 0.70 contra notas
    # e cos >= 0.955 no intra-lote. A auditoria de 2026-10-18 (781 notas) mediu
    # que 87% tem vizinho da mesma fonte a cos >= 0.85 — o numero nao foi trocado.
    dedupe_threshold: float = 0.85
    # Teto de caracteres por nota existente no prompt de dedupe (#209). Acima de
    # qualquer nota real (~4,3 mil hoje): o LLM ve o conteudo inteiro. Nao e um
    # recorte -- ate #209 eram 200 caracteres, muitas vezes nem a tese inteira.
    dedupe_note_chars: int = 6000
    # Caracteres por nota vizinha no contexto RAG do Prompt 2 (#212). 150 e o
    # recorte historico (corta 98% das teses); a troca por um teto acima de
    # qualquer nota depende da medicao pre-registrada em #212.
    rag_note_chars: int = 150
    # Alvo de saida por nota, usado APENAS na estimativa de pre-voo (nao e teto).
    preflight_output_tokens_per_note: int = 1200
    # Busca secundaria do connect: analogias fora do bucket taxonomico.
    # Piso LOCAL — nao altera retrieval.relevance_floor (compartilhado com ask).
    distant_analogy_topk: int = 5
    # Cosseno. Era 0.40 na escala (1+cos)/2; convertido por 2*s-1 (ADR-058), sem remedir.
    distant_analogy_min_similarity: float = -0.20
    # Corroboracao entre fontes: duas ZTL de source_id diferentes que dizem a
    # mesma coisa viram duas notas ligadas por `corroborates`, nao uma so.
    # Derivado por codigo a partir dos hits que o Retriever ja trouxe no connect
    # (zero embedding e zero chamada de LLM adicionais). Medido em 0.88 na escala
    # (1+cos)/2 contra rotulos cegos (#208, #226): a 0.85 nessa escala o erro era
    # so aresta indevida; nenhum par "mesma ideia" ficou abaixo. Convertido para
    # cosseno por 2*s-1 (ADR-058), sem remedir a escala. A rodada em si usou
    # gemini-embedding-2@1536 no lado consulta (shadow de 2026-10-06/07, depois
    # da troca em 6566919); o texto que citava qwen3 estava errado (#280).
    # Outro embedding exige medir de novo. Arestas ja gravadas: scripts/rebuild_corroborates.py.
    corroborates_min_similarity: float = 0.76
    corroborates_max_edges: int = 3
    # accept: aresta de LLM entra no grafo. propose: fica na fila ate um humano.
    # O padrao e propose porque a precisao medida (#212, #231) nao justifica
    # escrita direta. derived e manual nao passam por esta chave.
    llm_edges: Literal["accept", "propose"] = "accept"
    # combined: o Prompt 2 atual (escreve e liga). split: escrita com a fonte,
    # depois ligacao. O padrao fica combined ate a regra #288.
    prompt2_mode: Literal["combined", "split"] = "combined"
    write_source_chars: int = 4000
    # 0 nao marca nada. Acima disso, tese reescrita menos parecida que o limiar
    # ganha needs_thesis_review na proveniencia. O numero espera a medicao #288.
    thesis_drift_min_similarity: float = 0.0
    # Cota de sementes da mesma fonte no RAG do connect. 0 = sem cota (o
    # comportamento medido ate #285). So vale quando a busca recebe source_id;
    # o ask nao recebe, entao o piso do ask nao muda.
    seed_same_source_max: int = 0
    # Vizinha de grafo que ja entrou em N contextos recentes do connect sai do
    # proximo. 0 = desligado. Nao afeta o ask.
    graph_hub_repeat_limit: int = 0
    # Fontes diferentes cujo Prompt 2 roda ao mesmo tempo no connect. Dentro de
    # uma fonte a ordem continua sequencial (38% das arestas ligam notas a ate 4
    # posicoes; 4,9% cruzam fontes). 1 = connect sequencial.
    connect_parallel_sources: int = Field(default=4, ge=1)
    # Expansao do connect, separada da do ask (`retrieval.graph_expansion`).
    # Os numeros copiam o ask ate a regra em evals/preregistration/285-*.md.
    graph_expansion: GraphExpansionConfig = Field(
        default_factory=lambda: GraphExpansionConfig(max_hops=5, decay=0.2, max_neighbors=16)
    )


class HarvestConfig(BaseModel):
    """Dedupe em 5 camadas (hash, DOI/ISBN, titulo+autor, similaridade) e ABNT."""

    # Camada 5 — similaridade semantica de chunks (ADR-011/ADR-046).
    #
    # DESLIGADA por default. Ela responde uma pergunta binaria por arquivo
    # ingerido ("este arquivo e a mesma obra que uma fonte que ja tenho?"), mas
    # o preco e embedar TODO chunk de TODA fonte para manter o indice-alvo: o
    # gasto cresce com o acervo, o uso cresce com os arquivos novos. As camadas
    # 3 e 4 (DOI/ISBN exato, titulo+autor) cobrem material catalogado de forma
    # deterministica e sem limiar para calibrar.
    #
    # Ligar custa um repovoamento: `zettel reindex --collection chunks`. Nao
    # desligue com a colecao ja parcialmente povoada esperando que a camada 5
    # continue correta — este flag governa **escrita e leitura ao mesmo tempo**
    # justamente porque consultar um indice incompleto produz falso negativo
    # silencioso, e nao um erro.
    semantic_duplicate_enabled: bool = False
    # Cosseno. Era 0.88 na escala (1+cos)/2; convertido por 2*s-1 (ADR-058).
    # A camada 5 esta desligada: o numero e inerte ate `semantic_duplicate_enabled`.
    duplicate_chunk_threshold: float = 0.76
    duplicate_sample_size: int = 5
    non_interactive_duplicate_action: Literal["skip", "continue", "abort"] = "skip"
    # Same inbox path, different bytes. ``skip`` leaves the stored source
    # alone (the safe default). ``update`` rewrites that source. ``new``
    # ingests a second source and points the path at it.
    modified_file_action: Literal["skip", "update", "new"] = "skip"
    biblio_confidence_threshold: float = 0.7
    biblio_llm_enabled: bool = True
    biblio_text_sample_chars: int = 5000


class ExtractionConfig(BaseModel):
    min_relevance_score: int = 3  # candidatos abaixo sao descartados
    min_thesis_words: int = 5  # palavras minimas na tese
    require_anchor_quote: bool = True  # descartar se anchor_quote vazio
    min_definition_words: int = 10  # palavras minimas na definicao
    verify_anchor_quote: bool = True  # checa faixa de palavras e ancoragem no chunk
    anchor_quote_min_ratio: float = 0.85  # cobertura minima na checagem fuzzy
    anchor_quote_min_words: int = 10  # faixa que o prompt ja exige
    anchor_quote_max_words: int = 25
    # Margem sobre o teto antes de descartar o candidato inteiro. O modelo erra a
    # contagem por pouco e sempre para cima; `quote_is_grounded` e quem testa a
    # propriedade real. 1.0 = corte rigido (comportamento anterior a #153).
    anchor_quote_max_words_tolerance: float = 1.5
    # Alvo de saida por chunk, usado APENAS na estimativa de pre-voo (nao e teto).
    preflight_output_tokens_per_chunk: int = 800


class LiteratureReviewConfig(BaseModel):
    """Aprovacao seletiva de Notas de Literatura granulares (por chunk)."""

    # Placed just under 0.80 — the score a flawless chunk earns at the relevance
    # floor — so every defect-free chunk auto-approves and every chunk with a
    # detected defect does not. Kept in sync with config/config.yaml (issue #152).
    auto_approve_min_confidence: float = 0.75
    batch_sample_size: int = 20  # max drafts de baixa confianca a listar no review interativo
    drafts_subdir: str = "00_Inbox/Review"


class ImagesConfig(BaseModel):
    """Extracao de imagens no harvest (Docling/Markdown) e descricao multimodal."""

    enabled: bool = False  # extrai/descreve imagens de PDF (Docling) e Markdown
    scale: float = 2.0  # images_scale do Docling
    min_width: int = 64  # descarta imagens menores (icones/logos)
    min_height: int = 64
    context_chars: int = 600  # caracteres ao redor da imagem usados como contexto
    # Pacing + resiliencia a TPM (visao estoura tokens/min bem mais rapido que texto):
    min_interval_seconds: float = 0.4  # pausa minima entre chamadas LLM de imagem
    rate_limit_max_retries: int = 8  # tentativas por imagem em 429
    rate_limit_backoff_max: float = 60.0  # teto de espera (s) entre retries
    rate_limit_abort_after: int = 5  # 429 esgotados consecutivos => para o lote


# Formulas e codigo sao enriquecimentos do Docling no harvest de PDF. Os dois rodam o
# mesmo modelo local de visao (CodeFormulaV2, baixado do Hugging Face no primeiro uso) e
# deixam a conversao mais lenta. Markdown nativo nao passa pelo Docling: ja traz formula e
# codigo como texto. Ligar ou desligar muda o texto extraido -- logo os chunk_id das fontes
# recolhidas e os rotulos humanos presos a eles.
class FormulasConfig(BaseModel):
    """Decodifica regioes de formula do PDF em LaTeX (Docling ``do_formula_enrichment``)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


class CodeConfig(BaseModel):
    """Decodifica blocos de codigo do PDF em texto (Docling ``do_code_enrichment``)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


class DomainConfig(BaseModel):
    """Identidade do acervo e few-shots. Lido por extract, connect e garden."""

    model_config = ConfigDict(extra="forbid")

    name: str = "Geral"
    examples_path: Path = Path("config/domain_examples.yaml")

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        name = (v or "").strip()
        if not name:
            raise ValueError("domain.name nao pode ser vazio")
        return name

    @field_validator("examples_path", mode="before")
    @classmethod
    def resolve_examples_path(cls, v: Any) -> Path:
        if v is None or v == "":
            return Path("config/domain_examples.yaml").resolve()
        return Path(v).resolve()


class GardenerConfig(BaseModel):
    min_cluster_size: int = 5
    min_notes_for_moc: int = 3
    # Default ja aponta para o YAML da taxonomia. None = taxonomia nao configurada
    # (TaxonomyLoadError se strict_topics). Nao confundir None com "usar o default".
    topics_path: Path | None = Path("config/moc_topics.yaml")
    # Override de testes; nao e knob do config.yaml (whitelist vem de topics_path).
    allowed_topics: list[str] = Field(default_factory=list)
    strict_topics: bool = True  # rejeitar topic fora das categorias
    # Pipeline hibrido: taxonomia -> cluster por categoria -> grafo -> LLM.
    cluster_within_category: bool = True
    category_label_template: str = "{pilar}: {categoria}"
    # Como a categoria vira vetor (#295): label = so o template; leaves_in_label =
    # template com os topicos-folha anexados; max_leaf = um vetor por folha, a nota
    # vale a melhor folha. O padrao so muda pela regra pre-registrada em
    # evals/preregistration/295-atribuicao-categoria.md.
    category_label_mode: Literal["label", "leaves_in_label", "max_leaf"] = "label"
    # Cosseno minimo para atribuir uma nota a uma categoria (ADR-058). None = sem
    # limiar (toda nota recebe a melhor categoria); abaixo dele a nota vai para o
    # bucket _unassigned, clusterizado livremente (#295).
    assign_min_similarity: float | None = Field(default=None, ge=-1, le=1)
    # Fracao das entradas de uma subsecao do MOC que caem no cluster -> incremental.
    overlap_threshold: float = 0.4
    graph_cohesion_enabled: bool = True
    # Coesao = densidade ponderada 0..1 (2*W_int / (n*(n-1))). 0 = metrica apenas;
    # >0 rejeita MOC novo abaixo dela (o incremental nao e filtrado).
    graph_cohesion_min_ratio: float = Field(default=0.0, ge=0, le=1)
    # Arestas de LLM ainda propostas (#279) contam com esta fracao do peso no grau
    # e na BFS dos hubs, na coesao e no grau interno das entradas (#299). 0 = so o
    # grafo percorrivel. Alcancabilidade e recuperacao nunca usam propostas.
    proposed_edge_factor: float = Field(default=0.5, ge=0, le=1)
    # Avisos do relatorio (garden, garden --hubs, doctor): fracao minima de arestas
    # percorriveis e alcancabilidade minima a 2 saltos das portas de entrada.
    warn_min_traversable_share: float = Field(default=0.5, ge=0, le=1)
    warn_min_reach: float = Field(default=0.5, ge=0, le=1)
    umap_n_neighbors: int | None = None  # None = auto (min(15, n-1))
    hdbscan_min_samples: int | None = None  # None = default HDBSCAN
    # Semente do UMAP (e do KMeans de fallback). Fixa = particao reprodutivel;
    # None = paralelo e nao deterministico (ADR-019, #294).
    random_state: int | None = 42
    # MOCs e hubs sao portas de entrada, nao indices completos (ADR-060, #297).
    # Sinal que escolhe as notas de entrada de cada cluster; o padrao e provisorio
    # ate a medicao pre-registrada (evals/preregistration/297-portas-de-entrada.md).
    entry_selection: Literal[
        "internal_degree", "medoid", "first_in_source", "relevance", "corroboration"
    ] = "internal_degree"
    max_entries_per_moc: int = Field(default=10, ge=1)
    max_entries_per_subsection: int = Field(default=5, ge=1)
    # Um assunto (categoria) com k sub-clusters cabe num MOC so enquanto
    # k * min_entries_per_subtopic <= max_entries_per_moc; acima disso vira MOC
    # de MOCs, um sub-MOC por sub-cluster (#296).
    min_entries_per_subtopic: int = Field(default=3, ge=1)
    # Modelo de cada bucket persistido em cache_path/garden (#300): notas novas
    # entram nos clusters existentes por approximate_predict. Reajusta o bucket
    # quando as notas nunca vistas passam desta fracao das ajustadas (ou --refit).
    model_refit_growth: float = Field(default=0.5, gt=0)
    # Reescreve o resumo quando as entradas crescem esta fracao desde a ultima escrita.
    summary_refresh_growth: float = Field(default=0.5, gt=0)

    @field_validator("topics_path", mode="before")
    @classmethod
    def resolve_topics_path(cls, v: Any) -> Path | None:
        if v is None or v == "":
            return None
        return Path(v).resolve()


class HubMocsConfig(BaseModel):
    """Fallback de `zettel garden --hubs`. Catalogo operacional: config.yaml -> hub_mocs."""

    selection_mode: Literal["percentile", "absolute"] = "percentile"
    hub_percentile: float = 0.90
    top_n_hubs: int = 10
    min_weighted_degree: float = 8.0
    max_hops: int = 2
    max_neighbors: int = 15
    min_neighbors: int = 8
    decay: float = 0.5
    min_neighbor_weight: float = 0.3
    dedup_subset_threshold: float = 0.8


# Fallback dos pesos de aresta (grafo + hubs). Override operacional:
# retrieval.graph_expansion.relation_weights em config.yaml.
# contradicts no topo: embedding nao distingue "apoia" de "contradiz".
DEFAULT_RELATION_WEIGHTS: dict[str, float] = {
    "contradicts": 1.0,
    "extends": 0.9,
    "depends_on": 0.9,
    "supports": 0.8,
    "exemplifies": 0.7,
    "related": 0.5,
    # Convergencia de autoria (fontes diferentes, mesma ideia). Peso BAIXO de
    # proposito: o peso governa travessia, nao importancia. Um clique de N notas
    # quase identicas e valioso para quem escreve ("segundo A, corroborado por
    # B"), e toxico para uma fronteira de recuperacao que busca informacao nova —
    # com peso alto ele consome as vagas de max_neighbors com parafrases.
    # A relacao ganha destaque na renderizacao (Conexoes/backlinks), nao aqui.
    "corroborates": 0.45,
    # Aresta que o autor afirmou no corpo da nota (origin=manual). Nao e um
    # relation_type persistido — e o peso aplicado quando a origem e manual.
    "manual": 0.95,
}


class GraphExpansionConfig(BaseModel):
    """Expansao 1-N saltos sobre note_connections apos a fusao hibrida."""

    enabled: bool = True
    max_hops: int = 1  # 1 salto ja traz o valor do GraphRAG leve
    decay: float = 0.5  # atenuacao do score por salto adicional
    max_neighbors: int = 10  # teto de vizinhos trazidos para o contexto
    relation_weights: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_RELATION_WEIGHTS)
    )


class AskConfig(BaseModel):
    """Comando `zettel ask` — QA sobre o vault."""

    topk: int = 8
    max_context_notes: int = 8  # teto de notas montadas no contexto do LLM
    max_chars_per_note: int = 1500  # truncagem do corpo de cada nota no contexto


class ArticleConfig(BaseModel):
    """Comando `zettel article` — artigo estruturado a partir do vault."""

    topk: int = 20
    max_context_notes: int = 24
    max_chars_per_note: int = 1200
    max_hops: int = 2  # expansao de grafo mais ampla que o ask
    max_sections: int = 8
    max_figures: int = 6
    chars_per_section_draft: int = 2500
    personalities_path: Path = Path("./config/personalities.yaml")
    # Notas reflexivas (Estante, ADR-069) entram no artigo academico? No blog, sempre.
    academic_include_reflective: bool = False
    default_personality: str = "neutral"
    enrich_query_count: int = 6
    max_judge_iterations: int = 3
    judge_min_score: float = 7.0
    writer_temperature: float | None = None  # None = cfg.llm.temperature
    judge_temperature: float = 0.2
    enrich_temperature: float = 0.2


class RelevanceFloorConfig(BaseModel):
    """Piso absoluto alem do RRF (que so ranqueia). Catalogo: config.yaml -> retrieval."""

    enabled: bool = True
    # Cosseno. A medicao de 2026-09-06 (0.70 na escala (1+cos)/2, fora-dominio
    # ~0.67, dentro ~0.80) foi convertida por 2*s-1 (ADR-058), sem remedir.
    min_vector_similarity: float = 0.40
    bm25_hit_bypasses_floor: bool = True
    bm25_bypass_max_rank: int = 5
    # Cosseno. Era 0.15 na escala (1+cos)/2; convertido por 2*s-1 (ADR-058).
    absolute_min_similarity: float = -0.70
    # Fracao dos termos da pergunta que a nota precisa conter para o bypass
    # lexical valer. `bm25_bypass_max_rank` sozinho e um criterio RELATIVO:
    # num pool de 4 notas que casam, "top 5" quer dizer "todas". Cobertura e
    # ABSOLUTA -- mede quanto do que foi perguntado esta de fato na nota.
    # 0.5 medido em 2026-09-09 (ADR-003 addendum); 0.0 restaura o
    # comportamento anterior (so rank).
    bm25_bypass_min_coverage: float = 0.5


class CatalogConfig(BaseModel):
    """Busca de catalogo: quais fontes tratam de um assunto (ADR-047)."""

    model_config = ConfigDict(extra="forbid")

    # Sementes de nota (sinal A) e de resumo (sinal B). Os dois sinais sao
    # fundidos por RRF no nivel do capitulo.
    note_topk: int = 20
    summary_topk: int = 20
    max_sources: int = 10
    max_chapters_per_source: int = 8


# Hosts aceitos no header Host de /mcp. O par sem porta e com ":*" cobre o
# TestClient (Host sem porta) e o proxy (Host com porta). Fora desta lista o
# SDK responde 421. X-Forwarded-Host nao entra.
DEFAULT_MCP_ALLOWED_HOSTS: tuple[str, ...] = (
    "127.0.0.1",
    "127.0.0.1:*",
    "localhost",
    "localhost:*",
    "[::1]",
    "[::1]:*",
)


class WebConfig(BaseModel):
    """Interface web. Catalogo: config.yaml -> web."""

    model_config = ConfigDict(extra="forbid")

    # Jobs encerrados ha mais que isto (e seus eventos) saem do banco na subida
    # do worker (#313). 0 guarda todos. Os runs ficam, como historico.
    job_retention_days: int = Field(default=90, ge=0)
    # Um artigo pausado numa revisao ha mais que isto e liberado (grafo e conexao
    # SQLite) e marcado interrupted (#317). 0 nunca expira.
    article_pause_ttl_hours: float = Field(default=24, ge=0)
    # Allowlist do header Host em /mcp. O padrao e loopback. Na VPS, o dominio
    # que o proxy ja encaminha entra aqui (ADR-073).
    mcp_allowed_hosts: list[str] = Field(default_factory=lambda: list(DEFAULT_MCP_ALLOWED_HOSTS))
    # Cadastro, avaliacao, leitura e nota sem modelo, para o bot. O chat da UI
    # nao olha este interruptor: quem esta logado confirma na tela.
    mcp_allow_write: bool = False
    # Catalogo, busca semantica, pergunta, artigo e nota com modelo, para o bot.
    mcp_allow_paid: bool = False
    # Varre o vault em busca de edições externas (ex.: Syncthing) a cada N segundos
    # e enfileira um job `sync` após a janela de debounce. 0 desliga o watcher.
    auto_sync_interval_seconds: float = Field(default=0.0, ge=0)
    auto_sync_debounce_seconds: float = Field(default=15.0, ge=0)


class SyncConfig(BaseModel):
    """Papel desta instância na sincronização do estado (ADR-075)."""

    model_config = ConfigDict(extra="forbid")

    # hub responde /sync. replica puxa o upstream. autonomo nao tem par.
    # Uma replica nao se promove quando o hub nao responde.
    role: Literal["hub", "replica", "autonomous"] = "autonomous"
    upstream_url: str = ""
    # null usa web.auto_sync_interval_seconds. Padrao 60 s apos o fim de cada ciclo.
    interval_seconds: float | None = Field(default=60.0, ge=0, allow_inf_nan=False)
    # Prazo da reserva de extract, connect, garden e summarize. O mesmo holder renova.
    lease_seconds: float = Field(default=1800.0, gt=0)
    # Ligado, o push leva o markdown e as imagens e a materializacao mescla o disco.
    # Desligado, o Syncthing continua dono dos arquivos.
    carry_note_bodies: bool = False
    # Corpo guardado para sync-manual --undelete. O marcador do delete nao usa este prazo.
    undelete_hours: float = Field(default=24.0, gt=0)


class ObsidianConfig(BaseModel):
    """Vault preparado para o Obsidian pelo init (#345). Catalogo: config.yaml -> obsidian."""

    model_config = ConfigDict(extra="forbid")

    # `zettel init` grava os templates e configura o Templater no vault.
    setup_on_init: bool = True
    # Release do Templater instalado: uma tag ("2.9.1") ou "latest". Baixado uma
    # vez para cache_path/obsidian; sem rede, o init usa o cache ou so avisa.
    templater_version: str = "latest"
    # sha256 esperado por arquivo do release (main.js, manifest.json, styles.css).
    # Vazio nao verifica; o init mostra os hashes do que instalou para fixar aqui.
    templater_sha256: dict[str, str] = Field(default_factory=dict)


class ManuscriptConfig(BaseModel):
    """Exportacao da Mesa (ADR-067). Catalogo: config.yaml -> manuscript."""

    model_config = ConfigDict(extra="forbid")

    # Documento de estilos do DOCX (--reference-doc do Pandoc). Vazio usa o
    # que vem com o app (zettel/resources/manuscript-reference.docx), que ja
    # define o estilo "Complementar" das lacunas.
    docx_reference_path: Path | None = None
    # Valores iniciais do formulario de exportacao (e do CLI sem flag).
    placeholders: bool = True  # marcadores [Complementar] onde falta texto do autor
    quotes: bool = False  # trecho literal (anchor_quote) de cada cartao
    limits: bool = False  # "Ressalva:" com os limites de cada cartao
    appendix: bool = False  # apendice com a nota completa de cada cartao


class LibraryConfig(BaseModel):
    """Estante (ADR-068). Catalogo: config.yaml -> library; vocabulario em rating_path."""

    model_config = ConfigDict(extra="forbid")

    # Generos, criterios e perfis de avaliacao (zettel/library/schema.py). O
    # default e o arquivo do repositorio, nao um caminho relativo ao cwd.
    rating_path: Path = _PACKAGE_DIR.parent / "config" / "library.yaml"
    # Tipos que aparecem na estante. Capítulo de livro é colhido e fica de fora.
    document_types: list[str] = Field(
        default_factory=lambda: [
            "livro",
            "artigo_periodico",
            "artigo_internet",
            "tese",
            "material_curso",
            "relatorio",
            "anais_evento",
        ]
    )
    # Status de um livro criado sem status (pelo harvest ou pela web).
    initial_status: Literal["quero_ler", "lendo", "lido", "abandonado", "relendo"] = "quero_ler"
    # Letra do formato no codigo "0001 - F".
    format_letters: dict[str, str] = Field(
        default_factory=lambda: {"fisico": "F", "digital": "D", "audiolivro": "A"}
    )
    # Pesquisa de livros por ISBN ou titulo e busca de capa (Google Books; a
    # Open Library quando o usuario refaz a busca). Desligada, o cadastro e so o formulario manual.
    online_lookup: bool = True

    @field_validator("rating_path", mode="before")
    @classmethod
    def resolve_rating_path(cls, v: Any) -> Path:
        if v is None or v == "":
            return _PACKAGE_DIR.parent / "config" / "library.yaml"
        return Path(v).resolve()

    @field_validator("format_letters")
    @classmethod
    def letters_for_every_format(cls, v: dict[str, str]) -> dict[str, str]:
        missing = sorted({"fisico", "digital", "audiolivro"} - set(v))
        if missing:
            raise ValueError(f"library.format_letters sem letra para: {missing}")
        return v


class SummarizeConfig(BaseModel):
    """Resumo de capitulo e de fonte (ADR-047). Catalogo: config.yaml -> summarize."""

    model_config = ConfigDict(extra="forbid")

    # Acima deste orcamento o capitulo e resumido por map-reduce (grupos de
    # chunks -> resumos parciais -> um resumo so), em vez de uma chamada unica.
    max_input_chars: int = 60000
    # Alvo de saida por resumo. Alvo do estimador, nao teto do modelo.
    preflight_output_tokens_per_chapter: int = 600
    max_topics: int = 8


class RetrievalConfig(BaseModel):
    """Recuperacao hibrida (vetor + BM25) com fusao RRF e expansao por grafo.

    `mode: vector` preserva o comportamento historico (Chroma puro). `hybrid`
    funde a busca densa do Chroma com o BM25 do FTS5 no state.db.
    """

    mode: Literal["vector", "hybrid"] = "hybrid"
    rrf_k: int = 60  # constante do Reciprocal Rank Fusion (canonica)
    # Termo da pergunta que casa com o Topic Index vira semente EXTRA -- e passa
    # pelo mesmo piso de relevancia. Nunca fura o piso (ver ADR-036).
    topic_index_boost: bool = True
    topic_index_max_seeds: int = 5
    # Sementes das buscas que o autor le na web: Notas "pelo sentido" e a busca
    # da secao da Mesa. linking.topk (5) e o contexto do Prompt 2 do connect;
    # para pesquisar, poucas sementes e muitas vizinhas diluem o resultado.
    browse_topk: int = Field(default=12, ge=1, le=50)
    graph_expansion: GraphExpansionConfig = Field(default_factory=GraphExpansionConfig)
    relevance_floor: RelevanceFloorConfig = Field(default_factory=RelevanceFloorConfig)
    # Piso PROPRIO para resumos de capitulo (ADR-047). Objeto separado de
    # `relevance_floor` porque mede outra distribuicao de texto: um resumo de
    # capitulo e mais longo e difuso que uma nota. Os dois valem 0.40 hoje por
    # coincidencia de duas medicoes independentes, nao por heranca -- mexer em
    # um nao deve mexer no outro.
    #
    # Medido em 2026-09-07 sobre 71 capitulos resumidos
    # (ollama/qwen3-embedding@1024d), na escala (1+cos)/2: fora do dominio no
    # maximo 0.693 (cosseno 0.386), self-match no minimo 0.745 (cosseno 0.490).
    # O piso 0.70 dessa escala virou 0.40 por 2*s-1 (ADR-058), sem remedir.
    # Re-medir com `scripts/probe_relevance_floor.py --collection chapter_summaries`
    # apos qualquer troca de embedding -- o numero nao transfere entre modelos.
    chapter_floor: RelevanceFloorConfig = Field(
        default_factory=lambda: RelevanceFloorConfig(min_vector_similarity=0.40)
    )
    # Piso da busca quando nao ha vetor da pergunta. Provisorio: a medicao
    # do gold set (entrega seguinte) e quem calibra. Nao herda o piso denso.
    novector_floor: RelevanceFloorConfig = Field(
        default_factory=lambda: RelevanceFloorConfig(min_vector_similarity=0.20)
    )
    ask: AskConfig = Field(default_factory=AskConfig)
    article: ArticleConfig = Field(default_factory=ArticleConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)


DecisionSite = Literal["dedupe", "moc_category", "article_judge", "corroborates"]
DECISION_SITES: tuple[DecisionSite, ...] = (
    "dedupe",
    "moc_category",
    "article_judge",
    "corroborates",
)


class DecisionSitesConfig(BaseModel):
    """Modo de cada ponto de decisao. `shadow` grava o veredito do Jev sem agir."""

    model_config = ConfigDict(extra="forbid")

    dedupe: Literal["off", "shadow"] = "off"
    moc_category: Literal["off", "shadow"] = "off"
    article_judge: Literal["off", "shadow"] = "off"
    corroborates: Literal["off", "shadow"] = "off"


class DecisionConfig(BaseModel):
    """Camada de decisao tipada (TypeSafe Jev, ADR-055). Catalogo: config.yaml -> decision.

    Nao e uma fase de LLM: o Jev nao gera texto e nao passa por `get_llm`.
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["typesafe"] = "typesafe"
    # Versao fixa, nunca `jev-latest`: um shadow que troca de modelo no meio
    # mistura duas distribuicoes no mesmo relatorio.
    model: str = "jev-1.13.0"
    base_url: str | None = None
    timeout_s: float = 10.0
    max_retries: int = 2
    # Copias de cada `choice` com a ordem das opcoes rotacionada, na mesma
    # requisicao. O Jev declara vies para a primeira opcao; a media das
    # permutacoes o neutraliza e o desvio entre elas mede a estabilidade.
    order_permutations: int = Field(default=3, ge=1)
    # Idioma das instrucoes e criterios (o conteudo segue em PT-BR). Escolhido
    # pela sonda pre-registrada de #206.
    instructions_language: Literal["en", "pt"] = "en"
    # O LiteLLM nao conhece o modelo; sem isto o custo sairia US$ 0.
    input_price_per_mtok: float = 0.042
    # Pares de fontes diferentes julgados no site `corroborates`: a partir deste
    # cosseno, abaixo E acima de `linking.corroborates_min_similarity`, para que
    # a mesma ideia escrita com outras palavras (falso negativo) apareca (#208).
    # Cosseno. Era 0.75 na escala (1+cos)/2; convertido por 2*s-1 (ADR-058).
    corroborates_band_min: float = 0.50
    sites: DecisionSitesConfig = Field(default_factory=DecisionSitesConfig)


class AppConfig(BaseModel):
    """Schema do pipeline. Fonte operacional: config/config.yaml (load_config).

    Field defaults sao fallback de fabrica (YAML ausente, chave omitida, testes).
    """

    vault_path: Path = Path("./vault")
    inbox_path: Path = Path("./data/inbox")
    chroma_path: Path = Path("./data/chroma")
    state_db_path: Path = Path("./data/state.db")
    cache_path: Path = Path("./data/cache")
    prompts_path: Path = Path("./prompts")

    llm: LLMConfig = Field(default_factory=LLMConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    linking: LinkingConfig = Field(default_factory=LinkingConfig)
    harvest: HarvestConfig = Field(default_factory=HarvestConfig)
    extraction: ExtractionConfig = Field(default_factory=ExtractionConfig)
    literature_review: LiteratureReviewConfig = Field(default_factory=LiteratureReviewConfig)
    images: ImagesConfig = Field(default_factory=ImagesConfig)
    formulas: FormulasConfig = Field(default_factory=FormulasConfig)
    code: CodeConfig = Field(default_factory=CodeConfig)
    domain: DomainConfig = Field(default_factory=DomainConfig)
    gardener: GardenerConfig = Field(default_factory=GardenerConfig)
    hub_mocs: HubMocsConfig = Field(default_factory=HubMocsConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    summarize: SummarizeConfig = Field(default_factory=SummarizeConfig)
    decision: DecisionConfig = Field(default_factory=DecisionConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    sync: SyncConfig = Field(default_factory=SyncConfig)
    obsidian: ObsidianConfig = Field(default_factory=ObsidianConfig)
    manuscript: ManuscriptConfig = Field(default_factory=ManuscriptConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)

    language: str = "pt-BR"
    vault_timezone: str = "America/Sao_Paulo"
    log_level: str = "INFO"
    device: str = "auto"  # auto | cpu | cuda

    @field_validator(
        "vault_path",
        "inbox_path",
        "chroma_path",
        "state_db_path",
        "cache_path",
        "prompts_path",
        mode="before",
    )
    @classmethod
    def resolve_path(cls, v: Any) -> Path:
        return Path(v).resolve()

    @field_validator("vault_timezone")
    @classmethod
    def validate_vault_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as exc:
            msg = f"vault_timezone IANA invalido: {v!r}"
            raise ValueError(msg) from exc
        return v


def config_file_path(path: Path | str | None = None) -> Path:
    """The YAML ``load_config`` reads for ``path`` (the default file when None)."""
    return Path(path).resolve() if path else _DEFAULT_CONFIG_PATH


def env_file_path(path: Path | str | None = None) -> Path:
    """The ``.env`` that ``load_config`` reads for the config at ``path``."""
    return _project_root_for_config(config_file_path(path)) / ".env"


def load_config(path: Path | str | None = None) -> AppConfig:
    """Carrega config/config.yaml (ou ``path``) e valida em AppConfig.

    Contrato YAML-primeiro: cada chave do YAML substitui o Field default;
    chave ausente (ou arquivo faltando) usa o fallback de fabrica. Segredos
    (API keys) vêm de ``.env``, nao do YAML.

    Caminhos relativos no YAML são resolvidos a partir da raiz do repositório
    (pai de ``config/``), não do cwd do processo — o uvicorn/CLI enxergam o
    mesmo ``state.db`` e vault independentemente de onde foram iniciados.
    """
    config_path = config_file_path(path)
    project_root = _project_root_for_config(config_path)

    env_path = env_file_path(config_path)
    if env_path.exists():
        load_dotenv(env_path, override=False)
        logger.info("Variaveis de ambiente carregadas de .env")
    else:
        logger.debug(".env nao encontrado, usando apenas variaveis de ambiente do sistema")

    data: dict[str, Any] = {}

    if config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
            if isinstance(raw, dict):
                data = raw
        logger.info("Configuração carregada de %s", config_path)
    else:
        logger.warning("Arquivo de config não encontrado: %s — usando defaults", config_path)

    if not data:
        return _apply_sync_env(_default_app_config(project_root))

    return _apply_sync_env(AppConfig(**_anchor_relative_paths(data, project_root)))


def _apply_sync_env(cfg: AppConfig) -> AppConfig:
    """Coolify and the local ``.env`` override the sync knobs that differ per machine.

    An empty or absent variable keeps the YAML value. ``config.yaml`` stays the
    committed default (autonomous, no upstream).
    """
    updates: dict[str, Any] = {}
    role = os.environ.get("ZETTEL_SYNC_ROLE", "").strip()
    if role:
        if role not in ("hub", "replica", "autonomous"):
            raise ValueError(
                f"ZETTEL_SYNC_ROLE deve ser hub, replica ou autonomous, obtido {role!r}."
            )
        updates["role"] = role
    upstream = os.environ.get("ZETTEL_SYNC_UPSTREAM_URL", "").strip()
    if upstream:
        updates["upstream_url"] = upstream
    carry = os.environ.get("ZETTEL_SYNC_CARRY_NOTE_BODIES", "").strip()
    if carry:
        updates["carry_note_bodies"] = _env_bool("ZETTEL_SYNC_CARRY_NOTE_BODIES", carry)
    interval_raw = os.environ.get("ZETTEL_SYNC_INTERVAL_SECONDS", "").strip()
    if interval_raw:
        try:
            interval = float(interval_raw)
        except ValueError as exc:
            raise ValueError(
                f"ZETTEL_SYNC_INTERVAL_SECONDS deve ser um numero >= 0, obtido {interval_raw!r}."
            ) from exc
        if not math.isfinite(interval) or interval < 0:
            raise ValueError(
                "ZETTEL_SYNC_INTERVAL_SECONDS deve ser um numero finito >= 0, "
                f"obtido {interval_raw!r}."
            )
        updates["interval_seconds"] = interval
    if not updates:
        return cfg
    return cfg.model_copy(update={"sync": cfg.sync.model_copy(update=updates)})


def _env_bool(name: str, raw: str) -> bool:
    if raw.lower() in ("1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} deve ser true ou false, obtido {raw!r}.")


def llm_phase(cfg: Any, phase: str) -> LLMPhaseConfig:
    """Return the LLM identity for a pipeline/QA/vision consumer.

    ``phase`` must be one of ``LLM_PHASES``. Unknown names raise ``ValueError``
    rather than falling back to another phase.
    """
    if phase not in LLM_PHASES:
        raise ValueError(
            f"Fase LLM desconhecida: {phase!r}. Valores validos: {', '.join(LLM_PHASES)}"
        )
    spec = getattr(cfg.llm, phase)
    if not isinstance(spec, LLMPhaseConfig):
        raise TypeError(f"llm.{phase} deve ser LLMPhaseConfig, obtido {type(spec).__name__}")
    return spec


def effective_temperature(cfg: Any, spec: LLMPhaseConfig) -> float:
    """Resolve the sampling temperature for a phase: its own override, else the global default."""
    return cfg.llm.temperature if spec.temperature is None else spec.temperature


# Models whose API rejects or ignores temperature/top_p/top_k: the client sends
# none, and the cache key must not depend on a knob that never reaches the wire.
# Anthropic: Haiku 5.5, Sonnet 5.x, Opus 5.x, Opus 4.7/4.8, Fable, Mythos (dated
# snapshots keep the prefix). Gemini: every 3.x and later model.
ANTHROPIC_NO_SAMPLING_PREFIXES = (
    "claude-haiku-5-5",
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-fable-",
    "claude-mythos-",
)
_GEMINI_MAJOR_RE = re.compile(r"gemini-(\d+)")


def anthropic_omits_sampling(model: str) -> bool:
    """True when the Anthropic model rejects sampling params and budget_tokens."""
    name = (model or "").strip().casefold()
    return any(name.startswith(prefix) for prefix in ANTHROPIC_NO_SAMPLING_PREFIXES)


def gemini_omits_sampling(model: str) -> bool:
    """True for Gemini 3 and later, which ignore and will reject sampling params."""
    match = _GEMINI_MAJOR_RE.search((model or "").strip().casefold())
    return bool(match) and int(match.group(1)) >= 3


def omits_sampling(provider: str, model: str) -> bool:
    """True when ``get_llm`` sends no temperature/top_p for this provider + model."""
    name = (provider or "").strip().lower()
    if name == "anthropic":
        return anthropic_omits_sampling(model)
    if name == "gemini":
        return gemini_omits_sampling(model)
    return False


def checksum_sampling(
    cfg: Any, spec: LLMPhaseConfig, temperature: float | None = None
) -> tuple[float | None, float | None]:
    """``(temperature, top_p)`` for an LLM cache key; ``(None, None)`` when none is sent."""
    if omits_sampling(spec.provider, spec.model):
        return None, None
    temp = effective_temperature(cfg, spec) if temperature is None else temperature
    return temp, cfg.llm.top_p


def thinking_checksum_token(thinking: ThinkingValue) -> str:
    """Canonical cache-key fragment for ``llm.<phase>.thinking``.

    ``None`` is empty so callers that omit the checksum field stay aligned
    with a phase that left thinking at the vendor default.
    """
    if thinking is None:
        return ""
    if thinking is True:
        return "true"
    if thinking is False:
        return "false"
    return str(thinking)


def setup_logging(level: str = "INFO") -> None:
    """Configure root logger with RichHandler.

    Uses stderr so log messages flow correctly alongside Rich console.status() spinners.
    Quiets noisy HTTP client loggers so pipeline progress (X/Y) stays readable.
    """
    from rich.console import Console
    from rich.logging import RichHandler

    handler = RichHandler(
        console=Console(stderr=True),
        show_time=True,
        show_path=False,
        markup=False,
    )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(message)s",
        datefmt="%H:%M:%S",
        handlers=[handler],
    )
    # httpx/OpenAI emit one INFO line per request ("HTTP Request: POST ... 200 OK"),
    # which drowns the harvest progress when embedding hundreds of chunks.
    for noisy in (
        "httpx",
        "httpcore",
        "openai",
        "openai._base_client",
        "urllib3",
        "google_genai",
        "google.generativeai",
        "google.ai.generativelanguage",
        "langchain_google_genai",
        "grpc",
        "grpc._cython",
        "grpc._cython.cygrpc",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def detect_device(preference: str = "auto") -> str:
    """Detect the best available compute device.

    Args:
        preference: "auto" (detect), "cpu" (force CPU), "cuda" (force GPU).

    Returns:
        "cuda" if a GPU is available and selected, otherwise "cpu".
    """
    if preference == "cpu":
        logger.info("Dispositivo: CPU (forcado via config)")
        return "cpu"

    if preference == "cuda":
        if _cuda_available():
            logger.info("Dispositivo: CUDA (forcado via config) — %s", _gpu_name())
            return "cuda"
        logger.warning("CUDA solicitado mas nao disponivel. Usando CPU.")
        return "cpu"

    # auto
    if _cuda_available():
        logger.info("GPU detectada: %s — usando CUDA", _gpu_name())
        return "cuda"

    logger.info("Nenhuma GPU detectada. Usando CPU.")
    return "cpu"


def _cuda_available() -> bool:
    """Check if CUDA-capable GPU is available via PyTorch."""
    try:
        import torch

        return torch.cuda.is_available()
    except ImportError:
        return False


def _gpu_name() -> str:
    """Return the name of the current CUDA device."""
    try:
        import torch

        if torch.cuda.is_available():
            return torch.cuda.get_device_name(0)
    except Exception:
        pass
    return "desconhecida"


def get_gpu_info() -> dict[str, Any]:
    """Return detailed GPU information for diagnostics."""
    info: dict[str, Any] = {"available": False}
    try:
        import torch

        info["torch_version"] = torch.__version__
        info["cuda_built"] = torch.cuda.is_available()
        if torch.cuda.is_available():
            info["available"] = True
            info["device_name"] = torch.cuda.get_device_name(0)
            info["device_count"] = torch.cuda.device_count()
            mem = torch.cuda.get_device_properties(0).total_memory
            info["vram_gb"] = round(mem / (1024**3), 1)
            info["cuda_version"] = torch.version.cuda or "N/A"
    except ImportError:
        info["torch_version"] = "nao instalado"
    return info
