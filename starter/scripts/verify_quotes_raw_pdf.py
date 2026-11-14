"""Independent check of the benchmark evidence (run from starter/):  python scripts/verify_quotes_raw_pdf.py

Unlike verify_benchmark.py (which uses the pipeline's normalised pages), this reads the RAW text of each PDF page
with PyMuPDF and checks that every `evidence_quote` (gold and alt_valid) appears there as a contiguous run of
words (case, punctuation and line breaks ignored). It also counts how many OTHER pages of the same book contain the
same quote (a quote repeated elsewhere would make "gold page" ambiguous).
Writes results/benchmark_quote_check.csv and exits with an error if any quote is missing from its page.
"""
from __future__ import annotations

import csv
import json
import re
import sys
import unicodedata
from pathlib import Path

import pymupdf

STARTER = Path(__file__).resolve().parents[1]
ROOT = STARTER.parent


def toks(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).replace("’", "'").replace("­", "")
    return re.findall(r"[a-z0-9]+", text.lower())


def contains(page_tokens: list[str], quote_tokens: list[str]) -> bool:
    n = len(quote_tokens)
    return any(page_tokens[i:i + n] == quote_tokens for i in range(len(page_tokens) - n + 1))


def main() -> None:
    books = {}
    with open(ROOT / "data" / "manifest.csv", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            books[row["source_id"]] = pymupdf.open(ROOT / row["local_file"])
    # page tokens are cached lazily: (book, page) -> tokens
    cache: dict[tuple[str, int], list[str]] = {}

    def page_tokens(book: str, page: int) -> list[str]:
        if (book, page) not in cache:
            cache[(book, page)] = toks(books[book][page - 1].get_text("text"))
        return cache[(book, page)]

    questions = json.loads((ROOT / "benchmark" / "questions.json").read_text(encoding="utf-8"))
    rows, failures = [], 0
    for q in questions:
        targets = [(q["gold_source_id"], q["gold_page"], q["evidence_quote"], "gold")]
        targets += [(a["source_id"], a["page"], a["quote"], "alt_valid") for a in q.get("alt_valid") or []]
        for book, page, quote, kind in targets:
            qt = toks(quote)
            ok = contains(page_tokens(book, page), qt)
            # other pages (anywhere in the same book) that also contain the quote
            others = []
            if ok:
                first = qt[:6]
                for p in range(1, books[book].page_count + 1):
                    if p == page:
                        continue
                    # cheap pre-filter on the first words before the exact contiguous check
                    pt = page_tokens(book, p)
                    if first[0] in pt and contains(pt, qt):
                        others.append(p)
            failures += not ok
            rows.append({"question_id": q["id"], "split": q["split"], "kind": kind, "book": book, "page": page,
                         "quote_words": len(qt), "found_on_raw_pdf_page": ok,
                         "same_quote_on_other_pages": ";".join(map(str, others))})
    out = STARTER / "results" / "benchmark_quote_check.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    dup = [r for r in rows if r["same_quote_on_other_pages"]]
    print(f"checked {len(rows)} quotes ({len(questions)} questions): found on the raw PDF page: {len(rows) - failures}/{len(rows)}")
    print(f"quotes repeated on another page of the same book: {len(dup)}")
    for r in rows:
        if not r["found_on_raw_pdf_page"] or r["same_quote_on_other_pages"]:
            print("  ", r)
    print("->", out.relative_to(ROOT))
    if failures:
        raise SystemExit(f"{failures} quote(s) NOT found on the stated page")


if __name__ == "__main__":
    main()
