"""``StateDB``: the connection lifecycle plus every domain mixin (ADR-054)."""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from zettel.search_terms import fold
from zettel.state.assets import AssetsMixin
from zettel.state.books import BooksMixin
from zettel.state.chapters import ChaptersMixin
from zettel.state.chunks import ChunksMixin
from zettel.state.concepts import ConceptsMixin
from zettel.state.connections import ConnectionsMixin
from zettel.state.decisions import DecisionsMixin
from zettel.state.embeddings import EmbeddingsMixin
from zettel.state.fts import FtsMixin
from zettel.state.llm_cache import LlmCacheMixin
from zettel.state.mocs import MocsMixin
from zettel.state.notes import NotesMixin
from zettel.state.reviews import ReviewsMixin
from zettel.state.runs import RunsMixin
from zettel.state.schema import FTS_SQL, RETENTION_COLUMNS, SCHEMA_SQL, SOURCE_READER_COLUMNS
from zettel.state.sources import SourcesMixin
from zettel.state.web import WebMixin

logger = logging.getLogger(__name__)

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: dict[Path, tuple[tuple[int, int], int, bool]] = {}
_WAL_JOURNAL_SIZE_LIMIT = 16 * 1024 * 1024  # 16 MiB

# The mixins in pipeline order. `tests/test_state_package.py` checks that no two
# of them define the same attribute, since the MRO would silently shadow one.
MIXINS = (
    SourcesMixin,
    ChaptersMixin,
    ChunksMixin,
    ConceptsMixin,
    NotesMixin,
    ConnectionsMixin,
    MocsMixin,
    AssetsMixin,
    LlmCacheMixin,
    EmbeddingsMixin,
    DecisionsMixin,
    ReviewsMixin,
    RunsMixin,
    FtsMixin,
    WebMixin,
    BooksMixin,
)


class StateDB(*MIXINS):
    """SQLite (WAL) state for incremental processing — see ADR-001 / ADR-008."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._connect()

    def _connect(self) -> None:
        """Open ``db_path`` and apply the schema. ``reopen`` uses the same path."""
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.execute(f"PRAGMA journal_size_limit={_WAL_JOURNAL_SIZE_LIMIT};")
        self.conn.create_function("zfold", 1, fold, deterministic=True)
        # Triggers installed by sqlite-sync call cloudsync_* on every write.
        # The extension has to be on the connection before those triggers run.
        self._load_cloudsync()
        cached_fts = self._cached_fts_state()
        if cached_fts is not None:
            self.fts_enabled = cached_fts
            return
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        self._ensure_source_reader_columns()
        self._ensure_retention_columns()
        self._ensure_run_uid()
        self.drop_legacy_shelf_tables()
        self.fts_enabled = self._init_fts()
        self._record_schema_ready()

    def _file_identity(self) -> tuple[Path, tuple[int, int]] | None:
        if str(self.db_path) == ":memory:":
            return None
        try:
            resolved = self.db_path.resolve()
            st = resolved.stat()
        except OSError:
            return None
        return resolved, (st.st_dev, st.st_ino)

    def _schema_cookie(self) -> int:
        row = self.conn.execute("PRAGMA schema_version").fetchone()
        return int(row[0]) if row else 0

    def _cached_fts_state(self) -> bool | None:
        ident = self._file_identity()
        if ident is None:
            return None
        resolved, file_id = ident
        cookie = self._schema_cookie()
        if cookie <= 0:
            return None
        with _SCHEMA_LOCK:
            entry = _SCHEMA_READY.get(resolved)
        if entry is not None and entry[0] == file_id and entry[1] == cookie:
            return entry[2]
        return None

    def _record_schema_ready(self) -> None:
        ident = self._file_identity()
        if ident is None:
            return
        resolved, file_id = ident
        cookie = self._schema_cookie()
        if cookie <= 0:
            return
        with _SCHEMA_LOCK:
            _SCHEMA_READY[resolved] = (file_id, cookie, self.fts_enabled)

    def _ensure_source_reader_columns(self) -> None:
        """Colunas de leitor num ``sources`` criado antes desta versão do esquema.

        ``CREATE TABLE IF NOT EXISTS`` não acrescenta coluna a uma tabela que já
        existe. Um banco novo já nasce com elas no ``SCHEMA_SQL``.
        """
        have = {row[1] for row in self.conn.execute("PRAGMA table_info(sources)")}
        for name, decl in SOURCE_READER_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE sources ADD COLUMN {name} {decl}")
        self.conn.commit()

    def _ensure_retention_columns(self) -> None:
        """Colunas de retenção num banco criado antes do markdown integral.

        ``CREATE TABLE IF NOT EXISTS`` não acrescenta coluna a uma tabela que já
        existe. Um banco novo já nasce com elas no ``SCHEMA_SQL``. A tabela
        ``projects`` é nova e entra pelo próprio ``SCHEMA_SQL``.
        """
        for table, columns in RETENTION_COLUMNS.items():
            have = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.conn.commit()

    def _load_cloudsync(self) -> None:
        from zettel.db_sync.extension import CloudSyncError, extension_file, load_cloudsync

        self._cloudsync_loaded = False
        if not extension_file().is_file():
            return
        try:
            load_cloudsync(self.conn)
            self._cloudsync_loaded = True
        except CloudSyncError:
            logger.warning("sqlite-sync nao carregou; o sync de estado fica indisponivel")

    def _ensure_run_uid(self) -> None:
        """Add ``run_uid`` and backfill an existing database. Not ``init --reset``.

        ``run_id`` stays the local integer. The ULID is what another instance
        can store without colliding.
        """
        from ulid import ULID

        tables = (
            "runs",
            "run_usage",
            "garden_reports",
            "note_connections",
            "review_events",
        )
        for table in tables:
            have = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            if "run_uid" not in have:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN run_uid TEXT")
        missing = self.conn.execute(
            "SELECT run_id FROM runs WHERE run_uid IS NULL OR run_uid = ''"
        ).fetchall()
        for row in missing:
            self.conn.execute(
                "UPDATE runs SET run_uid=? WHERE run_id=?",
                (str(ULID()), row[0]),
            )
        for table in ("run_usage", "garden_reports", "note_connections", "review_events"):
            self.conn.execute(
                f"""UPDATE {table} SET run_uid = (
                        SELECT runs.run_uid FROM runs WHERE runs.run_id = {table}.run_id
                    )
                    WHERE (run_uid IS NULL OR run_uid = '')
                      AND run_id IS NOT NULL"""
            )
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_run_uid ON runs(run_uid)")
        self.conn.commit()

    def _init_fts(self) -> bool:
        """Create the FTS5 tables; False when the SQLite build lacks the module.

        Without fts5 the pipeline keeps working with vector search only (the
        Retriever degrades to ``mode="vector"``).
        """
        try:
            self.conn.executescript(FTS_SQL)
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "fts5" in msg or "no such module" in msg:
                logger.warning("SQLite sem suporte a FTS5 — busca hibrida (BM25) desabilitada")
                return False
            raise
        self.conn.commit()
        return True

    def close(self) -> None:
        """Release sqlite-sync, then close. A second call is a no-op.

        Without ``cloudsync_terminate`` the extension keeps per-table prepared
        statements alive; ``sqlite3_close_v2`` then leaves a zombie connection
        holding its page cache and file handles.
        """
        if getattr(self, "_cloudsync_loaded", False):
            from zettel.db_sync.extension import terminate_cloudsync

            terminate_cloudsync(self.conn)
            self._cloudsync_loaded = False
        try:
            self.conn.close()
        except sqlite3.ProgrammingError:
            return

    def reopen(self) -> None:
        """Close and open the file again.

        Restore replaces ``state.db`` while this object is the worker's
        connection. The next statement has to see the file that was just written.
        """
        if str(self.db_path) != ":memory:":
            try:
                resolved = self.db_path.resolve()
            except OSError:
                resolved = None
            if resolved is not None:
                with _SCHEMA_LOCK:
                    _SCHEMA_READY.pop(resolved, None)
        self.close()
        self._connect()

    def vacuum(self) -> None:
        """Reclaim free pages after bulk deletes (does not change logical data).

        Runs WAL checkpoint then VACUUM. Needs exclusive access; may use
        temporary disk space roughly the size of the DB file.
        """
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.execute("VACUUM")
        # VACUUM recreates the DB file; ensure subsequent writes still commit.
        self.conn.commit()
