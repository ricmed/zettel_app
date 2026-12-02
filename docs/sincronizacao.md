# Sincronização do Vault (Syncthing)

[← Voltar ao README](../README.md)

Guia enxuto para manter o `vault/` sincronizado em tempo real entre a VPS (Web UI + MCP/Grok Bot) e seus PCs **Windows** e **Linux** usando **Syncthing**, com disparo automático de `sync-manual` no servidor.

---

## Como funciona

- **Sincronize apenas `vault/` — nunca `data/`.** O `state.db` (SQLite) e o `chroma/` ficam exclusivamente na VPS; sincronizar bancos binários abertos corrompe os dados.
- **Todas as pastas do `vault/` sincronizam** (`00_Inbox/`, `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/`, `50_Projetos/`, `90_Assets/`, `99_Templates/`, `.claude/skills/` e `.obsidian/`), ficando de fora no `.stignore` apenas os arquivos de estado volátil por dispositivo (`workspace*.json`, `graph.json`, `cache`).
- **Online → Offline (VPS → Obsidian):** notas criadas ou editadas pela interface web ou pelo Grok Bot aparecem nos seus PCs em segundos.
- **Offline → Online (Obsidian → VPS):** ao detectar mudanças em `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/` ou `50_Projetos/`, o worker da web aguarda uma janela de silêncio e enfileira o job `sync` automaticamente (respeitando `data/zettel.lock`).

| Pasta em `vault/` | Sincronizada pelo Syncthing? | Dispara auto-sync (`sync-manual`)? | Observação |
|---|---|---|---|
| `00_Inbox/` (incl. `Review/`) | **Sim** | Não | Rascunhos, respostas do `ask` e artigos sincronizam; `sync-manual` ignora `00_Inbox/` por design. |
| `10_Sources/` | **Sim** | **Sim** | Adotado/atualizado no SQLite, Chroma e Estante (`mirror.py`). |
| `20_Literature/` (`{Citekey}/`) | **Sim** | **Sim** | Adotado no SQLite (`manual_lit` + `retention.flush`). |
| `30_Permanent/` | **Sim** | **Sim** | Adotado no SQLite, FTS5, grafo e Chroma. |
| `40_MOCs/` | **Sim** | **Sim** | Adotado no SQLite e atualiza `auto-moc-backrefs`. |
| `50_Projetos/` | **Sim** | **Sim** | Mesas `.md` e `.canvas` sincronizam e `retention.flush` salva no SQLite. |
| `90_Assets/` | **Sim** | Indireto (via `.md`) | Imagens e capas sincronizam direto; colar numa nota dispara o `sync` pelo `.md`. |
| `99_Templates/`, `.claude/skills/`, `.obsidian/` | **Sim** *(exceto cache/workspace)* | Não | Templates, skills, plugins e hotkeys ficam iguais nos dispositivos. |

Em [`config/config.yaml`](../config/config.yaml) (`web:`):

```yaml
web:
  auto_sync_interval_seconds: 10   # intervalo da varredura (0 desliga)
  auto_sync_debounce_seconds: 15   # aguarda N s sem novas edições antes de rodar sync
```

---

## 1. VPS (Docker Compose / Coolify)

O [`docker-compose.yml`](../docker-compose.yml) já traz o serviço opcional `syncthing` com o mesmo `uid 1000` (`PUID=1000`, `PGID=1000`) do usuário `zettel`, garantindo que o servidor continue conseguindo gravar nos arquivos sincronizados.

### Com Docker Compose direto

```bash
docker compose --profile syncthing up -d
```

Para acessar a interface web do Syncthing (`8384`) sem expô-la na internet, abra um túnel SSH a partir do seu PC:

```bash
ssh -N -L 8384:127.0.0.1:8384 usuario@sua-vps
```

Depois abra `http://127.0.0.1:8384` no navegador.

### No Coolify

1. No serviço/stack do `zettel`, adicione o bloco `syncthing` (sem a linha `profiles: ["syncthing"]`) montando **o mesmo volume** de `vault/` que o container `zettel` usa em `/app/vault`, mapeado como `/vault` no Syncthing.
2. Mantenha `PUID=1000` e `PGID=1000`.
3. Libere a porta `22000` (TCP e UDP) no firewall da VPS para transferência direta P2P (ou use os relays públicos padrão do Syncthing sem abrir portas).
4. Para a porta `8384`, use túnel SSH ou um proxy com autenticação em **Settings → GUI** (usuário e senha fortes).

### Configuração da pasta na VPS

Na UI do Syncthing da VPS:

- **Folder Path:** `/vault`
- **Folder ID / Label:** `zettel-vault`
- **File Versioning:** *Simple File Versioning* (ex.: manter `5` versões) para proteger contra exclusões acidentais.
- Defina uma senha na GUI (**Actions → Settings → GUI**).

---

## 2. Arquivo `.stignore` na raiz do vault

Crie um arquivo `.stignore` dentro de `vault/` (na VPS ou no primeiro PC antes de parear; o Syncthing não sincroniza o próprio `.stignore`, então copie-o para cada máquina):

```text
// Arquivos de estado por dispositivo do Obsidian (geram conflito à toa)
.obsidian/workspace.json
.obsidian/workspace-mobile.json
.obsidian/graph.json
.obsidian/cache
.obsidian/**/cache

// Escritas atômicas temporárias do Zettel
.*.part

// Lixo de sistema operacional
.DS_Store
Thumbs.db
desktop.ini

// Opcional: descomente se não quiser rascunhos da revisão no Obsidian local
// 00_Inbox/Review
```

---

## 3. PC Windows e PC Linux

### Windows

1. Instale o **Syncthing** (ou **SyncTrayzor** para ícone na bandeja).
2. Abra a UI local (`http://127.0.0.1:8384`), copie o **Device ID** (Actions → Show ID) e pareie com o Syncthing da VPS.
3. Aceite a pasta `zettel-vault` apontando para a pasta local do seu vault (ex.: `D:\Obsidian\Zettel`).
4. Abra essa pasta como vault no Obsidian.

### Linux

```bash
# Exemplo Debian/Ubuntu (ou gerenciador de pacotes da sua distro)
sudo apt install syncthing
systemctl --user enable --now syncthing
```

Acesse `http://127.0.0.1:8384`, pareie o **Device ID** com a VPS e aponte a pasta `zettel-vault` para o diretório local do vault (ex.: `~/Obsidian/Zettel`).

### Cuidado no Obsidian (Windows e Linux)

- **Mantenha desligado** *Trigger Templater on new file creation* nas configurações do plugin Templater caso receba notas criadas pela VPS com o Obsidian aberto ([notas-manuais.md](notas-manuais.md#o-vault-já-sai-pronto-para-o-obsidian)). Use **Templater: Create new note from template** (ou o atalho do template) para criar notas manuais.
- Ative *Simple File Versioning* nos PCs também se quiser proteção local adicional.

---

## 4. Conflitos e limites conhecidos

- **Conflitos (`.sync-conflict-*.md`):** se a mesma nota for editada offline nos dois lados antes da sincronia, o Syncthing nunca sobrescreve — ele cria um arquivo `...sync-conflict-AAAAMMDD-HHMMSS-ID.md` ao lado. O Zettel (`sync-manual`, `retention`, Estante, Mesas, `new_note`, `gardener`, `purge_source` e o watcher) **ignora automaticamente** arquivos `.sync-conflict-*`, temporários `.syncthing.*` / `~syncthing~*` e o histórico `.stversions/`. O `zettel doctor` lista conflitos pendentes para você revisar, consolidar na nota original e apagar o arquivo `.sync-conflict-*`.
- **Notas geradas pelo pipeline (`origin: pipeline` / `hub_pipeline`):** o `sync-manual` pula a re-adoção/re-embedding dessas notas; o `retention.flush` atualiza o corpo e o FTS5 no SQLite, mas não re-embeda no Chroma nem atualiza arestas manuais dessas notas.
- **Notas apagadas offline:** apagar um `.md` no Obsidian não remove a linha do banco automaticamente (por segurança, o auto-sync roda `sync-manual` sem `--prune`). Para remover notas manuais apagadas também do SQLite/Chroma, rode `python -m zettel sync-manual --prune` na CLI.

---

## 5. Processar SRC/PDF no computador local

| Tipo de processamento local | Funciona só com Syncthing? | O que fazer |
|---|---|---|
| **SRC manual** (ficha na Estante, bibliografia, resumo, impressões) e **LIT/ZTL manuais** (`origin: manual`) | **Sim, 100%** | Crie/edite no Obsidian ou via CLI local; o Syncthing envia para a VPS e o auto-sync atualiza SQLite, FTS5, Estante e Chroma. |
| **Pipeline completo de PDF** (`harvest` / `extract` / `connect` com GPU local) | **Não** | O pipeline grava estado estrutural (`extracted_text`, `chapters`, `chunks`, `concepts`, `note_connections`, `provenance_json`, `assets`) no `state.db` local, e `sync-manual` na VPS pula notas `origin: pipeline`. Para usar GPU local hoje, exporte `.zettelbak` da VPS em `/backup`, rode no PC e restaure de volta (sem editar online nesse intervalo); no dia a dia, envie o PDF em `/documents` na própria VPS. |

---

## Ver também

- [Notas manuais e proveniência](notas-manuais.md) — como o `sync-manual` adota notas do Obsidian
- [Interface web](interface-web.md) — fila de jobs e MCP
- [Operação](operacao.md) — retenção, `rebuild` e backup cifrado
