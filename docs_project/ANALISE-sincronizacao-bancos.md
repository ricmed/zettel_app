# Análise — Sincronização do `state.db` (SQLite) e do Chroma

**Data:** 2026-12-06
**Status:** rascunho para lapidar. Daqui sairão um ADR, as tarefas no Project 3 e as alterações de documentação. Nada aqui foi implementado.
**Escopo:** sincronizar os bancos entre a VPS (Docker/Coolify), um PC (Windows ou Linux) e o bot (Grok ou outro, via MCP), com edições simultâneas, sem perder o uso offline de tudo que não chama LLM.

---

## 1. Resumo

- **Hoje só o vault sincroniza.** O Syncthing cuida do vault, e o `data/` (`state.db` + `chroma/`) vive só na VPS. O conteúdo manual volta ao banco pelo auto-sync, mas o estado estrutural escrito no PC (harvest, decisões de revisão, de arestas e de dedupe) não volta.
- **Escritores:** VPS, um PC e o bot. O bot é só mais um escritor da instância a que está ligado (VPS ou PC local). O PC trabalha online ou offline, com a web e o bot locais ou os da VPS. A sincronização é nos dois sentidos, e nenhuma das duas instâncias é dona fixa da verdade (seção 10).
- **Nenhuma ferramenta pronta atende sozinha a todos os requisitos.** A que chega mais perto é o **sqlite-sync**, extensão CRDT para SQLite que sincroniza com um PostgreSQL self-hosted (que viraria um resource no Coolify). Ela merece um spike curto antes de qualquer outra coisa.
- **A recomendação de destino é um log de replicação na própria aplicação** (opção H). Triggers gravam as mudanças, e qualquer instância pode fazer o papel de hub. As regras de merge são do domínio: decisão humana vence estado automático, status de conceito só avança e **delete sempre vence**. Não precisa de resource novo no Coolify: o endpoint fica no FastAPI que já roda.
- **O Chroma não é sincronizado como arquivo.** Os vetores passam a ficar no SQLite (tabela `embeddings`) e viajam com ele. Cada máquina reconstrói o seu Chroma sem pagar embedding. Mais adiante, o sqlite-vec pode substituir o Chroma.
- **O vault sai do Syncthing aos poucos** (seção 11). O vault só é editado onde o app roda, então a nota e a sua linha passam a viajar juntas no mesmo log, com mescla em três vias no lugar do `.sync-conflict`. Imagens e os demais arquivos vão por hash. O Syncthing fica até o log estar pronto e depois sai.
- **Busca sem o vetor da pergunta** (seção 12). Vale offline e numa instância sem chave de API. A expansão de vocabulário e o vetor emprestado entram também na busca online, mesmo sem ganho equivalente ao vetor da pergunta. O que falta medir é o piso, não a adoção.
- **Há pré-requisitos que valem para qualquer opção.** O principal: o harvest hoje **não termina offline** com embedding remoto, porque `idx.upsert_source` é chamado sem condição antes do chunking (seção 4.1).

---

## 2. Requisitos e critérios de avaliação

| # | Requisito | Origem |
|---|---|---|
| R1 | Edições simultâneas na VPS (web, bot) e no PC (web, bot, CLI, Obsidian), com merge automático ao reconectar | Usuário (respostas 1 e 5) |
| R2 | Tudo que não chama LLM funciona offline: harvest (Docling), review, decisões de arestas e de dedupe, Estante, Mesa, `sync-manual`, leitura e busca | Filosofia do projeto (ADR-066) |
| R3 | PC Windows ou Linux; VPS em Docker Compose sob Coolify | Ambiente atual |
| R4 | Sincronizar não gera gasto pago (vetores não são recomputados em cada máquina) | Custo de embedding Gemini |
| R5 | Nenhum arquivo de banco aberto é copiado por baixo do processo | Integridade (`docs/sincronizacao.md`) |
| R6 | Mudança contida na camada `zettel/state/` e em `zettel/index.py`, sem reescrever o resto | Custo de mudança |
| R7 | Dependências com licença compatível e manutenção ativa | Risco |
| R8 | Topologia flexível: qualquer instância pode virar a única (perda da VPS, trabalho só offline), backup pode ser restaurado em qualquer lado, e o uso "bot alimenta, PC consulta" funciona sem passos manuais | Usuário (resposta 5) |
| R9 | Delete sempre vence edição concorrente, e propaga sem confirmação, inclusive `delete-source --delete-permanent` feito offline | Usuário (respostas 4 e 7) |
| R10 | O vault só é editado em instâncias onde o app roda (PC e VPS); não há Obsidian avulso, celular nem tablet. Por isso o vault sai do Syncthing e viaja no mesmo log do banco (seção 11) | Uso |

---

## 3. Ponto de partida

### 3.1 O que existe hoje

- **Vault.** Sincronizado pelo Syncthing, inclusive na VPS (sidecar no profile `syncthing` do `docker-compose.yml`). O `VaultWatcher` enfileira `sync` na VPS quando chegam mudanças em `10_Sources/`, `20_Literature/`, `30_Permanent/`, `40_MOCs/` e `50_Projetos/`.
- **`data/`.** Fica só na VPS por regra explícita em `docs/sincronizacao.md`: "sincronizar bancos binários abertos corrompe os dados".
- **Pipeline local com GPU.** O único caminho hoje é exportar `.zettelbak` da VPS, rodar no PC e restaurar de volta, sem editar online nesse intervalo (`docs/sincronizacao.md`, seção 5).
- **Concorrência entre stores.** Não há transação entre SQLite e Chroma (ADR-005); a recuperação depende de operações idempotentes. `zettel.lock` (`zettel/oplock.py`) exclui processos só dentro da mesma máquina.

### 3.2 O que cada store guarda

**`state.db`** (`zettel/state/schema.py`, cerca de 30 tabelas e 3 FTS5; 122 MB no banco local em 2026-12-04):

| Classe proposta | Tabelas | Observação |
|---|---|---|
| Estado de domínio (sincroniza, com merge) | `sources`, `source_printed_pages`, `files`, `chapters`, `chunks`, `concepts`, `notes`, `mocs`, `projects`, `moc_discards`, `assets`, `note_connections`, `topic_index_terms`, `embeddings` (nova) | Chaves globais (ULID, `{source_id}::...`, hashes). `files` guarda caminho local e precisa de cuidado. |
| Só acréscimo (sincroniza, sem conflito) | `review_events`, `decision_shadow`, `llm_cache`, `llm_failures`, `runs`, `run_usage`, `garden_reports` | `review_events`, `llm_failures` e `runs` usam `AUTOINCREMENT`: precisam de chave global. `runs` entra só depois de terminado (seção 9.6). O delete de uma chave do `llm_cache` também viaja (seção 4.6); o acréscimo puro não cobre esse caso. |
| Local do dispositivo (não sincroniza) | `web_jobs`, `web_job_runs`, `web_job_events`, `web_auth`, `web_harvest_reviews`, `chat_threads`, `chat_messages`, `app_meta` | Fila, sessão e conversa são da instância. `app_meta` não sincroniza como tabela; `device_id`, época e HLC vão no handshake. |
| Derivada (reconstruída localmente) | `fts_notes`, `fts_chunks`, `fts_chapter_summaries`, Chroma inteiro | Nunca viaja. |

**Chroma** (`zettel/index.py`, `PersistentClient`): coleções `sources`, `chunks` (só com `harvest.semantic_duplicate_enabled`), `permanent_notes`, `chapter_summaries`. É tratado como cache: `rebuild.run_reindex` o recria a partir do SQLite. Mas **os vetores não ficam no SQLite**, então recriar significa chamar de novo o provedor de embedding (`gemini-embedding-2@1536`, pago e com rede).

### 3.3 Quem escreve o quê offline

| Operação | Precisa de rede? | Escreve no banco | Já volta à VPS hoje? |
|---|---|---|---|
| `harvest` (Docling) | Não para extrair; **sim** para `idx.upsert_source` (ver 4.1) | `sources`, `chapters`, `chunks`, `assets`, `files` | Não |
| `review` (aprovar/rejeitar, dedupe) | Não | `chunks`, `concepts`, `review_events` | Só o arquivo LIT aprovado, via vault |
| Decisão de arestas (`zettel links`) | Não | `note_connections.status` | Não |
| `set-paging`, `purge-rejected`, `delete-source` | Não | Várias | Não |
| `sync-manual`, Estante, Mesa | Não (embedding é fail open) | `notes`, `sources`, `projects` etc. | **Sim**, pelo vault |
| Bot (MCP) e chat da web | Sim para o modelo do bot; a instância local responde offline às leituras | O que a ferramenta chamada escreve | Não, se a instância for o PC |
| `extract`, `connect`, `garden`, `summarize`, `ask`, `article` | **Sim** (LLM) | Várias | Só os arquivos gerados, via vault |

As fases que consomem filas de forma não idempotente (dois `connect` sobre o mesmo conceito gerariam dois ZTL) são justamente as que já precisam de rede. A exceção é um LLM local (Ollama), discutida em 9.5.

---

## 4. Achados que valem para qualquer opção

### 4.1 O harvest não termina offline com embedding remoto

Em `zettel/harvester/pipeline.py`, `_process_file` chama `idx.upsert_source(...)` (embedding de título + autores) **sem condição e antes de** `chunking.chunk_and_persist`. Sem rede e com provedor remoto, a chamada falha, a fonte fica `processing_status='in_progress'` e não ganha chunks. O próximo harvest com rede retoma (`_complete_incomplete_source`). Os embeddings de chunks são condicionais (`harvest.semantic_duplicate_enabled`, desligado por padrão), então não são o problema.

**Proposta:** tratar o embedding da fonte como o `sync-manual` já trata (ADR-059, adendo #343): falha aberta, contada como pendente, completada no próximo passe com índice. Isso é pré-requisito do R2 mesmo sem sincronização.

### 4.2 Vetores não estão no SQLite

Qualquer opção que sincronize só o SQLite obriga cada máquina a recalcular embeddings (viola R4). **Proposta:** tabela `embeddings` no `state.db` (coleção, id, `embedding_input_hash`, identidade do modelo — provedor, modelo, dimensões — e vetor em blob float32). O `VectorIndex` grava nela e no Chroma; o `run_reindex` passa a ler dela sem chamar o provedor. Cerca de 6 KB por item a 1536 dimensões; com ~2.000 notas e as fontes e resumos de capítulo, algo na casa de 15 a 25 MB.

### 4.3 Identidade do modelo de embedding

Vetores de modelos diferentes não se misturam. A sincronização precisa recusar (e o `doctor` reportar) quando dois dispositivos estão com `embedding.provider/model/dimensions` diferentes. Já existe `peek_stored_embedding_identity` para isso.

### 4.4 Busca sem o vetor da pergunta

Com embedding remoto, a busca por significado (`/notes/semantica`, `catalog`, `buscar_por_significado`) precisa de rede e de chave para embutir a pergunta. A busca sem esse vetor é requisito, inclusive numa instância hospedada sem chave de API (seção 12).

### 4.5 Chaves e restrições do schema

- `AUTOINCREMENT` em tabelas que sincronizariam: `review_events`, `llm_failures`, `runs`.
- `run_id INTEGER` aparece em tabelas sincronizadas (`note_connections.run_id`, `review_events.run_id`). Depois do merge, "run 12" do PC e "run 12" da VPS seriam a mesma referência para coisas diferentes (seção 9.6).
- FKs `NOT NULL` com `ON DELETE CASCADE` (por exemplo `chunks.chapter_id`). Qualquer merge que aplique linhas fora de ordem precisa aplicar pais antes de filhos e tratar deletes como tombstones.
- `files` guarda caminhos do inbox local; o caminho não é igual entre máquinas.

### 4.6 O `llm_cache`

- **O que guarda.** Uma linha por chamada de LLM já feita: `call_checksum` (chave), `request_json` (o prompt enviado), `response_json` (a resposta crua) e `created_at`.
- **Como a chave é formada** (`zettel/llm.py`, `llm_call_checksum`): hash do template do prompt, do prompt preenchido (system + user normalizados), do modelo, do provedor, da temperatura, do `top_p`, do idioma e do modo de raciocínio (`thinking`). Muda qualquer um, é outra chamada.
- **Para que serve.** `cached_call_llm` devolve a resposta guardada com custo zero quando a mesma chamada se repete. Isso torna reexecuções baratas e determinísticas: um `connect` que caiu no meio retoma com a mesma resposta do Prompt 2; descrições de imagem não são pagas duas vezes; o `extract` não repaga um chunk já avaliado.
- **Quando uma entrada é apagada.** Quando o veredito deve ser refeito: `review` reenviando ao extract (`e`) ou forçando (`f`) um chunk rejeitado (`reset_chunk_to_pending(drop_llm_cache=True)`), resposta que não passou no contrato JSON (`extractor`, `connector/prompt.py`) e regeneração de resumo (`summarize`).
- **Tamanho medido** (banco local, 2026-12-04): 5.498 entradas, cerca de 10 MB de texto, num `state.db` de 122 MB. Não é a tabela que mais pesa.

O `llm_cache` sincroniza como só acréscimo, e o delete de uma chave viaja como tombstone (seção 9.2). Uma fase rodada numa instância não é paga de novo na outra: o PC retoma um `connect` que a VPS começou com a resposta já guardada. Se o delete não viajasse, a outra instância devolveria o veredito antigo quando o chunk fosse reenviado, e o `e`/`f` da revisão deixaria de funcionar.

---

## 5. Opções para o SQLite

Para cada uma: como funciona, onde roda (Coolify/Docker), atendimento aos requisitos, riscos e veredito.

### A. Syncthing no `data/`

- **Como funciona:** incluir `data/` na pasta do Syncthing.
- **Problema:** copia arquivo SQLite aberto (com `-wal` e `-shm`) e o diretório HNSW do Chroma. Com dois escritores, o Syncthing gera `.sync-conflict` de arquivo binário; não existe merge.
- **Veredito:** rejeitada (viola R1 e R5).

### B. Snapshot com bastão

- **Como funciona:** `zettel pull` baixa um snapshot consistente (`conn.backup`, como o backup já faz em `zettel/backup/archive.py`) com um número de geração; `zettel push` devolve e é recusado se a VPS avançou desde o pull (`expected_version`, já usado na Estante e na Mesa).
- **Prós:** pouco código, reaproveita o `.zettelbak`.
- **Contras:** um escritor por vez. Com o bot escrevendo na VPS enquanto o PC está offline, o push seria recusado e o trabalho do PC, perdido.
- **Veredito:** não atende R1. **Fica como bootstrap** de dispositivo novo e como base da troca de época (seção 10.3).

### C. Litestream (replicação do WAL para S3)

- **Como funciona:** processo ao lado do app que envia o WAL para um armazenamento S3-compatível. No Coolify, um resource MinIO (ou um bucket externo).
- **Prós:** backup contínuo e restauração pontual do banco da VPS.
- **Contras:** uma direção só; a réplica não aceita escrita.
- **Veredito:** não sincroniza. **Complementar** como backup/DR da VPS, independente da escolha. Conferir a versão atual antes de adotar (não verificado).

### D. LiteFS

- **Como funciona:** sistema de arquivos FUSE com um primário (lease) e réplicas só de leitura.
- **Veredito:** rejeitada. FUSE só no Linux (viola R3), e réplica não escreve offline (viola R2).

### E. Banco online como primário (Postgres + pgvector ou Chroma servidor)

- **Como funciona:** resource Postgres (com pgvector) no Coolify, ou serviço no compose; o app e o PC falam com ele pela rede. Para vetores, Chroma em modo servidor (`HttpClient`).
- **Prós:** uma fonte única, sem merge.
- **Contras:** sem rede, nada funciona (viola R2). Trocar `sqlite3` + FTS5 por Postgres reescreve toda a camada `zettel/state/` e as consultas FTS (viola R6). Perder a VPS deixa o PC sem banco (viola R8).
- **Veredito:** rejeitada como primário. Postgres só aparece como **hub** de uma opção offline-first (ver I).

### F. Turso Sync (libSQL/pyturso, `push()`/`pull()`)

- **Como funciona:** o app abre o banco pelo SDK `turso.sync`; leituras e escritas são locais e `push()`/`pull()` trocam mudanças com o remoto.
- **O que a documentação diz (Context7, 2026-12-04):** escrita offline com `bootstrap_if_empty=False`; **resolução de conflito "last-push-wins"**; **o arquivo sincronizado nunca pode ser aberto fora do SDK de sync**; o SDK de sync é marcado BETA em parte da documentação; o alvo documentado é o Turso Cloud.
- **Contras:** last-push-wins por cima de decisões humanas (um push atrasado desfaz uma aprovação) viola o espírito do R1. Abrir só pelo SDK obriga a trocar o driver em todo `zettel/state/` e em scripts, backup e testes (viola R6). Self-hosting do servidor de sync e suporte a FTS5 no novo motor não foram confirmados.
- **Veredito:** rejeitada, salvo se um spike confirmar servidor self-hosted e FTS5. Não é prioridade.

### G. cr-sqlite (extensão CRDT, vlcn)

- **Como funciona:** tabelas viram CRRs; mudanças por coluna com relógio lógico; troca de changesets entre pares.
- **Contras:** manutenção do projeto incerta; restrições a UNIQUE e FKs; FTS5 fora (aceitável, é derivada).
- **Veredito:** só se o spike de I falhar por licença. Não conferido.

### H. Log de replicação na aplicação (recomendada como destino)

- **Como funciona:** triggers nas tabelas sincronizadas gravam em `sync_changes` (tabela, chave, linha serializada, HLC, `device_id`, tombstone). A instância hub expõe `POST /sync/push` e `GET /sync/pull?since=<seq>` no FastAPI que já roda, com bearer próprio (`ZETTEL_SYNC_TOKEN`, no padrão do `ZETTEL_MCP_TOKEN`). O hub aplica o push sob `zettel.lock`, resolve conflitos por regra de domínio e atribui um `seq` monotônico; a réplica puxa a partir do último `seq` visto e aplica com as mesmas regras. O mesmo código roda nas duas instâncias; o papel vem da configuração (seção 10).
- **Coolify/Docker:** nenhum resource novo. O endpoint fica no container `zettel`, atrás do proxy TLS do Coolify, como `/mcp`.
- **Prós:** regras de merge do domínio (seção 9.2); sem dependência nova (R7); contido em `zettel/state/` e num módulo `zettel/db_sync/` (R6); troca de papéis sem infraestrutura nova (R8).
- **Contras:** mais código para escrever e testar; triggers precisam acompanhar cada mudança de schema; é preciso um teste de propriedade (Hypothesis) mostrando que as instâncias convergem.
- **Veredito:** **recomendada**, se o spike de I não passar.

### I. sqlite-sync (sqlite.ai) com PostgreSQL self-hosted no Coolify

- **Como funciona:** extensão carregada no `sqlite3` do Python; transforma tabelas escolhidas em réplicas CRDT (merge por coluna) e sincroniza com um nó remoto. O nó pode ser SQLite Cloud, Supabase ou **PostgreSQL self-hosted**, com imagens prontas `sqlitecloud/sqlite-sync-postgres:15|17|18` e uma extensão `cloudsync` criada por `init.sql`.
- **O que a documentação diz (Context7, 2026-12-04):** chaves primárias TEXT (UUID/ULID), nunca `AUTOINCREMENT`, e escrita com chave NULL é rejeitada. Delete viaja como marcador. **FKs podem conflitar com o merge**, porque colunas são aplicadas uma a uma e podem receber DEFAULT temporário; a recomendação é cascade na aplicação e FKs anuláveis. Licença Apache 2.0, mas o README pede **contato comercial para "production or managed service use"**. O exemplo self-hosted inclui um serviço de autenticação (JWT) ao lado do Postgres.
- **Coolify/Docker:** dois resources novos (Postgres com cloudsync e o serviço de autenticação) ou dois serviços no compose. O Postgres guarda um espelho do schema sincronizado.
- **Prós:** é a opção pronta que atende R1, R2 e R3 sem trocar o driver: o app continua no `sqlite3`.
- **Contras:** o merge é genérico (último por coluna), sem regras de domínio como "status só avança"; nosso schema tem FKs `NOT NULL` com `CASCADE`; é preciso manter um schema Postgres espelhado; a licença é ambígua para uso pessoal self-hosted; há mais dois serviços para operar. **Contra R8:** o hub é sempre o Postgres; perdida a VPS, o PC fica sem par até subir outro Postgres, e restaurar um backup exige recriar o espelho.
- **Veredito:** **spike primeiro** (seção 13). Se a licença, as FKs e a troca de hub passarem, substitui a fase 2 da opção H.

---

## 6. Opções para o Chroma

| Opção | Como | Offline | Custo de sync | Veredito |
|---|---|---|---|---|
| V1. Reembutir em cada máquina | `run_reindex` como hoje | Sim, depois de reembutir | Paga embedding por dispositivo (viola R4) | Rejeitada |
| V2. Vetores no SQLite, Chroma derivado | Tabela `embeddings` viaja com o SQLite; `run_reindex` lê dela | Sim | Zero | **Recomendada** |
| V3. sqlite-vec no lugar do Chroma | Tabela virtual `vec0` com `distance_metric=cosine` dentro do `state.db`; Python carrega com `sqlite_vec.load(conn)`; aceita colunas de metadado no filtro do KNN | Sim | Zero; um store a menos | Passo posterior; resolve também o ADR-005 (transação única) |
| V4. Chroma servidor (`HttpClient`) no Coolify | Serviço no compose ou resource | Não | n/a | Rejeitada (viola R2) |

A V2 vem primeiro porque não muda a busca: o Chroma continua igual, e só passa a ser reconstruível de graça. Ela também é o que viabiliza a busca offline da seção 12. A V3 troca o motor de busca vetorial e exige remedir o piso de relevância (ADR-058: os limiares não transferem entre implementações sem medição). As tabelas `vec0` são virtuais, então ficam na classe "derivada", reconstruídas da tabela `embeddings`.

---

## 7. Matriz comparativa

| Opção | R1 simultâneo | R2 offline | R3 Win/Linux/Coolify | R4 sem custo | R5 sem cópia aberta | R6 contido | R7 dependência | R8 topologia flexível |
|---|---|---|---|---|---|---|---|---|
| A. Syncthing `data/` | Não | Sim | Sim | Sim | **Não** | Sim | Sim | Sim |
| B. Snapshot com bastão | **Não** | Sim | Sim | Sim (com V2) | Sim | Sim | Sim | Sim |
| C. Litestream | Não | Não se aplica | Sim | Sim | Sim | Sim | Sim | Não |
| D. LiteFS | Não | **Não** | **Não** | Sim | Sim | Sim | Sim | Não |
| E. Postgres primário | Sim | **Não** | Sim | Sim | Sim | **Não** | Sim | **Não** |
| F. Turso Sync | Parcial (last-push-wins) | Sim | A confirmar | Sim (com V2) | Sim | **Não** | BETA | A confirmar |
| G. cr-sqlite | Sim | Sim | A confirmar | Sim (com V2) | Sim | Sim | Incerta | Sim (par a par) |
| H. Log na aplicação | Sim | Sim | Sim | Sim (com V2) | Sim | Sim | Sim | Sim |
| I. sqlite-sync + Postgres | Sim (merge genérico) | Sim | Sim | Sim (com V2) | Sim | Sim | Licença a confirmar | Parcial (hub fixo) |

---

## 8. Princípio de desenho

> Operação que precisa de rede pode se coordenar online; operação offline precisa ser mesclável.

- As fases que consomem filas (`extract`, `connect`, `garden`, `summarize`) já exigem LLM, portanto rede. Antes de rodar, pedem ao hub um **lease** sobre os itens que vão consumir (chunks pendentes, conceitos aprovados). Duas instâncias nunca geram dois ZTL para o mesmo conceito.
- O que roda offline (harvest, review, arestas, dedupe, Estante, Mesa, `sync-manual`, `set-paging`, `delete-source`) grava mudanças com HLC e entra no merge.
- O bot é um escritor da instância a que está ligado; não há caminho especial para ele.
- Nota e linha viajam juntas. Enquanto o Syncthing existir, o log não carrega o texto das notas; depois que ele sair, carrega (seção 11).

```mermaid
flowchart LR
  subgraph pc [PC online ou offline]
    pcBot[bot local via MCP]
    pcWeb[web e CLI locais]
    pcVault[vault]
    pcDb["state.db + embeddings"]
    pcVec[Chroma derivado]
  end
  subgraph vps [VPS no Coolify]
    vpsBot[bot via MCP]
    vpsWeb[web]
    vpsVault[vault]
    vpsDb["state.db + embeddings"]
    vpsVec[Chroma derivado]
    syncApi["/sync push e pull"]
    leaseApi["/sync/lease filas LLM"]
  end
  pcBot --> pcDb
  pcWeb --> pcDb
  vpsBot --> vpsDb
  vpsWeb --> vpsDb
  pcVault <-.->|"Syncthing, so ate a fase 5"| vpsVault
  pcVault <-->|"materializado do log"| pcDb
  vpsVault <-->|"materializado do log"| vpsDb
  pcDb <-->|"sync_changes com HLC"| syncApi
  syncApi --> vpsDb
  pcDb -.->|"so com rede"| leaseApi
  pcDb --> pcVec
  vpsDb --> vpsVec
  vpsDb -.->|"opcional"| backupS3["MinIO via Litestream"]
```

---

## 9. Detalhamento da opção H

### 9.1 Protocolo

1. Cada instância tem `device_id` (ULID em `app_meta`), um relógio HLC persistido e uma **época** (`sync_epoch`, ULID em `app_meta`; seção 10.3).
2. Um trigger `AFTER INSERT/UPDATE/DELETE` em cada tabela sincronizada grava em `sync_changes`: `table`, `pk`, `row_json` (ou tombstone), `hlc`, `device_id`, `pushed=0`. Durante a aplicação de mudanças recebidas, os triggers ficam desligados por uma flag de conexão (por exemplo, uma tabela temporária consultada pelo trigger), para não gerar eco.
3. `zettel db-sync` (CLI), e um passo periódico no worker da web quando o hub responde, faz: push dos não enviados, pull desde o último `seq`, aplicação local na ordem pais antes de filhos, rebuild das derivadas tocadas (FTS por trigger, Chroma a partir de `embeddings`). O intervalo é `sync.interval_seconds` quando estiver definido; com `null` (o padrão desta entrega), usa `web.auto_sync_interval_seconds` (hoje 10 s), o mesmo do `VaultWatcher`. Os dois passos compartilham o mesmo disparo, para não enfileirar dois jobs. Offline, as mudanças acumulam. A chave própria já existe no schema para o dia em que o sync precisar de um ritmo diferente do watcher; ligá-la é preencher um número, sem mudar código.
4. O hub aplica o push sob `zettel.lock`, resolve conflitos, atribui `seq` e devolve o que a réplica ainda não viu.
5. A versão do schema e a época precisam bater dos dois lados; caso contrário, o sync recusa e o `doctor` explica o que fazer.

### 9.2 Regras de merge

| Caso | Regra |
|---|---|
| Padrão | Último por linha segundo o HLC (desempate por `device_id`) |
| `note_connections.status` | Decisão humana (`accepted`, `rejected`) vence `proposed`; entre duas humanas, vale o HLC |
| `chunks.status` / `concepts.status` | Status só avança na ordem do pipeline (`noted` não volta a `approved`); decisão de revisão vence estado automático |
| `concepts.dedupe_json.override` | Uma vez marcado, não se desfaz por merge |
| **Delete** (qualquer tabela: `delete-source`, `--delete-permanent`, `purge-rejected`, `sync-manual --prune`, apagar no Obsidian) | **Sempre vence**, sem confirmação, mesmo contra edição mais recente. Apagar SRC, LIT ou ZTL emite a cascata de 11.4 (item 7), um marcador por linha, na mesma transação. A edição descartada fica em `sync_conflicts` só para consulta. O marcador (chave + HLC) fica até a outra instância confirmar o pull: sem isso, um PC offline por mais de um dia recriaria a linha. O corpo, usado pelo `--undelete`, dura 24 h (11.5). Uma linha recriada depois do delete com a mesma chave precisa de HLC maior que o marcador |
| `llm_cache` | Só acréscimo por chave; delete viaja como tombstone (seção 4.6) |
| Só acréscimo (demais) | União por chave; nunca há conflito |
| `files` | Sincroniza checksum e `source_id`; o caminho local não viaja |

O delete de uma fonte no PC offline apaga, ao sincronizar, a fonte, os chunks e, com `--delete-permanent`, os ZTL também na VPS. Enquanto o Syncthing existir, os arquivos apagados no PC somem na VPS por ele, e o *File Versioning* do Syncthing (`docs/sincronizacao.md`) é a rede de proteção contra um delete por engano. Sem o Syncthing (seção 11), o tombstone do log apaga o arquivo, e a rede de proteção passa a ser o `.zettelbak` e o Litestream.

### 9.3 Vault e banco

Isto descreve a transição, enquanto o Syncthing ainda leva o vault. O estado final está na seção 11.

O texto das notas viaja pelo Syncthing. As colunas de retenção (`chunks.literature_body`, `sources.card_body`, `sources.lit_body`, corpo e frontmatter de `notes`/`mocs`, `projects`) **ficam fora do log** e são recalculadas localmente pelo `retention.flush`. Assim não há dois canais para o mesmo texto, nem conflito entre o `.sync-conflict` do Syncthing e o merge do banco. Uma chave de configuração (`sync.carry_note_bodies`, desligada) já deixa o log pronto para levá-las.

Na transição, a ordem de chegada varia. Arquivo antes da linha: o `retention.flush` conta como `unmatched` e resolve no passe seguinte. Linha antes do arquivo: `missing_note_files` acusa temporariamente. O `doctor` deve tolerar isso por uma janela curta.

### 9.4 Vetores

A tabela `embeddings` (seção 4.2) entra no log como estado de domínio, com chave `(collection, id)` e o `embedding_input_hash` como guarda. A instância que recebe uma linha faz `upsert` no Chroma com o vetor pronto, sem chamar o provedor.

### 9.5 Lease das filas LLM

`POST /sync/lease` reserva ids por um prazo (por exemplo, 30 min renováveis) para `extract`/`connect`/`garden`/`summarize`. Sem rede, as fases com LLM remoto já não rodam. Há dois casos sem lease:

- **LLM local (Ollama) sem rede:** a instância roda sem lease.
- **PC com internet mas hub fora do ar** (o LLM responde, a VPS não): a instância também roda sem lease.

Nos dois casos, um ZTL duplicado gerado em paralelo cai na fila de duplicatas da revisão (`dedupe_pending`) depois do merge. Isso é aceitável porque é raro e é visível.

### 9.6 `runs`, `run_usage` e `garden_reports`

O que essas tabelas fazem hoje:
- `runs`: uma linha por execução de fase, com custo, tokens e contagens.
- `run_usage`: o gasto de cada execução por (tipo, provedor, modelo). O pre-flight lê essa tabela (`phase_model_usage`, ADR-037) para estimar o custo da próxima execução.
- `garden_reports`: o relatório de cada `garden`. O `zettel status` e a página de job mostram o último.

| | Locais | Globais |
|---|---|---|
| Visão de custo | Fragmentada: cada instância mostra só o que ela gastou | Única: o gasto total aparece nas duas |
| Pre-flight | Estima só pelo histórico local; o PC, com poucas execuções, estima mal | Estima pelo histórico das duas instâncias |
| Relatório do `garden` | Só aparece onde rodou, embora os MOCs mudem nas duas | O último relatório vale nas duas, como os MOCs |
| `run_id` em `note_connections` e `review_events` | Colide depois do merge ("run 12" de cada lado); teria de ser zerado ou qualificado de qualquer jeito | Rastreável: a aresta aponta para a execução certa |
| Migração | Nenhuma nessas tabelas | Chave global (`run_uid` ULID) em `runs`, `run_usage`, `garden_reports` e nas referências de `note_connections` e `review_events` |
| Execução em andamento | Não aparece do outro lado | Apareceria como `running` do outro lado; por isso só viaja depois de terminada |
| Volume | — | Pequeno: 30 execuções, 42 linhas de uso e 3 relatórios no banco local |

As três são globais, como só acréscimo, e só viajam depois de a execução terminar. O `run_id` inteiro continua local, porque `web_job_runs` o usa para ligar job e execução na instância, e ganha um `run_uid` global. As tabelas sincronizadas passam a referenciar o `run_uid`. Sem essa chave, "execução 12" do PC e da VPS seriam a mesma referência para coisas diferentes.

### 9.7 Pré-requisitos de schema

- Chave global (ULID) em `review_events`, `llm_failures` e `runs` (`run_uid`).
- `sync_epoch`, `device_id` e o relógio HLC em `app_meta`.
- Migração: a convenção do projeto é `zettel init --reset` para schema novo; aqui o volume de dados pede uma migração explícita que preserve o banco da VPS.

---

## 10. Topologias e papéis

### 10.1 Cenários que precisam funcionar

| Cenário | O que acontece |
|---|---|
| PC online, usando web/bot locais e os da VPS | Sync contínuo nos dois sentidos, no intervalo de `web.auto_sync_interval_seconds` |
| PC offline; bot e web escrevendo na VPS | Os dois lados acumulam mudanças; ao reconectar, push e pull mesclam |
| "Bot alimenta, PC consulta" | O bot local escreve no PC; o sync leva isso à VPS. O bot da VPS escreve lá, e o PC puxa |
| VPS fora do ar, por um tempo | O bot local continua no PC. O PC segue réplica: não se promove a hub sozinho, senão os dois lados viram hub quando a VPS voltar |
| Perdeu a VPS de vez | Promoção explícita (`zettel db-sync --role hub`); o PC passa a responder `/sync` para uma VPS nova |
| VPS nova, ou volta da VPS | A VPS nova recebe um snapshot do PC e vira hub de novo (ou o PC permanece hub e a VPS entra como réplica) |
| Backup restaurado num dos lados | Quem restaurou é a fonte da verdade; o outro lado adota o snapshot (10.3) |

### 10.2 Papéis

O mesmo código roda nas duas instâncias. O papel vem da configuração:

- **hub de sync:** responde `/sync/*`. Normalmente a VPS.
- **réplica:** tem `sync.upstream_url` apontando para o hub e sincroniza quando o hub responde. Normalmente o PC.
- **autônomo:** sem upstream e sem par. Só depois de uma promoção explícita mal revertida, ou numa instalação que nunca teve par.

O bot local não depende desse papel. O MCP do PC fica no ar com a VPS no ar ou fora, e o `mcp-remote` aponta para o PC. As escritas do bot entram no `state.db` do PC e sobem no próximo sync. Promover o PC a hub de sync é um comando, nunca um efeito de a VPS não responder: dois hubs ao mesmo tempo não convergem.

Trocar de papel é editar a configuração e, se a outra instância já tiver dados, fazer o bootstrap (10.3). Com VPS + 1 PC é sempre um par, então a estrela com um hub não limita nada; se um dia houver um segundo PC, ele vira outra réplica do mesmo hub.

### 10.3 Época: restauração de backup e bootstrap

Restaurar um `.zettelbak` (em qualquer lado) ou rodar `init --reset` troca o banco inteiro por outro estado. O log de antes deixa de valer. Para isso não virar merge silencioso de dois históricos, cada banco carrega uma `sync_epoch`.

O restore é a fonte da verdade, venha do PC ou da VPS. O outro lado troca o próprio banco pelo restaurado. Não há rebase e não há pergunta. Trabalho que só existia do outro lado, enviado ou não, se perde. É o efeito de ter escolhido aquele backup.

Um caso concreto. VPS e PC estão na época A. Na segunda a VPS gerou um lote ruim de ZTL, o PC já tinha enviado duas notas boas e havia uma terceira que não chegou a subir. Você restaura na VPS o backup de domingo. A época passa a B e o PC, ao ver a época diferente, baixa esse banco e descarta o lote ruim, as duas notas boas e a terceira. O mesmo vale no sentido inverso: um restore no PC faz a VPS adotar o arquivo do PC, mesmo a VPS sendo o hub de sync. O papel configurado volta depois da adoção; quem manda no conteúdo, nessa troca, é quem restaurou.

`init --reset` entra na mesma regra: o banco vazio é a época nova, e o outro lado a adota.

1. `restore`, `init --reset` e o bootstrap geram uma época nova.
2. A outra instância, ao ver a época diferente, substitui o próprio `state.db` pelo snapshot e rematerializa o vault. Não envia as linhas que tinha.
3. **Bootstrap** é o snapshot da opção B: `conn.backup` do `state.db` mais a tabela `embeddings`, e o Chroma reconstruído localmente sem chamar o provedor. O comando é `zettel db-sync --seed-from <url>`, com a url de quem restaurou.

---

## 11. Sincronização do vault

### 11.1 Por que reabrir o Syncthing

O Syncthing entrou quando só o vault precisava viajar. Com o banco também viajando, a mesma mudança passa a ter dois caminhos que não se esperam:

- **Ordem de chegada.** Uma nota gerada pelo `connect` na VPS chega ao PC como arquivo pelo Syncthing e como linha pelo log, em momentos diferentes (seção 9.3).
- **Delete em dobro.** Um `delete-source` no PC apaga os arquivos, que o Syncthing propaga, e a linha, que o log propaga. Entre um e outro, a VPS fica com uma linha sem arquivo.
- **Duas políticas de conflito.** No banco, delete vence e as regras são do domínio. No vault, o Syncthing não mescla: cria `.sync-conflict-*.md` para resolver à mão.
- **Operação.** São mais dois processos para manter: o Syncthing no PC e o sidecar na VPS, com porta 22000, GUI, domínio e `.stignore` copiado em cada máquina.

O motivo para manter um canal de arquivos seria editar o vault num dispositivo sem o app (celular, tablet, Obsidian avulso). O R10 exclui esse caso.

### 11.2 O que o app já tem

- **Corpos no banco.** `retention.flush` guarda no SQLite o markdown inteiro de SRC (`card_body`), índice LIT (`lit_body`), LIT granular (`literature_body`), ZTL e MOC (corpo + frontmatter) e Mesa (`projects`), com o SHA-256 do arquivo.
- **Materialização.** `rebuild.run_rebuild_vault` recria no disco qualquer um desses arquivos a partir do banco.
- **Detecção de edição.** O `VaultWatcher` percebe edições do Obsidian por `(mtime_ns, size)` e dispara `sync`; `sync-manual` adota, e `retention.flush` atualiza o corpo.
- **Imagens.** `90_Assets/` tem nomes pelo hash do conteúdo (`img-<16 hex>`), então a transferência por hash é direta.
- **Configuração do Obsidian.** `zettel obsidian-setup` / `obsidian-templates` já geram templates, o script do Templater e a configuração do plugin.

**Fora do banco hoje:** `00_Inbox/` (rascunhos de revisão, respostas do `ask`, artigos), `.canvas` da Mesa, `.obsidian/` (tema, atalhos, outros plugins), `.claude/skills/`, e imagens ainda sem linha em `assets`.

### 11.3 Abordagens

| Abordagem | Como | Prós | Contras |
|---|---|---|---|
| VA. Syncthing para tudo (hoje) | Como está | Maduro; nada a construir | Dois canais, `.sync-conflict`, infraestrutura extra |
| VB. Híbrido | Notas e imagens pelo log; Syncthing só para `.obsidian/`, templates, skills e `00_Inbox/` | Notas com uma ordem só e mescla de verdade | Continua precisando do Syncthing |
| **VC. Tudo pelo app** | Notas pelo log (com corpo); demais arquivos por uma tabela `vault_files` (caminho, SHA-256, HLC, tombstone) e o conteúdo transferido por hash | Um canal, uma política de conflito, sem Syncthing, sem porta 22000 | Construir a materialização segura e o canal de arquivos |
| VD. Git (Obsidian Git + remoto no Coolify) | Commit e pull periódicos | Histórico, merge de texto | Marcadores de conflito dentro da nota quebram o frontmatter; imagens incham o repositório; não é tempo real |
| VE. Self-hosted LiveSync (CouchDB no Coolify) | Plugin do Obsidian | Tempo real, inclusive no celular | A VPS precisaria de uma ponte para materializar arquivos no disco; resolve um problema (celular) que o R10 exclui. Não conferido |

O destino é VC, chegando por VB. O Syncthing fica até o log de replicação estar estável (fase 2) e sai nas fases 5a e 5b.

### 11.4 Como VC funciona

1. **Nota = linha.** Com `sync.carry_note_bodies` ligado, as colunas de retenção entram no log. O `retention.flush` roda no início de cada push, e o salto por hash o mantém barato, para que a linha leve o texto atual do arquivo.
2. **Caminho na linha.** A linha guarda o caminho relativo no vault. Renomear ou mover uma nota (mesmo id, outro caminho) é uma atualização de linha, como o `update_note_path` de hoje.
3. **Materialização segura.** Ao receber uma linha, a instância compara o arquivo no disco com a **base**: o hash da última versão que ela mesma materializou ou enviou (coluna nova `synced_sha256`).
   - Disco igual à base: sobrescreve com a versão recebida.
   - Disco diferente da base (o usuário editou localmente, inclusive com o Obsidian aberto): **mescla em três vias** entre base, disco e recebida. Para isso, o corpo da base precisa ficar guardado, não só o hash. Sem conflito de linha, grava o resultado e o envia no próximo push.
   - Conflito na mesma linha de texto: grava a versão de maior HLC e registra a outra em `sync_conflicts` para consulta. Não usa marcador dentro da nota, para não quebrar o frontmatter.
   - Frontmatter mesclado por chave (YAML), corpo por linha. A biblioteca de mescla em três vias ainda não foi escolhida nem conferida.
4. **Escrita atômica.** O arquivo é gravado em `.<nome>.part` e renomeado, como os uploads da web já fazem. O `VaultWatcher` ignora a escrita do próprio app (hash igual ao recém-materializado) para não gerar eco.
5. **Arquivos que não são notas.** `vault_files` cobre `90_Assets/`, `00_Inbox/`, `99_Templates/`, `.canvas`, `.claude/skills/` e uma lista permitida de `.obsidian/`, agora incluindo `graph.json`. Ficam de fora `workspace*.json`, `workspace-mobile.json` e `cache`: são o que está aberto em cada máquina, não uma visualização que se queira igual. O log leva caminho + SHA-256. O conteúdo vai por `GET /sync/blob/{sha256}`, fora do SQLite, para não inflar o `state.db`. A regra é a última escrita (HLC), com delete vencendo.
6. **`graph.json` viaja.** O Obsidian grava ali os filtros, os grupos de cor, as forças e o que a vista Grafo mostra. As ligações não estão nesse arquivo: o grafo é recalculado dos wikilinks. A visualização fica igual nas duas máquinas. Duas edições offline dessa vista: vale o HLC maior, sem mescla campo a campo.
7. **Delete pelo Obsidian é em cascata**, para nota manual e para nota do pipeline. Hoje não é assim: `_missing_notes` só avisa, o `--prune` não apaga nota de pipeline, e o `rebuild` regrava o arquivo. Apagar o `.md` passa a valer, nas duas instâncias, com `--undelete` de 24 h.
   - **SRC.** Some a ficha, o índice LIT, as LIT granulares, os chunks, os conceitos e os ZTL daquela fonte. É o que `purge_source(..., delete_permanent=True)` já faz, e não o padrão atual, que conserva os ZTL. As arestas desses ZTL saem (`delete_note` apaga `note_connections` dos dois lados) e os wikilinks nas notas que ficam são reescritos (`clean_wikilinks_in_vault`, já usado pelo `delete-source`).
   - **LIT granular.** Somem os ZTL cuja proveniência aponta para essa nota, as arestas deles e os wikilinks. Os conceitos que geraram esses ZTL saem junto, para o `connect` não escrever a nota de novo. O chunk fica: é o texto da fonte, não a nota apagada, e não volta sozinho para `pending`. Reextrair continua sendo o comando da revisão.
   - **ZTL.** Em qualquer origem, saem as arestas dos dois lados e os wikilinks e `auto-backlinks` nas outras notas. Hoje `delete_note` tira a linha, o FTS e as arestas; a limpeza do texto nas outras notas só acontece no `delete-source`, e passa a acontecer também aqui.
   - **Hub.** O MOC de hub cuja nota hub era um ZTL apagado é removido. Hoje `list_orphan_hub_mocs` só aponta o órfão, não apaga. A nota também sai da lista dos outros MOCs que a citavam.
   - O índice LIT da pasta da fonte não é uma LIT granular: apagá-lo não dispara a cascata dos ZTL. A cascata da fonte é o delete do SRC.
8. **PDFs do `data/inbox/`.** Não viajam: depois do harvest, o texto está em `sources.extracted_text`. Reprocessar uma fonte na outra instância exige levar o PDF à mão, como hoje.

### 11.5 O que sai e o que fica

- **Sai:** o sidecar `syncthing` do `docker-compose.yml`, o domínio da GUI no Coolify, a porta 22000, o `.stignore`, o filtro de artefatos `.sync-conflict`/`.stversions` (mantido por uma versão, para vaults antigos) e a seção correspondente de `docs/sincronizacao.md`.
- **Fica:** o `VaultWatcher` (passa a disparar `sync` e o push), o `retention.flush`, o `rebuild` e o `.zettelbak`.
- **Proteção contra delete por engano:** sem o versionamento do Syncthing, entram o `.zettelbak` periódico e, opcionalmente, o Litestream. O `--undelete` lê o corpo guardado por 24 h (`sync.undelete_hours: 24`). O marcador do delete, que impede a outra instância de recriar a linha, não expira nesse prazo: sai só depois que o par confirmou o pull (9.2).

---

## 12. Busca sem o vetor da pergunta

### 12.1 O problema

A busca híbrida de hoje (`Retriever.search_notes`, `zettel/retrieval.py`) junta, por RRF:
- a busca densa, que precisa do vetor da pergunta;
- o BM25 do FTS5 (`unicode61 remove_diacritics 2`);
- as sementes do índice de tópicos;
- a expansão pelo grafo.

Sem rede, ou sem chave de API, a parte densa não existe. Os dois casos são o mesmo para o `Retriever`: não há vetor da pergunta. Uma instância hospedada sem chave cai nele o tempo todo, não só quando o cabo cai. **Com a V2, os vetores dos documentos já estão na máquina quando alguém um dia embutiu o acervo; o que falta é o vetor da pergunta.** Se o acervo nunca foi embutido, o vetor emprestado não tem de onde sair, e a busca fica no léxico, no vocabulário do acervo e no grafo.

### 12.2 Camadas propostas, em ordem de custo

1. **Léxico mais forte.**
   - Stemming em português numa coluna extra do FTS (texto reduzido em Python, por exemplo com um stemmer Snowball de português; a dependência ainda não foi conferida), para "conexões" achar "conectar".
   - Tokenizador `trigram` do FTS5 numa tabela auxiliar, para palavra parcial e erro de digitação.
   - Peso maior para o título que para o corpo no `bm25()`.
2. **Expansão de vocabulário sem LLM.** Os termos da pergunta são cruzados com o que o acervo já nomeia: `topic_index_terms` (ADR-036), tópicos dos MOCs, `tags`, categorias da taxonomia e os termos c-TF-IDF do `garden`. Os sinônimos vêm do próprio acervo, não de um dicionário.
3. **Vetor emprestado (realimentação por pseudo-relevância).** Pega as melhores sementes lexicais, tira a média dos seus vetores guardados em `embeddings` e consulta o Chroma local com esse vetor (`query_embeddings`). Isso traz notas próximas em significado que não compartilham palavras com a pergunta. Custo zero, sem rede.
4. **"Mais como esta".** A busca por vizinhos de uma nota usa o vetor dela própria, então funciona offline igual à online. Na web, entra como ação na página da nota.
5. **Grafo.** A expansão pelas arestas trafegáveis (`retrieval.graph_expansion`) já funciona offline e entra igual.
6. **Cache de vetores de pergunta.** As perguntas feitas online guardam o vetor (tabela local `query_embeddings`). Repetir a mesma pergunta offline usa a busca densa de verdade.
7. **Fusão e piso.** Com vetor da pergunta, as camadas 2 e 3 entram no mesmo RRF da busca densa e passam pelo piso que já existe; a medição diz se esse piso precisa de ajuste, não se as camadas entram. Sem vetor da pergunta, o RRF junta as camadas 1 a 6 com um piso próprio (`retrieval.novector_floor`). Essas notas não estão na escala da busca densa, e o ADR-058 proíbe herdar limiar sem medir.
8. **Se não bastar:** um modelo de embedding pequeno e local, só para uma coleção paralela. Custa CPU e disco, não dinheiro, e não mexe nos vetores Gemini. Esta é a única camada cuja adoção depende da medição de 12.3.

As camadas 2 e 3 fazem parte da busca normal, online ou não. O ganho não precisa igualar o do vetor da pergunta para elas entrarem: uma instância sem chave de API não tem esse vetor, e a busca tem de prestar mesmo assim. O `Retriever` usa o caminho sem vetor quando o embedding da pergunta não está disponível. Hoje, nesse caso, o `ask` cai no BM25 puro com o conjunto denso vazio.

### 12.3 Como medir

- **Referência:** a busca híbrida com vetor da pergunta. Hoje não existe gold set de recuperação: o harness do `ask` (`zettel.evals.replay`) não mede recall. É preciso montar um (perguntas e as notas que um humano considera relevantes), e ele serve também para a fase 4.
- **O que a medição decide:** o piso, e quanto cada camada acrescenta (recall@k e MRR, camadas ligadas em sequência). Não decide a adoção das camadas 2 e 3.
- **Registro:** pré-registro em `evals/preregistration/` e entrada em `evals/measurement_map.yaml` antes de rodar.
- **Calibração do piso:** `scripts/probe_relevance_floor.py`, como os outros pisos.

---

## 13. Fases e spikes

| Fase | Conteúdo | Critério de pronto |
|---|---|---|
| **0. Pré-requisitos** | Embedding da fonte em falha aberta no harvest (4.1); tabela `embeddings` e `run_reindex` sem provedor (4.2); checagem de identidade do modelo (4.3) | Harvest completo offline; `reindex` com zero chamadas de embedding |
| **0b. Busca sem vetor da pergunta** | Camadas 2 e 3 no RRF da busca com vetor; caminho sem vetor com as camadas 1 a 7 (seção 12); medição do piso | Busca responde sem chave de embedding; `retrieval.novector_floor` calibrado no gold set |
| **Spike I** (até 2 dias) | sqlite-sync + `sqlite-sync-postgres:17` em Docker local; 3 tabelas com FK (`sources`, `chapters`, `chunks`); dois clientes offline editando e convergindo; delete vencendo edição concorrente; extensão carregando no Python 3.12 do Windows e do Linux; resposta sobre a licença | Converge sem violar FK, delete vence, e a licença permite uso pessoal self-hosted. Se passar, I substitui a fase 2 |
| **1. Bootstrap e épocas** | Snapshot (opção B) para instância nova; `sync_epoch`; `--seed-from`; Litestream para MinIO no Coolify (opcional) | Instância nova sai com banco e Chroma utilizáveis sem chamar embedding; restore no PC ou na VPS faz o outro lado adotar esse banco, sem rebase (10.3) |
| **2. Replicação** | Opção H (ou I, se o spike passar): `sync_changes`, HLC, `/sync/push`, `/sync/pull`, regras de 9.2, `run_uid`, `sync_conflicts`, papéis hub/réplica/autônomo, `doctor` | Teste de propriedade: duas instâncias com sequências aleatórias de operações, deletes incluídos, convergem para o mesmo estado |
| **3. Lease** | `/sync/lease` nas fases com LLM | Dois `connect` simultâneos não duplicam ZTL |
| **4. Opcional** | sqlite-vec no lugar do Chroma (V3), com remedição do piso de relevância | Mesma qualidade de recuperação no gold set, um store a menos |
| **5a. Notas e imagens pelo log (VB)** | `sync.carry_note_bodies`, caminho na linha, `synced_sha256` e corpo da base, materialização com mescla em três vias, escrita atômica, `90_Assets/` por hash, delete no Obsidian em cascata (11.4, item 7) | Mesma nota editada nas duas instâncias converge sem `.sync-conflict`; apagar um SRC, uma LIT ou um ZTL no Obsidian reflete nas duas, com arestas e hub atualizados |
| **5b. Demais arquivos e saída do Syncthing (VC)** | `vault_files` e `/sync/blob` para `00_Inbox/`, `99_Templates/`, `.canvas`, skills e a lista permitida de `.obsidian/`; `--undelete` por 24 h; remover o sidecar | Vault idêntico nas duas instâncias sem Syncthing; `docker compose` sem o profile `syncthing` |

---

## 14. Impacto em ADRs e documentação (proposta, nada editado)

| Documento | Mudança proposta |
|---|---|
| **ADR novo** "Sincronização do estado entre instâncias" | Registra a escolha (H ou I), o princípio da seção 8, as regras de 9.2 (delete sempre vence), papéis e épocas (seção 10) e as opções rejeitadas com motivo |
| **ADR novo** "Busca sem o vetor da pergunta" | Camadas 2 e 3 sempre no RRF, caminho sem vetor (seção 12), `retrieval.novector_floor` e o que a medição decide e o que não decide |
| **ADR novo** "O vault é materializado do log de replicação" | Abordagens VA a VE (seção 11), mescla em três vias com base guardada, `vault_files` por hash, delete pelo Obsidian como tombstone e a saída do Syncthing. Substitui a decisão registrada em `docs_project/PLAN-vault-sync-syncthing.md` |
| `ADR-005` Dual-store persistence | Adendo: vetores passam a ter fonte no SQLite (`embeddings`), e o Chroma vira derivado de verdade |
| `ADR-059` Fail-fast on LLM unavailability | Adendo: o embedding da fonte no harvest falha aberto, como no `sync-manual` |
| `ADR-066` Obsidian offline authoring | Adendo: offline passa a incluir o estado estrutural, não só o vault; o Obsidian só é usado onde o app roda (R10) |
| `ADR-030` Manual notes adopted at sync | Adendo: apagar no Obsidian vale para nota manual e de pipeline, em cascata (11.4, item 7); hoje a de pipeline volta pelo `rebuild` |
| `ADR-072` Encrypted backup | Adendo: restore troca a época e é a fonte da verdade para o outro lado; bootstrap reaproveita o caminho de `conn.backup` |
| `ADR-073` MCP HTTP in the web process | Referência: `/sync` segue o mesmo padrão de bearer separado e throttle; o bot é um escritor da instância |
| `ADR-037` Pre-flight cost estimate | Adendo: `run_usage` passa a juntar o histórico das duas instâncias |
| `ADR-003` Hybrid dense+BM25 retrieval / `ADR-058` | Adendo: camadas 2 e 3 no RRF, caminho sem vetor e piso próprio; na fase 4 (sqlite-vec), remedir limiares |
| `docs/sincronizacao.md` | Até a fase 5, a regra "nunca sincronize `data/`" continua valendo para o Syncthing; entra uma seção sobre `db-sync`, papéis e épocas, e a seção 5 (pipeline local) deixa de exigir `.zettelbak`. Na fase 5b, o documento é reescrito sem Syncthing |
| `docs/operacao.md` | Bootstrap, troca de papel, restore como fonte da verdade, `sync_conflicts`, Litestream |
| `README.md` | Uma linha na seção de sincronização apontando para o `db-sync` |
| `CLAUDE.md` | Parágrafo novo em Architecture (módulo `db_sync`, classes de tabela, triggers e o cuidado de acompanhar mudança de schema, papéis, épocas, busca sem vetor da pergunta); comando `zettel db-sync` na lista de comandos; `ZETTEL_SYNC_TOKEN` na seção de ambiente. Na fase 5b, sai do bloco do Docker a nota sobre o profile `syncthing`, o domínio `sync-zettel.ricmed.dev` e a GUI na porta 8384 |
| `docker-compose.yml` | Na fase 5b, sai o serviço `syncthing`. Entra algo só na opção I (Postgres com cloudsync e o serviço de autenticação, em profile próprio) ou com Litestream (sidecar em profile) |
| `evals/measurement_map.yaml` | Fase 0b (busca sem vetor) e fase 4 |

---

## 15. Branch, tarefas e commits (proposta, nada criado)

**Branch:** `docs(sync)/analise-sincronizacao-bancos` para este documento e os ADRs (a branch já existe localmente, sem commits). As entregas de código terão branches próprias, por exemplo:
- `fix(harvest)/embedding-da-fonte-fail-open`
- `feat(index)/embeddings-no-sqlite`
- `feat(retrieval)/busca-sem-vetor-da-pergunta`
- `feat(sync)/log-de-replicacao`

**Epic** no Project 3: "Sincronizar o estado entre VPS, PC e bot", com milestone "Sync de bancos".

| Tarefa (título PT-BR, imperativo) | Área | Depende de |
|---|---|---|
| Registrar o ADR de sincronização do estado entre instâncias | docs | este documento |
| Registrar o ADR da busca sem o vetor da pergunta | docs | este documento |
| Deixar o embedding da fonte em falha aberta no harvest | harvest | — |
| Guardar os vetores no SQLite e reconstruir o Chroma sem provedor | index | — |
| Recusar sincronização entre modelos de embedding diferentes | sync | vetores no SQLite |
| Incluir vocabulário e vetor emprestado na busca, com e sem vetor da pergunta | retrieval | vetores no SQLite |
| Montar o gold set de recuperação (perguntas e notas relevantes) | evals | — |
| Medir a busca sem vetor da pergunta e calibrar o piso | evals | busca sem vetor, gold set |
| Avaliar o sqlite-sync com PostgreSQL self-hosted (spike) | sync | — |
| Dar chave global às execuções (`run_uid`) e aos eventos de revisão | state | — |
| Criar o bootstrap por snapshot e a época de sincronização | sync | vetores no SQLite |
| Implementar o log de replicação com merge por regra de domínio | sync | spike, ADR, `run_uid` |
| Configurar papéis hub, réplica e autônomo | sync | log de replicação |
| Adicionar lease das filas LLM no hub | sync | log de replicação |
| Substituir o Chroma pelo sqlite-vec (opcional) | index | log de replicação |
| Registrar o ADR do vault materializado do log | docs | este documento |
| Levar as notas e as imagens pelo log com mescla em três vias | sync | log de replicação, ADR do vault |
| Apagar no Obsidian em cascata (SRC, LIT, ZTL, arestas e hub) | sync | notas pelo log |
| Levar os demais arquivos do vault por hash e remover o Syncthing | sync | notas pelo log |

Cada tarefa leva corpo com resumo, contrato e critérios de aceite, criada pela skill `gh-project-task` (`tools/gh_project_task.py`). O comentário na issue vem depois do código e dos testes (`gh issue comment <id> --body-file ...`).

**Commits** (exemplos):
- `docs(sync): analisa opções de sincronização do SQLite e do Chroma (#<id>)`
- `fix(harvest): conclui o harvest offline sem o embedding da fonte (#<id>)`
- `feat(index): guarda os vetores no SQLite e reconstrói o Chroma sem provedor (#<id>)`
- `feat(retrieval): busca por vocabulário e vetor emprestado, com ou sem a chave de embedding (#<id>)`

---

## 16. Fontes consultadas

- Código: `zettel/state/schema.py`, `zettel/state/runs.py`, `zettel/state/llm_cache.py`, `zettel/llm.py`, `zettel/preflight.py`, `zettel/retrieval.py`, `zettel/index.py`, `zettel/rebuild.py`, `zettel/retention.py`, `zettel/oplock.py`, `zettel/backup/archive.py`, `zettel/harvester/pipeline.py`, `zettel/harvester/chunking.py`, `docker-compose.yml`, `config/config.yaml`.
- Medições no banco local (`data/state.db`, só leitura, 2026-12-04): 122 MB; `llm_cache` 5.498 linhas (~10 MB); `runs` 30; `run_usage` 42; `garden_reports` 3; `notes` 2.029; `chunks` 2.610; `note_connections` 5.458; `review_events` 2.080.
- Documentação do projeto: `docs/sincronizacao.md`, `docs/adrs/SYNC-module-analysis.md`, `CLAUDE.md`, índice de ADRs.
- Terceiros, via Context7 em 2026-12-04: Turso docs (`sync/usage`, SDK Python), sqlite-sync (`docs/schema.md`, `docs/postgresql/quickstarts/postgres.md`, README/licença), sqlite-vec (`site/using/python.md`, `site/features/knn.md`, `site/features/vec0.md`).
- Vault e delete: `zettel/rebuild.py` (`run_rebuild_vault` recria SRC, LIT, ZTL, MOC e Mesa; não recria `00_Inbox/`), `zettel/vault.py`, `zettel/sync.py` (`_missing_notes`), `zettel/purge_source.py` (`delete_permanent` apaga os ZTL da fonte e limpa wikilinks; sem a flag, os ZTL ficam), `zettel/state/notes.py` (`delete_note` tira arestas dos dois lados, não o texto das outras notas), `zettel/state/sources.py` (`delete_source_cascade` não apaga `notes`). Hub órfão é só listado (`list_orphan_hub_mocs`). `graph.json` guarda filtros, grupos, cores e forças da vista Grafo. Plano anterior do vault: `docs_project/PLAN-vault-sync-syncthing.md`.
- Não conferidos: Litestream, LiteFS, cr-sqlite, stemmer Snowball de português para Python, biblioteca de mescla em três vias para Python, Self-hosted LiveSync. Conferir antes de citar no ADR.
