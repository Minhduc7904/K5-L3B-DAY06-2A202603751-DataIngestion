"""Build the blank manual-labelling sheets (run from starter/):  python scripts/make_audit_sheets.py

Writes to artifacts/:
  audit_coherence.csv  10 fixed positions x {A, B}  (C reuses B's chunks)   -> fill `label` (0-2) and `reason`
  audit_metadata.csv   5 test questions x A/B/C x top-3                      -> fill `metadata_ok` (1/0) and `error_note`
  audit_grounding.csv  5 test questions x A/B/C, one row per question        -> fill `label` (0-2) and `reason`

Positions are fixed by a rule decided BEFORE looking at any score: pages sorted by (document_id, page);
take every 13th page starting at index 6 (10 pages); the position is the character in the middle of the page.
Labels are left empty on purpose: GUIDE.md asks for manual labelling by the author.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "starter"))
from src.chunking import chunk_corpus  # noqa: E402
from src.evaluation import canon  # noqa: E402
from src.ingestion import load_corpus, normalize_pages  # noqa: E402

OUT = ROOT / "artifacts"


def one_line(s: str) -> str:
    return s.replace("\r", "").replace("\n", " ⏎ ")


LABEL_COLUMNS = ("label_0_2", "metadata_ok_1_0")


def has_labels(path: Path) -> bool:
    if not path.exists():
        return False
    with open(path, encoding="utf-8-sig") as f:
        return any((row.get(c) or "").strip() for row in csv.DictReader(f) for c in LABEL_COLUMNS)


def write(name: str, rows: list[dict]) -> None:
    OUT.mkdir(exist_ok=True)
    if has_labels(OUT / name) and "--force" not in sys.argv:
        print(f"{name}: already has labels, NOT overwritten (pass --force to regenerate a blank sheet)")
        return
    with open(OUT / name, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{name}: {len(rows)} rows")


def covering_chunk(chunks: list, page_text: str, mid: int, strategy: str):
    """The chunk of one page that covers character `mid` (A: by offsets; B: by locating the anchor text)."""
    if strategy == "A":
        return next((c for c in chunks if c.metadata["char_start"] <= mid < c.metadata["char_end"]), None)
    for n in (80, 40, 20):  # B has no offsets: find the chunk that contains the text starting at `mid`
        anchor = canon(page_text[mid:mid + n])
        hit = next((c for c in chunks if anchor in canon(c.text)), None)
        if hit:
            return hit
    return None


def coherence(pages, by_strategy) -> None:
    ordered = sorted(pages, key=lambda p: (p.document_id, p.page))
    step = len(ordered) // 10
    chosen = [ordered[step // 2 + i * step] for i in range(10)]
    rows = []
    for i, p in enumerate(chosen, 1):
        mid = len(p.text) // 2
        for s in ("A", "B"):
            cs = [c for c in by_strategy[s] if c.document_id == p.document_id and c.page == p.page]
            c = covering_chunk(cs, p.text, mid, s)
            rows.append({"position": f"P{i:02d}", "document_id": p.document_id, "page": p.page, "strategy": s,
                         "anchor_text": one_line(p.text[mid:mid + 120]), "chunk_id": c.chunk_id if c else "NOT_FOUND",
                         "chunk_chars": len(c.text) if c else "", "chunk_text": one_line(c.text) if c else "",
                         "label_0_2": "", "reason": ""})
    write("audit_coherence.csv", rows)


def from_test_traces() -> None:
    res = json.loads((ROOT / "starter" / "results" / "eval_test.json").read_text(encoding="utf-8"))
    questions = {q["id"]: q for q in json.loads((ROOT / "benchmark" / "questions.json").read_text(encoding="utf-8"))}
    meta, ground = [], []
    for t in res["traces"]:
        q = questions[t["question_id"]]
        for r in t["top3"]:
            meta.append({"question_id": t["question_id"], "config": t["strategy"], "rank": r["rank"],
                         "chunk_id": r["chunk_id"], "document_id": r["document_id"], "page": r["page"],
                         "chapter": r["chapter"], "section": r["section"] or "", "score": r["score"],
                         "filter_required": json.dumps(q["filter"]) if q["filter"] else "",
                         "in_filter_scope(auto)": r["in_filter_scope"] if t["filter_applied"] else "",
                         "chunk_text": one_line(r["text"]), "metadata_ok_1_0": "", "error_note": ""})
        ground.append({"question_id": t["question_id"], "config": t["strategy"], "question": q["question"],
                       "expected_answer": q["expected_answer"],
                       **{f"top{r['rank']}": f"[{r['document_id']} p{r['page']}] " + one_line(r["text"]) for r in t["top3"]},
                       "label_0_2": "", "reason": ""})
    write("audit_metadata.csv", meta)
    write("audit_grounding.csv", ground)


def main() -> None:
    pages, issues = load_corpus()
    pages = [p for p in normalize_pages(pages, issues) if p.metadata.get("page_status") == "content"]
    by_strategy = {s: chunk_corpus(pages, s) for s in ("A", "B")}
    coherence(pages, by_strategy)
    from_test_traces()


if __name__ == "__main__":
    main()
