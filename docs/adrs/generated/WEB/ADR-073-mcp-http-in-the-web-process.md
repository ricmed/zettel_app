# ADR-073: MCP HTTP in the Web Process

**Status:** Accepted
**Date:** 2026-11-30
**Issue:** #449 (epic #448)
**Depends on:** [ADR-062: Web Handlers Run in the Threadpool](./ADR-062-web-handlers-run-in-threadpool.md), [ADR-063: Web Login Without a Secret Oracle](./ADR-063-web-login-without-secret-oracle.md)
**Related to:** [ADR-022: FastAPI Server-Rendered Web Interface](./ADR-022-fastapi-server-rendered-jinja2.md), [ADR-023: SQLite-Backed Job Queue](./ADR-023-sqlite-backed-job-queue-single-worker.md)

## Context and Problem Statement

A bot (Grok, Cursor, Claude) and the person at the browser both need the vault. A second process would grow a second pipeline. The bot's token must not be the web password, and nothing computed from that token may leave the server: ADR-063 exists because an HMAC of a known message is an offline oracle.

The installed SDK is `mcp` 2.3.0. Its streamable HTTP app accepts `stateless_http=True`.

## Decision Drivers

* One process, the FastAPI app that already serves the UI. TLS stays on the proxy that is already in front of uvicorn.
* The bearer is only compared, the same way `password_ok` compares `SESSION_SECRET`.
* SQLite, Chroma and the LLM stay off the single worker's event loop (ADR-062).
* A tool description is not a security boundary. The code decides what runs.
* Text from the vault is data. It is not rewritten, and it is not an instruction.

## Decision Outcome

1. **`/mcp` is mounted in the existing app.** `Mount("/mcp", app=mcp.streamable_http_app(streamable_http_path="/"))`. The host lifespan enters `mcp.session_manager.run()`, because a mounted sub-app's lifespan does not run.
2. **The transport is stateless.** `mcp` 2.3.0 supports `stateless_http=True` on `streamable_http_app`. Each POST is a new transport with no `Mcp-Session-Id`. The connection is born ready, so a tool call does not need a stored initialize. `json_response=True` returns one JSON body. A later SDK without this mode would keep initialize plus `Mcp-Session-Id`, and this ADR would say so. The protocol test covers the mode that is mounted.
3. **The bearer is `ZETTEL_MCP_TOKEN`, compared and nothing else.** `security.mcp_token_ok` compares bytes in constant time. No HMAC, no stored hash, no cookie. It is not `SESSION_SECRET`. Unset, `/mcp` answers 503. Wrong, 401. Failures use a separate `LoginThrottle` on `app.state`, so guessing the MCP token does not lock the browser. A short token (under 32 characters) is a `doctor` failure, same floor as the web password.
4. **The check sits between the body limit and the app.** Outermost are the security headers, then the body limit, then the bearer on `/mcp`. The SDK's host check runs inside the app, on the `Host` header only. `X-Forwarded-Host` is ignored. The default allowlist is loopback (`web.mcp_allowed_hosts`). A host outside it gets 421 from the SDK. On the VPS the public name is added to that list; `doctor` reports it and reminds that the bearer needs the proxy's TLS. The app does not terminate TLS and does not open a tunnel.
5. **Chunked bodies are counted only on `/mcp`, up to 1 MiB.** Every other route, including the 10 GiB restore, still refuses a body without `Content-Length`.
6. **Two switches, both false.** `web.mcp_allow_write` and `web.mcp_allow_paid` gate the bot. The model cannot turn them on. With both off, the bot can read the shelf and the notes. `buscar_obra` is a network read: it works with both off, takes no client URL, and counts toward the call ceiling. `sugerir_ligacoes` writes the file and opens the index, so it needs both switches.
7. **The lock is for writers and for Chroma.** A SQLite read (schema, shelf card, note, shelf list, FTS) does not take `data/zettel.lock`. A write or an index open takes it with surface `mcp` and releases it when the call ends. Busy, the tool returns the same holder text as the web's 409.
8. **Tools run off the event loop.** The function registered with the SDK is `async def`. Its only `await` is `anyio.to_thread.run_sync` of a synchronous body. FastAPI handlers, including the chat, stay plain `def`.
9. **Ceilings, in process.** 60 calls per minute and 20 paid jobs per day, in the style of `LoginThrottle`. Past the ceiling the tool returns an error and does not enqueue. The log line is the tool name, ok or error, and the response size. The note body is not a log field. Unexpected errors go through the web's `safe_error`.
10. **Long work uses the queue that already exists.** `catalogar` and `buscar_por_significado` run in the call, under the lock, like `POST /studio/catalog` and `POST /notes/semantica`. `perguntar`, `escrever_artigo` and `cadastrar_nota` with a model enqueue `ask`, `article` and `manual-ztl-from-lit` only when `confirmar` is true. That flag avoids an accidental spend by a cooperative client. What stops the bot from spending is `web.mcp_allow_paid`, not the flag. There is no new web operation.
11. **The UI chat does not use the bearer or the two switches.** The logged-in person is the authority. A write or a paid tool becomes a `pending` row in `chat_messages`. The POST reads that row, validates the arguments again, runs it once and marks it `done`. A second POST does not run it again. Reloading the page keeps the card. The model sees at most the last 20 messages or 24 000 characters. The page shows the saved thread, without the 20 000 character cut applied to Markdown tool results handed back to a model.
12. **Vault text is delimited as data.** Each field from the vault, a catalog or a book record comes back inside a fenced block with a fixed line that it is data, not an instruction. The note itself is not rewritten. No pipeline prompt changes for this. The sentence lives in `prompts/chat.md` and in the block the tool returns. `structuredContent` does not repeat that prose. It keeps identifiers, version, page, counts, score, status, enums and the `markdown` key, which is the same fenced block (#455).

### Consequences

* Leaking `ZETTEL_MCP_TOKEN` exposes the tools the YAML has switched on. It does not expose a shell, and it does not log into the UI.
* `doctor` fails while the token is absent or short, because `/mcp` would answer 503 or would be using a weak bearer. A public allowlist is reported, not failed: that is the VPS.
* The web test suite starts the MCP lifespan on every `TestClient`. The session manager runs once per app instance.

## Alternatives

* **A second process and a private port.** Rejected: two pipelines, two locks, and a token that still has to be compared the same way.
* **Reuse `SESSION_SECRET` as the bearer.** Rejected: the UI password and the bot token are different secrets, and a bot stored on grok.com must not be the browser password. ADR-063 is unchanged; this ADR points at it.
* **Trust `confirmar: true` as the security boundary.** Rejected: the model is the caller, so it can send the argument. The switches are the boundary for the bot. The chat never lets the model send it.
* **Stateful streamable HTTP.** Available, and rejected while `stateless_http` exists: a bot then has to store `Mcp-Session-Id` between calls. The installed SDK has the stateless mode, so that is what is mounted.

## References

* `zettel/mcp/server.py`, `zettel/mcp/auth.py` — mount, stateless transport, bearer, budgets
* `zettel/web/server.py` — lifespan enters `session_manager.run()`
* `zettel/web/hardening.py` — chunked body only on `/mcp`, 1 MiB
* `zettel/web/security.py` — `mcp_token_ok`
* `zettel/credentials.py`, `zettel/cli/diagnostics.py` — `doctor`
* `tests/test_mcp_auth.py`, `tests/test_web_hardening.py`

## Addendum: operational switches, exact `/mcp` route and `mcp-remote`

* `WebConfig` still defaults `mcp_allow_write` and `mcp_allow_paid` to `false`, while the repository's operational `config/config.yaml` enables both (`true`) for the deployed instance (`tests/test_mcp_auth.py` continues pinning the schema defaults).
* Exact `/mcp` (without a trailing slash) is registered via `Route("/mcp", endpoint=_McpExact(mcp_app))` in `zettel/web/server.py` before `Mount("/mcp", ...)` so Starlette never emits a `307` redirect behind a TLS-terminating proxy.
* OAuth remains out of scope (`/.well-known/oauth-*` is not implemented); clients whose remote-HTTPS connector expects OAuth (e.g. Grok Bot) connect through a stdio command bridge (`mcp-remote` with `--transport http-only` and `Authorization:Bearer <ZETTEL_MCP_TOKEN>`).
