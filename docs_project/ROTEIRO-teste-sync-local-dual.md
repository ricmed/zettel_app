# Roteiro — stack dual local (hub Docker + réplica uvicorn + MCP)

Simula a topologia VPS (hub) ↔ PC (réplica) **na mesma máquina**, sem Coolify e sem PR. Use para validar sync e o MCP do hub antes de abrir o PR.

O `config.yaml` do repositório continua `sync.role: autonomous`. Papéis e tokens do dual ficam em `.env.hub` e `.local-instances/replica/.env` (gerados pelo init; gitignored).

| Instância | Como sobe | UI | Dados |
|---|---|---|---|
| Hub | Docker (`zettel-hub-local`) | `http://localhost:5000` | `.local-instances/hub/{data,vault}` |
| Réplica | uvicorn no host | `http://127.0.0.1:5001` | `.local-instances/replica/{data,vault}` |

**Pastas nunca compartilhadas.** A sincronização é só HTTP (`/sync/*` + bootstrap). MCP do agente/plugin aponta para o **hub**: `http://localhost:5000/mcp`.

## Pré-requisitos

1. Docker Desktop ligado.
2. `.venv` e `.env` na raiz com `GOOGLE_API_KEY` (embedding Gemini; sem ela o `init` não cria Chroma e o bootstrap responde 409).
3. Stack compose **normal** parado (`docker compose down` no projeto do diretório), para liberar a porta 5000 e não misturar containers.
4. Syncthing do vault **desligado** durante o teste (dois canais de sync invalidam o checklist).
5. Extensão `cloudsync` no Windows (`zettel doctor` na réplica; DLL em `zettel/resources/cloudsync/`).

## 1. Init

Na raiz do repo:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-dual-init.ps1
```

O script:

- cria `.local-instances/hub` e `.local-instances/replica`
- gera `.env.hub` e `.local-instances/replica/.env` (chaves API copiadas do `.env` raiz; **tokens de sync/MCP/session novos**, não os da VPS; `TORCH_EXTRA=cpu`)
- gera `.local-instances/replica/config/config.yaml` (data/vault relativos; prompts/taxonomia absolutos ao repo)
- faz build da imagem `zettel-app-hub-local` e `zettel init` no hub
- aborta se `chroma.sqlite3` não existir

`-Force` regenera tokens e tenta init de novo. O hub começa **vazio** (sem copiar o acervo de produção).

## 2. Up

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-dual-up.ps1
```

Sobe o hub, espera `/login`, roda `db-sync --from-hub -c` na réplica (uvicorn parado) e sobe a réplica em `:5001`. Os scripts exportam o `.env` da réplica e `ZETTEL_CONFIG` no processo antes do CLI: importar `zettel.web.security` dispara `create_app()` no `__init__` do pacote web, e sem isso o bootstrap herdaria o `.env` da raiz (VPS).

No browser use **hostnames distintos** para não misturar cookies (`zettel_session` não isola por porta):

- Hub: `http://localhost:5000`
- Réplica: `http://127.0.0.1:5001`

## 3. Doctor / smoke MCP

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-dual-doctor.ps1
```

Confere `doctor` e `db-sync` nos dois papéis, compara `sync_epoch` e faz smoke MCP no hub: `POST /mcp` com bearer, `initialize` e `tools/list` (não use GET).

Plugin Antigravity/Cursor: [`.agents/plugins/zettel-mcp/mcp_config.json`](../.agents/plugins/zettel-mcp/mcp_config.json) já aponta para `http://127.0.0.1:5000/mcp`. Preencha `ZETTEL_MCP_TOKEN` com o valor de `.env.hub`.

Bot na nuvem (Grok) **não** alcança localhost sem túnel; túnel fica fora deste roteiro.

## 4. Checklist de sync

Espere ~20 s entre gestos (intervalo da réplica = 5 s + debounce do watcher).

1. No hub (`localhost:5000`), crie uma nota manual curta com título reconhecível. Ela deve aparecer em `.local-instances/replica/vault/30_Permanent/` sem copiar arquivo.
2. Edite outro parágrafo dessa nota no vault da réplica (ou na UI `127.0.0.1:5001`). O parágrafo novo deve aparecer no hub; o que você não tocou continua.
3. Apague a nota no hub. Na réplica, arquivo e linha somem no próximo ciclo. `zettel sync-manual --undelete --config .local-instances/replica/config/config.yaml` (dentro da janela de `undelete_hours`) deve devolver o texto se você testar undelete.
4. `local-dual-doctor.ps1` de novo: epoch igual nos dois.

## 5. Down

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-dual-down.ps1
```

Para uvicorn e `compose down` do projeto `zettel-hub-local`. **Não** apaga `.local-instances/` nem `.env.hub`.

Para zerar o teste: `down`, apague `.local-instances/`, rode `init` de novo (`-Force` se quiser tokens novos).

## Avisos

- Código do hub: bind-mount de `zettel/`, `prompts/` e `config/` (`:ro`). Mudança de código no working tree exige **restart** do container (sem `--reload`). Mudança de deps/`uv.lock` exige rebuild.
- SQLite/Chroma do hub ficam em bind mount NTFS do Docker Desktop: risco conhecido de WAL. Smoke curto; se corromper, apague `.local-instances/hub/data` e rode init de novo.
- O volume `model-cache` do projeto `zettel-hub-local` **não** compartilha cache com o stack compose normal (primeiro harvest de PDF pode baixar modelos de novo).
- Após editar código no hub, `docker compose ... restart zettel` (via os mesmos `-f` / `--env-file` dos scripts) ou `local-dual-down` + `local-dual-up -SkipBootstrap` se a réplica já estiver alinhada.

## Ver também

- Roteiro VPS↔PC: [ROTEIRO-teste-sync-vps-pc.md](ROTEIRO-teste-sync-vps-pc.md)
- [docs/sincronizacao.md](../docs/sincronizacao.md)
- [docs/interface-web.md](../docs/interface-web.md) (MCP)
- [docs/instalacao.md](../docs/instalacao.md) (Docker)
