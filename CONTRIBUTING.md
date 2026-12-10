# Fluxo de Entrega e Contribuição (`zettel_app`)

Este documento é a fonte única de verdade para o fluxo de trabalho de humanos e agentes de IA (Antigravity, Cursor, Claude Code) neste repositório.

## 1. Modo Plan

No modo Plan, todo plano inclui a seção **Branch, tarefas e commits** já preenchida com nomes, títulos, arquivos afetados e o que muda (ou não muda) em ADRs, `README.md` e `CLAUDE.md`. A execução só começa após aprovação explícita do plano.

## 2. Branches

- Crie a branch a partir do `HEAD` (ou de `main` quando a entrega for independente).
- Formato: `tipo(escopo)/descricao-curta`
  - Exemplo: `refactor(lit-note)/update-image-management`

## 3. Tarefas no GitHub Project #3 (`ricmed/zettel_app`)

- **Escopo**: uma issue por entrega independente, vinculada ao **Project #3 ("Zettel - Board")** com status inicial `Todo`.
- **Título**: em **PT-BR**, imperativo e orientado ao resultado (sem prefixo de conventional commit).
- **Estrutura do corpo (Markdown)** — omita seções vazias:
  - `## Resumo`
  - `## Motivação`
  - `## User story`
  - `## Contrato / comportamento`
  - `## Arquivos a tocar`
  - `## Fora de escopo`
  - `## Critérios de aceite` (`- [ ] ...`)
  - `## Testes`
  - `## Dependências`
- **Criação e vínculo ao Project #3**:
  - Use **sempre** a skill `gh-project-task` e o script `tools/gh_project_task.py` (o servidor MCP `github` não possui tools de GitHub Projects v2).
  - O script é idempotente por título entre issues abertas, aplica labels padronizadas (`--priority p0`..`p5`, `--area cli|extract|harvest|ask|evals|web`, `--type-label enhancement|bug`), vincula sub-issues (`--parent <id>` ou `--no-parent`), associa milestone (`--milestone` ou `--no-milestone`), adiciona ao Project #3 e define `Status = Todo`.
  - Exemplo:
    ```powershell
    .venv/Scripts/python.exe tools/gh_project_task.py add `
      --title "TITULO" `
      --body-file PATH_TO_BODY.md `
      --priority p3 `
      --area cli `
      --no-parent `
      --no-milestone
    ```
- **Hierarquia**: crie Epics, Milestones, tarefas-pai e vincule sub-issues conforme a necessidade.
- **Limitação no terminal sandbox do Antigravity (Windows)**: `tools/gh_project_task.py` usa cliente HTTP Python (`urllib` + `SSL_CERT_FILE`) com token local (`GH_TOKEN`/`GITHUB_TOKEN` ou `gh auth token`) e funciona normalmente dentro do sandbox. Já comandos diretos de rede do `gh.exe` (como `gh pr create` e `gh issue comment`) ainda falham com `x509: certificate signed by unknown authority` no proxy local; nesses casos, use o MCP `github` (`create_pull_request`, `add_issue_comment`, `sub_issue_write`).

## 4. Contexto e Conformidade Arquitetural

Antes de modificar código:

1. Leia a seção correspondente de `CLAUDE.md` (invariantes, *seams* de teste e limiares medidos).
2. Consulte os ADRs aplicáveis em `docs/adrs/ADR-INDEX.md` e o guia correspondente em `docs/INDICE.md`.
3. Revise os critérios de `docs/code-review-adr-checklist.md`.
4. Atualize `CLAUDE.md`, `README.md`, `docs/` e ADRs apenas quando o comportamento ou a arquitetura mudar (e mantenha `CLAUDE.md` abaixo de 80 KB / 1.500 caracteres por linha).

## 5. Pull Requests e CI

- Ao abrir um PR (via `gh pr create` ou MCP `github` `create_pull_request`), siga integralmente `.github/pull_request_template.md` (incluindo *Related ADRs* e *ADR Compliance Checklist*).
- Use o MCP `github` para ler issues/PRs, comentar (`add_issue_comment`), vincular sub-issues (`sub_issue_write`) e revisar PRs (`pull_request_read`, `pull_request_review_write`).
- Paridade com o CI (`.github/workflows/tests.yml`):
  ```powershell
  .venv/Scripts/python.exe -m ruff check zettel tests
  .venv/Scripts/python.exe -m ruff format --check zettel tests
  .venv/Scripts/python.exe -m pytest -q -n auto --cov
  ```
- Mudanças em prompts (`prompts/`) ou chaves monitoradas em `evals/measurement_map.yaml` exigem atualização do mapa para passar no job `measurements` e em `tests/evals/test_measurement_map.py`.

## 6. Comentário Pós-Entrega na Issue

Depois que código e testes passarem, publique um comentário na issue correspondente descrevendo:
- o que foi feito;
- decisões tomadas;
- o que ficou de fora;
- problemas encontrados.

Use `gh issue comment <id> --body-file ...` ou a tool `add_issue_comment` do MCP `github`.

## 7. Commits

- Commit semântico em **PT-BR**, com uma frase clara que baste para entender a mudança.
- O número da issue entra no assunto como `(#123)` (vincula sem fechar a issue).
- Detalhes, decisões e problemas ficam no comentário da issue, não no corpo do commit.
- Exemplo: `fix(lit): coloca a explicação da imagem na primeira ocorrência (#412)`
- Adicione ao stage e faça commit **apenas** do que foi alterado na sessão atual.
