"""Verify benchmark/questions.json against the corpus (data/manifest_pages.csv + PDFs).

    python starter/scripts/verify_benchmark.py            # full check
    python starter/scripts/verify_benchmark.py --show bizlaw 102   # print a normalized corpus page

Checks: required fields, split sizes, filter counts, gold page is a corpus page of the
right source/chapter, evidence_quote really appears on the gold page, evidence does NOT
also appear on other corpus pages (alternative valid sources), lexical overlap between
question and evidence, dev/test page overlap, and that each filter admits the gold page.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_manifest as bm  # noqa: E402

ROOT = bm.ROOT
DATA = bm.DATA
QFILE = ROOT / "benchmark" / "questions.json"
REQUIRED = ["id", "split", "type", "question", "expected_answer", "gold_source_id",
            "gold_page", "gold_chapter", "evidence_quote", "filter"]
STOP = set("a an the of to in on for and or is are was were be by with as at from that this it its "
           "what which who how when where why does do did can may must should under after before "
           "their they them his her he she we you your into than then".split())


def canon(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace("­", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def toks(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", canon(s))


def longest_common_run(a: list[str], b: list[str]) -> int:
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            best = max(best, k)
    return best


def load_pages() -> dict[tuple[str, int], dict]:
    docs = {s["source_id"]: pymupdf.open(DATA / s["file"]) for s in bm.SOURCES}
    pages = {}
    with open(DATA / "manifest_pages.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["status"] == "excluded":
                continue
            sid, p = r["source_id"], int(r["pdf_page"])
            pages[(sid, p)] = {"chapter": int(r["chapter"]), "status": r["status"],
                               "text": bm.normalize_page(docs[sid][p - 1].get_text())}
    return pages


def main() -> int:
    pages = load_pages()
    if len(sys.argv) >= 4 and sys.argv[1] == "--show":
        print(pages[(sys.argv[2], int(sys.argv[3]))]["text"])
        return 0

    qs = json.loads(QFILE.read_text(encoding="utf-8"))
    errors, warns = [], []
    ids = [q.get("id") for q in qs]
    if len(set(ids)) != len(ids):
        errors.append("duplicate ids")

    canon_pages = {k: canon(v["text"]) for k, v in pages.items()}
    for q in qs:
        qid = q.get("id", "?")
        miss = [k for k in REQUIRED if k not in q]
        if miss:
            errors.append(f"{qid}: missing fields {miss}")
            continue
        key = (q["gold_source_id"], q["gold_page"])
        if key not in pages:
            errors.append(f"{qid}: gold page {key} is not an in-corpus page")
            continue
        if pages[key]["chapter"] != q["gold_chapter"]:
            errors.append(f"{qid}: gold_chapter {q['gold_chapter']} != corpus chapter {pages[key]['chapter']}")
        ev = canon(q["evidence_quote"])
        if ev not in canon_pages[key]:
            errors.append(f"{qid}: evidence_quote NOT found on {key}")
        others = [k for k, t in canon_pages.items() if k != key and ev[:80] in t]
        if others:
            warns.append(f"{qid}: evidence prefix also appears on {others} (alternative valid sources?)")
        qt, et = toks(q["question"]), toks(q["evidence_quote"])
        run = longest_common_run(qt, et)
        content = [t for t in qt if t not in STOP]
        cover = sum(t in set(et) for t in content) / max(1, len(content))
        q["_run"], q["_cover"] = run, cover
        if run >= 6:
            warns.append(f"{qid}: question copies a {run}-word run from the evidence (lexical leakage)")
        if re.search(r"\bpage\b|\bp\.\s*\d+|\bchapter\s+\d+|bizlaw|bizethics|\bphil\b", q["question"], re.I):
            errors.append(f"{qid}: question leaks source/page/chapter identifiers")
        for alt in q.get("alt_valid", []):
            akey = (alt["source_id"], alt["page"])
            if akey not in pages:
                errors.append(f"{qid}: alt_valid page {akey} not in corpus")
            elif canon(alt["quote"]) not in canon_pages[akey]:
                errors.append(f"{qid}: alt_valid quote NOT found on {akey}")
            else:
                flt_ = q["filter"] or {}
                if flt_.get("document_id", alt["source_id"]) != alt["source_id"]:
                    warns.append(f"{qid}: alt_valid {akey} lies outside the filter scope (harmless)")
        flt = q["filter"]
        if flt:
            bad = set(flt) - {"document_id", "chapter"}
            if bad:
                errors.append(f"{qid}: unsupported filter keys {bad}")
            if flt.get("document_id", q["gold_source_id"]) != q["gold_source_id"]:
                errors.append(f"{qid}: filter excludes the gold source")
            if flt.get("chapter", q["gold_chapter"]) != q["gold_chapter"]:
                errors.append(f"{qid}: filter excludes the gold chapter")
        if q["split"] not in ("dev", "test"):
            errors.append(f"{qid}: bad split {q['split']}")

    dev = [q for q in qs if q["split"] == "dev"]
    test = [q for q in qs if q["split"] == "test"]
    filt = [q for q in qs if q.get("filter")]
    if len(qs) < 20: errors.append(f"only {len(qs)} questions (<20)")
    if len(dev) < 15: errors.append(f"only {len(dev)} dev (<15)")
    if len(test) < 5: errors.append(f"only {len(test)} test (<5)")
    if len(filt) < 3: errors.append(f"only {len(filt)} filter questions (<3)")
    if not [q for q in test if q.get("filter")]: errors.append("no filter question in test")
    dp = {(q["gold_source_id"], q["gold_page"]) for q in dev}
    tp = {(q["gold_source_id"], q["gold_page"]) for q in test}
    if dp & tp:
        warns.append(f"dev/test share gold pages: {sorted(dp & tp)}")

    from collections import Counter
    print(f"questions={len(qs)} dev={len(dev)} test={len(test)} filter={len(filt)} "
          f"(test filter={len([q for q in test if q.get('filter')])})")
    print("by split x source:", dict(Counter((q["split"], q["gold_source_id"]) for q in qs)))
    print("by split x type:  ", dict(Counter((q["split"], q["type"]) for q in qs)))
    print("by chapter:       ", dict(sorted(Counter((q["gold_source_id"], q["gold_chapter"]) for q in qs).items())))
    print("lexical overlap (longest shared run / content-word coverage):")
    for q in qs:
        print(f"  {q['id']}: run={q.get('_run','?')} cover={q.get('_cover',0):.2f}")
    for w in warns: print("WARN ", w)
    for e in errors: print("ERROR", e)
    print("RESULT:", "FAIL" if errors else "PASS (no errors)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
