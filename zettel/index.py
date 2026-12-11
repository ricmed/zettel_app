"""ChromaDB index management — collections, embeddings, queries."""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings

from zettel.config import AppConfig
from zettel.similarity import HNSW_SPACE, cosine_from_distance

logger = logging.getLogger(__name__)


def _as_floats(vector: Any) -> list[float]:
    return [float(x) for x in vector]


# Collection names
COL_SOURCES = "sources"
COL_CHUNKS = "chunks"
COL_PERMANENT = "permanent_notes"
# There is no MOC collection (#301): nothing ever queried it, as with the
# extinct `literature_notes`; MOCs live in the vault and in SQLite.
# Resumos de capitulo (ADR-047). Leitor nomeado: zettel/catalog.py -- a colecao
# nasce com consumidor, ao contrario da extinta `literature_notes`.
COL_CHAPTER_SUMMARIES = "chapter_summaries"

_ALL_COLLECTIONS = [COL_SOURCES, COL_CHUNKS, COL_PERMANENT, COL_CHAPTER_SUMMARIES]

_DEFAULT_OLLAMA_URL = "http://localhost:11434"
_GEMINI_KEY_ENVS = ("GOOGLE_API_KEY", "GEMINI_API_KEY")
# Same set google-genai retries when given retry options (it gets none from LangChain).
_GEMINI_TRANSIENT_CODES = frozenset({408, 429, 500, 502, 503, 504})


def _normalize_ollama_base_url(url: str | None) -> str:
    """Native Ollama host (no /v1). Strips legacy OpenAI-compatible suffix."""
    base = (url or _DEFAULT_OLLAMA_URL).rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return base or _DEFAULT_OLLAMA_URL


def _gemini_api_key() -> str | None:
    return next((os.environ[k] for k in _GEMINI_KEY_ENVS if os.environ.get(k)), None)


class _LangChainChromaEF:
    """Adapt a LangChain ``Embeddings`` client to Chroma's EmbeddingFunction protocol.

    Documents go through ``embed_documents`` and queries through ``embed_query``:
    Chroma calls ``embed_query`` on ``collection.query``, which is what lets an
    asymmetric model (Gemini's ``RETRIEVAL_QUERY`` task type) embed the question
    differently from the stored text. With ``normalize`` every vector leaves with
    unit L2 norm -- the relevance floor's ``1 - distance/2`` cosine conversion is
    only valid on unit vectors, and some models (Gemini below 3072d) do not
    return them.

    A call that fails with an error ``_is_transient`` accepts (rate limit, 5xx)
    is retried with exponential backoff: one 429 late in a long run must not
    abort it. Anything else propagates on the first attempt.

    Subclasses define ``name()`` (the key Chroma persists to rebuild the EF) and
    ``_client(config)``, which builds the LangChain client from ``get_config()``.
    """

    normalize = False
    retry_attempts = 6  # including the first call
    retry_initial_wait = 1.0  # seconds; doubles per attempt, capped at retry_max_wait
    retry_max_wait = 60.0
    retry_jitter = 1.0

    def __init__(self, embeddings: Any, *, model: str, dimensions: int | None = None, **extra: Any):
        self._emb = embeddings
        self.model_name = model
        self.dimensions = dimensions
        self._extra = extra

    def _vectors(self, vectors: list[list[float]]) -> list[Any]:
        import numpy as np

        out = [np.asarray(v, dtype=np.float32) for v in vectors]
        if self.normalize:
            out = [v / n if (n := float(np.linalg.norm(v))) else v for v in out]
        return out

    @staticmethod
    def _is_transient(exc: BaseException) -> bool:
        return False

    def _with_retry(self, fn: Callable[..., Any], *args: Any) -> Any:
        import tenacity

        def _log_retry(state: tenacity.RetryCallState) -> None:
            logger.warning(
                "Embedding %s: erro transitorio (%s); tentativa %d/%d em %.1fs",
                self.name(),
                state.outcome.exception() if state.outcome else "?",
                state.attempt_number + 1,
                self.retry_attempts,
                state.next_action.sleep if state.next_action else 0.0,
            )

        retrying = tenacity.Retrying(
            stop=tenacity.stop_after_attempt(self.retry_attempts),
            wait=tenacity.wait_exponential_jitter(
                initial=self.retry_initial_wait,
                max=self.retry_max_wait,
                jitter=self.retry_jitter,
            ),
            retry=tenacity.retry_if_exception(self._is_transient),
            before_sleep=_log_retry,
            reraise=True,
        )
        return retrying(fn, *args)

    def __call__(self, input: Any) -> Any:
        if not input:
            return []
        return self._vectors(self._with_retry(self._emb.embed_documents, list(input)))

    def embed_query(self, input: Any) -> Any:
        if not input:
            return []
        return self._vectors([self._with_retry(self._emb.embed_query, t) for t in input])

    def embed_queries(self, input: Any) -> Any:
        """Query-side vectors of many texts. One request per text unless overridden."""
        return self.embed_query(input)

    def is_legacy(self) -> bool:
        return False

    def get_config(self) -> dict[str, Any]:
        return {"model": self.model_name, "dimensions": self.dimensions, **self._extra}

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> _LangChainChromaEF:
        cls.validate_config(config)
        return cls._client(config)

    @classmethod
    def _client(cls, config: dict[str, Any]) -> _LangChainChromaEF:
        raise NotImplementedError

    def validate_config_update(
        self, old_config: dict[str, Any], new_config: dict[str, Any]
    ) -> None:
        if "model" in new_config and new_config["model"] != old_config.get("model"):
            raise ValueError(
                f"O modelo de embedding {self.name()} nao pode ser alterado apos a colecao "
                f"ser criada."
            )

    @staticmethod
    def validate_config(config: dict[str, Any]) -> None:
        if not config.get("model"):
            raise ValueError("config de embedding exige 'model'")

    def default_space(self) -> str:
        return "cosine"

    def supported_spaces(self) -> list[str]:
        return ["cosine", "l2", "ip"]


class _OllamaChromaEF(_LangChainChromaEF):
    """``langchain_ollama.OllamaEmbeddings`` (symmetric model: query == document side)."""

    @staticmethod
    def name() -> str:
        return "ollama"

    @classmethod
    def _client(cls, config: dict[str, Any]) -> _OllamaChromaEF:
        try:
            from langchain_ollama import OllamaEmbeddings
        except ImportError as e:
            raise RuntimeError(
                "Provider ollama exige langchain-ollama (instale com: uv add langchain-ollama)."
            ) from e

        base_url = _normalize_ollama_base_url(config.get("base_url"))
        dims = _parse_dimensions(config.get("dimensions"))
        kwargs: dict[str, Any] = {"model": config["model"], "base_url": base_url}
        if dims is not None:
            kwargs["dimensions"] = dims
        return cls(
            OllamaEmbeddings(**kwargs), model=config["model"], dimensions=dims, base_url=base_url
        )


class _GeminiChromaEF(_LangChainChromaEF):
    """Gemini embeddings in a child process (asymmetric, normalized).

    The API key is read from the environment and never enters ``get_config``,
    which Chroma persists to disk. The child does not open Chroma.
    """

    normalize = True

    @staticmethod
    def name() -> str:
        return "zettel_gemini"

    @staticmethod
    def _is_transient(exc: BaseException) -> bool:
        """True for a rate limit / server error anywhere in the exception chain.

        LangChain wraps the SDK's ``APIError`` in ``GoogleGenerativeAIError``,
        so the status code is on ``__cause__``, not on ``exc`` itself. The child
        process reports the same codes as :class:`WorkerStatus`.
        """
        from google.genai.errors import APIError

        from zettel.embedding_worker import WorkerStatus

        seen: BaseException | None = exc
        while seen is not None:
            if isinstance(seen, WorkerStatus) and seen.code in _GEMINI_TRANSIENT_CODES:
                return True
            if isinstance(seen, APIError) and seen.code in _GEMINI_TRANSIENT_CODES:
                return True
            seen = seen.__cause__
        return False

    def embed_queries(self, input: Any) -> Any:
        """Query-side vectors in batches of 100: the same ``RETRIEVAL_QUERY`` config
        ``embed_query`` sends, so each vector equals the one-text call."""
        if not input:
            return []

        def batch(texts: list[str]) -> list[list[float]]:
            return self._emb.embed_documents(texts, task_type="RETRIEVAL_QUERY")

        return self._vectors(self._with_retry(batch, list(input)))

    @classmethod
    def _client(cls, config: dict[str, Any]) -> _GeminiChromaEF:
        from zettel import embedding_worker

        dims = _parse_dimensions(config.get("dimensions"))
        return cls(
            embedding_worker.gemini_embeddings(config["model"], dims),
            model=config["model"],
            dimensions=dims,
        )


def _register_chroma_efs() -> None:
    """Register the adapters so Chroma can reconstruct collections by EF name."""
    from chromadb.utils.embedding_functions import register_embedding_function

    for ef in (_OllamaChromaEF, _GeminiChromaEF):
        try:
            register_embedding_function(ef)
        except Exception as e:
            logger.debug("Nao foi possivel registrar EF %s no Chroma: %s", ef.name(), e)


_register_chroma_efs()


class EmbeddingSpaceMismatch(Exception):
    """Raised when config embedding provider/model/dims differs from Chroma metadata."""

    def __init__(
        self,
        stored_provider: str | None,
        stored_model: str | None,
        current_provider: str,
        current_model: str,
        stored_dimensions: int | None = None,
        current_dimensions: int | None = None,
    ):
        self.stored_provider = stored_provider
        self.stored_model = stored_model
        self.stored_dimensions = stored_dimensions
        self.current_provider = current_provider
        self.current_model = current_model
        self.current_dimensions = current_dimensions
        stored = _format_space_id(stored_provider, stored_model, stored_dimensions)
        current = _format_space_id(current_provider, current_model, current_dimensions)
        super().__init__(
            f"Espaco vetorial incompativel: Chroma tem {stored}, config pede {current}. "
            f"Rode 'zettel reindex --force' (ou confirme o reprocessamento)."
        )


def _format_space_id(
    provider: str | None,
    model: str | None,
    dimensions: int | None,
) -> str:
    base = f"{provider}/{model}"
    if dimensions is not None:
        return f"{base}@{dimensions}d"
    return base


def _parse_dimensions(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def embedding_identity_conflict(
    identities: list[tuple[str, str, int]],
    *,
    provider: str,
    model: str,
    dimensions: int | None,
) -> str | None:
    """Text for the doctor when SQLite holds a different embedding identity.

    Empty storage is not a conflict. ``dimensions is None`` means the config
    does not pin a width, so only provider and model are compared.
    """
    bad: list[str] = []
    for stored_provider, stored_model, stored_dimensions in identities:
        width_ok = dimensions is None or int(stored_dimensions) == int(dimensions)
        if stored_provider != provider or stored_model != model or not width_ok:
            bad.append(f"{stored_provider}/{stored_model}@{stored_dimensions}d")
    if not bad:
        return None
    current = f"{provider}/{model}"
    if dimensions is not None:
        current = f"{current}@{dimensions}d"
    return f"SQLite={', '.join(bad)} -> config={current}"


def peek_stored_embedding_identity(
    chroma_path: Path,
) -> tuple[str | None, str | None, int | None]:
    """Read embedding provider/model/dimensions markers from an existing Chroma store.

    Returns ``(None, None, None)`` when the path is missing, empty, or collections
    have no markers yet (fresh / legacy store). The client is closed before
    return: Chroma keeps its ``System`` until ``close()``.
    """
    if not chroma_path.exists():
        return None, None, None
    try:
        client = chromadb.PersistentClient(
            path=str(chroma_path),
            settings=Settings(anonymized_telemetry=False),
        )
    except Exception as e:
        logger.debug("Nao foi possivel abrir Chroma em %s: %s", chroma_path, e)
        return None, None, None
    try:
        return _identity_from_client(client)
    finally:
        # No __del__: dropping the client leaves the process-wide System alive.
        client.close()


def _release_freed_pages() -> None:
    """Ask glibc to return arenas freed by ``client.close()``.

    The configured-store probe left ``SharedSystemClient`` empty and raised RSS
    once (about 115 MiB to 220 MiB, then flat). Those pages were already free.
    ``malloc_trim`` is optional: a libc without the symbol must not fail
    ``close()``, which has already released the Chroma client. There is no
    ``gc.collect()`` here. The bindings are dropped by ``client.close()``, and
    a full collection would scan the process on every MCP search.
    """
    import sys

    if sys.platform == "win32":
        return
    import ctypes

    try:
        libc = ctypes.CDLL("libc.so.6")
    except OSError:
        return
    trim = getattr(libc, "malloc_trim", None)
    if trim is None:
        return
    try:
        trim(0)
    except (AttributeError, OSError):
        return


def _identity_from_client(client: Any) -> tuple[str | None, str | None, int | None]:
    for name in (COL_PERMANENT, COL_CHUNKS, COL_SOURCES, COL_CHAPTER_SUMMARIES):
        try:
            col = client.get_collection(name)
        except Exception:
            continue
        meta = col.metadata or {}
        provider = meta.get("embedding_provider")
        model = meta.get("embedding_model")
        dims = _parse_dimensions(meta.get("embedding_dimensions"))
        if provider is not None or model is not None or dims is not None:
            return (
                str(provider) if provider is not None else None,
                str(model) if model is not None else None,
                dims,
            )
    return None, None, None


def index_kwargs(cfg: AppConfig, *, reset_mismatched: bool = False) -> dict[str, Any]:
    """Translate an ``AppConfig`` into the keyword arguments of ``VectorIndex``.

    This is the **only** place in the project that knows how config maps onto the
    index constructor. It exists because the mapping used to be copy-pasted into
    every entry point (the CLI's composition root and the web worker), and the two
    copies drifted: the web one silently omitted ``embedding.dimensions``, so a
    dimension-reducing model (e.g. ``text-embedding-3-large`` at 1024d) produced
    full-width vectors in jobs submitted through the web UI and reduced ones
    through the CLI — two incompatible spaces in the same Chroma store.

    Args:
        cfg: the loaded application config.
        reset_mismatched: drop and recreate collections whose stored embedding
            identity differs from ``cfg``, instead of raising
            ``EmbeddingSpaceMismatch``. Only a caller that is about to repopulate
            the store (``zettel reindex --force``) may pass True.

    Returns:
        Keyword arguments ready for ``VectorIndex(**index_kwargs(cfg))``.
    """
    return {
        "chroma_path": cfg.chroma_path,
        "embedding_provider": cfg.embedding.provider,
        "embedding_model": cfg.embedding.model,
        "device": cfg.device,
        "allow_fallback": cfg.embedding.allow_fallback,
        "base_url": cfg.embedding.base_url,
        "dimensions": cfg.embedding.dimensions,
        "reset_mismatched": reset_mismatched,
    }


class VectorIndex:
    """Manages ChromaDB collections for the Zettelkasten pipeline."""

    def __init__(
        self,
        chroma_path: Path,
        embedding_provider: str = "openai",
        embedding_model: str = "text-embedding-3-small",
        device: str = "auto",
        allow_fallback: bool = False,
        base_url: str | None = None,
        dimensions: int | None = None,
        reset_mismatched: bool = False,
    ):
        self.chroma_path = chroma_path
        self.chroma_path.mkdir(parents=True, exist_ok=True)
        self.device = device
        self.embedding_provider = embedding_provider
        self.embedding_model = embedding_model
        self.dimensions = int(dimensions) if dimensions is not None else None
        self.allow_fallback = allow_fallback
        self.base_url = base_url
        self.reset_mismatched = reset_mismatched

        self.client = chromadb.PersistentClient(
            path=str(chroma_path),
            settings=Settings(anonymized_telemetry=False),
        )
        try:
            self._open_collections(embedding_provider, embedding_model)
        except BaseException:
            try:
                self.close()
            except Exception:
                logger.debug("Nao fechou o cliente apos falha na abertura", exc_info=True)
            raise

    def _open_collections(self, embedding_provider: str, embedding_model: str) -> None:
        """Finish opening after the client exists. The caller closes on failure."""
        self.embedding_fn = self._build_embedding_fn(embedding_provider, embedding_model)
        # SQLite copy of every vector (ADR-005). None until ``attach_state``.
        self._state = None
        # Vectors computed ahead by ``prime_query_embeddings``, keyed by text.
        self._query_vectors: dict[str, list[float]] = {}
        self._document_vectors: dict[str, list[float]] = {}

        stored = self.get_stored_embedding_identity()
        if not self.embedding_space_matches(stored):
            if self.reset_mismatched:
                logger.warning(
                    "Resetando colecoes Chroma por troca de embedding: %s -> %s",
                    _format_space_id(stored[0], stored[1], stored[2]),
                    _format_space_id(
                        self.embedding_provider,
                        self.embedding_model,
                        self.dimensions,
                    ),
                )
                self._delete_all_collections()
            else:
                raise EmbeddingSpaceMismatch(
                    stored[0],
                    stored[1],
                    self.embedding_provider,
                    self.embedding_model,
                    stored_dimensions=stored[2],
                    current_dimensions=self.dimensions,
                )

        self._ensure_collections()

    def close(self) -> None:
        """Release the PersistentClient so chroma.sqlite3 can be VACUUMed or deleted on Windows.

        Dropping the reference is not enough: Chroma caches one ``System`` per path
        for the whole process and keeps its SQLite connection open until the last
        client calls ``close()``.
        """
        if self.client is not None:
            self.client.close()
        self.sources = None  # type: ignore[assignment]
        self.chunks = None  # type: ignore[assignment]
        self.permanent = None  # type: ignore[assignment]
        self.chapter_summaries = None  # type: ignore[assignment]
        self.client = None  # type: ignore[assignment]
        self.embedding_fn = None  # type: ignore[assignment]
        self._log_remaining_systems()
        _release_freed_pages()

    def _log_remaining_systems(self) -> None:
        """How many Chroma systems this process still holds after ``close()``."""
        try:
            from chromadb.api.shared_system_client import SharedSystemClient
        except ImportError:
            return
        remaining = len(SharedSystemClient._identifier_to_system)
        logger.debug("Chroma depois de close(): %d sistema(s) ainda no processo", remaining)

    def vacuum(self) -> Path | None:
        """VACUUM ``chroma.sqlite3`` after closing the client. Returns DB path or None.

        Reclaims free pages in Chroma's SQLite metadata store. HNSW segment
        directories on disk are not rebuilt (would need external tooling).
        Safe for logical content — does not delete remaining embeddings.
        """
        import gc
        import sqlite3

        self.close()
        gc.collect()
        db_path = self.chroma_path / "chroma.sqlite3"
        if not db_path.exists():
            return None
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()
        logger.info("Chroma VACUUM concluido: %s", db_path)
        return db_path

    def _build_embedding_fn(self, provider: str, model: str) -> Any:
        """Build the embedding function, failing fast unless allow_fallback is set.

        Silent fallback to ChromaDB's default (384-dim MiniLM) would mix incompatible
        vector spaces, so by default a missing key / unknown provider raises instead.
        """
        builder = _EF_BUILDERS.get(provider)
        try:
            if builder is not None:
                return builder(self, model)
            if not self.allow_fallback:
                raise ValueError(
                    f"Embedding provider desconhecido: '{provider}'. "
                    f"Use {', '.join(repr(p) for p in _EF_BUILDERS)}, "
                    f"ou ajuste embedding.allow_fallback: true para usar o default "
                    f"do ChromaDB."
                )
            logger.warning(
                "Embedding provider '%s' desconhecido, usando default do ChromaDB",
                provider,
            )
            return None
        except ImportError as e:
            if not self.allow_fallback:
                raise
            logger.warning(
                "Embedding function indisponivel (%s). Colecoes usarao default do ChromaDB.",
                e,
            )
            return None

    def _require_api_key(self, api_key: str | None, message: str) -> None:
        if not api_key and not self.allow_fallback:
            raise RuntimeError(
                f"{message} Para usar o embedding local padrao do ChromaDB, ajuste "
                "embedding.allow_fallback: true no config.yaml."
            )

    def _build_openai_ef(self, model: str) -> Any:
        from chromadb.utils.embedding_functions import OpenAIEmbeddingFunction

        api_key = os.environ.get("CHROMA_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        self._require_api_key(
            api_key, "Sem API key para embeddings OpenAI (defina OPENAI_API_KEY)."
        )
        kwargs: dict[str, Any] = {"model_name": model, "api_key": api_key}
        if self.base_url:
            kwargs["api_base"] = self.base_url
        if self.dimensions is not None:
            kwargs["dimensions"] = self.dimensions
        return OpenAIEmbeddingFunction(**kwargs)

    def _build_sentence_transformers_ef(self, model: str) -> Any:
        from chromadb.utils.embedding_functions import (
            SentenceTransformerEmbeddingFunction,
        )

        from zettel.config import detect_device

        device = detect_device(self.device)
        logger.info("SentenceTransformers usando dispositivo: %s", device.upper())
        if self.dimensions is not None:
            logger.warning(
                "embedding.dimensions=%s ignorado para sentence-transformers "
                "(suportado em openai, ollama e gemini)",
                self.dimensions,
            )
        return SentenceTransformerEmbeddingFunction(model_name=model, device=device)

    def _build_ollama_ef(self, model: str) -> Any:
        ef = _OllamaChromaEF.build_from_config(
            {"model": model, "dimensions": self.dimensions, "base_url": self.base_url}
        )
        logger.info(
            "Ollama embeddings (langchain_ollama) em %s (modelo=%s dims=%s)",
            ef.get_config()["base_url"],
            model,
            self.dimensions,
        )
        return ef

    def _build_gemini_ef(self, model: str) -> Any:
        api_key = _gemini_api_key()
        self._require_api_key(
            api_key,
            f"Sem API key para embeddings Gemini (defina {' ou '.join(_GEMINI_KEY_ENVS)}).",
        )
        if not api_key:
            return None
        if self.base_url:
            logger.warning("embedding.base_url=%s ignorado para gemini", self.base_url)
        logger.info("Gemini embeddings (modelo=%s dims=%s)", model, self.dimensions)
        return _GeminiChromaEF.build_from_config({"model": model, "dimensions": self.dimensions})

    def _collection_metadata(self) -> dict[str, Any]:
        """Provider marker stored on each collection to detect embedding-space drift."""
        meta: dict[str, Any] = {
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
        }
        if self.dimensions is not None:
            meta["embedding_dimensions"] = int(self.dimensions)
        return meta

    def get_stored_embedding_identity(
        self,
    ) -> tuple[str | None, str | None, int | None]:
        """Return ``(provider, model, dimensions)`` markers from existing collections."""
        return _identity_from_client(self.client)

    def embedding_space_matches(
        self,
        stored: tuple[str | None, str | None, int | None] | None = None,
    ) -> bool:
        """True when there is no stored marker, or it equals the current space."""
        if stored is None:
            stored = self.get_stored_embedding_identity()
        sp, sm, sd = stored
        if sp is None and sm is None and sd is None:
            return True
        return (
            sp == self.embedding_provider and sm == self.embedding_model and sd == self.dimensions
        )

    def _delete_all_collections(self) -> None:
        for name in _ALL_COLLECTIONS:
            with contextlib.suppress(Exception):
                self.client.delete_collection(name)

    def _get_or_create(self, name: str, **kwargs: Any) -> Any:
        """Get or create a collection.

        Refuses to silently drop data on an embedding-function conflict: the Chroma
        store is a rebuildable cache, so the fix is `zettel reindex --force`, not an
        automatic delete.
        """
        # Proactive metadata check (covers cases where Chroma does not raise EF conflict).
        try:
            existing = self.client.get_collection(name)
            meta = existing.metadata or {}
            sp, sm = meta.get("embedding_provider"), meta.get("embedding_model")
            sd = _parse_dimensions(meta.get("embedding_dimensions"))
            if (sp is not None or sm is not None or sd is not None) and (
                sp != self.embedding_provider or sm != self.embedding_model or sd != self.dimensions
            ):
                raise EmbeddingSpaceMismatch(
                    str(sp) if sp is not None else None,
                    str(sm) if sm is not None else None,
                    self.embedding_provider,
                    self.embedding_model,
                    stored_dimensions=sd,
                    current_dimensions=self.dimensions,
                )
        except EmbeddingSpaceMismatch:
            raise
        except Exception:
            pass

        try:
            return self.client.get_or_create_collection(name, **kwargs)
        except ValueError as e:
            if "Embedding function conflict" in str(e):
                raise RuntimeError(
                    f"Conflito de embedding na colecao '{name}': o provider/modelo atual "
                    f"difere do que gerou os vetores existentes. O ChromaDB e reconstruivel "
                    f"a partir do SQLite -- rode 'zettel reindex --force' para regerar os "
                    f"vetores com o embedding atual."
                ) from e
            raise

    def _collection_kwargs(self) -> dict[str, Any]:
        """Metadata plus an explicit HNSW space.

        The embedding adapter's ``default_space`` is cosine, but a collection
        created without ``configuration`` follows Chroma's own default (``l2``)
        when no adapter is attached. Declaring the space here is what makes
        ``distance_space`` and the config thresholds the same number.
        """
        kwargs: dict[str, Any] = {
            "metadata": self._collection_metadata(),
            "configuration": {"hnsw": {"space": HNSW_SPACE}},
        }
        if self.embedding_fn:
            kwargs["embedding_function"] = self.embedding_fn
        return kwargs

    @property
    def distance_space(self) -> str:
        """HNSW space of ``permanent_notes``.

        Other collections can differ after ``reindex --force --collection``.
        Query results carry ``distance_space`` for the collection that produced
        the distance; use that value to convert.
        """
        return self.collection_space(self.permanent)

    def collection_space(self, collection: Any) -> str:
        """HNSW space reported by one Chroma collection (``cosine`` or ``l2``).

        Reads the raw ``configuration_json``: ``Collection.configuration`` rebuilds
        the embedding function on every access (a Gemini client and three SSL
        contexts, ~90 ms), and this runs once per query hit (#369).
        """
        config = getattr(collection, "configuration_json", None) or {}
        hnsw = config.get("hnsw") or {}
        space = hnsw.get("space")
        name = getattr(collection, "name", None) or "chroma"
        if space not in ("cosine", "l2"):
            raise RuntimeError(f"Colecao {name} sem espaco hnsw conhecido (obtido: {space!r}).")
        return str(space)

    def _stamp_distance(self, entry: dict[str, Any], collection: Any, distance: float) -> None:
        entry["distance"] = distance
        entry["distance_space"] = self.collection_space(collection)

    def to_cosine(self, distance: float) -> float:
        """Cosine similarity for a ``permanent_notes`` distance."""
        return cosine_from_distance(distance, self.distance_space)

    def _warn_if_distance_space_drifted(self) -> None:
        drifted: list[str] = []
        for name, collection in (
            (COL_SOURCES, self.sources),
            (COL_CHUNKS, self.chunks),
            (COL_PERMANENT, self.permanent),
            (COL_CHAPTER_SUMMARIES, self.chapter_summaries),
        ):
            if self.collection_space(collection) != HNSW_SPACE:
                drifted.append(f"{name}={self.collection_space(collection)}")
        if not drifted:
            return
        logger.warning(
            "Colecoes Chroma fora do espaco %s: %s. Os limiares de similaridade "
            "significam cosseno. Rode `zettel reindex --force --collection <nome>` "
            "em cada uma.",
            HNSW_SPACE,
            ", ".join(drifted),
        )

    def _ensure_collections(self) -> None:
        kwargs = self._collection_kwargs()

        self.sources = self._get_or_create(COL_SOURCES, **kwargs)
        self.chunks = self._get_or_create(COL_CHUNKS, **kwargs)
        self.permanent = self._get_or_create(COL_PERMANENT, **kwargs)
        self.chapter_summaries = self._get_or_create(COL_CHAPTER_SUMMARIES, **kwargs)
        self._warn_if_distance_space_drifted()
        logger.debug("Coleções ChromaDB prontas")

    def reset_collection(self, name: str) -> Any:
        """Delete and recreate a collection (used by `reindex --force`)."""
        with contextlib.suppress(Exception):
            self.client.delete_collection(name)
        kwargs = self._collection_kwargs()
        col = self.client.get_or_create_collection(name, **kwargs)
        # Refresh the cached handle so subsequent upserts hit the new collection.
        attr = {
            COL_SOURCES: "sources",
            COL_CHUNKS: "chunks",
            COL_PERMANENT: "permanent",
            COL_CHAPTER_SUMMARIES: "chapter_summaries",
        }.get(name)
        if attr:
            setattr(self, attr, col)
        return col

    # ── Stored vectors (SQLite) ────────────────────────────────────────

    def attach_state(self, db: Any) -> None:
        """Keep a copy of every vector in this ``StateDB`` (table ``embeddings``)."""
        self._state = db

    def pull_embeddings_into_state(self, collection_name: str) -> int:
        """Copy vectors Chroma already has into SQLite. Does not call the provider.

        Rows already stored are left as they are. Used by ``run_reindex`` before
        a collection reset, so ``--force`` can rebuild without re-embedding.
        """
        if self._state is None:
            return 0
        collection = self._named_collection(collection_name)
        data = collection.get(include=["embeddings", "documents"])
        ids = list(data.get("ids") or [])
        raw_embeddings = data.get("embeddings")
        raw_documents = data.get("documents")
        embeddings = [] if raw_embeddings is None else list(raw_embeddings)
        documents = [] if raw_documents is None else list(raw_documents)
        copied = 0
        for index, item_id in enumerate(ids):
            if self._state.get_embedding(collection_name, item_id):
                continue
            if index >= len(embeddings) or embeddings[index] is None:
                continue
            document = documents[index] if index < len(documents) and documents[index] else ""
            if not document:
                continue
            self._remember_vector(collection_name, item_id, document, _as_floats(embeddings[index]))
            copied += 1
        return copied

    def _named_collection(self, collection_name: str) -> Any:
        collection = {
            COL_SOURCES: self.sources,
            COL_CHUNKS: self.chunks,
            COL_PERMANENT: self.permanent,
            COL_CHAPTER_SUMMARIES: self.chapter_summaries,
        }.get(collection_name)
        if collection is None:
            raise ValueError(f"Colecao desconhecida: {collection_name}")
        return collection

    def _document_hash(self, document: str) -> str:
        from zettel.hashing import normalize_text_for_hash, sha256_hex

        return sha256_hex(normalize_text_for_hash(document))

    def _recall_vector(
        self, collection_name: str, item_id: str, document: str
    ) -> list[float] | None:
        if self._state is None:
            return None
        row = self._state.get_embedding(collection_name, item_id)
        if not row:
            return None
        if row["provider"] != self.embedding_provider or row["model"] != self.embedding_model:
            return None
        if self.dimensions is not None and int(row["dimensions"]) != int(self.dimensions):
            return None
        if row["embedding_input_hash"] != self._document_hash(document):
            return None
        from zettel.state.embeddings import unpack_f32

        return unpack_f32(row["vector"])

    def _remember_vector(
        self, collection_name: str, item_id: str, document: str, vector: list[float]
    ) -> None:
        if self._state is None:
            return
        from zettel.state.embeddings import pack_f32

        floats = _as_floats(vector)
        self._state.upsert_embedding(
            collection_name,
            item_id,
            self._document_hash(document),
            self.embedding_provider,
            self.embedding_model,
            len(floats),
            pack_f32(floats),
        )

    def _embed_document(self, document: str) -> list[float]:
        if self.embedding_fn is None:
            raise RuntimeError("Embedding function not configured")
        cached = self._document_vectors.get(document)
        if cached is not None:
            return list(cached)
        return _as_floats(self.embedding_fn([document])[0])

    def _write_point(
        self,
        collection: Any,
        collection_name: str,
        item_id: str,
        document: str,
        metadata: dict[str, Any],
    ) -> bool:
        """Upsert one point. True when this call paid the embedding provider."""
        safe_meta = _sanitize_metadata(metadata)
        vector = self._recall_vector(collection_name, item_id, document)
        if vector is None and self._state is not None and self.embedding_fn is not None:
            vector = self._embed_document(document)
            collection.upsert(
                ids=[item_id],
                documents=[document],
                metadatas=[safe_meta],
                embeddings=[vector],
            )
            self._remember_vector(collection_name, item_id, document, vector)
            return True
        if vector is not None:
            collection.upsert(
                ids=[item_id],
                documents=[document],
                metadatas=[safe_meta],
                embeddings=[vector],
            )
            return False
        collection.upsert(ids=[item_id], documents=[document], metadatas=[safe_meta])
        return True

    def _forget_vectors(self, collection_name: str, item_ids: list[str]) -> None:
        if self._state is not None and item_ids:
            self._state.delete_embeddings(collection_name, item_ids)

    # ── Sources ────────────────────────────────────────────────────────

    def upsert_source(self, source_id: str, summary: str, metadata: dict[str, Any]) -> None:
        if self._write_point(self.sources, COL_SOURCES, source_id, summary, metadata):
            self._record_embed_usage(summary, label=f"source:{source_id}")
        logger.debug("Index: upsert source %s", source_id)

    # ── Chunks ─────────────────────────────────────────────────────────

    def upsert_chunk(
        self,
        chunk_id: str,
        text: str,
        metadata: dict[str, Any],
        *,
        progress: tuple[int, int] | None = None,
    ) -> None:
        """Embed and upsert a chunk. Optional ``progress=(i, total)`` logs X/Y."""
        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        if progress:
            i, total = progress
            logger.debug(
                "Embedding [%d] upsert chunk %d/%d %s | %s",
                self._embed_call_count,
                i,
                total,
                chunk_id,
                clip_text(text),
            )
        else:
            logger.debug(
                "Embedding [%d] upsert chunk %s | %s",
                self._embed_call_count,
                chunk_id,
                clip_text(text),
            )
        paid = self._write_point(self.chunks, COL_CHUNKS, chunk_id, text, metadata)
        if not paid:
            return
        if progress:
            i, tot = progress
            self._record_embed_usage(
                text,
                label=f"chunk:{chunk_id}",
                step=i,
                total=tot,
                kind="chunk",
            )
        else:
            self._record_embed_usage(text, label=f"chunk:{chunk_id}")

    def delete_chunks(self, chunk_ids: list[str]) -> None:
        """Remove chunks from the index (e.g. orphans after a re-chunk)."""
        if chunk_ids:
            self.chunks.delete(ids=chunk_ids)
            self._forget_vectors(COL_CHUNKS, chunk_ids)
            logger.debug("Index: %d chunks removidos", len(chunk_ids))

    def chunk_ids_for_source(self, source_id: str) -> set[str]:
        """Chunk ids indexed for this source.

        Resume compares this set with SQLite. A delete that failed after the
        chapter commit would otherwise stay in the collection: the next pass
        sees a matching checksum and skips the chapter.
        """
        got = self.chunks.get(where={"source_id": source_id})
        return set(got.get("ids") or [])

    def existing_ids(self, collection_name: str, ids: list[str]) -> set[str]:
        """Return the subset of `ids` already present in the given collection.

        Used to skip re-embedding chunks/notes whose content-addressed id is
        already indexed (identical content => identical id => nothing to do).
        ChromaDB rejects duplicate ids in a single get(), so callers may pass
        a list with repeats (e.g. two chunks hashing to the same content id).
        """
        if not ids:
            return set()
        collection = {
            COL_SOURCES: self.sources,
            COL_CHUNKS: self.chunks,
            COL_PERMANENT: self.permanent,
            COL_CHAPTER_SUMMARIES: self.chapter_summaries,
        }.get(collection_name)
        if collection is None:
            raise ValueError(f"Colecao desconhecida: {collection_name}")
        unique_ids = list(dict.fromkeys(ids))
        got = collection.get(ids=unique_ids)
        return set(got.get("ids") or [])

    # ── Permanent Notes ────────────────────────────────────────────────

    def upsert_permanent_note(
        self, note_id: str, embeddable_text: str, metadata: dict[str, Any]
    ) -> None:
        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        logger.debug(
            "Embedding [%d] upsert nota %s | %s",
            self._embed_call_count,
            note_id,
            clip_text(embeddable_text),
        )
        if self._write_point(self.permanent, COL_PERMANENT, note_id, embeddable_text, metadata):
            self._record_embed_usage(embeddable_text, label=f"note:{note_id}")
        logger.debug("Index: upsert nota permanente %s", note_id)

    def delete_sources(self, source_ids: list[str]) -> None:
        if source_ids:
            self.sources.delete(ids=source_ids)
            self._forget_vectors(COL_SOURCES, source_ids)
            logger.debug("Index: %d sources removidos", len(source_ids))

    def delete_permanent_notes(self, note_ids: list[str]) -> None:
        if note_ids:
            self.permanent.delete(ids=note_ids)
            self._forget_vectors(COL_PERMANENT, note_ids)
            logger.debug("Index: %d notas permanentes removidas", len(note_ids))

    def query_similar_notes(
        self,
        query_text: str,
        n_results: int = 5,
        exclude_id: str | None = None,
        *,
        purpose: str = "densa",
        where: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Find the most similar permanent notes to the given text.

        ``where`` is a Chroma metadata filter (dedupe passes ``source_id`` so a
        nearer note from another work cannot push the same-source neighbour
        out of the top-k).
        """
        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        logger.debug(
            "Embedding [%d] busca notas | n=%d | query=%s",
            self._embed_call_count,
            n_results,
            clip_text(query_text),
        )
        query_kwargs: dict[str, Any] = {
            **self._query_input(query_text),
            "n_results": min(n_results + (1 if exclude_id else 0), self.permanent.count() or 1),
        }
        if where:
            query_kwargs["where"] = where
        results = self.permanent.query(**query_kwargs)
        if "query_texts" in query_kwargs:
            self._record_embed_usage(
                query_text, label="query_notes", purpose=purpose, count=n_results
            )
        output: list[dict] = []
        if not results or not results["ids"] or not results["ids"][0]:
            return output
        for i, nid in enumerate(results["ids"][0]):
            if exclude_id and nid == exclude_id:
                continue
            entry: dict[str, Any] = {"id": nid}
            if results["documents"] and results["documents"][0]:
                entry["document"] = results["documents"][0][i]
            if results["metadatas"] and results["metadatas"][0]:
                entry["metadata"] = results["metadatas"][0][i]
            if results["distances"] and results["distances"][0]:
                self._stamp_distance(entry, self.permanent, results["distances"][0][i])
            output.append(entry)
        return output[:n_results]

    def query_similar_notes_by_vector(
        self,
        vector: list[float],
        n_results: int = 5,
        exclude_id: str | None = None,
        *,
        purpose: str = "densa",
        where: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Nearest notes to a vector this process already has. Does not embed."""
        marker = "\x00zettel-vector"
        self._query_vectors[marker] = _as_floats(vector)
        try:
            return self.query_similar_notes(
                marker, n_results, exclude_id, purpose=purpose, where=where
            )
        finally:
            self._query_vectors.pop(marker, None)

    def query_notes_by_ids(
        self,
        query_text: str,
        note_ids: list[str],
        *,
        purpose: str = "topic index",
    ) -> list[dict]:
        """Similarity of ``query_text`` against a fixed set of permanent notes.

        Same shape as :meth:`query_similar_notes`, but the search space is
        restricted to ``note_ids``. Used by the topic-index boost so a routed
        note arrives carrying a real distance and faces the relevance floor on
        the same evidence as every other candidate.
        """
        from zettel.llm import clip_text

        if not note_ids:
            return []
        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        logger.debug(
            "Embedding [%d] busca notas por id | n=%d | query=%s",
            self._embed_call_count,
            len(note_ids),
            clip_text(query_text),
        )
        query_input = self._query_input(query_text)
        results = self.permanent.query(**query_input, ids=note_ids, n_results=len(note_ids))
        if "query_texts" in query_input:
            self._record_embed_usage(
                query_text,
                label="query_notes_by_ids",
                purpose=purpose,
                count=len(note_ids),
            )
        output: list[dict] = []
        if not results or not results["ids"] or not results["ids"][0]:
            return output
        for i, nid in enumerate(results["ids"][0]):
            entry: dict[str, Any] = {"id": nid}
            if results["documents"] and results["documents"][0]:
                entry["document"] = results["documents"][0][i]
            if results["metadatas"] and results["metadatas"][0]:
                entry["metadata"] = results["metadatas"][0][i]
            if results["distances"] and results["distances"][0]:
                self._stamp_distance(entry, self.permanent, results["distances"][0][i])
            output.append(entry)
        return output

    # ── Chapter summaries (ADR-047) ────────────────────────────────────

    def upsert_chapter_summary(
        self, chapter_id: str, embeddable_text: str, metadata: dict[str, Any]
    ) -> None:
        """Embed a chapter summary. Read back by `zettel/catalog.py`."""
        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        logger.debug(
            "Embedding [%d] upsert resumo de capitulo %s | %s",
            self._embed_call_count,
            chapter_id,
            clip_text(embeddable_text),
        )
        if self._write_point(
            self.chapter_summaries, COL_CHAPTER_SUMMARIES, chapter_id, embeddable_text, metadata
        ):
            self._record_embed_usage(embeddable_text, label=f"chapter:{chapter_id}")

    def query_chapter_summaries(self, query_text: str, n_results: int = 20) -> list[dict]:
        """Nearest chapter summaries to ``query_text``.

        Same result shape as :meth:`query_similar_notes` (``id`` / ``document``
        / ``metadata`` / ``distance`` / ``distance_space``) so the Retriever can
        fuse both pools with one code path. ``distance_space`` is this
        collection's HNSW space, which can differ from ``permanent_notes``.
        """
        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        logger.debug(
            "Embedding [%d] busca resumos de capitulo | n=%d | query=%s",
            self._embed_call_count,
            n_results,
            clip_text(query_text),
        )
        total = self.chapter_summaries.count()
        if not total:
            return []
        results = self.chapter_summaries.query(
            query_texts=[query_text], n_results=min(n_results, total)
        )
        self._record_embed_usage(
            query_text,
            label="query_chapter_summaries",
            purpose="resumos",
            count=n_results,
        )
        output: list[dict] = []
        if not results or not results["ids"] or not results["ids"][0]:
            return output
        for i, cid in enumerate(results["ids"][0]):
            entry: dict[str, Any] = {"id": cid}
            if results["documents"] and results["documents"][0]:
                entry["document"] = results["documents"][0][i]
            if results["metadatas"] and results["metadatas"][0]:
                entry["metadata"] = results["metadatas"][0][i]
            if results["distances"] and results["distances"][0]:
                self._stamp_distance(entry, self.chapter_summaries, results["distances"][0][i])
            output.append(entry)
        return output

    def delete_chapter_summaries(self, chapter_ids: list[str]) -> None:
        if chapter_ids:
            self.chapter_summaries.delete(ids=chapter_ids)
            self._forget_vectors(COL_CHAPTER_SUMMARIES, chapter_ids)
            logger.debug("Index: %d resumos de capitulo removidos", len(chapter_ids))

    def find_similar_chunks(
        self,
        texts: list[str],
        n_results: int = 3,
        *,
        where: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Find already-indexed chunks similar to a sample of newly extracted chunks.

        Mirrors `query_similar_notes` but runs over the `chunks` collection, and
        supports multiple query texts at once (a representative sample of a new
        file's chunks). ``query_texts`` goes through the embedding function's
        query side (``RETRIEVAL_QUERY`` on Gemini). ``where`` is a Chroma
        metadata filter; the edition check passes ``source_id`` so only the
        linked edition's chunks are scored. Returns a flat list of match dicts,
        one per (query, hit) pair, each with id/document/metadata/distance.
        """
        results: list[dict] = []
        texts = [t for t in texts if t and t.strip()]
        if where:
            available = len((self.chunks.get(where=where) or {}).get("ids") or [])
        else:
            available = self.chunks.count()
        if not texts or available == 0:
            return results

        from zettel.llm import clip_text

        self._embed_call_count = getattr(self, "_embed_call_count", 0) + 1
        preview = " | ".join(clip_text(t, 40) for t in texts[:3])
        if len(texts) > 3:
            preview += f" (+{len(texts) - 3} textos)"
        logger.debug(
            "Embedding [%d] busca chunks | amostras=%d n=%d | %s",
            self._embed_call_count,
            len(texts),
            n_results,
            preview,
        )

        query_kwargs: dict[str, Any] = {
            "query_texts": texts,
            "n_results": min(n_results, available),
        }
        if where:
            query_kwargs["where"] = where
        raw = self.chunks.query(**query_kwargs)
        for t in texts:
            self._record_embed_usage(t, label="query_chunks", purpose="chunks", count=n_results)
        ids_lists = raw.get("ids") or []
        for qi, ids in enumerate(ids_lists):
            for i, cid in enumerate(ids):
                entry: dict[str, Any] = {"id": cid}
                if raw.get("documents") and raw["documents"][qi]:
                    entry["document"] = raw["documents"][qi][i]
                if raw.get("metadatas") and raw["metadatas"][qi]:
                    entry["metadata"] = raw["metadatas"][qi][i]
                if raw.get("distances") and raw["distances"][qi]:
                    self._stamp_distance(entry, self.chunks, raw["distances"][qi][i])
                results.append(entry)
        return results

    def _record_embed_usage(
        self,
        text: str,
        *,
        label: str = "",
        step: int | None = None,
        total: int | None = None,
        kind: str | None = None,
        purpose: str = "",
        count: int | None = None,
    ) -> None:
        """Attribute estimated embedding tokens/cost to the active CostTracker."""
        from zettel.logfmt import embed_step, fmt_money, fmt_tokens, log_step
        from zettel.pricing import estimate_embed_cost, estimate_embed_tokens
        from zettel.usage import get_tracker, record_embed

        tokens = estimate_embed_tokens(text)
        cost = estimate_embed_cost(
            self.embedding_model,
            tokens,
            provider=self.embedding_provider,
        )
        if get_tracker() is None:
            verb, detail = embed_step(purpose, label, count)
            log_step(
                logger,
                verb,
                detail,
                model=self.embedding_model,
                tokens=fmt_tokens(tokens),
                cost=fmt_money(cost),
            )
            return
        record_embed(
            model=self.embedding_model,
            tokens=tokens,
            cost_usd=cost,
            label=label,
            step=step,
            total=total,
            kind=kind,
            purpose=purpose,
            count=count,
            provider=self.embedding_provider,
        )

    # ── Utility ────────────────────────────────────────────────────────

    def get_all_permanent_embeddings(self) -> tuple[list[str], list[list[float]]]:
        """Retrieve all permanent note IDs and their embeddings."""
        data = self.permanent.get(include=["embeddings"])
        ids = data.get("ids", [])
        embeddings = data.get("embeddings", [])
        if embeddings is None:
            embeddings = []
        return ids, embeddings  # type: ignore[return-value]

    def count_permanent_notes(self) -> int:
        return self.permanent.count()

    def embed_texts(self, texts: list[str], *, label: str = "embed_texts") -> list[list[float]]:
        """Embed arbitrary texts with the same function used for Chroma collections.

        Records the estimated usage of every text on the active ``CostTracker``,
        so no caller has to remember to (#327).
        """
        if not texts:
            return []
        if self.embedding_fn is None:
            raise RuntimeError("Embedding function not configured")
        missing = [t for t in dict.fromkeys(texts) if t not in self._document_vectors]
        fresh = dict(zip(missing, self.embedding_fn(missing), strict=True)) if missing else {}
        for text in missing:
            self._record_embed_usage(text, label=label)
        return [list(fresh[t]) if t in fresh else list(self._document_vectors[t]) for t in texts]

    def prime_query_embeddings(self, texts: list[str], *, documents: bool = True) -> None:
        """Embed ``texts`` ahead, in batches, for the searches that will run them.

        The query side feeds ``query_similar_notes`` / ``query_notes_by_ids``;
        with ``documents`` the document side feeds ``embed_texts``. A vector
        equals the one the per-call path computes (same text, model, task type
        and normalisation), so results do not change; only the requests do.
        Usage is recorded here, once per text and side.
        """
        if self.embedding_fn is None:
            raise RuntimeError("Embedding function not configured")
        wanted = [t for t in dict.fromkeys(texts) if t]
        queries = [t for t in wanted if t not in self._query_vectors]
        if queries:
            embed = (
                getattr(self.embedding_fn, "embed_queries", None) or self.embedding_fn.embed_query
            )
            for text, vector in zip(queries, embed(queries), strict=True):
                self._query_vectors[text] = [float(x) for x in vector]
            self._record_embed_usage(
                "\n".join(queries),
                label="consultas",
                purpose=f"consultas em lote ({len(queries)} textos, lado consulta)",
            )
        docs = [t for t in wanted if t not in self._document_vectors] if documents else []
        if docs:
            for text, vector in zip(docs, self.embedding_fn(docs), strict=True):
                self._document_vectors[text] = list(vector)
            self._record_embed_usage(
                "\n".join(docs),
                label="consultas (documento)",
                purpose=f"consultas em lote ({len(docs)} textos, lado documento)",
            )

    def clear_query_embeddings(self) -> None:
        """Drop the vectors ``prime_query_embeddings`` computed."""
        self._query_vectors.clear()
        self._document_vectors.clear()

    def _query_input(self, query_text: str) -> dict[str, Any]:
        """Chroma query input: the primed vector when there is one, else the text."""
        vector = self._query_vectors.get(query_text)
        if vector is not None:
            return {"query_embeddings": [vector]}
        return {"query_texts": [query_text]}


# Provider name (``embedding.provider``) -> builder. Adding a provider is one
# entry here plus one ``_build_*_ef`` method; ``tests/test_config.py`` pins this
# registry to the ``EmbeddingConfig.provider`` Literal.
_EF_BUILDERS: dict[str, Callable[[VectorIndex, str], Any]] = {
    "openai": VectorIndex._build_openai_ef,
    "sentence-transformers": VectorIndex._build_sentence_transformers_ef,
    "ollama": VectorIndex._build_ollama_ef,
    "gemini": VectorIndex._build_gemini_ef,
}


def _sanitize_metadata(meta: dict[str, Any]) -> dict[str, Any]:
    """ChromaDB only accepts str/int/float/bool in metadata."""
    safe: dict[str, Any] = {}
    for k, v in meta.items():
        if v is None:
            continue
        if isinstance(v, (str, int, float, bool)):
            safe[k] = v
        elif isinstance(v, list):
            safe[k] = ", ".join(str(x) for x in v)
        else:
            safe[k] = str(v)
    return safe
