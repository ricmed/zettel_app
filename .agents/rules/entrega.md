---
trigger: always_on
---

# Entrega

Fonte única do fluxo de entrega: `CONTRIBUTING.md` (espelho de `.cursor/rules/entrega.mdc`; mantenha ambos sincronizados).

- **Modo Plan**: todo plano inclui a seção **Branch, tarefas e commits** preenchida (branch, títulos/escopo de issues, o que muda em ADRs/`README.md`/`CLAUDE.md` e commits previstos). Só execute após aprovação.
- **Branch**: a partir do HEAD no formato `tipo(escopo)/descricao-curta`.
- **Tarefas no Project #3 (`ricmed/zettel_app`)**: sempre via skill `gh-project-task` e `tools/gh_project_task.py` (o MCP `github` não cobre GitHub Projects v2; o script usa HTTP Python compatível com o proxy TLS do sandbox). Título imperativo em PT-BR.
- **Contexto e PRs**: leia a seção relevante de `CLAUDE.md`, `README.md` e `docs/adrs/ADR-INDEX.md`. Ao abrir PR, siga `.github/pull_request_template.md` e `docs/code-review-adr-checklist.md`.
- **Comentário na issue**: após código e testes, comente o que foi feito, decisões, o que ficou de fora e problemas (`add_issue_comment` via MCP `github` ou `gh issue comment <id> --body-file ...`).
- **Commit**: semântico em PT-BR com `(#<id>)` no assunto (vincula sem fechar); detalhe e decisões ficam no comentário da issue.
