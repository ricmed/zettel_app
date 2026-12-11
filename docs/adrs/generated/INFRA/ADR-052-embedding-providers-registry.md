# ADR-052: Embedding Providers via Registry, Asymmetric Query Side, Unit-Norm Contract

**Status:** Accepted  
**Date:** 2026-09-21  
**Related to:** [ADR-002](./ADR-002-chromadb-embedded-vector-store.md), [ADR-003](./ADR-003-hybrid-dense-bm25-retrieval.md), [ADR-024](../LLM/ADR-024-multi-provider-llm-strategy.md)

## Context and Problem Statement

`embedding.provider` accepted `openai | sentence-transformers | ollama`, spelled out three times: the `EmbeddingConfig.provider` Literal, a `_SUPPORTED_PROVIDERS` tuple and an `if/elif` chain in `VectorIndex._build_embedding_fn`. Adding Google's `gemini-embedding-001` — the LLM side already runs on Gemini (ADR-050) and `langchain-google-genai` is installed — meant touching all three, the same debt ADR-024 records for chat providers.

Gemini also differs from the three existing providers in two ways that matter for retrieval:

1. **It is asymmetric.** The API takes a `task_type`; a stored passage should be embedded as `RETRIEVAL_DOCUMENT` and a question as `RETRIEVAL_QUERY`. The old Ollama adapter answered Chroma's `embed_query` hook with the document path, so the distinction had nowhere to go.
2. **It is not unit-normalized below 3072 dimensions.** With `output_dimensionality` reduced (MRL), vectors come back with norm != 1. Every similarity the system reasons about — the relevance floor's `1 - distance/2`, `dedupe_threshold`, `corroborates_min_similarity` — assumes unit vectors under Chroma's default squared L2 (see ADR-003; `scripts/probe_relevance_floor.py` checks it).

## Decision Outcome

**Chosen:** a provider registry plus one LangChain-backed adapter with explicit query and normalization contracts.

- `zettel/index.py` holds `_EF_BUILDERS: dict[str, builder]` (`openai`, `sentence-transformers`, `ollama`, `gemini`). `_build_embedding_fn` is a lookup; the unknown-provider error lists the registry. Adding a provider is one entry and one `_build_*_ef` method. `tests/test_index.py` pins the registry to the `EmbeddingConfig.provider` Literal so they cannot drift.
- `_LangChainChromaEF` adapts any LangChain `Embeddings` client to Chroma: `__call__` -> `embed_documents`, `embed_query` -> the client's `embed_query`. Chroma 1.5.9 calls `embed_query` from `collection.query`, so every retrieval question takes the query side with no change at call sites. `VectorIndex.embed_texts` stays on the document side: all its callers (gardener category labels, connect's candidate-to-category assignment, extract's intra-batch dedupe) compare document with document.
- `normalize = True` on an adapter L2-normalizes both sides. Gemini sets it; Ollama keeps it off (qwen3-embedding already returns unit vectors, and the adapter keeps Chroma's persisted name `ollama`, so the existing store opens without a reindex).
- The Gemini adapter persists under the name `zettel_gemini` (Chroma ships its own `google_*` EFs), reads `GOOGLE_API_KEY` or `GEMINI_API_KEY` and never writes the key into the config Chroma stores on disk. A missing key fails fast unless `embedding.allow_fallback`, like OpenAI.
- **Transient errors are retried in the adapter.** LangChain builds the `google-genai` client without `retry_options`, and the SDK then makes a single attempt: the first `429 RESOURCE_EXHAUSTED` aborted a `run-all` in the garden phase after every earlier phase had spent its quota. `_LangChainChromaEF._with_retry` retries (tenacity, exponential backoff 1s -> 60s with jitter, 6 attempts) only what `_is_transient` accepts; the Gemini adapter accepts `408/429/5xx` found anywhere in the exception chain, since LangChain wraps the SDK error in `GoogleGenerativeAIError`. A `400` fails at once. A per-minute limit resolves itself; an exhausted daily quota still fails, after about two minutes.
- Credential readiness moves to `zettel/credentials.py`, shared by the web settings page and `zettel doctor` ("Embedding credential").

## Consequences

* Good, because switching to Gemini is a config change (`provider: gemini`, `model: gemini-embedding-001`, `dimensions: 768|1536|3072`) followed by the existing drift flow (`reindex --force`).
* Good, because the unit-norm assumption behind every similarity threshold is now enforced by the adapter instead of hoped for.
* Neutral, because the vector-space identity is still `provider/model/dimensions`; `task_type` and normalization are fixed per provider, so they need no marker of their own.
* Bad, because thresholds do not transfer between models: `retrieval.relevance_floor`, `retrieval.chapter_floor`, `linking.dedupe_threshold` and `linking.corroborates_min_similarity` must be re-measured with `scripts/probe_relevance_floor.py` after a switch. The probe already measures through `collection.query`, i.e. the production query side. Those thresholds are cosine (ADR-058), not `1 − d/2`.
* Bad, because with an asymmetric model every `collection.query` embeds its text as a question — including connect's RAG search, where the "question" is a candidate note. `corroborates_min_similarity` (0.85) and the dedupe thresholds were measured on a symmetric model and are likely too strict under Gemini until re-measured.

## Addendum 2026-10-21 — an offline provider for the tests (#324)

Tests that need the real `VectorIndex` and Chroma used an unknown provider with `allow_fallback=True`, which hands the embedding to Chroma's default: an ONNX model downloaded (83 MB) on first use, so every fresh CI runner went to the network. The registry is also the seam for tests: the `token_hash_embedding` fixture (`tests/conftest.py`) puts a test-only entry in `_EF_BUILDERS`, built on `_LangChainChromaEF` with `normalize = True` and a deterministic token-hash `Embeddings` (`tests/fakes.py`), so the unit-norm contract above holds in tests too. The entry exists only for the test that asks for it; the production registry and the `EmbeddingConfig.provider` Literal are unchanged. The suite refuses network connections outside loopback, so `allow_fallback=True` with an embedding call now fails a test instead of downloading.

## Addendum 2026-12-10 — the PersistentClient stays until close()

Chroma 1.5.9 caches one `System` per store path in `SharedSystemClient` and the client has no `__del__`. Dropping the object leaves the HNSW cache in the process. That is what kept the hub's RSS up after an MCP search once `/settings` (`peek_stored_embedding_identity`) or the database report had opened the store: the tool's `close()` does not reach zero while that earlier client is still counted. `peek_stored_embedding_identity`, `_inspect_chroma_collections` and a `VectorIndex` constructor that fails after `PersistentClient` all call `close()`. `VectorIndex.close()` logs, at debug, how many systems remain. On Linux it then calls `malloc_trim(0)` when that symbol exists: a local probe of the configured store (Chroma 71 MiB) left the system map empty and lifted RSS once, from about 115 MiB to 220 MiB, with the next two rounds flat. The pages were already free inside the process. A libc without the symbol is ignored, so `close()` still returns. `close()` does not run `gc.collect()`; the bindings are dropped by the client, and a full collection would scan the process on every search.

## Addendum 2026-12-11 — Gemini embeddings leave the process (#530)

Importing the Gemini client kept about 85 MB resident in the web process after the first embedding, and neither `gc` nor `VectorIndex.close()` unmaps those libraries. The client now runs in `python -m zettel.embedding_worker`. The child only returns vectors; Chroma stays in the parent, which also keeps unit normalization and the transient retry. The child starts on the first `embed_documents` or `embed_query`, not when the collection config is built, and the API key stays in the inherited environment. Each request resets a one-hour idle timer. A request in flight is not killed. The next call starts a new child. On Windows the child is in a job with `KILL_ON_JOB_CLOSE`. On Linux it sets `PR_SET_PDEATHSIG` so a killed parent does not leave it behind. `ChatGoogleGenerativeAI` is unchanged and still loads in the parent when an LLM phase uses Gemini.

## Addendum 2026-12-11 — Docker PID 1 must not look like an orphan (#532)

The Linux child used to exit when `getppid() == 1` after `PR_SET_PDEATHSIG`, treating init as proof the parent was already gone. In Docker without tini the uvicorn worker *is* PID 1, so every spawn exited immediately, the parent saw an empty stdout line, and the outage was mislabeled `connection refused`. The race check now compares the ppid before and after `prctl` and only exits when it changed. An empty IPC reply raises `RuntimeError("processo de embedding encerrou")`, not `ConnectionError`.

## References

- `zettel/index.py` — `_LangChainChromaEF`, `_OllamaChromaEF`, `_GeminiChromaEF`, `_EF_BUILDERS`; `zettel/embedding_worker.py` — Gemini child process
- `tests/fakes.py` — `TokenHashEmbeddings`, `token_hash_ef_builder`; `tests/conftest.py` — `token_hash_embedding`, network guard
- `zettel/credentials.py` — `EMBEDDING_PROVIDER_ENV`, `embedding_ready`
- `tests/test_index.py` — registry/Literal pin, Gemini query routing and normalization, key never persisted
