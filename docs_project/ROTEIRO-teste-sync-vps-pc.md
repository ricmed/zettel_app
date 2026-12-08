# Roteiro — testar o sync entre a VPS e o PC

A VPS é o hub. O PC, com internet, é a réplica e puxa a web da VPS. O Syncthing não entra neste teste.

Os dois lados precisam estar na branch `feat(sync)/sincronizacao-entre-instancias`. O `config.yaml` operacional do repositório continua com `sync.role: autonomous` e `sync.carry_note_bodies: false`. Este roteiro muda a configuração de cada instância, não o padrão do repositório.

Antes de ligar os papéis, os dois bancos precisam da mesma época. Sem isso o pull responde 409 e nada se mistura.

## 0. Guarde o que já existe

Na VPS, faça um backup pelo caminho que você já usa (`zettel backup` ou a página `/backup`).

No PC, se o `data/state.db` local tiver alguma coisa que a VPS não tem, exporte também:

```powershell
.venv\Scripts\python.exe -m zettel db-sync --export data\pc-antes.db
```

O passo 2 substitui o banco local pelo da VPS.

## 1. Coloque esta branch na VPS

No Coolify, faça o deploy de `feat(sync)/sincronizacao-entre-instancias`, não do `main`. Esse compose não sobe mais o serviço Syncthing. Pare o Syncthing do vault no PC durante o teste. Se os dois canais ficarem ligados, o arquivo e a linha viajam por caminhos diferentes.

No painel do Coolify, nas variáveis de ambiente deste recurso (não no arquivo do repositório):

| Variável | Valor na VPS |
|---|---|
| `ZETTEL_SYNC_TOKEN` | a mesma senha longa do PC. Sem ela, `/sync/push` responde 503 |
| `ZETTEL_SYNC_ROLE` | `hub` |
| `ZETTEL_SYNC_UPSTREAM_URL` | vazio (não crie, ou deixe em branco) |
| `ZETTEL_SYNC_CARRY_NOTE_BODIES` | `true` |
| `ZETTEL_PUBLISH_PORT` | `5001` se este recurso é o segundo na VPS e o antigo ainda ocupa a 5000. `5000` se este deploy substitui o recurso que já escuta a 5000 |

`carry_note_bodies: true` nas duas pontas. Com `false`, as notas em Markdown não viajam. Reinicie o container depois de salvar as variáveis.

Confira na VPS:

```bash
docker compose exec zettel python -m zettel doctor
docker compose exec zettel python -m zettel db-sync
```

O doctor deve dizer papel `hub`, token configurado e extensão `cloudsync.so` presente. Anote o `sync_epoch`.

## 2. Iguale o banco do PC ao da VPS

No PC, fique nesta mesma branch. A identidade de embedding (`provider`, `model`, `dimensions`) tem de ser a da VPS. O `doctor` acusa se forem diferentes.

Na VPS:

```bash
docker compose exec zettel python -m zettel db-sync --export /app/data/snapshot.db
```

Copie `/app/data/snapshot.db` para o PC (o volume é `./data` no host). No PC:

```powershell
.venv\Scripts\python.exe -m zettel db-sync --seed-from CAMINHO\snapshot.db
```

Isso troca o `state.db` local pelo da VPS e reconstrói o Chroma sem chamar o provedor de embedding. Rode `db-sync` de novo: o `sync_epoch` tem de ser o mesmo da VPS.

## 3. O PC vira réplica

No `.env` local (já é o arquivo desta máquina; não vai para o git):

```text
ZETTEL_SYNC_ROLE=replica
ZETTEL_SYNC_UPSTREAM_URL=https://zettel-app.ricmed.dev
ZETTEL_SYNC_CARRY_NOTE_BODIES=true
ZETTEL_PUBLISH_PORT=5000
ZETTEL_SYNC_TOKEN=<a mesma senha da VPS>
```

A URL é a da interface do Zettel, sem barra no fim. Não é o domínio da GUI do Syncthing. O PC envia o token no header `Authorization`.

Suba a web local. O ciclo da réplica só roda com o worker da web ligado:

```powershell
.venv\Scripts\python.exe -m uvicorn zettel.web:app --host 127.0.0.1 --port 5000
```

```powershell
.venv\Scripts\python.exe -m zettel doctor
```

Papel `replica`, upstream com a URL da VPS, extensão `cloudsync.dll` presente. O intervalo fica em 10 s, o mesmo de `web.auto_sync_interval_seconds`, porque `sync.interval_seconds` está nulo.

Se o doctor ou o log disser `epoca diferente`, não continue. Volte ao passo 2. A réplica não vira hub se a VPS cair.

## 4. O teste, nesta ordem

Espere uns 20 segundos entre cada gesto. É o intervalo mais a janela de silêncio do watcher.

1. Na web da VPS, crie uma nota manual curta, com um título que você reconheça. Ela deve aparecer no vault do PC, em `30_Permanent/`, sem você copiar arquivo.
2. No Obsidian do PC, edite outro parágrafo dessa nota. O parágrafo novo deve aparecer na VPS, e o parágrafo que você não tocou deve continuar.
3. Na VPS, apague essa nota. No PC, a linha e o arquivo devem sumir no próximo ciclo. No PC:

```powershell
.venv\Scripts\python.exe -m zettel sync-manual --undelete
```

O texto volta se ainda estiver dentro de 24 horas. No ciclo seguinte a VPS também o recebe de volta.

4. Confira `.obsidian/graph.json`: uma mudança de filtro ou cor na vista Grafo de um lado chega ao outro. `workspace.json` não chega. É a disposição das abas daquela máquina.

Pare no primeiro 401 (token diferente), 409 (época ou papel) ou 503 (token ausente na VPS). Esses três não se resolvem esperando o próximo ciclo.

## O que a suíte já cobre

Isto não substitui o teste entre as duas máquinas. Rode na branch, no PC:

```powershell
.venv\Scripts\python.exe -m pytest -m "not slow" -n auto tests/test_sync.py tests/test_sync_cascade.py tests/test_sync_http.py tests/test_sync_lease.py tests/test_sync_files.py tests/test_sync_blobs.py tests/test_sync_epoch.py tests/test_db_sync.py tests/test_harvest_resume.py tests/test_retrieval_novector.py tests/evals/test_novector_gold.py tests/test_rebuild.py -q
```

A planilha `evals/gold/busca-sem-vetor-modelo.csv` só tem o cabeçalho. O piso `retrieval.novector_floor` continua provisório até as notas relevantes serem marcadas.
