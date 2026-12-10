# AGENTS.md

Entrypoint do repositório `zettel_app` para o **Antigravity**.

> **Regra de leitura sob demanda (*progressive disclosure*):**
> O `CLAUDE.md` (~66 KB) contém os invariantes detalhados por fase, limiares medidos e *seams* de teste, excedendo o teto de 24 KB por regra do Antigravity. **Antes de editar qualquer módulo, leia a seção correspondente de `CLAUDE.md` e os ADRs citados em `docs/adrs/ADR-INDEX.md`.**
> Novas regras arquiteturais continuam indo para `CLAUDE.md` + ADR/`docs/`; mantenha este `AGENTS.md` enxuto (< 24.000 bytes).

## Convenções Inegociáveis

- **Idioma**: conteúdo gerado pelo sistema em **PT-BR** por padrão (`config.yaml`). Este arquivo, `CLAUDE.md` e identificadores de código ficam em inglês (ou PT-BR nos docs de processo); o módulo **Estante** (`zettel/library/`) mantém comentários e valores em PT-BR.
- **Sem retrocompatibilidade**: vault e `state.db` são dados de desenvolvimento (`zettel init --reset`). Não adicione shims, fallbacks nem migrações para dados antigos.
- **Dependências via `uv`**: PyTorch vem via Docling e exige extra explícito (`uv sync --extra cu126` ou `uv sync --extra cpu`). Execute comandos sempre via `.venv/Scripts/python.exe` ou `uv run --no-sync` (um `uv run` puro remove o extra do torch).
- **Vault e nomes**:
  - Pastas: `00_Inbox/`, `10_Sources/` (SRC = ficha da Estante), `20_Literature/` (índice na raiz + `{Citekey}/` granular), `30_Permanent/`, `40_MOCs/`, `50_Projetos/` (Mesas), `90_Assets/`.
  - Arquivos: `PREFIX - IDENTIFIER - slug.md` (`AuthorYear` para SRC/LIT índice; `LIT - AuthorYear - pNNN - topic-NNNN.md` para LIT granular; ULID para ZTL/MOC/PRJ). Nunca coloque `@`, `/`, `\` ou `..` em caminhos do vault.
  - Escreva arquivos do vault com `newline="\n"` (no Windows evita CRLF).
  - Blocos gerenciados (`zettel/vault.py`): exatamente 1 marcador inicial e 1 final, ou ausente (`MalformedManagedBlock` aborta a escrita sem tocar no texto do usuário).
- **IDs**: fontes `@citekey`; chunks `source_id::chapter_id::short_hash`; conceitos `{chunk_id}::concept::{8 hex}`; notas/MOCs/projetos ULID.
- **Timestamps (`zettel/time.py`)**: use `now_utc_iso()`, `now_vault_iso`, `now_filename_ts`, `vault_date_iso` e `format_local_datetime`. Datetimes *naive* são rejeitados.
- **Console Windows `cp1252`**: não use setas Unicode nem caracteres especiais em help strings da CLI (`UnicodeEncodeError`).
- **ChromaDB**: metadados aceitam apenas `str|int|float|bool`; listas são serializadas por `_sanitize_metadata()`.
- **Entrega (branches, tasks, Project #3, PRs, commits)**: siga `CONTRIBUTING.md` (regra ativa em `.agents/rules/entrega.md`).

## Comandos Essenciais e Testes

```powershell
# Setup inicial (escolhe cu126/cpu automaticamente, cria .env, init, doctor)
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1

# CLI (todos os subcomandos passam por aqui)
.venv/Scripts/python.exe -m zettel <command>
.venv/Scripts/python.exe -m zettel doctor

# Web UI (app FastAPI separado, porta padrão 5000)
.venv/Scripts/python.exe -m uvicorn zettel.web:app --host 0.0.0.0 --port 5000

# Loop rápido de edição (pula testes slow, em paralelo)
.venv/Scripts/python.exe -m pytest -m "not slow" -n auto

# Paridade completa com o CI (.github/workflows/tests.yml)
.venv/Scripts/python.exe -m pytest -n auto --cov

# Lint e formatação (Ruff — .agents/rules/python-ruff.md e pyproject.toml)
.venv/Scripts/python.exe -m ruff check zettel tests --fix
.venv/Scripts/python.exe -m ruff format zettel tests

# Testes direcionados
.venv/Scripts/python.exe -m pytest tests/test_pipeline_smoke.py -v
.venv/Scripts/python.exe -m pytest tests/test_docs_adr_references.py -v
.venv/Scripts/python.exe -m pytest tests/evals/ -v
.venv/Scripts/python.exe -m pytest tests/ -k web
.venv/Scripts/python.exe -m zettel.evals.replay evals/configs/current-ask.yaml
```

### Invariantes da Suíte de Testes

- **Suíte hermética**: `tests/conftest.py` bloqueia qualquer conexão fora de loopback (`NetworkBlockedInTests`) e remove variáveis `*_PROXY`.
- **Doubles e fixtures**: use `token_hash_embedding` e `FakeVectorIndex` de `tests/fakes.py` (`tests/test_fakes_contract.py` proíbe imports diretos entre arquivos de teste). Nunca use `allow_fallback=True` no Chroma.
- **Helpers compartilhados**: `tests/web_support.py` (`web_test_client`, `login`, `wait_for_job`) e `tests/cli_support.py` (`cli_instance`).
- **Mapa de medições**: alterar `prompts/` ou renomear chaves monitoradas exige atualização em `evals/measurement_map.yaml` (`tests/evals/test_measurement_map.py`).

## Tabela de Roteamento (Módulo → Onde Ler Antes de Editar)

| Área / Arquivos | Seção em `CLAUDE.md` | Docs & Contratos Adicionais |
| :--- | :--- | :--- |
| `zettel/harvester/`, `paging.py` | *Phase 1 — harvest* / *Duplicate detection* | `docs/pipeline.md`, ADRs `011`, `012`, `013`, `014`, `027`, `046` |
| `zettel/extractor.py`, `review.py` | *Phase 2 — extract* / *Phase 2b — review* / *Images* | `docs/pipeline.md`, ADRs `015`–`018`, `025` |
| `zettel/connector/`, `citation.py` | *Phase 3 — connect* / *Citation provenance* / *Corroboration* | ADRs `043`, `045`, `051`, `053` |
| `zettel/gardener*.py`, `garden_entries.py` | *Phase 4 — garden* / *Phase 4b — hubs* | ADRs `019`–`021`, `060`, `061` |
| `zettel/retrieval.py`, `graph.py`, `ask.py`, `article*.py` | *Hybrid retrieval + GraphRAG* | `docs/recuperacao.md`, ADRs `003`, `009`, `010`, `028`, `029` |
| `zettel/db_sync/` | *Instance sync* | `docs/sincronizacao.md`, ADRs `072`, `075` |
| `zettel/library/`, `project*.py`, `manuscript*.py` | *Estante* / *Mesa* | `docs/interface-web.md`, ADRs `067`–`070` |
| `zettel/web/`, `web_app.py`, `zettel/mcp/` | *Web UI* | `docs/interface-web.md`, ADRs `022`, `023`, `039`, `062`, `063`, `073` |
| `zettel/state/`, `index.py`, `vault.py`, `llm.py`, `config.py` | *Shared infrastructure* / *LLM provider pattern* | `tests/test_state_package.py`, `tests/test_managed_blocks_properties.py` |
| `zettel/cli/` | *CLI* (3 regras AST em `tests/test_cli.py`) | `docs/cli.md`, `tests/test_cli_commands.py`, ADRs `026`, `032` |
| `zettel/evals/`, `evals/`, `zettel/decision/` | *Ask evaluation harness* / *Typed decision layer* | `evals/measurement_map.yaml`, `tests/test_threshold_boundaries.py`, ADRs `038`, `055` |
| Revisão arquitetural e ADRs | *Where to read more* | `docs/adrs/ADR-INDEX.md`, `docs/code-review-adr-checklist.md` |

## Skills, Regras e MCPs no Antigravity

- **Regras em `.agents/rules/`**:
  - `entrega.md` (`always_on`): ponteiro para `CONTRIBUTING.md` (mantenha sincronizado com `.cursor/rules/entrega.mdc`).
  - `python-ruff.md` (`glob: **/*.py`): estilo Python/Ruff e comandos de verificação (mantenha sincronizado com `.cursor/rules/python-ruff.mdc`).
- **Skill `gh-project-task`** (carregada via `.agents/skills.json` → `.cursor/skills/gh-project-task/SKILL.md`): obrigatória para criar cards no **Project #3 (`Zettel - Board`)** via `tools/gh_project_task.py`.
- **MCP `github`**: use para consultar/comentar issues, vincular sub-issues e abrir/revisar PRs (seguindo `.github/pull_request_template.md`). No terminal sandbox do Windows, se `gh.exe` falhar com erro TLS `x509` do proxy local, use `issue_write` / `add_issue_comment` do MCP `github` e peça ao usuário rodar `tools/gh_project_task.py add --title "..."` localmente para fixar no Project #3.
- **MCP `context7`**: consulte docs atualizadas de bibliotecas (`FastAPI`, `Typer`, `Pydantic`, `ChromaDB`, `Docling`, `LangGraph`, `LiteLLM`).
- **Skill global `adrs-management`**: use ao criar, auditar, renumerar ou vincular ADRs em `docs/adrs/`.
- **Plugin opcional `.agents/plugins/zettel-mcp/`**: conecta ao endpoint `/mcp` local (`http://127.0.0.1:5000/mcp`, ADR-073) após preencher `ZETTEL_MCP_TOKEN` e habilitar o plugin na UI do Antigravity.
