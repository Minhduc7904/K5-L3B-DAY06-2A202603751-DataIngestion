"""Chunking strategies (step 3).

A  `fixed_size`    : naive character windows with overlap; ignores document structure.
B  `by_paragraph`  : structure-aware. Uses the PDF layout (font size/bold -> headings, blocks ->
                     paragraphs), merges paragraph fragments split by the layout, packs
                     consecutive paragraphs of the SAME section up to `max_size` characters and
                     prepends the section title so each chunk is self-explanatory.
C                  : reuses B's chunks unchanged; it only adds a metadata filter at search time.

Both strategies chunk page by page, so every chunk belongs to exactly one physical page
(`page` metadata stays single-valued). Sentences that continue across a page break are cut;
that is a known limitation, reported rather than hidden.
"""
from __future__ import annotations

import re
from collections import defaultdict
from statistics import mean, median

from .models import Chunk, DocumentPage

# Defaults chosen from chunk statistics only (never from retrieval results).
# paragraph_max=1000 leaves room for the longest benchmark evidence (~470 chars) in one chunk.
# fixed_size=700 ~ mean B chunk length (~680), so A-vs-B changes the chunking method and not the
# chunk size (a controlled comparison). overlap = 10% of the window. The textbook-style 500/50
# is kept as an optional variant: --a-size 500 --a-overlap 50.
DEFAULTS = {"fixed_size": 700, "fixed_overlap": 70, "paragraph_max": 1000}

_INHERIT = ("chapter", "chapter_title", "title", "page_status")
# a paragraph "ends" at . ! ? : ; ) or a closing quote, optionally followed by footnote digits
_TERMINAL = re.compile(r"""[.!?:;)"”’]\d*\s*$""")
_SENT_SPLIT = re.compile(r"""\n|(?<=[.!?])\s+(?=[A-Z“"(•\d])""")
_HEADING_MAX_CHARS = 90
_HEADING_MIN_SIZE = 9.0  # sub-headings are bold at body size (9pt); captions are 7.5pt bold
_LEVEL1_MIN_SIZE = 12.0  # section titles (13pt) vs sub-headings (<12pt)


def _base_meta(page: DocumentPage) -> dict:
    return {k: page.metadata[k] for k in _INHERIT if k in page.metadata}


# --------------------------------------------------------------------------- A: fixed size
def fixed_size(page: DocumentPage, size: int, overlap: int) -> list[Chunk]:
    """Overlapping character windows over the page text (whitespace flattened to single spaces).

    Deliberately naive: windows may cut words and sentences. The last window ends exactly at
    the end of the page text (no tail chunk fully contained in the previous one).
    """
    if size <= 0 or not 0 <= overlap < size:
        raise ValueError("need size > 0 and 0 <= overlap < size")
    text = " ".join(page.text.split())
    chunks: list[Chunk] = []
    start, i, n = 0, 0, len(text)
    while start < n:
        end = min(start + size, n)
        meta = {**_base_meta(page), "chunk_strategy": "fixed", "char_start": start, "char_end": end,
                "n_chars": end - start}
        chunks.append(Chunk(f"fixed:{page.document_id}:p{page.page:04d}:{i:02d}", page.document_id,
                            page.source, page.page, text[start:end], meta))
        if end == n:
            break
        start += size - overlap
        i += 1
    return chunks


# ------------------------------------------------------------------- B: structure-aware
def _flatten_block(text: str) -> str:
    """Join the hard-wrapped lines of a block with spaces; keep bullet items on their own line."""
    out = ""
    for ln in text.split("\n"):
        if not out:
            out = ln
        elif ln.startswith("•"):
            out += "\n" + ln
        else:
            out += " " + ln
    return out.strip()


def _page_blocks(page: DocumentPage) -> list[dict]:
    """Layout blocks from metadata; fallback (no layout info): one block per text line."""
    blocks = page.metadata.get("blocks")
    if blocks:
        return blocks
    return [{"text": ln, "size": 9.0, "bold": False} for ln in page.text.split("\n") if ln.strip()]


def _is_heading(b: dict) -> bool:
    t = b["text"].replace("\n", " ").strip()
    return bool(t) and b["bold"] and b["size"] >= _HEADING_MIN_SIZE and len(t) <= _HEADING_MAX_CHARS \
        and not re.search(r"[.!?]$", t)


def _split_long(text: str, max_size: int) -> list[str]:
    """Split an oversized paragraph at sentence boundaries, then at words if still too long."""
    pieces: list[str] = []
    cur = ""
    for sent in (s for s in _SENT_SPLIT.split(text) if s):
        while len(sent) > max_size:  # a single sentence longer than the limit: cut at a word
            cut = sent.rfind(" ", 0, max_size)
            cut = cut if cut > 0 else max_size
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(sent[:cut].strip())
            sent = sent[cut:].strip()
        if cur and len(cur) + 1 + len(sent) > max_size:
            pieces.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        pieces.append(cur)
    return pieces


def _paragraph_chunks(page: DocumentPage, max_size: int, inherited_path: list[str] | None,
                      prefix_section: bool) -> tuple[list[Chunk], list[str]]:
    """Core of B. Returns (chunks, section path in force at the end of the page)."""
    path = list(inherited_path or [])
    chunks: list[Chunk] = []
    units: list[str] = []
    cur_len = 0
    chunk_path = list(path)
    n_fragments_merged = 0

    def flush() -> None:
        nonlocal units, cur_len
        if not units:
            return
        section = " > ".join(chunk_path)
        body = "\n".join(units)
        text = f"{section}\n{body}" if (prefix_section and section) else body
        meta = {**_base_meta(page), "chunk_strategy": "paragraph", "section": section,
                "n_paragraphs": len(units), "n_chars": len(text)}
        chunks.append(Chunk(f"para:{page.document_id}:p{page.page:04d}:{len(chunks):02d}",
                            page.document_id, page.source, page.page, text, meta))
        units, cur_len = [], 0

    # Pass 1: classify blocks, merge paragraph fragments the layout split mid-sentence.
    events: list[tuple[str, str, float]] = []  # ("h"|"p", text, font size)
    for b in _page_blocks(page):
        if _is_heading(b):
            events.append(("h", b["text"].replace("\n", " ").strip(), b["size"]))
            continue
        para = _flatten_block(b["text"])
        if not para:
            continue
        # previous block stops mid-sentence and this one starts in lowercase: same paragraph
        if events and events[-1][0] == "p" and not _TERMINAL.search(events[-1][1]) and para[:1].islower():
            events[-1] = ("p", f"{events[-1][1]} {para}", events[-1][2])
            n_fragments_merged += 1
        else:
            events.append(("p", para, b["size"]))

    # Pass 2: pack consecutive paragraphs of the same section up to max_size (never across headings).
    for kind, text, size in events:
        if kind == "h":
            flush()
            path = [text] if size >= _LEVEL1_MIN_SIZE else (path[:1] + [text])
            chunk_path = list(path)
            continue
        for piece in (_split_long(text, max_size) if len(text) > max_size else [text]):
            if units and cur_len + 1 + len(piece) > max_size:
                flush()
                chunk_path = list(path)
            units.append(piece)
            cur_len = cur_len + len(piece) + (1 if len(units) > 1 else 0)
    flush()
    return chunks, path


def by_paragraph(page: DocumentPage, max_size: int, inherited_path: list[str] | None = None,
                 prefix_section: bool = True) -> list[Chunk]:
    """Structure-aware chunks for ONE page (see module docstring).

    `inherited_path` = section title(s) in force when the page starts (set by chunk_corpus so
    a page that opens mid-section still knows its section).
    """
    if max_size < 100:
        raise ValueError("max_size too small")
    return _paragraph_chunks(page, max_size, inherited_path, prefix_section)[0]


def chunk_corpus(pages: list[DocumentPage], strategy: str, **params) -> list[Chunk]:
    """Chunk all pages. strategy: 'A' (fixed) or 'B'/'C' (paragraph; C reuses B's chunks)."""
    if strategy == "A":
        size = params.get("size", DEFAULTS["fixed_size"])
        overlap = params.get("overlap", DEFAULTS["fixed_overlap"])
        return [c for p in pages for c in fixed_size(p, size, overlap)]
    if strategy in ("B", "C"):
        max_size = params.get("max_size", DEFAULTS["paragraph_max"])
        prefix = params.get("prefix_section", True)
        out: list[Chunk] = []
        by_doc: dict[str, list[DocumentPage]] = defaultdict(list)
        for p in pages:
            by_doc[p.document_id].append(p)
        for doc_pages in by_doc.values():
            path: list[str] = []
            prev_chapter = None
            for p in sorted(doc_pages, key=lambda x: x.page):
                if p.metadata.get("chapter") != prev_chapter:  # new chapter: do not inherit a section
                    path, prev_chapter = [], p.metadata.get("chapter")
                chunks, path = _paragraph_chunks(p, max_size, path, prefix)
                out.extend(chunks)
        return out
    raise ValueError(f"unknown strategy {strategy!r}")


# ------------------------------------------------------------------------------ CLI
def _canon(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def _length_stats(chunks: list[Chunk]) -> str:
    L = sorted(len(c.text) for c in chunks)
    return (f"n={len(L)} mean={mean(L):.0f} median={median(L):.0f} p10={L[len(L)//10]} "
            f"p90={L[int(len(L)*.9)]} min={L[0]} max={L[-1]} total_chars={sum(L)}")


def _main() -> None:
    """Run from starter/:
        python -m src.chunking                       # stats for A and B + dev evidence coverage
        python -m src.chunking --show bizlaw 102     # print the chunks of one page (A and B)
        python -m src.chunking --a-size 800 --a-overlap 80 --b-max 1000
        python -m src.chunking --include-test        # also report coverage on test questions (final report only)
    """
    import argparse
    import json

    from .ingestion import REPO_ROOT, load_corpus, normalize_pages

    ap = argparse.ArgumentParser(description="Step 3: chunk the normalized corpus")
    ap.add_argument("--a-size", type=int, default=DEFAULTS["fixed_size"])
    ap.add_argument("--a-overlap", type=int, default=DEFAULTS["fixed_overlap"])
    ap.add_argument("--b-max", type=int, default=DEFAULTS["paragraph_max"])
    ap.add_argument("--show", nargs=2, metavar=("DOCUMENT_ID", "PAGE"))
    ap.add_argument("--include-test", action="store_true",
                    help="also check test questions (do not use this to tune parameters)")
    args = ap.parse_args()

    pages, issues = load_corpus()
    pages = normalize_pages(pages, issues)
    a = chunk_corpus(pages, "A", size=args.a_size, overlap=args.a_overlap)
    b = chunk_corpus(pages, "B", max_size=args.b_max)

    if args.show:
        doc, pg = args.show[0], int(args.show[1])
        for name, cs in (("A fixed", a), ("B paragraph", b)):
            sel = [c for c in cs if c.document_id == doc and c.page == pg]
            print(f"===== {name}: {len(sel)} chunks on {doc} p{pg}")
            for c in sel:
                print(f"--- {c.chunk_id} ({len(c.text)} chars) section={c.metadata.get('section', '-')!r}")
                print(c.text)
        return

    print(f"A fixed({args.a_size}, overlap {args.a_overlap}): {_length_stats(a)}")
    print(f"B paragraph(max {args.b_max}):                {_length_stats(b)}")
    print(f"B chunks with section prefix: {sum(bool(c.metadata['section']) for c in b)}/{len(b)}")

    qs = json.loads((REPO_ROOT / "benchmark" / "questions.json").read_text(encoding="utf-8"))
    splits = {"dev", "test"} if args.include_test else {"dev"}
    qs = [q for q in qs if q["split"] in splits]
    print(f"\nStrict evidence coverage = quote fully inside ONE chunk of the gold page "
          f"({'/'.join(sorted(splits))} questions, {len(qs)}):")
    for name, cs in (("A", a), ("B", b)):
        miss = []
        for q in qs:
            quote = _canon(q["evidence_quote"])
            ok = any(quote in _canon(c.text) for c in cs
                     if c.document_id == q["gold_source_id"] and c.page == q["gold_page"])
            if not ok:
                miss.append(q["id"])
        print(f"  {name}: {len(qs) - len(miss)}/{len(qs)} fully contained; split across chunks: {miss}")


if __name__ == "__main__":
    _main()
