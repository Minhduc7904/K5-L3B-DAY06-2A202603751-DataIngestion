"""Step 5: store and search vectors with PostgreSQL + pgvector.

One table `chunks`, separated by the `strategy` column ('A' = fixed, 'B' = paragraph).
Strategy C is NOT stored: it searches B's rows and only adds a metadata filter.

Search is EXACT: cosine distance (`<=>`) with a sequential scan, no ANN index (HNSW/IVFFlat). With
only ~700 rows per strategy this is fast, and results carry no approximation error.
All user-supplied values are passed as query parameters; filter keys are whitelisted columns.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import psycopg
from dotenv import dotenv_values
from psycopg.types.json import Jsonb

from .models import Chunk

STARTER_DIR = Path(__file__).resolve().parents[1]
FILTER_COLUMNS = {"document_id", "chapter", "page", "section"}  # columns a search filter may use


def database_url_from_env() -> str:
    url = os.getenv("DATABASE_URL") or dotenv_values(STARTER_DIR / ".env").get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL missing: copy starter/.env.example to starter/.env")
    return url


def _vec(v: list[float]) -> str:
    """pgvector text literal, e.g. '[0.1,0.2]' (cast with ::vector in SQL)."""
    return "[" + ",".join(repr(float(x)) for x in v) + "]"


class PgVectorStore:
    def __init__(self, database_url: str, dimensions: int) -> None:
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self.database_url = database_url
        self.dimensions = dimensions

    @classmethod
    def from_env(cls, dimensions: int) -> "PgVectorStore":
        return cls(database_url_from_env(), dimensions)

    # ------------------------------------------------------------------ connection helper
    def _connect(self) -> psycopg.Connection:
        try:
            return psycopg.connect(self.database_url, connect_timeout=5)
        except psycopg.Error as exc:  # never fall back to anything else
            raise RuntimeError(
                "Cannot connect to PostgreSQL/pgvector. Is Docker running and DATABASE_URL correct?"
                f" ({exc.__class__.__name__})") from None

    # ------------------------------------------------------------------------ schema
    def create_schema(self) -> None:
        """Create the extension, table and filter index; refuse a table with other dimensions."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS chunks (
                    strategy     TEXT   NOT NULL,
                    chunk_id     TEXT   NOT NULL,
                    document_id  TEXT   NOT NULL,
                    source       TEXT   NOT NULL,
                    page         INT    NOT NULL,
                    chapter      INT,
                    section      TEXT,
                    text         TEXT   NOT NULL,
                    content_hash TEXT   NOT NULL,
                    model        TEXT   NOT NULL,
                    metadata     JSONB  NOT NULL,
                    embedding    vector({self.dimensions}) NOT NULL,
                    PRIMARY KEY (strategy, chunk_id)
                )""")
            cur.execute("CREATE INDEX IF NOT EXISTS chunks_filter_idx ON chunks (strategy, document_id, chapter)")
            cur.execute("""SELECT atttypmod FROM pg_attribute
                           WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'""")
            existing = cur.fetchone()[0]
            if existing != self.dimensions:
                raise RuntimeError(f"table 'chunks' has vector({existing}) but this store expects "
                                   f"vector({self.dimensions}); use a new database or drop the table")

    # ------------------------------------------------------------------------ writes
    def upsert(self, strategy: str, chunks: list[Chunk], vectors: list[list[float]],
               model: str = "") -> dict[str, int]:
        """Write chunks with stable IDs (no duplicates) and remove obsolete chunks.

        Rows of the same strategy and the same document(s) whose chunk_id is not in this batch are
        deleted, so re-ingesting a changed document does not leave stale chunks behind.
        Returns {"upserted": n, "deleted_obsolete": m}.
        """
        if len(chunks) != len(vectors):
            raise ValueError(f"{len(chunks)} chunks but {len(vectors)} vectors")
        if len({c.chunk_id for c in chunks}) != len(chunks):
            raise ValueError("duplicate chunk_id in batch")
        for v in vectors:
            if len(v) != self.dimensions:
                raise ValueError(f"vector has {len(v)} dims, expected {self.dimensions}")
        rows = [(strategy, c.chunk_id, c.document_id, c.source, c.page, c.metadata.get("chapter"),
                 c.metadata.get("section"), c.text, hashlib.sha256(c.text.encode("utf-8")).hexdigest(),
                 model, Jsonb(c.metadata), _vec(v)) for c, v in zip(chunks, vectors)]
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO chunks (strategy, chunk_id, document_id, source, page, chapter, section,
                                    text, content_hash, model, metadata, embedding)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                ON CONFLICT (strategy, chunk_id) DO UPDATE SET
                    document_id=EXCLUDED.document_id, source=EXCLUDED.source, page=EXCLUDED.page,
                    chapter=EXCLUDED.chapter, section=EXCLUDED.section, text=EXCLUDED.text,
                    content_hash=EXCLUDED.content_hash, model=EXCLUDED.model,
                    metadata=EXCLUDED.metadata, embedding=EXCLUDED.embedding""", rows)
            docs = sorted({c.document_id for c in chunks})
            ids = [c.chunk_id for c in chunks]
            cur.execute("""DELETE FROM chunks
                           WHERE strategy = %s AND document_id = ANY(%s) AND NOT (chunk_id = ANY(%s))""",
                        (strategy, docs, ids))
            return {"upserted": len(rows), "deleted_obsolete": cur.rowcount}

    def delete_strategy(self, strategy: str) -> int:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chunks WHERE strategy = %s", (strategy,))
            return cur.rowcount

    # ------------------------------------------------------------------------ reads
    def search(self, strategy: str, query_vector: list[float], top_k: int = 3,
               filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Top-k by cosine similarity, optionally restricted by metadata (filter applied in SQL).

        filters: {"document_id": "bizlaw"} or {"document_id": "bizethics", "chapter": 6}; only the
        whitelisted columns in FILTER_COLUMNS are allowed. For configuration C call this with
        strategy='B' and filters=...; for A and B pass filters=None.
        Each result: chunk_id, document_id, source, page, chapter, section, text, score
        (cosine similarity, higher is better) and metadata.
        """
        if len(query_vector) != self.dimensions:
            raise ValueError(f"query vector has {len(query_vector)} dims, expected {self.dimensions}")
        where, params = ["strategy = %s"], [strategy]
        for key, value in (filters or {}).items():
            if key not in FILTER_COLUMNS:
                raise ValueError(f"filter on {key!r} not allowed; allowed: {sorted(FILTER_COLUMNS)}")
            where.append(f"{key} = %s")
            params.append(value)
        qv = _vec(query_vector)
        sql = f"""SELECT chunk_id, document_id, source, page, chapter, section, text, metadata,
                         1 - (embedding <=> %s::vector) AS score
                  FROM chunks WHERE {' AND '.join(where)}
                  ORDER BY embedding <=> %s::vector, chunk_id LIMIT %s"""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(sql, [qv, *params, qv, top_k])
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def get_chunk(self, strategy: str, chunk_id: str) -> dict[str, Any] | None:
        """One stored chunk by (strategy, chunk_id), without its vector; None if it does not exist."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT chunk_id, document_id, source, page, chapter, section, text
                           FROM chunks WHERE strategy = %s AND chunk_id = %s""", (strategy, chunk_id))
            row = cur.fetchone()
            return dict(zip([d.name for d in cur.description], row)) if row else None

    def server_info(self) -> dict[str, str]:
        """PostgreSQL and pgvector versions, for the reproducibility record."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT current_setting('server_version'), extversion FROM pg_extension WHERE extname='vector'")
            pg, vec = cur.fetchone()
            return {"postgresql": pg, "pgvector": vec, "driver": f"psycopg {psycopg.__version__}",
                    "search": "exact (sequential scan, cosine distance <=>), no ANN index"}

    def counts(self) -> dict[str, dict[str, int]]:
        """Rows per strategy and distinct chunk_ids (a mismatch would reveal duplicates)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT strategy, count(*), count(DISTINCT chunk_id), count(DISTINCT document_id)
                           FROM chunks GROUP BY strategy ORDER BY strategy""")
            return {s: {"rows": n, "distinct_chunk_ids": d, "documents": docs} for s, n, d, docs in cur.fetchall()}
