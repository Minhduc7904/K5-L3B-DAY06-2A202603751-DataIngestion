"""Step 4: embeddings with the local model `BAAI/bge-base-en-v1.5` (Sentence Transformers).

Facts this module relies on (from the model card):
- 768 dimensions; max input 512 tokens (our chunks are <= ~1100 chars, about 250 tokens, so nothing is cut).
- Asymmetric retrieval: the QUERY gets the instruction prefix
      "Represent this sentence for searching relevant passages: "
  while DOCUMENTS are embedded as plain text, with no prefix. Same document format for A, B and C.
- Vectors are L2-normalized (`normalize_embeddings=True`), so cosine similarity == dot product.

Rules from the lab: a real embedding model only, never a silent fallback to mock vectors. If the model
cannot be loaded (e.g. first run without internet), this raises RuntimeError.
"""
from __future__ import annotations

import logging
import math
import os
import time
from typing import Protocol

log = logging.getLogger(__name__)

DEFAULT_MODEL = "BAAI/bge-base-en-v1.5"
DEFAULT_DIMENSIONS = 768
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
DOCUMENT_PREFIX = ""  # documents are embedded as-is


class Embedder(Protocol):
    model_name: str
    dimensions: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per input text, in the same order."""
        ...

    def embed_query(self, question: str) -> list[float]:
        """Return a query vector compatible with the stored document vectors."""
        ...


class LocalEmbedder:
    """Sentence-Transformers adapter for BAAI/bge-base-en-v1.5 (runs on the CPU, no API key)."""

    def __init__(self, model_name: str | None = None, batch_size: int = 32, device: str = "cpu") -> None:
        self.model_name = model_name or os.getenv("EMBEDDING_MODEL") or DEFAULT_MODEL
        self.batch_size = batch_size
        self.device = device
        try:
            from sentence_transformers import SentenceTransformer
            t0 = time.time()
            self._model = SentenceTransformer(self.model_name, device=device)
            log.info("loaded %s on %s in %.1fs", self.model_name, device, time.time() - t0)
        except Exception as exc:  # never fall back to anything else
            raise RuntimeError(f"Cannot load embedding model {self.model_name!r} "
                               f"({exc.__class__.__name__}: {exc}). First run needs internet to download it.") from None
        self.dimensions = int(self._model.get_sentence_embedding_dimension())
        expected = int(os.getenv("EMBEDDING_DIMENSIONS") or self.dimensions)
        if expected != self.dimensions:
            raise RuntimeError(f"EMBEDDING_DIMENSIONS={expected} but {self.model_name} outputs {self.dimensions}")
        self.stats = {"texts_embedded": 0, "chars_embedded": 0, "seconds": 0.0}

    # -- public API ---------------------------------------------------------------------
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([DOCUMENT_PREFIX + t for t in texts])

    def embed_query(self, question: str) -> list[float]:
        return self._encode([QUERY_PREFIX + question])[0]

    def model_info(self) -> dict:
        """What to record in the report / experiment log."""
        import importlib.metadata as md
        return {"provider": "local (Sentence Transformers)", "model": self.model_name, "dimensions": self.dimensions,
                "device": self.device, "sentence_transformers": md.version("sentence-transformers"),
                "torch": md.version("torch"), "max_seq_length": self._model.max_seq_length,
                "query_prefix": QUERY_PREFIX, "document_prefix": DOCUMENT_PREFIX, "normalized": True,
                "cost_usd": 0.0, **self.stats}

    # -- internals ----------------------------------------------------------------------
    def _encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        t0 = time.time()
        arr = self._model.encode(texts, batch_size=self.batch_size, normalize_embeddings=True,
                                 convert_to_numpy=True, show_progress_bar=len(texts) > 64)
        vectors = arr.tolist()
        if len(vectors) != len(texts):
            raise RuntimeError(f"expected {len(texts)} embeddings, got {len(vectors)}")
        for v in vectors:
            if len(v) != self.dimensions or not all(math.isfinite(x) for x in v):
                raise RuntimeError("embedding has wrong size or non-finite values")
        self.stats["texts_embedded"] += len(texts)
        self.stats["chars_embedded"] += sum(len(t) for t in texts)
        self.stats["seconds"] = round(self.stats["seconds"] + time.time() - t0, 2)
        return vectors


def _main() -> None:
    """Smoke test (run from starter/): python -m src.embeddings
    Embeds the B chunks of one page and ranks them for a DEV question by cosine similarity.
    """
    from .chunking import chunk_corpus
    from .ingestion import load_corpus, normalize_pages

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    emb = LocalEmbedder()
    pages, issues = load_corpus()
    pages = normalize_pages(pages, issues)
    chunks = [c for c in chunk_corpus(pages, "B") if c.document_id == "bizlaw" and c.page == 82]
    qvec = emb.embed_query("Can someone under 18 who signed a contract cancel it, and are there contracts they cannot cancel?")
    dvecs = emb.embed_documents([c.text for c in chunks])
    scored = sorted(((sum(a * b for a, b in zip(qvec, d)), c) for d, c in zip(dvecs, chunks)), key=lambda x: -x[0])
    print(f"model={emb.model_name} dims={emb.dimensions}; ranking {len(chunks)} B chunks of bizlaw p82 for dev question d10:")
    for s, c in scored:
        print(f"  cos={s:.3f}  {c.chunk_id}  section={c.metadata['section']!r}  {c.text[:60]!r}")
    print("stats:", emb.stats)


if __name__ == "__main__":
    _main()
