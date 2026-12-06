"""Stored embedding vectors. Chroma is rebuilt from these rows (ADR-005)."""

from __future__ import annotations

import array
import sys

from zettel.state.base import StateBase, placeholders


def pack_f32(vector: list[float]) -> bytes:
    """Little-endian float32. The width is ``dimensions`` on the row."""
    buf = array.array("f", (float(x) for x in vector))
    if sys.byteorder != "little":
        buf.byteswap()
    return buf.tobytes()


def unpack_f32(blob: bytes) -> list[float]:
    if len(blob) % 4:
        raise ValueError("vetor truncado")
    buf = array.array("f")
    buf.frombytes(blob)
    if sys.byteorder != "little":
        buf.byteswap()
    return [float(x) for x in buf]


class EmbeddingsMixin(StateBase):
    def upsert_embedding(
        self,
        collection: str,
        item_id: str,
        embedding_input_hash: str,
        provider: str,
        model: str,
        dimensions: int,
        vector: bytes,
    ) -> None:
        self.conn.execute(
            """INSERT INTO embeddings (
                   collection, item_id, embedding_input_hash, provider, model,
                   dimensions, vector, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(collection, item_id) DO UPDATE SET
                 embedding_input_hash=excluded.embedding_input_hash,
                 provider=excluded.provider,
                 model=excluded.model,
                 dimensions=excluded.dimensions,
                 vector=excluded.vector,
                 updated_at=excluded.updated_at""",
            (
                collection,
                item_id,
                embedding_input_hash,
                provider,
                model,
                int(dimensions),
                vector,
                self._now(),
            ),
        )
        self.conn.commit()

    def get_embedding(self, collection: str, item_id: str) -> dict | None:
        return self._fetchone(
            "SELECT * FROM embeddings WHERE collection=? AND item_id=?",
            (collection, item_id),
        )

    def delete_embeddings(self, collection: str, item_ids: list[str]) -> None:
        if not item_ids:
            return
        marks = placeholders(item_ids)
        self.conn.execute(
            f"DELETE FROM embeddings WHERE collection=? AND item_id IN ({marks})",
            (collection, *item_ids),
        )
        self.conn.commit()

    def list_embedding_identities(self) -> list[tuple[str, str, int]]:
        rows = self._fetchall(
            "SELECT DISTINCT provider, model, dimensions FROM embeddings "
            "ORDER BY provider, model, dimensions"
        )
        return [(row["provider"], row["model"], int(row["dimensions"])) for row in rows]

    def count_embeddings(self) -> int:
        return self._count("SELECT COUNT(*) FROM embeddings")

    def upsert_query_embedding(
        self,
        query_hash: str,
        provider: str,
        model: str,
        dimensions: int,
        vector: bytes,
    ) -> None:
        self.conn.execute(
            """INSERT INTO query_embeddings
                 (query_hash, provider, model, dimensions, vector, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(query_hash) DO UPDATE SET
                 provider=excluded.provider,
                 model=excluded.model,
                 dimensions=excluded.dimensions,
                 vector=excluded.vector,
                 updated_at=excluded.updated_at""",
            (query_hash, provider, model, int(dimensions), vector, self._now()),
        )
        self.conn.commit()

    def get_query_embedding(self, query_hash: str) -> dict | None:
        return self._fetchone(
            "SELECT * FROM query_embeddings WHERE query_hash=?",
            (query_hash,),
        )
