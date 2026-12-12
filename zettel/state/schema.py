"""DDL for ``state.db``: relational tables, indexes and FTS5 virtual tables.

There is no migration layer. The database belongs to a development vault and
is recreated with ``zettel init --reset`` when the schema changes (ADR-054).
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS files (
    path            TEXT PRIMARY KEY,
    file_checksum   TEXT NOT NULL,
    origin_type     TEXT NOT NULL,
    source_id       TEXT,
    last_seen_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    source_id            TEXT PRIMARY KEY,
    citekey              TEXT NOT NULL UNIQUE,
    title                TEXT NOT NULL DEFAULT '',
    authors              TEXT NOT NULL DEFAULT '[]',
    year                 INTEGER,
    file_checksum        TEXT NOT NULL,
    extraction_checksum  TEXT,
    origin_path          TEXT NOT NULL,
    origin_type          TEXT NOT NULL,
    extracted_text       TEXT,
    lit_body             TEXT,
    -- Markdown integral da ficha SRC, com ## Resumo e ## Impressões.
    -- CREATE TABLE IF NOT EXISTS não altera a tabela que já existe: um banco
    -- antigo ganha a coluna em StateDB._ensure_retention_columns.
    card_body            TEXT,
    -- SHA-256 do card_body e do lit_body. A mescla quieta compara isto com
    -- sync_file_bases.base_sha e não carrega o texto. Banco antigo: retenção.
    card_sha             TEXT,
    lit_sha              TEXT,
    -- Caminho no vault da ficha e do indice. O texto viaja na coluna; o arquivo
    -- e materializado a partir daqui quando sync.carry_note_bodies esta ligado.
    card_path            TEXT,
    lit_path             TEXT,
    origin               TEXT NOT NULL DEFAULT 'pipeline',
    document_type        TEXT,
    bibliography_json    TEXT,
    -- Chaves bibliograficas de alta precisao, promovidas para fora do blob
    -- bibliography_json para poderem ser indexadas. Normalizadas (minusculas,
    -- sem pontuacao/hifens) por harvester.biblio_dedupe.
    doi                  TEXT,
    isbn                 TEXT,
    abnt_reference       TEXT,
    -- Resumo geral da fonte (ADR-047), reduzido a partir dos resumos de
    -- capitulo. Nao e embarcado: a unidade de busca e o capitulo.
    -- `summary_checksum` e o hash sobre os `summary_checksum` dos capitulos
    -- em ordem, entao qualquer capitulo que mude o invalida.
    summary              TEXT,
    summary_topics       TEXT,
    summary_checksum     TEXT,
    summary_model        TEXT,
    summary_updated_at   TEXT,
    total_pages_file     INTEGER,
    total_pages_book     INTEGER,
    page_offset          INTEGER,
    page_offset_confidence TEXT,
    content_start_file_page INTEGER,
    content_start_book_page INTEGER,
    processing_status    TEXT NOT NULL DEFAULT 'completed',
    last_chunk_processed INTEGER,
    total_chunks         INTEGER,
    docling_config_hash  TEXT,
    cost_usd_total       REAL NOT NULL DEFAULT 0,
    cost_usd_llm         REAL NOT NULL DEFAULT 0,
    cost_usd_embedding   REAL NOT NULL DEFAULT 0,
    tokens_prompt        INTEGER NOT NULL DEFAULT 0,
    tokens_completion    INTEGER NOT NULL DEFAULT 0,
    tokens_embedding     INTEGER NOT NULL DEFAULT 0,
    -- Leitura da estante, espelhada do frontmatter do SRC. Um banco já
    -- existente ganha as colunas em StateDB._ensure_source_reader_columns:
    -- CREATE TABLE IF NOT EXISTS não altera a tabela que já está lá.
    code_number          INTEGER,
    code                 TEXT,
    format               TEXT,
    status               TEXT,
    readings_json        TEXT NOT NULL DEFAULT '[]',
    genres_json          TEXT NOT NULL DEFAULT '[]',
    subjects_json        TEXT NOT NULL DEFAULT '[]',
    nature               TEXT,
    reading_mode         TEXT,
    country              TEXT,
    original_language    TEXT,
    original_publication_year INTEGER,
    original_title       TEXT,
    series               TEXT,
    series_number        INTEGER,
    page_count           INTEGER,
    cover                TEXT,
    ratings_json         TEXT NOT NULL DEFAULT '{}',
    rating_profile       TEXT,
    score                REAL,
    favorite             INTEGER NOT NULL DEFAULT 0,
    -- Obra que reúne edições (ADR-071). Vazio no arquivo vira NULL. Um banco
    -- já existente ganha a coluna em StateDB._ensure_source_reader_columns.
    work_id              TEXT,
    shelf_mtime_ns       INTEGER,
    shelf_size           INTEGER,
    shelf_schema_stamp   TEXT NOT NULL DEFAULT '',
    -- Nome do SRC em 10_Sources/. Com mtime e tamanho, o espelho faz stat()
    -- e não reabre o arquivo. Banco antigo ganha a coluna no ALTER.
    shelf_path           TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

-- Printed page read from the PDF text layer, one JSON array per source
-- (index 0 = file page 1, null where no series locked). A new table, so an
-- existing state.db picks it up on the next open without init --reset.
CREATE TABLE IF NOT EXISTS source_printed_pages (
    source_id  TEXT PRIMARY KEY,
    pages_json TEXT NOT NULL,
    FOREIGN KEY (source_id) REFERENCES sources(source_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS chapters (
    chapter_id       TEXT PRIMARY KEY,
    source_id        TEXT NOT NULL,
    title            TEXT NOT NULL DEFAULT '',
    chapter_checksum TEXT NOT NULL,
    locator          TEXT NOT NULL DEFAULT '',
    -- Resumo de capitulo (ADR-047). `summary_checksum` guarda o
    -- `chapter_checksum` vigente quando o resumo foi gerado: quando os dois
    -- divergem o resumo esta defasado. Nunca listadas no DO UPDATE SET de
    -- `upsert_chapter`, para que um re-harvest preserve o resumo.
    summary          TEXT,
    summary_topics   TEXT,
    summary_checksum TEXT,
    summary_model    TEXT,
    summary_updated_at TEXT,
    FOREIGN KEY (source_id) REFERENCES sources(source_id)
);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id                  TEXT PRIMARY KEY,
    source_id                 TEXT NOT NULL,
    chapter_id                TEXT NOT NULL,
    text                      TEXT NOT NULL,
    chunk_checksum            TEXT NOT NULL,
    locator                   TEXT NOT NULL DEFAULT '',
    section_path              TEXT NOT NULL DEFAULT '',
    status                    TEXT NOT NULL DEFAULT 'pending',
    chunk_index               INTEGER,
    page_in_file              INTEGER,
    page_in_book              INTEGER,
    page_confidence           TEXT NOT NULL DEFAULT 'unknown',
    literature_note_path      TEXT,
    literature_id             TEXT,
    -- Markdown integral da LIT granular. Banco antigo: _ensure_retention_columns.
    literature_body           TEXT,
    -- SHA-256 de literature_body. A mescla quieta não carrega o texto quando
    -- ele bate com sync_file_bases.base_sha. Banco antigo: retenção.
    literature_sha            TEXT,
    review_confidence         REAL,
    summary_json              TEXT,
    llm_prompt1_hash          TEXT,
    llm_call_checksum_prompt1 TEXT,
    FOREIGN KEY (source_id) REFERENCES sources(source_id),
    FOREIGN KEY (chapter_id) REFERENCES chapters(chapter_id)
);

CREATE TABLE IF NOT EXISTS concepts (
    concept_id     TEXT PRIMARY KEY,
    source_id      TEXT NOT NULL,
    chunk_id       TEXT NOT NULL,
    anchor_hash    TEXT NOT NULL DEFAULT '',
    thesis_hash    TEXT NOT NULL DEFAULT '',
    note_id        TEXT,
    candidate_json TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',
    dedupe_json    TEXT,
    FOREIGN KEY (source_id) REFERENCES sources(source_id),
    FOREIGN KEY (chunk_id) REFERENCES chunks(chunk_id)
);

CREATE TABLE IF NOT EXISTS notes (
    note_id                TEXT PRIMARY KEY,
    source_id              TEXT,
    path                   TEXT,
    title                  TEXT NOT NULL DEFAULT '',
    body                   TEXT,
    frontmatter_json       TEXT,
    provenance_json        TEXT,
    origin                 TEXT NOT NULL DEFAULT 'pipeline',
    note_semantic_checksum TEXT,
    embedding_input_hash   TEXT,
    -- sha256 do arquivo inteiro. Chave de skip da retenção: não é o checksum
    -- semântico, então frontmatter ou bloco gerenciado também atualizam a linha.
    -- Banco antigo: StateDB._ensure_retention_columns.
    file_checksum          TEXT,
    embedding_model        TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mocs (
    moc_id              TEXT PRIMARY KEY,
    topic               TEXT NOT NULL DEFAULT '',
    path                TEXT,
    body                TEXT,
    frontmatter_json    TEXT,
    -- sha256 do arquivo inteiro (retenção). Banco antigo: _ensure_retention_columns.
    file_checksum       TEXT,
    origin              TEXT NOT NULL DEFAULT 'pipeline',
    cluster_signature   TEXT,
    parent_moc_id       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- Retenção da Mesa. O arquivo em 50_Projetos continua o registro vivo; a linha
-- só deixa o rebuild recriar o .md se ele sumir. Tabela nova: um state.db
-- antigo a recebe no próximo open, sem init --reset.
CREATE TABLE IF NOT EXISTS projects (
    project_id        TEXT PRIMARY KEY,
    path              TEXT,
    body              TEXT,
    frontmatter_json  TEXT,
    file_checksum     TEXT
);

-- Entry candidates the garden LLM answered "ignorar" for one MOC (#296): kept
-- so the incremental update does not offer (and pay for) them again while the
-- note's semantic checksum is unchanged.
CREATE TABLE IF NOT EXISTS moc_discards (
    moc_id          TEXT NOT NULL,
    note_id         TEXT NOT NULL,
    reason          TEXT NOT NULL DEFAULT '',
    note_checksum   TEXT NOT NULL DEFAULT '',
    prompt_checksum TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    PRIMARY KEY (moc_id, note_id)
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id        TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    chapter_id      TEXT,
    path            TEXT NOT NULL,
    image_checksum  TEXT NOT NULL,
    context_snippet TEXT NOT NULL DEFAULT '',
    description     TEXT,
    description_call_checksum TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    page_in_file    INTEGER,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (source_id) REFERENCES sources(source_id)
);

-- Bytes das imagens, enderecados pelo hash. O arquivo em 90_Assets e so a copia.
CREATE TABLE IF NOT EXISTS asset_blobs (
    image_checksum TEXT PRIMARY KEY,
    content        BLOB NOT NULL,
    ext            TEXT NOT NULL DEFAULT ''
);

-- Base local da mescla em tres vias. Nao entra no sqlite-sync.
CREATE TABLE IF NOT EXISTS sync_file_bases (
    path      TEXT PRIMARY KEY,
    base_text TEXT NOT NULL,
    base_sha  TEXT NOT NULL,
    -- Stat da última leitura. Um push com o mesmo par não relê o arquivo.
    mtime_ns  INTEGER,
    size      INTEGER
);

-- Resto do vault por hash. O byte fica em cache_path/sync-blobs, nao nesta tabela.
CREATE TABLE IF NOT EXISTS vault_files (
    path   TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
);

-- Hashes de vault_files ja confirmados pelo hub atual. Nao entra no sqlite-sync.
CREATE TABLE IF NOT EXISTS sync_published_blobs (
    upstream_url TEXT NOT NULL,
    sync_epoch   TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    PRIMARY KEY (upstream_url, sync_epoch, sha256)
);

-- Stat local dos arquivos binarios/hash (vault_files e 90_Assets). Nao entra no sqlite-sync.
CREATE TABLE IF NOT EXISTS sync_blob_stats (
    path     TEXT PRIMARY KEY,
    sha256   TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size     INTEGER NOT NULL
);

-- Delete feito no Obsidian. O corpo dura undelete_hours. O marcador fica ate o par confirmar.
CREATE TABLE IF NOT EXISTS sync_tombstones (
    kind       TEXT NOT NULL,
    item_id    TEXT NOT NULL,
    path       TEXT NOT NULL DEFAULT '',
    body       TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL,
    acked      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, item_id)
);

CREATE TABLE IF NOT EXISTS llm_cache (
    call_checksum TEXT PRIMARY KEY,
    request_json  TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

-- Typed-decision verdicts recorded beside the decision the pipeline actually
-- took (ADR-055). Shadow only: nothing reads this table to decide. One row per
-- (site, subject, state): re-running an unchanged decision reuses the answer.
-- `human_json` is filled when a reviewer later decides the same subject.
-- `state_json` is exactly what the model was shown: a blind labelling sheet is
-- exported from it, so a human judges the same input as the model and the LLM.
CREATE TABLE IF NOT EXISTS decision_shadow (
    site            TEXT NOT NULL,
    subject_id      TEXT NOT NULL,
    state_checksum  TEXT NOT NULL,
    model           TEXT NOT NULL,
    state_json      TEXT NOT NULL,
    baseline_json   TEXT NOT NULL,
    jev_json        TEXT,
    human_json      TEXT,
    latency_ms      INTEGER,
    input_tokens    INTEGER,
    error           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (site, subject_id, state_checksum)
);

CREATE TABLE IF NOT EXISTS note_connections (
    source_note_id TEXT NOT NULL,
    target_note_id TEXT NOT NULL,
    relation_type  TEXT NOT NULL,
    description    TEXT DEFAULT '',
    origin         TEXT NOT NULL DEFAULT 'llm',
    prompt_checksum TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    run_id          INTEGER,
    run_uid         TEXT,
    status          TEXT NOT NULL DEFAULT 'accepted',
    created_at     TEXT NOT NULL,
    PRIMARY KEY (source_note_id, target_note_id, relation_type)
);

-- Cheap term -> note routing index (ADR-036), rebuilt from each MOC's notes so
-- `ask` can look a term up. SQLite is its only surface.
-- `note_id` is set only when the target is a permanent note; a literature target
-- routes a human/agent but is not something the Retriever can score.
CREATE TABLE IF NOT EXISTS topic_index_terms (
    scope_kind  TEXT NOT NULL,
    scope_id    TEXT NOT NULL,
    term        TEXT NOT NULL,
    term_folded TEXT NOT NULL,
    target      TEXT NOT NULL,
    note_id     TEXT,
    PRIMARY KEY (scope_kind, scope_id, term_folded, target)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pipeline_signature  TEXT NOT NULL,
    started_at          TEXT NOT NULL,
    finished_at         TEXT,
    status              TEXT NOT NULL DEFAULT 'running',
    duplicate_file_count     INTEGER NOT NULL DEFAULT 0,
    duplicate_content_count  INTEGER NOT NULL DEFAULT 0,
    duplicate_semantic_count INTEGER NOT NULL DEFAULT 0,
    duplicate_biblio_count   INTEGER NOT NULL DEFAULT 0,
    cost_usd_total      REAL NOT NULL DEFAULT 0,
    cost_usd_llm        REAL NOT NULL DEFAULT 0,
    cost_usd_embedding  REAL NOT NULL DEFAULT 0,
    tokens_prompt       INTEGER NOT NULL DEFAULT 0,
    tokens_completion   INTEGER NOT NULL DEFAULT 0,
    tokens_embedding    INTEGER NOT NULL DEFAULT 0,
    llm_calls           INTEGER NOT NULL DEFAULT 0,
    cache_hits          INTEGER NOT NULL DEFAULT 0,
    prompt_cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    prompt_cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    -- ULID global. run_id continua local (web_job_runs). Banco antigo ganha
    -- a coluna em StateDB._ensure_run_uid.
    run_uid             TEXT
);

-- What one run spent per (kind, provider, model): llm | embed | decision.
-- The unit a provider bills, so a run can be compared with a vendor panel,
-- and what the pre-flight reads to estimate a phase with its current model.
CREATE TABLE IF NOT EXISTS run_usage (
    run_id              INTEGER NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    kind                TEXT NOT NULL,
    provider            TEXT NOT NULL DEFAULT '',
    model               TEXT NOT NULL DEFAULT '',
    calls               INTEGER NOT NULL DEFAULT 0,
    tokens_prompt       INTEGER NOT NULL DEFAULT 0,
    tokens_completion   INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    tokens_embedding    INTEGER NOT NULL DEFAULT 0,
    cost_usd            REAL NOT NULL DEFAULT 0,
    run_uid             TEXT,
    PRIMARY KEY (run_id, kind, provider, model)
);

-- What one garden run did and how far its entry points reach (#298).
CREATE TABLE IF NOT EXISTS garden_reports (
    run_id      INTEGER PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    pipeline    TEXT NOT NULL,
    report_json TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    run_uid     TEXT
);

CREATE TABLE IF NOT EXISTS web_jobs (
    job_id          TEXT PRIMARY KEY,
    operation       TEXT NOT NULL,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    state           TEXT NOT NULL DEFAULT 'queued',
    phase           TEXT NOT NULL DEFAULT 'queued',
    current_item    TEXT,
    current_index   INTEGER,
    total_items     INTEGER,
    message         TEXT NOT NULL DEFAULT '',
    result_json     TEXT,
    error_message   TEXT,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT
);

-- Every run a web job opened, linked when the run starts (#311). A job can
-- open several (run_all opens five) and an article opens its run before a
-- pause that the job outlives.
CREATE TABLE IF NOT EXISTS web_job_runs (
    job_id  TEXT NOT NULL REFERENCES web_jobs(job_id) ON DELETE CASCADE,
    run_id  INTEGER NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    PRIMARY KEY (job_id, run_id)
);

CREATE TABLE IF NOT EXISTS web_job_events (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          TEXT NOT NULL,
    phase           TEXT NOT NULL,
    current_item    TEXT,
    current_index   INTEGER,
    total_items     INTEGER,
    message         TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES web_jobs(job_id) ON DELETE CASCADE
);

-- The key that signs web session cookies (#305): random, never derived from
-- SESSION_SECRET, so a captured cookie says nothing about the password.
-- Logout replaces it, which ends every session. One row.
CREATE TABLE IF NOT EXISTS web_auth (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    session_key TEXT NOT NULL,
    rotated_at  TEXT NOT NULL
);

-- Bibliographic review of a web upload: the preparation job snapshots the
-- file, the reviewer confirms once, and that confirmation enqueues the harvest.
-- It belongs to the instance, not to a browser session: a new login or an
-- expired cookie must not strand minutes of Docling work (#315).
CREATE TABLE IF NOT EXISTS web_harvest_reviews (
    job_id           TEXT PRIMARY KEY,
    file_checksum    TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'ready',
    harvest_job_id   TEXT,
    FOREIGN KEY (job_id) REFERENCES web_jobs(job_id)
);

CREATE INDEX IF NOT EXISTS idx_chunks_status    ON chunks(status);
CREATE INDEX IF NOT EXISTS idx_chunks_source_id ON chunks(source_id);
-- Chapter lookups (summarize, its pre-flight, the chapter map) scanned the
-- whole table, text included (#307).
CREATE INDEX IF NOT EXISTS idx_chunks_chapter   ON chunks(chapter_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_concepts_note_id ON concepts(note_id);
-- Notes created since the last garden, for the next-action banner (#316): without
-- it the count reads every note body.
CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at);
-- The job page reads its events after the last one it saw (#313).
CREATE INDEX IF NOT EXISTS idx_web_job_events_job ON web_job_events(job_id, event_id);
CREATE INDEX IF NOT EXISTS idx_concepts_status  ON concepts(status);
CREATE INDEX IF NOT EXISTS idx_nc_source        ON note_connections(source_note_id);
CREATE INDEX IF NOT EXISTS idx_nc_target        ON note_connections(target_note_id);
CREATE INDEX IF NOT EXISTS idx_topic_terms_folded ON topic_index_terms(term_folded);
CREATE INDEX IF NOT EXISTS idx_assets_source    ON assets(source_id);
CREATE INDEX IF NOT EXISTS idx_assets_status    ON assets(status);
CREATE INDEX IF NOT EXISTS idx_sources_doi      ON sources(doi);
CREATE INDEX IF NOT EXISTS idx_sources_isbn     ON sources(isbn);
CREATE INDEX IF NOT EXISTS idx_chapters_source  ON chapters(source_id);

-- Raw LLM answers that failed the JSON/Pydantic contract (issue #256).
-- A new table means `zettel init --reset`; there is no migration.
CREATE TABLE IF NOT EXISTS llm_failures (
    failure_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    phase         TEXT NOT NULL,
    subject_id    TEXT NOT NULL DEFAULT '',
    call_checksum TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL,
    raw_response  TEXT NOT NULL,
    attempt       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_failures_phase ON llm_failures(phase);

-- Human review decisions (issue #270). No foreign key: purge and delete-source
-- remove the chunk, and the snapshot on the row is the label that remains.
CREATE TABLE IF NOT EXISTS review_events (
    event_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id          TEXT NOT NULL DEFAULT '',
    chunk_id           TEXT NOT NULL,
    concept_id         TEXT,
    decision           TEXT NOT NULL,
    mode               TEXT NOT NULL,
    review_confidence  REAL,
    surface            TEXT NOT NULL,
    run_id             INTEGER,
    run_uid            TEXT,
    snapshot_json      TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_review_events_source ON review_events(source_id);
CREATE INDEX IF NOT EXISTS idx_review_events_chunk ON review_events(chunk_id);

-- Vetor float32 (little-endian) por item do Chroma. CREATE TABLE IF NOT EXISTS
-- cria a tabela num state.db que já existe, sem init --reset. O Chroma é
-- derivado: run_reindex relê estas linhas e não chama o provedor (ADR-005).
CREATE TABLE IF NOT EXISTS embeddings (
    collection            TEXT NOT NULL,
    item_id               TEXT NOT NULL,
    embedding_input_hash  TEXT NOT NULL,
    provider              TEXT NOT NULL,
    model                 TEXT NOT NULL,
    dimensions            INTEGER NOT NULL,
    vector                BLOB NOT NULL,
    updated_at            TEXT NOT NULL,
    PRIMARY KEY (collection, item_id)
);

-- Vetor de uma pergunta ja embutida nesta maquina. Nao sincroniza: e cache local
-- para repetir a busca densa quando o provedor nao responde.
CREATE TABLE IF NOT EXISTS query_embeddings (
    query_hash  TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    model       TEXT NOT NULL,
    dimensions  INTEGER NOT NULL,
    vector      BLOB NOT NULL,
    updated_at  TEXT NOT NULL
);

-- Marcador da migração da estante. A abertura do StateDB só derruba as tabelas
-- antigas da estante depois que este marcador existe (a migração é quem o grava
-- e quem derruba; isto cobre o processo que morre entre as duas coisas).
CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Uma instância, uma pessoa. O cartão de confirmação é uma linha pending.
CREATE TABLE IF NOT EXISTS chat_threads (
    thread_id   TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    message_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id       TEXT NOT NULL,
    role            TEXT NOT NULL,
    body            TEXT NOT NULL DEFAULT '',
    tool_name       TEXT,
    arguments_json  TEXT,
    status          TEXT NOT NULL DEFAULT 'done',
    created_at      TEXT NOT NULL,
    FOREIGN KEY (thread_id) REFERENCES chat_threads(thread_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_thread ON chat_messages(thread_id, message_id);

-- Reservas das filas de LLM. So o hub decide; a tabela nao entra no sqlite-sync.
CREATE TABLE IF NOT EXISTS sync_leases (
    phase      TEXT NOT NULL,
    item_id    TEXT NOT NULL,
    holder     TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (phase, item_id)
);
"""

# Added to an existing database on open. Declarations match SCHEMA_SQL.
# ``projects`` is a new table and arrives through CREATE TABLE IF NOT EXISTS.
RETENTION_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "sources": (
        ("card_body", "TEXT"),
        ("card_path", "TEXT"),
        ("lit_path", "TEXT"),
        ("card_sha", "TEXT"),
        ("lit_sha", "TEXT"),
    ),
    "chunks": (
        ("literature_body", "TEXT"),
        ("literature_sha", "TEXT"),
    ),
    "notes": (("file_checksum", "TEXT"),),
    "mocs": (("file_checksum", "TEXT"),),
    "sync_file_bases": (
        ("mtime_ns", "INTEGER"),
        ("size", "INTEGER"),
    ),
}

# Added to an existing ``sources`` table on open. Declarations match SCHEMA_SQL.
SOURCE_READER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("code_number", "INTEGER"),
    ("code", "TEXT"),
    ("format", "TEXT"),
    ("status", "TEXT"),
    ("readings_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("genres_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("subjects_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("nature", "TEXT"),
    ("reading_mode", "TEXT"),
    ("country", "TEXT"),
    ("original_language", "TEXT"),
    ("original_publication_year", "INTEGER"),
    ("original_title", "TEXT"),
    ("series", "TEXT"),
    ("series_number", "INTEGER"),
    ("page_count", "INTEGER"),
    ("cover", "TEXT"),
    ("ratings_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("rating_profile", "TEXT"),
    ("score", "REAL"),
    ("favorite", "INTEGER NOT NULL DEFAULT 0"),
    ("work_id", "TEXT"),
    ("shelf_mtime_ns", "INTEGER"),
    ("shelf_size", "INTEGER"),
    ("shelf_schema_stamp", "TEXT NOT NULL DEFAULT ''"),
    ("shelf_path", "TEXT"),
)

# FTS5 virtual tables for BM25 lexical search, kept in sync with notes/chunks.
# `remove_diacritics 2` matters for PT-BR: "conexao" matches "conexão".
# Executed separately from SCHEMA_SQL so an fts5-less SQLite build degrades
# gracefully (see ``StateDB._init_fts``) instead of aborting all schema creation.
FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_notes USING fts5(
    note_id UNINDEXED, title, body,
    tokenize='unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks USING fts5(
    chunk_id UNINDEXED, text,
    tokenize='unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_chapter_summaries USING fts5(
    chapter_id UNINDEXED, title, summary,
    tokenize='unicode61 remove_diacritics 2'
);
"""
