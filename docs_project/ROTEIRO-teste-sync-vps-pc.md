# Roteiro — testar o sync entre a VPS e o PC

A VPS é o hub. O PC, com internet, é a réplica e puxa `https://zettel-app.ricmed.dev`. O Syncthing não entra neste teste.

O `config.yaml` do repositório fica como está: `sync.role: autonomous` e `sync.carry_note_bodies: false`. O que muda de máquina para máquina vai no ambiente. Variável vazia ou ausente deixa valer o YAML.

| Variável | PC (já no `.env` local) | VPS (painel do Coolify) |
|---|---|---|
| `ZETTEL_SYNC_ROLE` | `replica` | `hub` |
| `ZETTEL_SYNC_UPSTREAM_URL` | `https://zettel-app.ricmed.dev` | em branco |
| `ZETTEL_SYNC_CARRY_NOTE_BODIES` | `true` | `true` |
| `ZETTEL_SYNC_TOKEN` | o valor do `.env` | o mesmo valor |
| `ZETTEL_PUBLISH_PORT` | `5000` | `5001` no recurso novo; `5000` se o deploy substitui o recurso que já escuta a 5000 |

`ZETTEL_PUBLISH_PORT` só existe no `docker-compose.yml` a partir do commit `283824e`. Sem esse commit na branch que o Coolify publica, a variável não muda a porta e o recurso novo continua tentando a 5000.

Antes de ligar os papéis, os dois bancos precisam da mesma época. Sem isso o pull responde 409 e nada se mistura.

## 0. Guarde o que já existe

Na VPS, faça um backup pelo caminho que você já usa (`zettel backup` ou a página `/backup`).

No PC, se o `data/state.db` local tiver alguma coisa que a VPS não tem, faça um `zettel backup` antes. O passo 2 substitui o banco, o Chroma e os arquivos do vault que vierem da VPS.

## 1. Publique a branch e faça o deploy na VPS

A branch é `feat(sync)/sincronizacao-entre-instancias`, com o commit `283824e` ou outro mais novo. O Coolify não vê um commit que ainda está só no PC.

Pare o Syncthing do vault no PC durante o teste. Se os dois canais ficarem ligados, o arquivo e a linha viajam por caminhos diferentes.

No painel do recurso, em variáveis de ambiente, grave a coluna da VPS da tabela acima. Não edite o `config.yaml` da imagem. `ZETTEL_SYNC_CARRY_NOTE_BODIES=true` nas duas pontas. Com `false`, as notas em Markdown não viajam.

`ZETTEL_PUBLISH_PORT=5001` só no recurso novo, o que falhou com `Bind for 0.0.0.0:5000 failed`. Esse recurso sobe com a pasta `data/` dele, não com o acervo que já está no ar. Para testar o banco da VPS atual, faça o deploy no recurso antigo e deixe a porta em `5000`.

Salve as variáveis e rode o deploy de novo.

Confira na VPS:

```bash
docker compose exec zettel python -m zettel doctor
docker compose exec zettel python -m zettel db-sync
```

O doctor deve dizer papel `hub`, token configurado e extensão `cloudsync.so` presente, mesmo com o YAML em `autonomous`.

## 2. Iguale o PC à VPS

No PC, nesta mesma branch, com o `.env` de réplica já preenchido:

```powershell
.venv\Scripts\python.exe -m zettel db-sync --from-hub
```

O comando baixa o banco, o Chroma e o vault, confere o pacote e instala. Não chama o embedding. Código 0 imprime `Igual ao hub` e o `sync_epoch` da VPS. Código 1 diz o erro e não troca o banco local. A identidade de embedding (`provider`, `model`, `dimensions`) tem de ser a da VPS. Se for outra, o comando para antes de instalar.

## 3. Suba a réplica no PC

O `.env` local já tem papel, URL, envio das notas, porta 5000 e o token. Não commite esse arquivo. A URL não tem barra no fim e não é o domínio da GUI do Syncthing. O PC envia o token no header `Authorization`.

O ciclo da réplica só roda com o worker da web ligado:

```powershell
.venv\Scripts\python.exe -m uvicorn zettel.web:app --host 127.0.0.1 --port 5000
```

```powershell
.venv\Scripts\python.exe -m zettel doctor
```

Papel `replica`, upstream `https://zettel-app.ricmed.dev`, extensão `cloudsync.dll` presente. O intervalo fica em 10 s, o mesmo de `web.auto_sync_interval_seconds`, porque `sync.interval_seconds` está nulo.

Se o doctor ou o log disser `epoca diferente`, não continue. Volte ao passo 2. A réplica não vira hub se a VPS cair.

## 4. O teste, nesta ordem

Espere uns 20 segundos entre cada gesto. É o intervalo mais a janela de silêncio do watcher.

1. Na web da VPS (`https://zettel-app.ricmed.dev`), crie uma nota manual curta, com um título que você reconheça. Ela deve aparecer no vault do PC, em `30_Permanent/`, sem você copiar arquivo.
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
