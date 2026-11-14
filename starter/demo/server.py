"""Demo chat UI backend (run from starter/):  python demo/server.py   ->  http://127.0.0.1:8765

An EXTRACTIVE retrieval chatbot over the vector store built by `python -m src.run ingest`:
  POST /api/chat    {question, strategy: "A"|"B", document_id?: <book filter>}  -> top-3 passages + best sentence
  GET  /api/page    ?doc=&page=&strategy=&chunk=   -> PNG of the real PDF page with the evidence highlighted
  GET  /pdf/{doc}   the original PDF (open with #page=N)
No LLM is used: the "answer" is the best sentence of the best passage, with its exact PDF location.
Listens on 127.0.0.1 only.
"""
from __future__ import annotations

import csv
import difflib
import re
import sys
import unicodedata
from pathlib import Path

import pymupdf
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

STARTER = Path(__file__).resolve().parents[1]
ROOT = STARTER.parent
sys.path.insert(0, str(STARTER))
from src.embeddings import LocalEmbedder  # noqa: E402
from src.store import PgVectorStore  # noqa: E402

STATIC = Path(__file__).parent / "static"
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])|\n+")

app = FastAPI(title="Day 06 retrieval chat demo")

# --- loaded once at startup --------------------------------------------------------------
BOOKS: dict[str, dict] = {}
with open(ROOT / "data" / "manifest.csv", encoding="utf-8-sig") as f:
    for row in csv.DictReader(f):
        BOOKS[row["source_id"]] = {"title": row["title"], "path": ROOT / row["local_file"]}
for doc_id, b in BOOKS.items():
    if not b["path"].is_file():
        raise SystemExit(f"PDF missing for {doc_id}: {b['path']}")
EMB = LocalEmbedder()
STORE = PgVectorStore.from_env(EMB.dimensions)


class ChatIn(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    strategy: str = Field(default="B", pattern="^[AB]$")
    document_id: str | None = None


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).replace("’", "'").replace("­", "")
    return re.findall(r"[a-z0-9]+", text.lower())


def best_sentence(text: str, qvec: list[float]) -> str:
    """The sentence of a passage whose embedding is closest to the query (dot product = cosine)."""
    sents = [s.strip() for s in SENT_SPLIT.split(text) if len(s.strip()) >= 25]
    if not sents:
        return ""
    vecs = EMB.embed_documents(sents)
    scores = [sum(a * b for a, b in zip(qvec, v)) for v in vecs]
    return sents[max(range(len(sents)), key=scores.__getitem__)]


@app.get("/api/books")
def books() -> list[dict]:
    return [{"id": k, "title": v["title"]} for k, v in BOOKS.items()]


@app.post("/api/chat")
def chat(body: ChatIn) -> dict:
    if body.document_id is not None and body.document_id not in BOOKS:
        raise HTTPException(400, "unknown document_id")
    flt = {"document_id": body.document_id} if body.document_id else None
    qvec = EMB.embed_query(body.question)
    hits = STORE.search(body.strategy, qvec, top_k=3, filters=flt)
    results = []
    for rank, h in enumerate(hits, start=1):
        results.append({
            "rank": rank, "chunk_id": h["chunk_id"], "document_id": h["document_id"],
            "book": BOOKS[h["document_id"]]["title"], "page": h["page"], "chapter": h["chapter"],
            "section": h["section"], "score": round(float(h["score"]), 3), "text": h["text"],
            "best_sentence": best_sentence(h["text"], qvec),
            "pdf_url": f"/pdf/{h['document_id']}#page={h['page']}",
        })
    label = body.strategy + (" + lọc theo sách" if flt else "")
    return {"question": body.question, "config": label, "results": results}


@app.get("/pdf/{doc_id}")
def pdf(doc_id: str) -> FileResponse:
    if doc_id not in BOOKS:
        raise HTTPException(404, "unknown document")
    return FileResponse(BOOKS[doc_id]["path"], media_type="application/pdf",
                        headers={"Content-Disposition": "inline"})


def highlight_rects(page: "pymupdf.Page", chunk_text: str) -> list["pymupdf.Rect"]:
    """Rectangles (one per text line) of the words of `chunk_text` found on the PDF page.

    The chunk was cut from this page's text, so its word sequence appears (almost) verbatim in the page's word
    list. Matching blocks of >= 3 consecutive words are highlighted; short coincidental matches are ignored.
    """
    words = page.get_text("words")  # (x0, y0, x1, y1, word, block, line, wordno)
    page_tokens, owner = [], []
    for i, w in enumerate(words):
        for t in tokens(w[4]):
            page_tokens.append(t)
            owner.append(i)
    chunk_tokens = tokens(chunk_text)
    if not page_tokens or not chunk_tokens:
        return []
    sm = difflib.SequenceMatcher(None, page_tokens, chunk_tokens, autojunk=False)
    hit_words: list[int] = []
    for a, _b, size in sm.get_matching_blocks():
        if size >= 3:
            hit_words.extend(owner[a:a + size])
    rects: list[pymupdf.Rect] = []
    last_key = None
    for i in sorted(set(hit_words)):
        w = words[i]
        key = (w[5], w[6])  # (block, line): merge consecutive words of one line into one rectangle
        r = pymupdf.Rect(w[:4])
        if key == last_key and rects:
            rects[-1] |= r
        else:
            rects.append(r)
        last_key = key
    return rects


@app.get("/api/page")
def page_image(doc: str, page: int = Query(ge=1), strategy: str = "B", chunk: str | None = None,
               zoom: float = Query(1.7, ge=0.8, le=3.0)) -> Response:
    """PNG of one PDF page (1-based). With `chunk`, the evidence words are highlighted when that chunk is on this page."""
    if doc not in BOOKS:
        raise HTTPException(404, "unknown document")
    with pymupdf.open(BOOKS[doc]["path"]) as pdf_doc:
        n_pages = pdf_doc.page_count
        if page > n_pages:
            raise HTTPException(404, "page out of range")
        pg = pdf_doc[page - 1]
        highlighted = 0
        if chunk and strategy in ("A", "B"):
            c = STORE.get_chunk(strategy, chunk)
            if c and c["document_id"] == doc and c["page"] == page:
                for r in highlight_rects(pg, c["text"]):
                    pg.draw_rect(r + (-1, -1, 1, 1), color=None, fill=(1, 0.85, 0), fill_opacity=0.4)
                    highlighted += 1
        png = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
    return Response(png, media_type="image/png",
                    headers={"X-Page-Count": str(n_pages), "X-Highlights": str(highlighted),
                             "Access-Control-Expose-Headers": "X-Page-Count, X-Highlights"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
