"""Pipeline entry point (run from starter/).

    python -m src.run ingest      # read -> normalize -> chunk (A, B) -> embed -> store; writes results/ingest_report.json

    python -m src.run eval --split dev    # retrieval A/B/C over the dev questions -> results/eval_dev.json
    python -m src.run eval --split test   # ONLY after the configuration is frozen; refuses a second run

Strategy C has no ingest of its own: it searches B's rows with a metadata filter.
"""
from __future__ import annotations

import argparse
import json
import logging
import platform
import time
from datetime import datetime, timezone
from statistics import mean, median

from .chunking import DEFAULTS, chunk_corpus
from .embeddings import LocalEmbedder
from .evaluation import TOP_K, evaluate_query, summarize
from .ingestion import REPO_ROOT, load_corpus, normalize_pages
from .store import PgVectorStore

RESULTS_DIR = REPO_ROOT / "starter" / "results"
QUESTIONS_PATH = REPO_ROOT / "benchmark" / "questions.json"
# configuration name -> (stored strategy to search, whether the question's metadata filter is applied)
CONFIGS = {"A": ("A", False), "B": ("B", False), "C": ("B", True)}


def _length_stats(chunks) -> dict:
    n = sorted(len(c.text) for c in chunks)
    return {"chunks": len(n), "mean_chars": round(mean(n)), "median_chars": round(median(n)),
            "p10": n[len(n) // 10], "p90": n[int(len(n) * 0.9)], "min": n[0], "max": n[-1], "total_chars": sum(n)}


def ingest(a_size: int, a_overlap: int, b_max: int) -> dict:
    """Run the whole ingest and return the report (also saved to results/ingest_report.json)."""
    t_start = time.time()
    phases: dict[str, float] = {}

    t = time.time()
    pages, issues = load_corpus()
    raw_chars = sum(p.metadata["raw_chars"] for p in pages)
    pages = normalize_pages(pages, issues)
    phases["read_and_normalize_s"] = round(time.time() - t, 2)

    t = time.time()
    params = {"A": {"size": a_size, "overlap": a_overlap}, "B": {"max_size": b_max}}
    chunks = {s: chunk_corpus(pages, s, **params[s]) for s in ("A", "B")}
    phases["chunking_s"] = round(time.time() - t, 2)

    emb = LocalEmbedder()
    store = PgVectorStore.from_env(emb.dimensions)
    store.create_schema()

    per_strategy: dict[str, dict] = {}
    for s in ("A", "B"):
        t = time.time()
        vectors = emb.embed_documents([c.text for c in chunks[s]])
        t_embed = time.time() - t
        t = time.time()
        write = store.upsert(s, chunks[s], vectors, model=emb.model_name)
        per_strategy[s] = {"params": params[s], **_length_stats(chunks[s]), **write,
                           "embed_s": round(t_embed, 2), "store_s": round(time.time() - t, 2)}

    report = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "corpus": {"pages": len(pages), "raw_chars": raw_chars, "normalized_chars": sum(len(p.text) for p in pages),
                   "documents": sorted({p.document_id for p in pages}), "issues": issues},
        "embedding": emb.model_info(),
        "database": store.server_info(),
        "strategies": per_strategy,
        "strategy_C": "reuses B's rows; only adds a metadata filter at search time",
        "store_counts": store.counts(),
        "phases": phases,
        "total_s": round(time.time() - t_start, 2),
        "cost_note": "Local model: no API cost (cost_usd=0); the cost is CPU time (see embed_s per strategy).",
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "ingest_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def run_eval(split: str, rerun_test: bool = False) -> dict:
    """Search every question of `split` with A, B and C (top-3), score strictly, save traces + summary."""
    out_path = RESULTS_DIR / f"eval_{split}.json"
    if split == "test" and out_path.exists() and not rerun_test:
        raise SystemExit(f"{out_path.name} already exists: the test split is run ONCE after freezing the configuration. "
                         "Pass --rerun-test only if you will document that this was a repeat.")
    questions = [q for q in json.loads(QUESTIONS_PATH.read_text(encoding="utf-8")) if q["split"] == split]
    emb = LocalEmbedder()
    store = PgVectorStore.from_env(emb.dimensions)
    counts = store.counts()
    for s in ("A", "B"):
        if counts.get(s, {}).get("rows", 0) == 0:
            raise SystemExit(f"no rows for strategy {s}: run `python -m src.run ingest` first")

    t0 = time.time()
    traces = []
    for q in questions:
        qvec = emb.embed_query(q["question"])  # one query vector shared by A, B and C (same model, same format)
        for name, (strategy, use_filter) in CONFIGS.items():
            flt = q["filter"] if use_filter else None
            hits = store.search(strategy, qvec, top_k=TOP_K, filters=flt)
            traces.append(evaluate_query(q, hits, strategy=name, filter_applied=flt))
    result = {
        "split": split, "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "questions": len(questions), "top_k": TOP_K, "configs": CONFIGS, "embedding": emb.model_info(),
        "database": store.server_info(), "store_counts": counts, "seconds": round(time.time() - t0, 2),
        "summary": summarize(traces), "traces": traces,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def print_eval(res: dict) -> None:
    """Console report: per-question first strict-hit rank for A/B/C, then the aggregate table."""
    split = res["split"]
    by_q: dict[str, dict[str, dict]] = {}
    for t in res["traces"]:
        by_q.setdefault(t["question_id"], {})[t["strategy"]] = t
    def cell(t):  # rank of the first strict hit, '.' = miss; '*' = a page hit exists but the quote is split
        r = t["first_hit_rank"]
        return str(r) if r else ("p" if t["page_hit_at_3"] else ".")
    print(f"\n[{split}] first strict-hit rank in top-3 (1-3, '.'=miss, 'p'=right page but quote not whole in a chunk)")
    print(f"{'id':5}{'type':12}{'filter':9}{'A':>3}{'B':>3}{'C':>3}  question")
    for qid, d in by_q.items():
        t = d["A"]
        print(f"{qid:5}{t['type']:12}{'yes' if t['question_has_filter'] else '':9}"
              f"{cell(d['A']):>3}{cell(d['B']):>3}{cell(d['C']):>3}  {t['question'][:62]}")
    print(f"\n[{split}] summary (strict; n = questions)")
    print(f"{'cfg':4}{'subset':18}{'n':>3}{'Hit@1':>9}{'Hit@3':>9}{'pageHit@1':>11}{'pageHit@3':>11}")
    for name in CONFIGS:
        for subset, r in res["summary"][name][split].items():
            print(f"{name:4}{subset:18}{r['n']:>3}{r['hit_at_1_count']:>4}/{r['n']:<4}{r['hit_at_3_count']:>4}/{r['n']:<4}"
                  f"{r['page_hit_at_1']:>11}{r['page_hit_at_3']:>11}")
    c = res["summary"]["C"][split].get("filter_questions", {})
    if "all_top3_inside_filter_scope" in c:
        print("C: every top-3 chunk inside the filter scope:", c["all_top3_inside_filter_scope"])
    print(f"-> results/eval_{split}.json ({res['seconds']}s)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Day 06 pipeline")
    sub = ap.add_subparsers(dest="command", required=True)
    p_ing = sub.add_parser("ingest", help="read, normalize, chunk, embed and store strategies A and B")
    p_ing.add_argument("--a-size", type=int, default=DEFAULTS["fixed_size"])
    p_ing.add_argument("--a-overlap", type=int, default=DEFAULTS["fixed_overlap"])
    p_ing.add_argument("--b-max", type=int, default=DEFAULTS["paragraph_max"])
    p_eval = sub.add_parser("eval", help="retrieve top-3 for A, B, C over one benchmark split and score it")
    p_eval.add_argument("--split", choices=["dev", "test"], default="dev")
    p_eval.add_argument("--rerun-test", action="store_true", help="allow repeating the test split (must be documented)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("src.embeddings").setLevel(logging.INFO)  # show model loading
    if args.command == "eval":
        print_eval(run_eval(args.split, args.rerun_test))
    if args.command == "ingest":
        rep = ingest(args.a_size, args.a_overlap, args.b_max)
        print(f"pages={rep['corpus']['pages']} issues={len(rep['corpus']['issues'])} model={rep['embedding']['model']} "
              f"dims={rep['embedding']['dimensions']}")
        for s, r in rep["strategies"].items():
            print(f"  {s}: chunks={r['chunks']} mean={r['mean_chars']} upserted={r['upserted']} "
                  f"deleted_obsolete={r['deleted_obsolete']} embed={r['embed_s']}s store={r['store_s']}s")
        print("embedding usage:", {k: rep["embedding"][k] for k in ("texts_embedded", "chars_embedded", "seconds")})
        print("store counts:", rep["store_counts"])
        print(f"total {rep['total_s']}s -> results/ingest_report.json")


if __name__ == "__main__":
    main()
