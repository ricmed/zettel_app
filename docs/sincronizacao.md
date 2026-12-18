# Sincronização

[← Voltar ao README](../README.md)

O estado (`state.db`) e o vault andam juntos entre a VPS e o PC. O papel de cada instância fica em `sync.role`: `hub` responde o sync, `replica` puxa o `sync.upstream_url`, `autonomous` não tem par. O bearer é `ZETTEL_SYNC_TOKEN`.

Não há serviço Syncthing no `docker-compose.yml`. Não há GUI na porta 8384 nem domínio de sincronia de arquivos.

## O que viaja

| O quê | Como |
|---|---|
| Linhas do banco (fontes, chunks, notas, arestas, cache de LLM) | Payload do sqlite-sync em `POST /sync/push` e `GET /sync/pull` |
| Markdown das notas e imagens de `90_Assets/` | Com `sync.carry_note_bodies`. A nota no disco é mescla em três vias. A imagem vai pelo hash. A capa da estante entra em `asset_blobs` na gravação e de novo antes da limpeza, para o sync não apagar o arquivo |
| `00_Inbox/`, `99_Templates/`, `.claude/skills/`, `*.canvas`, JSON de `.obsidian/` (inclusive `graph.json`) | `vault_files` (caminho + SHA-256) e `GET /sync/blob/{sha256}` |
| `workspace.json`, `workspace-mobile.json`, `.obsidian/cache` | Ficam na máquina. São o que está aberto ali |

Apagar um arquivo no Obsidian apaga a linha. `zettel sync-manual --undelete` devolve o texto dentro de `sync.undelete_hours` (24 h).

## Auto-sync na web

Com `web.auto_sync_interval_seconds` maior que zero, o worker olha `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/` e `50_Projetos/`. Um toque que não muda os bytes não enfileira `sync`. A réplica usa `sync.interval_seconds` (`60` s após o fim de cada rodada por padrão; `null` acompanha o intervalo do watcher). Cada arquivo de `vault_files` sobe apenas uma vez por `(upstream_url, sync_epoch)`, e arquivos com `mtime_ns` e `size` inalterados em `vault_files` ou `90_Assets/` não são relidos do disco nem carregados do banco.

Um push com o vault quieto não relê os Markdown e não abre o Chroma; o índice fecha no fim do job. Esse push compara o hash já guardado com a base da mescla e não carrega o corpo da nota quando eles coincidem.

```yaml
web:
  auto_sync_interval_seconds: 10
  auto_sync_debounce_seconds: 15
sync:
  role: autonomous
  upstream_url: ""
  interval_seconds: 60
  carry_note_bodies: false
```

Na VPS o papel é `hub`. No PC é `replica`, com `upstream_url` apontando para a VPS. A réplica não vira hub se a VPS cair.

Para ficar igual à VPS de uma vez, no PC:

```bash
python -m zettel db-sync --from-hub
```

O comando baixa o banco, o Chroma e o vault, inclusive `.claude/skills/`. A época não muda e o embedding não é chamado de novo. Código 0 imprime `Igual ao hub`.

## Stack dual local (hub + réplica na mesma máquina)

Para exercitar o sync e o MCP do hub **sem** deploy na VPS: hub em Docker (`127.0.0.1:5000`) e réplica em uvicorn no host (`127.0.0.1:5001`), com `data/` e `vault/` isolados sob `.local-instances/`. Scripts: `scripts/local-dual-init.ps1`, `local-dual-up.ps1`, `local-dual-down.ps1`, `local-dual-doctor.ps1`. Roteiro e critérios de aceite: [docs_project/ROTEIRO-teste-sync-local-dual.md](../docs_project/ROTEIRO-teste-sync-local-dual.md). O roteiro VPS↔PC continua em [docs_project/ROTEIRO-teste-sync-vps-pc.md](../docs_project/ROTEIRO-teste-sync-vps-pc.md).

## Ver também

- [Notas manuais e proveniência](notas-manuais.md)
- [Interface web](interface-web.md)
- [Configuração](configuracao.md)
- [Operação](operacao.md)
