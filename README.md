# Zettelkasten — Pipeline Automatizado de Geração de Notas

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![uv](https://img.shields.io/badge/gerenciado%20com-uv-DE5FE9?logo=uv&logoColor=white)
![Obsidian](https://img.shields.io/badge/saída-Obsidian-7C3AED?logo=obsidian&logoColor=white)
![LangChain](https://img.shields.io/badge/LLM-LangChain%20%2B%20LangGraph-1C3C3C)
![Stores](https://img.shields.io/badge/stores-SQLite%20FTS5%20%2B%20ChromaDB-003B57?logo=sqlite&logoColor=white)
![ADRs](https://img.shields.io/badge/ADRs-decisões%20registradas-0A7EA4)
![Licença](https://img.shields.io/badge/licença-MIT-green)

Sistema em Python que transforma PDFs e Markdown num Zettelkasten vivo no Obsidian: extrai apenas ideias que merecem virar nota, escreve Notas de Literatura e Permanentes de forma atômica e rastreáveis, com revisão humana.

```
Arquivo (PDF/MD)
    ↓ harvest
Texto extraído → Chunks (com pagina) → SRC + indice LIT
    ↓ extract
Drafts de LIT granular (1 por chunk) em 00_Inbox/Review
    ↓ review
LIT aprovadas em 20_Literature/{Citekey}/ + conceitos aprovados (dedupe da mesma fonte)
    ↓ connect
Notas Permanentes (ZTL) com links e backlinks
    ↓ garden
MOCs (portas de entrada) por categoria da taxonomia + clusterização
```



### Princípios

- **Atomicidade real**: cada nota permanente = uma tese + explicação autônoma em prosa fluida (+ limites quando aplicável)
- **Rastreabilidade**: toda nota aponta para sua fonte (literatura + localizador)
- **Autonomia**: notas permanentes são compreensíveis sem consultar a fonte
- **Conectividade intencional**: links apenas quando há relação clara
- **Não-regressão**: atualizações automáticas não destroem edições manuais (blocos gerenciados)
- **Resistência a drift**: hashes em camadas + IDs estáveis + cache de LLM

---



## Documentação


| Guia                                            | O que você encontra                                                                      |
| ----------------------------------------------- | ---------------------------------------------------------------------------------------- |
| [Instalação](docs/instalacao.md)                | uv, script de setup, torch CPU/CUDA, chaves por fase, Docker, `init`, testes            |
| [Configuração](docs/configuracao.md)            | Catálogo completo do `config.yaml`, provedores de LLM/embedding, caches, troca de modelo |
| [Comandos (CLI)](docs/cli.md)                   | Referência de **todos** os comandos e flags                                              |
| [Arquitetura](docs/arquitetura.md)              | Mapa dos módulos, estrutura do vault, anti-drift, IDs estáveis, custos                   |
| [Pipeline](docs/pipeline.md)                    | O que cada fase faz por dentro, incluindo paginação arquivo vs. impressa                 |
| [Notas geradas](docs/notas.md)                  | Formato de SRC, índice LIT, LIT granular e ZTL; tipos documentais ABNT                   |
| [Recuperação](docs/recuperacao.md)              | Busca híbrida (vetor + BM25 + RRF), GraphRAG, piso de relevância, `ask` e `article`      |
| [Notas manuais](docs/notas-manuais.md)          | `new-note`, templates do Obsidian, `sync-manual` offline, `suggest-links`, adoção de LIT e de imagens, caminho LIT → ZTL |
| [Sincronização](docs/sincronizacao.md)           | Hub na VPS, réplica no PC, `zettel db-sync --from-hub`                                  |
| [Interface web](docs/interface-web.md)          | Subir a UI, páginas, fila de jobs, o que é exclusivo da CLI                              |
| [Operação](docs/operacao.md)                    | Retenção, `reindex`/`rebuild`/`rechunk`, dumps, purga, remoção de fonte, backup          |
| [Solução de problemas](docs/troubleshooting.md) | Sintomas comuns e como sair deles                                                        |
| [Prompts e taxonomia](docs/prompts.md)          | Personalizar `prompts/`, `domain_examples.yaml`, `moc_topics.yaml` e as personalidades do `article` |
| [Avaliação do `ask`](evals/README.md)         | Replay offline de trajetórias, veredictos e guardrail de afirmações       |
| [ADRs](docs/adrs/ADR-INDEX.md)                  | Decisões de arquitetura, com contexto e alternativas                                     |


Índice completo em [docs/INDICE.md](docs/INDICE.md).

---



## Início rápido

Não há ferramenta para instalar antes. Dentro do clone, o setup baixa o [uv](https://docs.astral.sh/uv/) se ele faltar, e o uv baixa o Python 3.12. O script escolhe o torch (CUDA se houver `nvidia-smi`, senão CPU), cria o `.env` com um `SESSION_SECRET` gerado e roda `init` e `doctor`:

```bash
scripts/setup.sh                                          # Linux / macOS
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1  # Windows
```

**Chaves de API.** O `config/config.yaml` padrão usa **quatro provedores**: OpenAI, Google Gemini (extract e embedding), Anthropic (connect) e DeepSeek (ask e article). Preencha no `.env` as chaves que o `doctor` marcar como FALHA; ele nomeia a variável de cada fase. Para usar menos provedores, troque `llm.<fase>.provider` no `config.yaml`. A tabela de fases e chaves está em [Chaves de API](docs/instalacao.md#chaves-de-api).

```bash
cp meu_artigo.pdf data/inbox/
uv run --no-sync python -m zettel run-all
# depois abra a pasta ./vault no Obsidian
```

> Use `uv run --no-sync` (ou ative o `.venv`). O setup instala o torch por um extra do uv (`cpu` ou `cu126`), e um `uv run` simples ressincroniza sem o extra, trocando o torch.

Para fazer à mão (`uv sync --extra cpu|cu126`, `.env`, `init`, `doctor`) ou rodar em **Docker** (`docker compose up`), veja [docs/instalacao.md](docs/instalacao.md).

O `init` também deixa o vault pronto para escrever notas no próprio Obsidian, sem rede: templates com o Templater geram a nota com o mesmo formato do pipeline, e `zettel sync-manual` a leva para o banco ([notas manuais](docs/notas-manuais.md#criar-notas-direto-no-obsidian-templates), ADR-066).

Os exemplos abaixo usam `python -m zettel ...`; prefixe com `uv run --no-sync` se o ambiente não estiver ativado.

---



## Comandos principais


| Comando                           | O que faz                                                                    |
| --------------------------------- | ---------------------------------------------------------------------------- |
| `zettel init`                     | Cria o vault (sem apagar o que existe) e recria do banco os `.md` que faltam; `--reset` recria SQLite/Chroma/cache, remove só as notas do pipeline e apaga as linhas manuais com o banco — `zettel backup` as traz de volta |
| `zettel harvest`                  | Escaneia o inbox, extrai texto, cria SRC + índice LIT + chunks com página    |
| `zettel set-paging`               | Corrige a página impressa de um PDF já harvestado, sem LLM (`--from-pdf` lê o número no arquivo) |
| `zettel extract`                  | Prompt 1: gera drafts de LIT granular em `00_Inbox/Review`                   |
| `zettel review`                   | Portão humano: aprova/rejeita os drafts; um chunk recusado pelo extract pode voltar para extração obrigatória |
| `zettel connect`                  | Prompt 2: gera notas permanentes (ZTL) com links e backlinks                 |
| `zettel garden`                   | Clusteriza notas e gera/atualiza MOCs (`--hubs` para MOCs ancorados em hubs) |
| `zettel ask "..."`                | QA sobre o vault com recuperação híbrida + grafo, sempre citando as notas    |
| `zettel article "..."`            | Artigo longo a partir do vault, com outline interativo                       |
| `zettel skill`                    | Exporta um recorte aprovado do vault como Agent Skill plana                  |
| `zettel new-note`                 | Scaffold de nota manual (`ztl`/`src`/`lit`/`moc`)                            |
| `zettel sync-manual`              | Adota notas escritas à mão e retém o Markdown. Apagar o arquivo remove a linha; `--undelete` a devolve dentro de 24 h |
| `zettel db-sync --from-hub`       | Na réplica, baixa o banco, o Chroma e o vault do hub e instala sem reembutir            |
| `zettel obsidian-templates`       | Gera `99_Templates/` a partir dos scaffolds do `new-note`; `--force` regrava |
| `zettel obsidian-setup`           | Templates, plugin Templater e `.obsidian/` num vault existente |
| `zettel suggest-links`            | Sugere conexões (incl. analogias distantes) sem reescrever a ZTL             |
| `zettel backup PATH` / `zettel restore PATH` | `PATH` é obrigatório: o arquivo `.zettelbak` (relativo ao diretório atual ou absoluto). O backup grava nesse caminho; o restore lê esse arquivo e devolve o banco, o vault, o Chroma e o `.env` neste projeto. A senha não fica no arquivo nem na linha de comando. O restore não troca o `.env` sem `--force-env`. A mesma operação está na página `/backup` |
| `zettel status` / `zettel doctor` | Estatísticas do pipeline / diagnóstico de config e dependências              |
| `zettel db-report`                | Relatório de tamanho e conteúdo de `state.db` e Chroma                       |
| `zettel run-all`                  | Pipeline completo, do inbox aos MOCs                                         |


Fluxo típico do dia a dia:

```bash
python -m zettel harvest      # ingere o que está em data/inbox/
python -m zettel extract      # gera os drafts de literatura
python -m zettel review       # você aprova o que vale a pena
python -m zettel connect      # vira nota permanente
python -m zettel garden       # atualiza os mapas de conteúdo
```

Todas as flags de cada comando: [docs/cli.md](docs/cli.md).

A página da citação é a **impressa**, não o índice do PDF. No harvest, o número é lido na camada de texto (cabeçalho, rodapé ou linha de copyright). Onde essa série não trava, vale o deslocamento do início do conteúdo (`arquivo − início do arquivo + página impressa do início`). Markdown não tem página. Uma fonte já processada se corrige com `zettel set-paging --source-id @Citekey --from-pdf`, sem nova chamada de modelo. O detalhe está em [Paginação](docs/pipeline.md#paginação-arquivo-vs-impressa).

> **Pré-voo de custo.** Antes de gastar LLM, `extract`, `connect` e `article` mostram um painel com o modelo da fase, a contagem de itens, os tokens estimados e o custo em USD, e pedem confirmação. `--yes` ou stdin sem TTY (scripts, CI) seguem direto; recusar aborta **antes** de qualquer chamada. É estimativa e limite de ordem de grandeza, não teto de orçamento: o cache de respostas do SQLite não é descontado, então o número é um limite superior. Quando já houve execuções da fase com o **mesmo modelo**, entrada, saída (com thinking) e cache de prompt vêm das contagens reais do provedor (`run_usage`), com desconto de cache e preço por requisição. `zettel status` mostra o **custo por provedor e modelo**, para comparar com o painel de cada provedor. Detalhes em [ADR-037](docs/adrs/generated/CLI/ADR-037-llm-cost-preflight-estimate.md).

> **Índice de tópicos.** As notas de entrada de cada MOC alimentam um índice **termo → nota** guardado só no SQLite (`topic_index_terms`; frameworks nomeados, depois tags, e a cabeça da tese como último recurso). O MOC não ganha bloco nenhum. É roteamento, não representação: quando a pergunta casa com um termo, a nota entra na busca do `ask` como semente extra **carregando distância vetorial real**, e passa pelo mesmo piso de relevância que qualquer outra — estar no índice não fura o piso. O índice LIT não entra nesse índice. Desligue com `retrieval.topic_index_boost: false`. Detalhes em [ADR-036](docs/adrs/generated/RETRIEVAL/ADR-036-topic-index-routing-not-representation.md).

> **Exportar para um agente.** `zettel skill --source-id @Citekey` (ou `--moc-id`, ou `--topic`) projeta um recorte **já aprovado** do vault como [Agent Skill](https://code.claude.com/docs/en/skills) plana em `<vault>/.claude/skills/<slug>/`: um `SKILL.md` pequeno com Core + Topic Index + Note Index, mais `notes/`, `cheatsheet.md` e `glossary.md` que o agente abre sob demanda. É projeção determinística — **não** chama LLM e não grava nada nas bases. O trecho da fonte fica de fora por padrão (pack publicável); citekey, localizador e teses permanecem. Detalhes em [ADR-035](docs/adrs/generated/CLI/ADR-035-flat-agent-skill-export.md).

> **Julgamento do autor.** Quando o trecho *enuncia* como o autor decidiria, a extração registra `decision_rules` ("Quando X, faça Y, porque Z"), `anti_patterns` e `named_frameworks` (o nome exato do autor, sem tradução). São **opcionais**: um trecho que só define um conceito continua sendo um candidato válido, e nada no pipeline depende desses campos. A LIT ganha o bloco `auto-decision`; a ZTL carrega as listas no frontmatter. Detalhes em [ADR-034](docs/adrs/generated/EXTRACT/ADR-034-optional-author-judgement-fields.md).

> **Higiene da extração.** Antes de chamar o Docling, o `harvest` verifica a camada de texto das 3 primeiras páginas do PDF; um arquivo escaneado é recusado na hora, com a sugestão de rodar OCR (`ocrmypdf entrada.pdf saida.pdf`), sem gastar conversão. O texto extraído passa por uma limpeza de Unicode invisível (zero-width, marcas bidi, bloco de tags) **antes** do checksum de extração, para que nada invisível ao revisor chegue ao prompt, ao vault ou ao embedding. Um arquivo ruim não derruba o lote: os demais são processados e os recusados aparecem no fim com o motivo (a CLI sai com código 1). Fontes já colhidas mantêm o checksum antigo até um novo `harvest`. Detalhes em [ADR-033](docs/adrs/generated/HARVEST/ADR-033-invisible-unicode-sanitization-and-text-layer-probe.md).

> **Chunking e fences.** No `harvest`, um bloco cercado CommonMark (`````/`~~~`) é uma **unidade atômica**: nunca é cortado, e os headings dentro dele não viram `section_path`. Fence maior que `chunk_size` gera um chunk *oversized* de propósito. O heading ATX da seção entra **só no primeiro chunk** daquela seção (depois do split por fences); as continuações seguem só com o corpo. No PDF, a extração reúne a cerca cortada no marcador de página e tira de dentro dela a prosa que o Docling ecoou; o Markdown nativo, sem esse marcador, não é reescrito. Fontes antigas só mudam com `zettel rechunk`. Detalhes em [docs/pipeline.md](docs/pipeline.md#chunking) e [ADR-014](docs/adrs/generated/HARVEST/ADR-014-hybrid-structural-chunking-strategy.md).

---



## Estrutura do vault

```
vault/
├── 00_Inbox/                # Entrada; respostas do `ask` e artigos salvos
│   └── Review/              # Drafts de LIT granular (aguardando aprovacao)
├── 10_Sources/              # SRC: bibliografia e ficha de leitura; fica no init --reset
├── 20_Literature/           # Indice LIT (raiz) + {Citekey}/ com as LIT granulares
├── 30_Permanent/            # Notas permanentes (ZTL)
├── 40_MOCs/                 # Mapas de Conteudo
├── 50_Projetos/             # Mesas de escrita (PRJ) e seus .canvas; suas, ficam no init --reset
├── 90_Assets/               # Imagens extraidas de PDFs/Markdown (nome por hash)
├── 99_Templates/            # Templates Templater (gerados; sync-manual nao varre)
│   ├── SRC.md
│   ├── LIT - indice.md
│   ├── LIT - granular.md
│   ├── ZTL.md               # LIT granular preenchida → ZTL (sem --llm)
│   ├── MOC.md
│   └── scripts/zettel.js    # ULID, citekey, LIT→ZTL; nao editar
└── .obsidian/               # Plugin Templater e folder templates (init)
```

`init --reset` mantém no disco as fichas `type: source`, as notas manuais, as Mesas e `.obsidian/`. As linhas dessas notas somem com o banco. A frase do comando é: `As linhas das notas manuais somem com o banco. 'zettel backup' e o que as traz de volta.` Os arquivos que ficaram voltam ao banco com `zettel sync-manual`.

Nomes seguem `PREFIXO - IDENTIFICADOR - slug.md` (SRC/LIT usam `AuthorYear`; ZTL/MOC usam ULID). O `@` vive em `source_id` e na CLI, nunca em caminhos.

`99_Templates/` nasce no `init` (ou em `zettel obsidian-templates` / `obsidian-setup`). Os templates usam os mesmos scaffolds do `new-note`; o ZTL do Templater pede uma LIT granular já preenchida (`--llm` só na CLI/web). No Obsidian use **Create new note from template**, não Insert. Depois de atualizar o Zettel, `zettel obsidian-templates --force` regrava a pasta. Detalhes: [notas manuais](docs/notas-manuais.md#criar-notas-direto-no-obsidian-templates).

Mapa dos módulos, blocos gerenciados e camadas anti-drift: [docs/arquitetura.md](docs/arquitetura.md). Exemplos completos de cada nota: [docs/notas.md](docs/notas.md).

---



## Interface web

```bash
uvicorn zettel.web:app --host 0.0.0.0 --port 5000
```

- App FastAPI server-rendered (Jinja2), sem Node nem bundler — não há subcomando `zettel web`.
- Login por `SESSION_SECRET` (variável de ambiente, não vai no `config.yaml`), com tentativas limitadas; cookie assinado por uma chave aleatória (nada derivado do segredo sai do servidor), revogado no "Sair", e CSRF em todo POST.
- Instância única com fila de jobs no SQLite: **um** trabalho mutante por vez; operações destrutivas continuam só na CLI. Com `web.auto_sync_interval_seconds > 0`, o worker detecta edições no `vault/` e dispara `sync` automático após o debounce. A réplica puxa o hub em `sync.interval_seconds` (`60` s após cada ciclo por padrão; `null` acompanha o intervalo do watcher, [docs/sincronizacao.md](docs/sincronizacao.md)).
- **Acervo** (`/studio`): perguntar, catálogo, resumir, artigo (com pausa para revisar contexto e outline) e exportar skill. O catálogo responde na página; os outros entram na fila.
- **Mesas** (`/projetos`): escrever a partir das ZTLs. Veja a seção a seguir.
- **Estante** (`/books`): seus livros, leituras, notas e painel. Veja [A Estante](#a-estante).

### Da pesquisa ao texto: a Mesa

O método de Luhmann não termina na nota. Para escrever, ele tirava as fichas do arquivo, colocava na mesa, punha em ordem e escrevia o que faltava entre elas. A Mesa faz isso com as ZTLs, sem LLM:

1. **Pesquisar.** Em **Notas** há a busca por termos (filtros por fonte, autor e tag) e a busca **pelo sentido**, híbrida, que encontra sinônimos e fontes em outra língua. O catálogo do Acervo mostra quais capítulos tratam do assunto. Marque as notas e escolha **Adicionar à mesa**; também dá para adicionar pelo detalhe de uma nota (e pelas conexões dela), por um MOC e pelas fontes de uma resposta do `ask`.
2. **Organizar.** As notas chegam em "Para organizar". Crie seções, ordene os cartões com as setas ou arrastando, anote cada cartão e escreva as pontes entre eles.
3. **Conversar.** O painel lateral lê o grafo de conexões. Ele mostra:
   - as tensões (o que contradiz algo da mesa);
   - a fronteira do argumento (notas ligadas aos seus cartões que ainda não estão nela);
   - outras fontes que dizem o mesmo;
   - cartões sem ligação com o resto da seção;
   - seções apoiadas numa fonte só.

   **Buscar para uma seção** procura notas novas para a seção. Você pode escrever o que procura; sem texto, a busca usa o título e as teses dos cartões dela. Ela traz até 12 notas (`retrieval.browse_topk`). Se você marcar **Incluir vizinhas do grafo**, também traz as notas ligadas a elas, numa lista à parte que diz por qual nota e relação cada uma veio.
4. **Exportar.** O manuscrito segue a sua ordem. Cada cartão vira a tese com a citação ABNT (com página), a definição e, se você quiser, o trecho literal e os limites. As figuras saem numeradas, com legenda e fonte. `[Complementar]` marca o que falta você escrever. No fim vem `## Referências`, com cada obra uma vez, em ordem alfabética. Os formatos são:
   - **.docx**, gerado pelo Pandoc embutido, com equações nativas do Word e o estilo "Complementar" para achar as lacunas;
   - **.zip**, com `manuscrito.md`, `figuras/` e `referencias.bib`;
   - **.canvas**, que abre no Canvas do Obsidian.

A Mesa é um arquivo comum, `50_Projetos/PRJ - ULID - slug.md`: seções `##`, cartões `- [[ZTL - …]]` e o seu texto entre eles. Ela também pode ser editada no Obsidian; a web recusa salvar por cima de uma edição feita lá. Pela CLI: `python -m zettel manuscript <id ou arquivo> --format docx`.

### A Estante

A Estante guarda o lado leitor: o que você leu, quando, em que formato e o que achou, de livros técnicos, romances, quadrinhos, filosofia.

- **A ficha é o SRC.** Ela fica em `10_Sources/SRC - AuthorYear - slug.md`, também editável no Obsidian, e o `init --reset` a mantém. Ela guarda:
  - o código `0001 - F`, que é o número sequencial universal mais a letra do formato (F físico, D digital, A audiolivro);
  - o status, as leituras (início e término, com releituras), gêneros, país e idioma original;
  - a capa, o resumo, as impressões e a avaliação.
- **Cadastrar começa pela pesquisa.** Em **Adicionar**, digite o ISBN, o DOI ou o título. ISBN e título vão ao Google Books (se não servirem, refaça a busca na Open Library). Um DOI vai ao Crossref e a ficha só é gravada quando você confirma. País do autor, idioma, título e ano originais de um livro vêm do Wikidata. Dá para cadastrar à mão também: um livro de papel cria o SRC na hora.
- **O harvest grava o SRC.** Livro, artigo, tese, apostila, relatório e anais aparecem na estante. Capítulo de livro é colhido e fica de fora. Depois de um reset, o mesmo PDF reusa o SRC que ficou no vault.
- **A avaliação é ponderada por perfil.** Os perfis ficam em [`config/library.yaml`](config/library.yaml): quadrinho, biografia/memórias, ilustrado, contos/crônicas, poesia, técnico/didático, ideias (filosofia, psicologia, ensaio), história/divulgação, ficção e não ficção, cada um nacional ou traduzido, e um perfil geral para o livro sem gênero.
- **Gêneros e assuntos.** Os gêneros aparecem agrupados (forma, gênero ficcional, não ficção, público, marcador) e decidem perfil e modo de leitura; a área do livro (Programação, Economia…) vai em Assuntos. Na pesquisa, as categorias do Google Books já sugerem os gêneros.
  - Vale o primeiro perfil que casa com os gêneros e com a tradução, e cada critério tem seu peso.
  - A nota conta só os critérios avaliados.
  - O arquivo é seu: mude pesos, critérios e perfis.
- **As vistas.** Há tabela, galeria de capas e quadro por status, com filtros e vistas prontas (Lendo agora, Lidos no ano, Quero ler, Mais bem avaliados). **Lido em** lista só os anos em que uma leitura terminou e abre em todos. A ordem fica na barra de resultados, ao lado da tabela, da galeria e do quadro, e vale ao escolher uma opção. Filtrar, ordenar, trocar a vista ou paginar abre a página nos resultados. O **painel** mostra leituras por mês e por ano, páginas, distribuição das notas, gêneros, formatos, países e média por critério.
- **Notas de leitura.** Escreva-as a partir do livro: elas viram LIT manuais (o livro sem PDF ganha uma fonte manual com o ISBN) e, com **Gerar ZTL**, notas permanentes.
- **A mesma obra em duas edições.** O PDF em inglês e o físico em português continuam duas fichas. Cadastre o físico em separado e, na ficha, **Mesma obra** aponta o inglês. As duas listam as notas, cada grupo com o rótulo da edição. Uma nota nova avisa se a outra edição já tem uma passagem parecida e só grava se você confirmar. A citação continua na edição que está sendo lida.
- **Leitura reflexiva.** Romances, contos, quadrinhos, filosofia e biografia são lidos em modo **reflexão**, com prompts próprios.
  - Em vez de conceitos, o extract procura a metáfora, o pensamento, a analogia, a questão filosófica e a situação de personagem.
  - A ZTL guarda a ideia, a obra que a mostra e como usá-la.
  - No `ask` e no artigo estilo blog essas notas entram como analogia ("Assim como Bilbo em *O Hobbit*..."). No artigo acadêmico ficam de fora (`retrieval.article.academic_include_reflective`).
  - O modo vem dos gêneros e pode ser trocado em cada livro.

Páginas, operações enfileiráveis e o chat: [docs/interface-web.md](docs/interface-web.md). O servidor MCP (clientes, tools e limites): [docs/mcp.md](docs/mcp.md). O único prompt novo do chat é `prompts/chat.md`, listado sem medição porque só despacha tools.

---



## Configuração

A **fonte operacional** é `[config/config.yaml](config/config.yaml)` — é o arquivo que o CLI e a web carregam. `[zettel/config.py](zettel/config.py)` define o schema Pydantic e só aplica fallback quando o YAML falta ou omite uma chave. Segredos (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `DEEPSEEK_API_KEY`, `TYPESAFE_API_KEY`, `SESSION_SECRET`) ficam no `.env`. `zettel backup` e a página `/backup` podem levar esse `.env` para dentro do `.zettelbak` cifrado; a senha do backup não é gravada.


| Bloco                                                                                    | Controla                                                                                                                             |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `vault_path`, `inbox_path`, `chroma_path`, `state_db_path`, `cache_path`, `prompts_path` | Caminhos do projeto                                                                                                                  |
| `llm.*`                                                                                  | Identidade de LLM **por fase** (`harvest`, `extract`, `review`, `connect`, `garden`, `ask`, `article`, `images`, `summarize`) + amostragem global. `thinking` é por fase: no Gemini só nível (`false` = `minimal`); `false` desliga de fato no Claude Haiku 5.5. Gemini 3+ e Claude 5.x não recebem `temperature`/`top_p` (por isso `temperature: null` nessas fases) |
| `embedding.*`                                                                            | Provider, modelo, `dimensions` (MRL) e política de fallback                                                                          |
| `domain.*`                                                                               | Nome do acervo (`{domain}` nos prompts) e caminho dos few-shots (`examples_path`)                                                    |
| `chunking.*`, `harvest.*`, `extraction.*`, `literature_review.*`                         | Ingestão, duplicatas, filtragem de candidatos e portão de aprovação                                                                  |
| `retrieval.*`                                                                            | Busca híbrida, piso de relevância, expansão por grafo, `ask` e `article`                                                             |
| `linking.*`                                                                              | RAG do `connect`, analogias distantes (piso local), pesos de aresta e `connect_parallel_sources` (fontes processadas em paralelo; dentro de uma fonte a ordem é sequencial) |
| `gardener.*`, `hub_mocs.*`                                                               | Clusterização e geração de MOCs (rótulo `{pilar}: {categoria}`)                                                                      |
| `images.*`                                                                               | Extração e descrição multimodal de imagens                                                                                           |
| `decision.*`                                                                             | Camada de decisão tipada (TypeSafe Jev) em modo shadow: grava o veredito ao lado de dedupe, categoria do cluster, juiz do artigo e aresta `corroborates`, sem agir (ADR-055) |
| `library.*`                                                                              | Estante: caminho do vocabulário (`config/library.yaml`: gêneros, critérios, perfis de avaliação), tipos de documento que viram livro no harvest, status inicial, letras do código e pesquisa de livros e capas (Google Books, Open Library) |
| `web.*`                                                                                  | Interface web: retenção de jobs, TTL de artigo pausado, allowlist/interruptores do `/mcp` e varredura de auto-sync do `vault/` (`auto_sync_interval_seconds`, `auto_sync_debounce_seconds`) |
| `sync.*`                                                                                 | Sincronização entre instâncias: papel (`hub`/`replica`/`autonomous`), `upstream_url`, intervalo de replicação (`60` s por padrão), leases, envio de notas/imagens (`carry_note_bodies`) e prazo de undelete |
| `language`, `log_level`, `device`                                                        | Idioma do conteúdo gerado, logging e dispositivo (CPU/CUDA)                                                                          |


Catálogo completo, provedores suportados e o procedimento de troca de embedding: [docs/configuracao.md](docs/configuracao.md).

---



## Testes

```bash
# Suíte completa, como o CI (testes lentos incluídos)
uv run --no-sync pytest

# Ciclo de edição: sem os testes lentos (UMAP, Docling, scikit-learn, subprocessos), em paralelo
uv run --no-sync pytest -m "not slow" -n auto

# Cobertura, como o CI roda (falha abaixo do piso em [tool.coverage.report])
uv run --no-sync pytest -n auto --cov

# Um arquivo / uma função
uv run --no-sync pytest tests/test_hashing.py -v
uv run --no-sync pytest tests/test_hashing.py::test_normalize_collapses_whitespace -v

# Interface web: seleção por nome (todo tests/test_web_*.py e os testes que citam a web)
uv run --no-sync pytest tests/ -k web

# Contrato entre as fases: run-all sobre um Markdown, LLM fixo, embedding local
uv run --no-sync pytest tests/test_pipeline_smoke.py -v

# Avaliação offline: replay do ask, estatística dos gold sets, mapa de medições (sem LLM, sem rede)
uv run --no-sync pytest tests/evals/ -v
uv run --no-sync python -m zettel.evals.replay evals/configs/current-ask.yaml

# Repetir a ordem aleatória de uma execução (a semente aparece no cabeçalho)
uv run --no-sync pytest --randomly-seed=N
```

O CI ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) roda `ruff check`, `ruff format --check` e a suíte completa com cobertura a cada push na `main` e em todo PR, sem segredos: um teste que chegue a um provedor falha lá. Em PR, ele também comenta quais medições do gold set cobrem um prompt, limiar ou modelo alterado ([evals/README.md](evals/README.md#qual-medição-cobre-uma-mudança-333)). A estratégia de testes está no [ADR-065](docs/adrs/generated/INFRA/ADR-065-test-strategy.md).

Problemas conhecidos e diagnósticos: [docs/troubleshooting.md](docs/troubleshooting.md).

---



## Licença

MIT
