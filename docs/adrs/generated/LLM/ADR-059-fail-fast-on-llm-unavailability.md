# ADR-059: Fail-Fast on LLM Unavailability

**Status:** Accepted
**Date:** 2026-09-09
**Number:** Written on 2026-09-09 as ADR-045. Renumbered **059** on 2026-10-19 (issue #275): that number already belonged to the corroboration decision of 2026-09-07 ([ADR-045](../REVIEW/ADR-045-cross-source-overlap-is-corroboration.md)). The decision text is unchanged.
**Depends on:** [ADR-024: Pluggable Multi-Provider LLM Strategy](./ADR-024-multi-provider-llm-strategy.md)
**Related to:** [ADR-033: Invisible Unicode Sanitization and Text-Layer Probe](../HARVEST/ADR-033-invisible-unicode-sanitization-and-text-layer-probe.md), [ADR-023: SQLite-Backed Job Queue](../WEB/ADR-023-sqlite-backed-job-queue-single-worker.md)

## Context and Problem Statement

`call_llm` forwarded raw LangChain exceptions. Extract marked every remaining chunk `failed`. Connect swallowed the error and tried the next concept. Harvest bibliography fell back to a seed and kept walking the inbox. `get_llm` ImportError left the `runs` row unfinished.

A down provider is not a content defect. Marking the whole queue `failed` forces `retry-failed`. Trying every item burns the LangChain retry budget N times.

Image description already classifies 429s and stops the batch (`images.rate_limit_abort_after`). Harvest isolates *Docling* failures per file (ADR-033). Neither rule covers a dead chat model.

ADR-024 forbids switching provider at call time. The remaining choice is how the current provider's outage stops the phase.

## Decision Outcome

**Transport, auth, and missing-package errors become `LLMUnavailableError` in `get_llm` / `call_llm`.** Parse and schema failures stay per-item.

1. `llm.max_retries` is the budget for **one** HTTP call (LangChain client; Ollama is wrapped because `ChatOllama` has no such field).
2. After that budget is exhausted, harvest / extract / connect **stop**. They do not try the next SRC, LIT chunk, or ZTL candidate.
3. The item in flight is not marked `failed` — chunk stays `pending`, concept stays `approved` without a note, SRC is not written. Re-run the same command.
4. CLI prints the message and exits 1. The web worker treats it like `UserFacingError`. `finish_pipeline_run(..., "failed")` always runs.

Docling `PdfExtractionError` is unchanged: one bad file is skipped, the inbox continues.

## Consequences

An outage is visible and cheap to resume. A malformed JSON on one chunk still marks that chunk `failed` and the batch continues. There is no second provider and no health probe in `doctor` or preflight (ADR-037).

## References

* `zettel/llm.py` (`LLMUnavailableError`, `is_llm_unavailable`, `call_llm`, `get_llm`)
* `zettel/extractor.py`, `zettel/connector/run.py`, `zettel/connector/note.py`, `zettel/harvester/pipeline.py`, `zettel/bibliography.py`

## Addendum (2026-10-18): review dedupe fails fast (issue #272)

**Status:** Accepted amendment. `deduplicate_candidates` propagates `LLMUnavailableError` (and any exception `is_llm_unavailable` classifies). Concepts in that call stay `extracted`; the review run is recorded `failed` and the CLI exits 1 with the same message as extract. A parse error on one candidate leaves that concept `extracted` and lets the others continue. `get_llm` runs only when a candidate actually reaches the model. A concept whose `candidate_json` does not parse is logged with its id and counted by `zettel status` as `concepts_extracted`.

## Addendum (2026-10-18): vision is part of the same fail-fast (issue #258)

**Status:** Accepted amendment. `LLMUnavailableError` raised while describing images propagates out of `describe_pending_assets` and out of `run_extract`. Images that were not described stay `pending`. They are not marked `failed`. A rate-limit abort still leaves the rest of the batch `pending`, and a chunk whose neighborhood (same chapter, page ± 1) still has a pending image stays `pending` and is not sent to Prompt 1. Images disabled in config do not hold chunks back.

## Addendum (2026-10-18): a raw vision transport error is classified too

**Status:** Accepted amendment. Image description calls `llm.invoke` directly, so a dead provider arrives as `ConnectionError`, a timeout, or a provider exception, not as `LLMUnavailableError`. `describe_pending_assets` runs that exception through `is_llm_unavailable` / `_raise_unavailable(phase="images")` before the per-asset `failed` mark — the same boundary `call_llm` already uses. The asset stays `pending` and the extract run stops. A 429 still becomes `RateLimitExhausted` and keeps the existing retry-and-abort-the-batch path. A content error (empty answer, unreadable file) still marks that one image `failed`.

## Addendum (2026-10-19): a Prompt 2 rejection is per concept (issue #284)

**Status:** Accepted amendment. `ConnectRejected` and a Prompt 2 response that
does not parse do not fail the connect run and do not mark the concept `failed`.
A rejection stores `connect_rejected` plus the reason and category, and the next
`connect` does not call the model for it. `connect --requeue-rejected` returns
those concepts to `approved`; `--force-rejected` also asks the model to write
the note. A parse error is recorded in `llm_failures` (`phase='connect'`) and
the cached response is deleted, so the same broken JSON is not replayed. One
invalid connection (unknown type, duplicate, outside the RAG block, or past the
cap of 4) is dropped. The note is still written. `LLMUnavailableError` remains
the failure that stops the phase.

## Addendum (2026-10-19): embedding outages fail the connect run (issue #282)

**Status:** Accepted amendment. A dead embedding service is the same class of fault as a dead chat model. `Retriever(strict_embedding=True)` — what `run_connect` builds — turns a transport, auth or quota error in the vector search into `LLMUnavailableError` (`phase="embedding"`) instead of returning an empty hit list. The same classification wraps `upsert_permanent_note`. Prompt 2 is not called when the search already failed. The concept is marked `connecting` once its `note_id` is chosen and becomes `noted` only after the vector and the edges are stored, so the next `connect` reuses the file and the SQLite prompt cache. `ask` does not set `strict_embedding`: a vector failure there still falls through to BM25. Any exception that leaves `run_connect`, not only `LLMUnavailableError`, stores the run as `failed`.

## Addendum (2026-10-19): the PT-BR guard is on the same fail-fast (issue #289)

**Status:** Accepted amendment. `apply_ptbr_guard` goes through `cached_call_llm`. A replay of Prompt 2 does not pay the guard again. `LLMUnavailableError` and any exception `is_llm_unavailable` classifies are re-raised, so a dead provider during the translation does not leave an English body as if the guard had merely "failed". A parse error on the guard still keeps the original text.

## Addendum (2026-10-19): garden and garden --hubs fail fast (issue #293)

**Status:** Accepted amendment. The garden wrapped every LLM call in `except Exception: return None`, so a dead provider made every cluster fail one by one (spending the retry budget N times), wrote no MOC and recorded the run `completed`; an exception outside those blocks (`get_llm` without the package) left the run `running`.

- `gardener.call_garden_llm` is the single garden call: an error `is_llm_unavailable` classifies is re-raised as `LLMUnavailableError(phase="garden")`; a response that does not parse or validate is stored in `llm_failures` (`phase='garden'`, raw text, `subject_id` = cluster signature or MOC id) and only that cluster is skipped. Used by the four prompts (taxonomy and hub, generation and incremental).
- A transport/auth/quota failure while embedding the category labels raises `LLMUnavailableError(phase="embedding")` instead of silently switching to global clustering. Any other failure still falls back to the global path.
- `run_garden` and `run_garden_hubs` record `failed` for any exception that escapes, in a `finally`. The taxonomy check, `get_llm` and the label embeddings run **before** `--recreate` purges, so a broken setup never deletes MOCs without writing new ones.
- CLI `zettel garden` exits 1 with the classified message (`exit_llm_unavailable`); the web worker and `run-all` already handled `LLMUnavailableError`.

## Addendum (2026-10-21): the classifier decides by type and status, not by digits (issue #323)

**Status:** Accepted amendment. `is_llm_unavailable` looked for `"401"`, `"404"`, `"429"`, `"503"`... anywhere in the message of every exception in the chain. Two content errors quote text the code does not control: pydantic's `ValidationError` carries the model's answer (`input_value='ver p. 429 do livro'`) and `json.JSONDecodeError` the error offset (`char 429`). Either one turned a parse failure of one item into an aborted run labelled "LLM indisponível" in the review dedupe and in the PT-BR guard, the two places that parse inside the `try` that wraps the call. The tests that pinned "a schema error is not an outage" used inputs without digits.

The order is now explicit, first match wins:

1. `LLMUnavailableError` / `ImportError` -> unavailable.
2. Any `ValueError` (which includes `ValidationError` and `JSONDecodeError`) -> never unavailable.
3. A status code a client attached (`status_code`, `status`, `code`, or the same on `.response`): 401, 403, 404, 408, 429 and 5xx stop the run; other 4xx (400, 422) do not, since the same request will fail again. The code also names the reason (`rate limit esgotado`, `autenticação recusada`, ...).
4. Exception type (`ConnectionError`, `TimeoutError`, `OSError`, SDK class names such as `RateLimitError`).
5. In the message, a code only where a client wrote it as a status (`Error code: 503`, `status 429`, `HTTP 401`), plus the transport phrases (`connection refused`, `quota`, `timed out`, ...). Bare digits no longer count.

## Addendum (2026-10-22): both sides of the embedding decision are tested (issue #329)

**Status:** Accepted amendment. `Retriever._raise_if_strict` decides that `connect` stops when the embedding search fails while `ask` keeps the BM25 fall-through. Only the strict side ran in a test (`connect` with an index raising `ConnectionError`); the tolerant `return` and the strict re-raise of an error that is not a transport failure were never executed. `tests/test_ask.py` now runs `ask` with the dense search down and a note matching every term at BM25 rank 1: it clears the floor by the lexical bypass and reaches the LLM. `tests/test_retrieval.py` pins that strict mode re-raises a `KeyError` as itself and that tolerant mode returns an empty dense pool. Making `ask` strict, or converting every error into unavailability, each fails a test.

The same path had an `except TypeError` that silently repeated the search without `purpose`. It served test doubles that took no `purpose`; every index double now has the real signature (#327), so it is removed: a `TypeError` from the index is a failure like any other, logged in tolerant mode and re-raised in strict mode, not a second call that hides it.

## Addendum (2026-11-03): sync-manual fails open on embedding (issue #343)

**Status:** Accepted amendment. `sync-manual` is the one path where an embedding outage does not stop the run. It writes manual notes to SQLite and FTS, which are the durable store, before touching the vector index. A note without a vector is still a note the user owns, can search with BM25, can link and can see on the web.

Before this change, the CLI opened the index up front and refused to run without the credential, and the web button required it too. An outage in the middle of the run left the note in SQLite with no vector. The next sync skipped it on its semantic checksum, so the note never got a vector, `auto-connections` or body edges.

- **Lazy index.** `sync._Vectors` opens the index on first use. Without a credential (`credentials.embedding_ready`) it never opens.
- **Outage mid-run.** An error that `is_llm_unavailable` classifies stops further embeds for the rest of the run. The run itself continues.
- **Pending notes.** A note or source whose vector was not written is counted in `embedding_pending`, and `embedding_offline` gives the reason.
- **What still stops the run.** Any other embedding error fails only that note (#342). `sqlite3.Error` still stops the run.
- **Skipping is by both hashes.** A ZTL is skipped only when its semantic checksum **and** its `embedding_input_hash` are current. A source is skipped only when its vector is in Chroma. The next sync that reaches the index writes what is pending, without the note being edited.
- **Visibility.** `StateDB.count_notes_pending_embedding` feeds `zettel status` and `zettel doctor`.
- **Web.** `sync` is no longer in `preconditions._EMBEDDING`.

Every other phase keeps this ADR's fail-fast, including `connect`, whose search is strict.

## Addendum (2026-12-06): harvest source-card embedding fails open (issue #484)

**Status:** Accepted amendment. `idx.upsert_source` in `_process_file` runs before chunking and used to abort the file when the remote embedding provider was unreachable: the source stayed `processing_status='in_progress'` and never gained chunks. That call now fails open, the same way `sync-manual` does. An error `is_llm_unavailable` classifies is logged, the source is listed in `HarvestOutcome.embedding_pending`, and chunking continues to `completed`. Any other embedding error still propagates. Bibliography LLM unavailability still stops the inbox. A later harvest of the same unchanged file retries the vector when it is missing from the `sources` collection and does not re-chunk. `_complete_incomplete_source` retries it too, so a crash after a failed embed still heals on resume.

