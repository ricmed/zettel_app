---
trigger: glob
globs: "**/*.py"
description: Padrões Python/Ruff do zettel_app — geração e verificação antes de encerrar
---

# Python / Ruff (zettel_app)

Espelho nativo para Antigravity de `.cursor/rules/python-ruff.mdc` (mantenha ambos sincronizados).

Ao criar ou editar código Python em `zettel/` ou `tests/`:

## Estilo (evite os erros mais comuns do Ruff aqui)

- Tipos opcionais: `str | None`, `Path | None` — **não** `Optional[str]` (`UP045`).
- Com `from __future__ import annotations`, não use aspas desnecessárias em anotações (`UP037`).
- Imports ordenados: stdlib → terceiros → `zettel` (`I001`); remova imports não usados (`F401`).
- `datetime.now(timezone.utc)` (ou tz explícito) — não `datetime.now()` sem tz (`DTZ005`).
- Não use `except Exception:` amplo sem necessidade (`BLE001`); prefira exceções específicas.
- Sem variáveis atribuídas e não usadas (`F841`); sem `_ = x` descartado sem motivo (`RUF059`).
- Evite `def f(x=mutable_or_call())` em defaults de API (`B008`) — Typer/FastAPI às vezes exigem; só use quando o framework pedir.

## Antes de encerrar a tarefa

Se você alterou qualquer `.py`:

```powershell
.venv/Scripts/python.exe -m ruff check zettel tests --fix
.venv/Scripts/python.exe -m ruff check zettel tests --fix --unsafe-fixes
.venv/Scripts/python.exe -m ruff format zettel tests
.venv/Scripts/python.exe -m ruff check zettel tests --statistics
```

Corrija o que restar (especialmente nos arquivos que **você** editou). O CI também valida com `ruff check zettel tests` e `ruff format --check zettel tests`.

Regras PLR/TRY ruidosas, `S608`, `BLE001`, `SIM102`, `S110`, `S112` e `B904` estão em `ignore` (dívida legada / resiliência). `tests/**` ignora `S101`, `S108`, `E402`, etc. Typer/FastAPI: `B008` em `zettel/cli/**` e `zettel/web/**`. `S101` em `zettel/article_graph/**`.

Configuração completa: `[tool.ruff]` em `pyproject.toml`.
