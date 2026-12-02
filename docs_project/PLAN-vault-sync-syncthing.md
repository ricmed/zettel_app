# Plano de Execução — Sincronização do Vault via Syncthing e Auto-Sync

> **Status:** Planejamento aprovado para registro · aguardando confirmação para executar na branch e no GitHub.
> **Repositório:** `ricmed/zettel_app` · **Board:** Project 3 (`Zettel - Board`)

---

## 1. Objetivo e Decisões Aprovadas

Estruturar e finalizar a sincronização bidirecional da pasta `vault/` entre a instância online na VPS (Web UI + MCP/Grok Bot) e os PCs locais **Windows** e **Linux** via **Syncthing**, com disparo automático de `sync-manual` no worker da web quando alterações externas chegarem, seguindo todas as convenções do repositório (`.cursor/rules/entrega.mdc`, `.cursor/rules/python-ruff.mdc`, `.cursor/skills/gh-project-task/SKILL.md`, `.github/pull_request_template.md` e ADRs).

### Decisões aprovadas pelo usuário

1. **GitHub & Backlog:** criar o milestone **`Sincronização do vault`**, o Épico + 3 sub-tarefas no Project 3 via `tools/gh_project_task.py`, e criar também uma tarefa futura separada no backlog para `export-source`/`import-source` (processamento de PDFs com GPU local → instância online).
2. **Política de auto-sync após escritas online e na subida (Opção A):**
   - Manter o auto-sync ativo também após edições feitas pela própria VPS (Web/MCP), garantindo que `retention.flush` permaneça sempre atualizado e que nenhuma edição concorrente chegada via Syncthing seja perdida.
   - Manter `VaultWatcher.reset()` na inicialização do `WebWorker` (não dispara `sync` sozinho a cada restart do container).
3. **ADRs:** registrar a decisão arquitetural como **Addenda** em `ADR-023` e `ADR-066` (com entrada no `ADR-INDEX.md`), sem criar um novo número de ADR.

---

## 2. Como funciona o sync (Máquina Local ↔ Online)

A regra fundamental é: **apenas `vault/` é sincronizado entre as máquinas — nunca `data/`** (`state.db` em WAL e `chroma/` são exclusivos da VPS; sincronizar bancos binários abertos corrompe o SQLite/Chroma).

```mermaid
sequenceDiagram
    participant PC as Obsidian (Windows / Linux)
    participant ST_PC as Syncthing (PC)
    participant ST_VPS as Syncthing Sidecar (VPS uid 1000)
    participant Vault as /app/vault (Volume compartilhado)
    participant WW as WebWorker + VaultWatcher
    participant DB as StateDB + FTS5 + Chroma

    Note over PC,DB: Fluxo 1 — Offline / Local → Online
    PC->>ST_PC: Cria ou edita nota .md / imagem
    ST_PC-->>ST_VPS: Transfere delta criptografado P2P (porta 22000) ou Relay
    ST_VPS->>Vault: Grava arquivo com PUID=1000 / PGID=1000
    WW->>Vault: Varredura leve (mtime_ns, size) a cada 10s
    Note over WW: Aguarda 15s sem novas mudanças (debounce)
    WW->>DB: Verifica data/zettel.lock livre e enfileira job sync (auto)
    WW->>DB: Executa run_sync_manual() + retention.flush()
    WW->>Vault: Escreve note_id/origin/auto-connections/auto-backlinks
    WW->>WW: VaultWatcher.reset() (evita loop)

    Note over PC,DB: Fluxo 2 — Online (Web UI / Grok Bot) → Local
    DB->>Vault: Web UI ou Grok Bot cria/edita nota .md em /app/vault
    ST_VPS-->>ST_PC: Detecta alteração e envia ao PC em segundos
    ST_PC->>PC: Arquivo atualizado aparece no Obsidian
```

### Detalhamento passo a passo

1. **Na sua máquina (Windows ou Linux):** você cria ou edita notas normalmente no Obsidian (ou cola imagens). O Syncthing sincroniza **todas as pastas do `vault/`** (`00_Inbox/`, `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/`, `50_Projetos/`, `90_Assets/`, `99_Templates/`, `.claude/skills/` e `.obsidian/`), ignorando apenas arquivos de estado volátil por dispositivo via `.stignore` (`.obsidian/workspace*.json`, `.obsidian/graph.json`, `.obsidian/**/cache`, `.*.part`, etc.).

| Pasta em `vault/` | Sincronizada pelo Syncthing? | Dispara `VaultWatcher` (`sync-manual`)? | Papel |
|---|---|---|---|
| `00_Inbox/` (incl. `Review/`) | **Sim** | Não | Rascunhos, respostas do `ask` e artigos ficam sincronizados; `sync-manual` ignora `00_Inbox/` por design. |
| `10_Sources/` | **Sim** | **Sim** | Adotado/atualizado no SQLite, Chroma e Estante (`mirror.py`). |
| `20_Literature/` (`{Citekey}/`) | **Sim** | **Sim** | Adotado no SQLite (`manual_lit` + `retention.flush`). |
| `30_Permanent/` | **Sim** | **Sim** | Adotado no SQLite, FTS5, grafo e Chroma. |
| `40_MOCs/` | **Sim** | **Sim** | Adotado no SQLite e atualiza `auto-moc-backrefs`. |
| `50_Projetos/` | **Sim** | **Sim** | Mesas `.md` e `.canvas` sincronizam e `retention.flush` salva o `.md` no SQLite. |
| `90_Assets/` | **Sim** | Indireto (via `.md`) | Imagens e capas sincronizam direto; colar numa nota dispara o `sync` pelo `.md`. |
| `99_Templates/`, `.claude/skills/`, `.obsidian/` | **Sim** *(exceto cache/workspace)* | Não | Templates, skills, plugins e hotkeys sincronizam entre os dispositivos. |

*(Pastas internas do Syncthing como `.stversions/` e `.stfolder` são ignoradas pelos leitores do Zettel.)*

2. **Transporte criptografado:** assim que o PC estiver online, o Syncthing envia apenas os blocos alterados para o sidecar `syncthing` na VPS (conexão direta na porta `22000` TCP/UDP ou via relay padrão do Syncthing se estiver atrás de NAT).
3. **Permissões na VPS:** o sidecar roda com `PUID=1000` e `PGID=1000` — o mesmo UID do usuário `zettel` no container principal — garantindo que tanto o Syncthing quanto a Web UI / MCP possam ler e escrever em `/app/vault`.
4. **Detecção automática e debounce:** o `WebWorker` (que já roda no processo da interface web) faz uma varredura leve por `stat()` (`mtime_ns` e `size`) nas pastas `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/` e `50_Projetos/` a cada **10 s** (`web.auto_sync_interval_seconds`). Quando detecta mudança, espera **15 s** sem novas edições (`web.auto_sync_debounce_seconds`) para não disparar no meio de um lote de sincronia.
5. **Execução segura com trava única:** após o debounce, verifica se `data/zettel.lock` está livre (`lock_holder`) e enfileira um job `sync` (`{"source": "auto"}`) na fila única `web_jobs`. O `run_sync_manual` indexa as notas manuais no SQLite, FTS5, grafo de wikilinks, Estante, `90_Assets/`, Chroma e roda `retention.flush()`. Ao concluir, atualiza o baseline do `VaultWatcher` para que as escritas do próprio `sync` (`note_id`, `auto-connections`, `auto-backlinks`) não disparem um segundo sync.
6. **Como ficam as diferentes pastas:**
   - **ZTL / LIT / SRC / MOC manuais:** adotadas/atualizadas automaticamente no `state.db`, FTS5, grafo e Chroma (visíveis na Web e para o Grok Bot).
   - **Estante (`10_Sources/`):** lida dinamicamente por `library/mirror.py` por `mtime`/tamanho ao abrir `/books` e atualizada também no `sync`.
   - **Mesas (`50_Projetos/`):** lidas direto do disco; mudanças chegam instantaneamente e ficam protegidas por `version` (409 em caso de edição simultânea).
   - **Notas geradas pelo pipeline (`origin: pipeline` / `hub_pipeline`):** `sync-manual` não as re-adota nem re-embeda; `retention.flush()` mantém o texto e o FTS5 atualizados no SQLite.
   - **Exclusões feitas offline:** por segurança, o `sync` automático não roda `--prune` (apagar um arquivo offline não apaga a linha do banco sozinho; para podar notas manuais apagadas, rode `python -m zettel sync-manual --prune`).
   - **Conflitos (`.sync-conflict-*.md`):** se a mesma nota for editada nos dois lados antes de sincronizar, o Syncthing preserva os dois arquivos sem sobrescrever. O Zettel ignora arquivos `.sync-conflict-*` em todos os leitores e o `zettel doctor` passa a emitir aviso listando conflitos pendentes para revisão manual.
7. **Processar SRC/PDF localmente vs. na VPS:**
   - **SRC manual** (ficha de livro na Estante, bibliografia, resumo, impressões) e **LIT/ZTL manuais**: funcionam 100% pelo Syncthing + auto-sync.
   - **Pipeline completo de PDF (`harvest` / `extract` / `connect`) com GPU local:** **não** sincroniza só com `vault/`, porque grava `extracted_text`, `chapters`, `chunks`, `concepts`, `note_connections` e `provenance_json` no `state.db` local (e `sync-manual` na VPS pula notas `origin: pipeline`). Para usar GPU local hoje, use `zettel backup` / `restore` (`.zettelbak`); no dia a dia, envie o PDF em `/documents` na VPS; e para o futuro fica registrada a issue de backlog `export-source`/`import-source`.

---

## 3. Revisão Crítica do Trabalho Já Iniciado em `main`

Os 12 arquivos modificados e 3 novos estão atualmente **sem commit diretamente em `main`**. A revisão técnica identificou **5 pontos** que serão corrigidos na execução deste plano:

1. **Workflow Git (`main` suja):** mover as alterações da `main` para a branch `feat(vault-sync)/syncthing-auto-sync` via `git checkout -b`, mantendo `main` intacta no commit `feb047b`.
2. **Bug de busy-loop de CPU em `zettel/vault_watch.py`:** em `VaultWatcher.next_wait()`, quando `debounce` já expirou (`now - _changed_at >= debounce`) mas o enfileiramento foi adiado porque `data/zettel.lock` estava ocupado (CLI ou MCP segurando a trava), `max(0.05, debounce - (now - _changed_at))` devolve `0.05` s. O `WebWorker` passa a acordar **20 vezes por segundo**, varrendo o vault e testando o lock em loop apertado até a trava liberar.
   - **Correção:** adicionar parâmetro `retry_wait: float = 2.0` em `next_wait()` e retornar `min(wait, retry_wait)` sempre que `remaining <= 0` (além de repassar `_LOCK_RETRY_SECONDS` no `WebWorker._idle_wait_seconds()`).
3. **Leitores do vault que ainda não filtram `.sync-conflict-*.md` nem `.stversions/`:** varredura em todos os `.glob()` / `.rglob()` de `zettel/` identificou pontos adicionais que podem ler uma cópia de conflito (ou arquivo arquivado em `.stversions/`) no lugar da nota real:
   - `zettel/library/sources.py` (`source_note_path`, `source_note_paths`, `find_surviving_source`)
   - `zettel/new_note.py` (`resolve_src_in_vault` na linha 126 e `next_manual_chunk_index` na linha 241)
   - `zettel/vault.py` (`sync_source_costs_to_vault` na linha 826; além de `vault_notes_with_malformed_blocks` na linha 221 e `partition_vault_notes` na linha 375 para não apontar falsos positivos de `.stversions/` nem apagar cópias de conflito no `init --reset`)
   - `zettel/gardener.py` (`orphan_moc_files` na linha 584)
   - `zettel/purge_source.py` (`_strip_dead_links` na linha 209)
   - **Correção:** aplicar `is_sync_artifact(path)` nesses pontos e adicionar `find_sync_conflicts(vault_path)` (varrendo **todas** as pastas do vault, pulando `.stversions/`, `.stfolder`, `.obsidian/cache` e `.trash/`) + linha de alerta no `zettel doctor` (`zettel/cli/diagnostics.py`).
4. **Condição de corrida no teste `tests/test_vault_watch.py`:** `test_web_worker_auto_syncs_new_manual_note_once` acessa `worker._watcher.check(...)` na thread principal *antes* de `worker.stop()` (enquanto a thread do worker ainda está viva) e usa `interval=0.01` que pode cair apenas no short-circuit de intervalo.
   - **Correção:** chamar `worker.stop()` antes de inspecionar o watcher, validar `worker._watcher._baseline == snapshot_vault(vault)` diretamente e adicionar teste de regressão para o busy-loop de lock (`next_wait` retorna `2.0` s após debounce expirado).
5. **Documentação completa pendente:** falta atualizar `README.md`, `CLAUDE.md`, `docs/configuracao.md`, `docs/notas-manuais.md`, `docs/operacao.md`, completar `docs/sincronizacao.md` (seção sobre processamento local de SRC/PDF) e registrar os addenda em `ADR-023`, `ADR-066` e `ADR-INDEX.md`.

---

## 4. Branch, Tarefas e Commits (`.cursor/rules/entrega.mdc`)

### Branch
- **`feat(vault-sync)/syncthing-auto-sync`** criada a partir do `HEAD` atual (`feb047b`), preservando `main` limpa.

### Milestone no GitHub (`ricmed/zettel_app`)
- **`Sincronização do vault`** (criado via `gh api repos/ricmed/zettel_app/milestones`).

### Tarefas no Project 3 (`Zettel - Board`) via `tools/gh_project_task.py`

1. **Épico (pai):**
   - **Título:** `Sincronizar o vault via Syncthing com auto-sync na interface web`
   - **Comando:**
     `.venv/Scripts/python.exe tools/gh_project_task.py add --title "Sincronizar o vault via Syncthing com auto-sync na interface web" --body-file <tmp_epic.md> --priority p1 --area web --no-parent --milestone "Sincronização do vault"`
   - **Escopo:** coordena proteção contra artefatos de conflito, watcher de alterações externas com auto-sync e infraestrutura Docker + documentação operacional.

2. **Sub-tarefa 1:**
   - **Título:** `Ignorar artefatos do Syncthing nos leitores do vault e alertar conflitos no doctor`
   - **Comando:**
     `.venv/Scripts/python.exe tools/gh_project_task.py add --title "Ignorar artefatos do Syncthing nos leitores do vault e alertar conflitos no doctor" --body-file <tmp_t1.md> --priority p1 --area cli --parent <ID_EPICO> --milestone "Sincronização do vault"`
   - **Arquivos a tocar:** `zettel/vault.py`, `zettel/sync.py`, `zettel/retention.py`, `zettel/library/book_file.py`, `zettel/library/sources.py`, `zettel/projects.py`, `zettel/new_note.py`, `zettel/gardener.py`, `zettel/purge_source.py`, `zettel/cli/diagnostics.py`, `tests/test_vault_watch.py`.

3. **Sub-tarefa 2:**
   - **Título:** `Adicionar watcher de alterações externas no vault com auto-sync no WebWorker`
   - **Comando:**
     `.venv/Scripts/python.exe tools/gh_project_task.py add --title "Adicionar watcher de alterações externas no vault com auto-sync no WebWorker" --body-file <tmp_t2.md> --priority p1 --area web --parent <ID_EPICO> --milestone "Sincronização do vault"`
   - **Arquivos a tocar:** `zettel/vault_watch.py`, `zettel/config.py`, `config/config.yaml`, `zettel/web_app.py`, `tests/test_vault_watch.py`.

4. **Sub-tarefa 3:**
   - **Título:** `Adicionar sidecar Syncthing no Docker Compose e documentar sincronização, ADRs e guias`
   - **Comando:**
     `.venv/Scripts/python.exe tools/gh_project_task.py add --title "Adicionar sidecar Syncthing no Docker Compose e documentar sincronização, ADRs e guias" --body-file <tmp_t3.md> --priority p2 --area web --parent <ID_EPICO> --milestone "Sincronização do vault"`
   - **Arquivos a tocar:** `docker-compose.yml`, `.gitignore`, `docs/sincronizacao.md`, `docs/INDICE.md`, `docs/interface-web.md`, `docs/configuracao.md`, `docs/notas-manuais.md`, `docs/operacao.md`, `README.md`, `CLAUDE.md`, `docs/adrs/generated/WEB/ADR-023-sqlite-backed-job-queue-single-worker.md`, `docs/adrs/generated/MANUAL/ADR-066-obsidian-offline-authoring.md`, `docs/adrs/ADR-INDEX.md`.

5. **Tarefa futura (backlog separado, fora desta branch):**
   - **Título:** `Exportar e importar fonte processada localmente com GPU para a instância online`
   - **Comando:**
     `.venv/Scripts/python.exe tools/gh_project_task.py add --title "Exportar e importar fonte processada localmente com GPU para a instância online" --body-file <tmp_t4.md> --priority p3 --area cli --no-parent --no-milestone`
   - **Escopo:** comando futuro `zettel export-source` / `zettel import-source` para transportar uma fonte completa (SQLite + vault + `90_Assets/`) processada com GPU local fazendo merge aditivo no `state.db` da VPS sem sobrescrever o que foi editado online.

### Comentários e Commits (após código e testes)

- Em cada uma das 3 sub-tarefas e no épico, postar comentário via `gh issue comment <id> --body-file ...` detalhando o que foi feito, decisões (Opção A, addenda em ADR-023/ADR-066), correção do busy-loop no lock, o que ficou de fora (export/import de fonte GPU) e resultado dos testes.
- Commits semânticos em PT-BR (uma frase no assunto referenciando `(#<id>)`, sem fechar a issue):
  1. `feat(sync): ignora artefatos do Syncthing nos leitores do vault e alerta conflitos no doctor (#<ID1>)`
  2. `feat(web): adiciona watcher do vault com auto-sync no worker web (#<ID2>)`
  3. `docs(sync): adiciona sidecar Syncthing, guia operacional e atualiza README, CLAUDE e ADRs (#<ID3>)`
- Quando você solicitar abertura de PR, preencher conforme `.github/pull_request_template.md` listando `ADR-023`, `ADR-066`, `ADR-030` e `ADR-005` e o checklist de conformidade.

---

## 5. Contexto: ADRs, `README.md`, `CLAUDE.md` e `docs/`

| Documento / ADR | Situação | O que ganha (ou justificativa se não muda) |
|---|---|---|
| `docs/adrs/generated/WEB/ADR-023-sqlite-backed-job-queue-single-worker.md` | **Atualizar (Addendum)** | Registrar que o worker ocioso varre `vault/` com `VaultWatcher` (debounce, respeito a `data/zettel.lock` via `lock_holder`, retry de 2 s quando ocupado, política conservadora após edições online) e enfileira `sync` na mesma fila única sem broker ou segundo processo. |
| `docs/adrs/generated/MANUAL/ADR-066-obsidian-offline-authoring.md` | **Atualizar (Addendum)** | Registrar a sincronização externa restrita a `vault/` (nunca `data/`), o filtro `is_sync_artifact` contra `.sync-conflict-*` e temporários do Syncthing nos leitores, e o alerta no `zettel doctor`. |
| `docs/adrs/ADR-INDEX.md` | **Atualizar** | Adicionar *Status Update* (2026-12-02) resumindo os addenda em ADR-023 e ADR-066. |
| `ADR-001`, `ADR-004`, `ADR-005`, `ADR-030`, `ADR-072`, `ADR-073` | **Não mudam** | O desenho preserva SQLite/Chroma só na VPS, `config.yaml` YAML-first, `sync-manual` como ponto único de adoção sem portão, `backup`/`restore` para migração de `state.db` e o processo único web+MCP. |
| `CLAUDE.md` | **Atualizar** | Documentar `vault.is_sync_artifact` / `find_sync_conflicts` (`sync`, `retention`, Estante, Mesas, `new_note`, `gardener`, `doctor`), `zettel/vault_watch.py` no `WebWorker` e as novas chaves `web.auto_sync_interval_seconds` / `web.auto_sync_debounce_seconds` (0.0 no schema, 10/15 no YAML). |
| `README.md` | **Atualizar** | Adicionar `[Sincronização do vault](docs/sincronizacao.md)` na tabela `## Documentação`, mencionar o auto-sync na seção `## Interface web` e listar o bloco `web.*` na tabela `## Configuração`. |
| `docs/configuracao.md` | **Atualizar** | Adicionar o bloco `web:` ao catálogo completo (incluindo `auto_sync_interval_seconds` e `auto_sync_debounce_seconds`) e nota explicando que `0` desliga o watcher. |
| `docs/sincronizacao.md` | **Atualizar** | Acrescentar seção **"Processar SRC/PDF no computador local"** explicando manual vs. pipeline com GPU local (`backup`/`restore` vs. `/documents` na VPS). |
| `docs/INDICE.md` e `docs/interface-web.md` | **Já atualizados** | Já referenciam `docs/sincronizacao.md`; conferir consistência final. |
| `docs/notas-manuais.md` e `docs/operacao.md` | **Atualizar (link)** | Comportamento de `sync-manual`, retenção e backup não muda; apenas adicionar link em `## Ver também` apontando para `sincronizacao.md`. |

---

## 6. Alterações Propostas por Entrega

### Entrega 1 — Proteção contra artefatos Syncthing e diagnóstico (`#<ID1>`)

#### [MODIFY] `zettel/vault.py`
- Manter `is_sync_artifact(path: Path) -> bool` (já adicionado).
- Em `sync_source_costs_to_vault` (linha ~826), ignorar `is_sync_artifact(candidate)`.
- Em `vault_notes_with_malformed_blocks` (linha ~221), ignorar pastas ocultas (`.stversions/`, `.obsidian/`, `.trash/`, `.claude/`) e `is_sync_artifact(path)`.
- Em `partition_vault_notes` (linha ~375), manter arquivos `is_sync_artifact(path)` em `kept` (nunca removê-los no `init --reset`, mesmo se o frontmatter tiver `origin: pipeline`).
- Adicionar `find_sync_conflicts(vault_path: Path) -> list[Path]` varrendo **todas** as pastas do vault (`vault_path.rglob("*")`, pulando `.stversions`, `.stfolder`, `.trash` e `.obsidian/cache`) por arquivos cujo nome casa com `_SYNCTHING_CONFLICT_RE` (retornando caminhos ordenados).

#### [MODIFY] `zettel/library/sources.py`, `zettel/new_note.py`, `zettel/gardener.py`, `zettel/purge_source.py`
- Filtrar `is_sync_artifact(path)` ao listar `.md` em:
  - `zettel/library/sources.py`: `source_note_path`, `source_note_paths` e `find_surviving_source` (linhas ~23–62)
  - `zettel/new_note.py`: `resolve_src_in_vault` (linha ~126) e `next_manual_chunk_index` (linha ~241)
  - `zettel/gardener.py`: `orphan_moc_files` (linha ~584)
  - `zettel/purge_source.py`: `_strip_dead_links` (linha ~209)

#### [MODIFY] `zettel/cli/diagnostics.py`
- Em `zettel doctor`, chamar `find_sync_conflicts(cfg.vault_path)` (importado localmente na função, respeitando a regra #3 da CLI em `tests/test_cli.py`).
- Adicionar linha `"Conflitos de sincronizacao (Syncthing)"` na tabela do `doctor`: quando houver arquivos de conflito, marcar falha/aviso listando a quantidade e os caminhos relativos ao vault; quando vazio, marcar `OK` (`"nenhum"`).

*(Já implementado em `zettel/sync.py`, `zettel/retention.py`, `zettel/library/book_file.py` e `zettel/projects.py`.)*

---

### Entrega 2 — Correção do `VaultWatcher` / `WebWorker` e testes (`#<ID2>`)

#### [MODIFY] `zettel/vault_watch.py`
- Atualizar assinatura de `next_wait`:
  ```python
  def next_wait(
      self,
      *,
      interval: float,
      debounce: float,
      default: float,
      retry_wait: float = 2.0,
  ) -> float:
      """How long the idle worker should sleep before the next poll or debounce check."""
      if interval <= 0:
          return default
      now = self._clock()
      wait = min(default, interval)
      if self._last_check is not None:
          wait = min(wait, max(0.05, interval - (now - self._last_check)))
      if self._changed_at is not None:
          remaining = debounce - (now - self._changed_at)
          if remaining <= 0:
              return min(wait, max(0.05, retry_wait))
          wait = min(wait, max(0.05, remaining))
      return wait
  ```
- Isso garante que, quando o debounce já venceu mas o lock está ocupado, o worker aguarde `retry_wait` (`2.0` s) em vez de `0.05` s (eliminando o busy-loop de 20 scans/s).

#### [MODIFY] `zettel/web_app.py`
- Em `WebWorker._idle_wait_seconds()`, passar `retry_wait=_LOCK_RETRY_SECONDS`.
- Manter Opção A já implementada: `reset()` na subida de `WebWorker.start()` (quando `interval > 0`) e após `sync`/`restore` concluídos com sucesso em `WebWorker._execute()`.

#### [MODIFY] `tests/test_vault_watch.py`
- Em `test_web_worker_auto_syncs_new_manual_note_once`: chamar `worker.stop()` **antes** de inspecionar o watcher e verificar `worker._watcher._baseline == snapshot_vault(vault)`.
- Adicionar `test_vault_watcher_does_not_busy_spin_when_debounce_elapsed_and_lock_busy` validando que `next_wait(...)` retorna `2.0` s (e não `0.05` s) após o debounce expirar.
- Adicionar teste cobrindo `library/sources.py` (`source_note_path`, `source_note_paths`, `find_surviving_source`), `new_note.py` (`resolve_src_in_vault`, `next_manual_chunk_index`), `gardener.py` (`orphan_moc_files`), `purge_source.py` (`_strip_dead_links`), `vault_notes_with_malformed_blocks` / `partition_vault_notes` (inclusive ignorando `.stversions/`), e `find_sync_conflicts` detectando conflitos inclusive em `00_Inbox/`.

*(Já implementado em `zettel/config.py` e `config/config.yaml`.)*

---

### Entrega 3 — Infraestrutura Docker, Documentação e ADRs (`#<ID3>`)

#### [MODIFY] `docs/sincronizacao.md`
- Adicionar seção objetiva **"Processar SRC/PDF no computador local"** explicando:
  - Notas/fichas manuais (`origin: manual`) sincronizam direto via Syncthing + auto-sync.
  - Pipeline de PDFs (`harvest`/`extract`/`connect` com GPU local) grava estado estrutural no `state.db` e exige transporte via `zettel backup` / `restore` hoje (ou processar na própria VPS em `/documents`), até a implementação futura de `export-source`/`import-source`.

#### [MODIFY] `README.md`, `CLAUDE.md`, `docs/configuracao.md`, `docs/notas-manuais.md`, `docs/operacao.md`
- Atualizar conforme mapeado na Seção 5.

#### [MODIFY] `docs/adrs/generated/WEB/ADR-023-sqlite-backed-job-queue-single-worker.md`, `docs/adrs/generated/MANUAL/ADR-066-obsidian-offline-authoring.md`, `docs/adrs/ADR-INDEX.md`
- Adicionar os respectivos addenda e atualizar o índice de ADRs.

*(Já implementado em `docker-compose.yml`, `.gitignore`, `docs/INDICE.md` e `docs/interface-web.md`.)*

---

## 7. Plano de Verificação

### Verificação automatizada (antes dos commits)

1. **Ruff (`.cursor/rules/python-ruff.mdc`):**
   ```powershell
   .venv/Scripts/python.exe -m ruff check zettel tests --fix
   .venv/Scripts/python.exe -m ruff format zettel tests
   .venv/Scripts/python.exe -m ruff check zettel tests --statistics
   ```
2. **Testes direcionados:**
   ```powershell
   .venv/Scripts/python.exe -m pytest tests/test_vault_watch.py tests/test_config.py tests/test_sync.py tests/test_library_books.py tests/test_cli_commands.py tests/test_web_package.py tests/test_web_state.py tests/test_web.py tests/evals/test_measurement_map.py -n auto -v
   ```
3. **Verificação de branch e estado:**
   - `git branch --show-current` → `feat(vault-sync)/syncthing-auto-sync`
   - `git log main -1 --oneline` → `feb047b` (`main` intacta)
   - `git status --short` → working tree limpo após os 3 commits semânticos

### Verificação manual (após deploy na VPS)

1. Subir o sidecar `syncthing` (`PUID=1000`, `PGID=1000`) montando o mesmo volume de `vault/` na VPS/Coolify.
2. Criar `.stignore` na raiz do vault na VPS, no Windows e no Linux; parear os Device IDs.
3. **Offline → Online:** criar uma nota manual no Obsidian (Windows/Linux), aguardar ~25 s e confirmar o job `sync` automático em `/runs` na Web UI e a nota acessível em `/notes` e pelo Grok Bot.
4. **Online → Offline:** criar/editar uma ficha ou nota pelo Grok Bot ou Web UI e confirmar a chegada automática no Obsidian nos dois PCs.
5. **Conflito:** colocar um arquivo de teste `*.sync-conflict-20261202-170000-TEST123.md` em `30_Permanent/` e rodar `zettel doctor` (deve alertar o conflito e `sync-manual` deve ignorá-lo).
