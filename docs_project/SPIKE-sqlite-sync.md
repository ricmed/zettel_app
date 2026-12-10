# Spike sqlite-sync 1.2.4

**Data:** 2026-12-06. **Resultado:** passou nos critérios do plano. A entrega do motor usa o sqlite-sync (opção I), não o log próprio da seção 9.

## O que rodou

- Imagem `sqlitecloud/sqlite-sync-postgres:17` no Docker local. `CREATE EXTENSION cloudsync` já vinha aplicada. `cloudsync_version()` = `1.2.4`.
- Extensão no Python 3.12 do Windows (CPython 3.12.12, SQLite 3.50.4, `cloudsync.dll` do release 1.2.4): `load_extension` ok, `cloudsync_version()` = `1.2.4`.
- Extensão no Python 3.12 de Linux (container `python:3.12-slim-bookworm`, SQLite 3.40.1, `cloudsync.so` x86_64 do mesmo release): `cloudsync_version()` = `1.2.4`.
- Três tabelas com FK (`sources`, `chapters`, `chunks`), chave TEXT, colunas `NOT NULL` com `DEFAULT ''`. `cloudsync_init` aceitou as três.
- Dois clientes SQLite no Windows. O Postgres local foi o hub: cada um envia `cloudsync_payload_encode` e o hub aplica com `cloudsync_payload_apply`; o outro lê `cloudsync_changes_select` e aplica. Não usei o dashboard da SQLite Cloud.
- Insert no cliente A chegou no B com as três linhas e `PRAGMA foreign_key_check` vazio.
- A apagou o chunk e B editou o `body` ao mesmo tempo. Depois dos dois pushes, A, B e o Postgres ficaram sem o chunk e sem órfão de FK. O delete venceu a edição. O mesmo aconteceu apagando a `sources` com `ON DELETE CASCADE` contra uma edição do chunk.

## Licença

O arquivo `LICENSE` do repositório é Apache 2.0. Isso permite uso pessoal self-hosted, sem royalty. O README do pacote Node pede contato comercial para "production or managed service use". Essa frase não está na licença. Para este projeto (uso pessoal, Postgres nosso) a licença Apache basta.

## O que não é o caminho oficial de rede

`cloudsync_network_init` pede um id de banco gerido pelo dashboard da SQLite Cloud. O spike não criou conta lá. A convergência foi pelo protocolo de payload em cima da extensão do Postgres, que já está na imagem. É o que dá para self-host sem o serviço deles.

## Limites para o nosso schema

- `cloudsync_init` recusa `INTEGER PRIMARY KEY` e coluna `NOT NULL` sem `DEFAULT`, a menos que o terceiro argumento pule a checagem (flag 1 e flag 2). Uma tabela `runs` com `AUTOINCREMENT` só inicializou com a flag `3`.
- O merge é CRDT (padrão `cls`), coluna a coluna. Não tem "status só avança" nem "decisão humana vence proposed". O delete, no teste, venceu.
- A documentação deles avisa que FK pode quebrar no merge porque a coluna recebe `DEFAULT` no meio do caminho. Neste spike, com as três tabelas acima, o `foreign_key_check` ficou vazio.

O motor da entrega 9 carrega essa extensão e sincroniza pelo payload com o Postgres. As regras de domínio da seção 9.2 que o CRDT não expressa continuam fora dele.
