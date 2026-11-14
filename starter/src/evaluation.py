"""Step 6: evaluate retrieved evidence and preserve per-query traces.

Policy (fixed in benchmark/README.md before any retrieval was run):
- STRICT hit (the headline metric): a retrieved chunk comes from the gold page or from an `alt_valid` page
  AND contains that page's whole `evidence_quote` (whitespace/quote-style/case normalised).
- PAGE hit (diagnostic only, reported separately): the chunk comes from a gold/alt page but may hold only part of
  the evidence. It shows where the strict metric is hurt by chunk boundaries rather than by retrieval.
- Human labels (chunk coherence, grounding, "equivalent" hits) are NOT inferred here.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

TOP_K = 3


def canon(s: str) -> str:
    """Same canonical form as scripts/verify_benchmark.py, so quotes verified there match here."""
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace("­", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def gold_targets(question: dict[str, Any]) -> list[dict[str, Any]]:
    """All accepted (document, page, quote) triples: the gold page first, then alt_valid pages."""
    targets = [{"document_id": question["gold_source_id"], "page": question["gold_page"],
                "quote": question["evidence_quote"], "kind": "gold"}]
    for alt in question.get("alt_valid") or []:
        targets.append({"document_id": alt["source_id"], "page": alt["page"], "quote": alt["quote"], "kind": "alt_valid"})
    return targets


def _in_scope(hit: dict[str, Any], flt: dict[str, Any] | None) -> bool:
    return all(hit.get(k) == v for k, v in (flt or {}).items())


def evaluate_query(question: dict[str, Any], hits: list[dict[str, Any]], strategy: str = "?",
                   filter_applied: dict[str, Any] | None = None) -> dict[str, Any]:
    """Score one query's top-k hits and keep the full trace (chunk ids, scores, text, why it did/didn't hit)."""
    targets = gold_targets(question)
    ranked = []
    for rank, h in enumerate(hits[:TOP_K], start=1):
        text_c = canon(h["text"])
        match = next((t for t in targets if t["document_id"] == h["document_id"] and t["page"] == h["page"]), None)
        strict = bool(match) and canon(match["quote"]) in text_c
        ranked.append({
            "rank": rank, "chunk_id": h["chunk_id"], "document_id": h["document_id"], "page": h["page"],
            "chapter": h.get("chapter"), "section": h.get("section"), "score": round(float(h["score"]), 4),
            "page_match": match["kind"] if match else None,   # 'gold' / 'alt_valid' / None
            "contains_full_quote": strict,
            "in_filter_scope": _in_scope(h, filter_applied),
            "text": h["text"],
        })
    strict_ranks = [r["rank"] for r in ranked if r["contains_full_quote"]]
    page_ranks = [r["rank"] for r in ranked if r["page_match"]]
    return {
        "question_id": question["id"], "split": question["split"], "type": question["type"], "strategy": strategy,
        "question": question["question"], "filter_applied": filter_applied,
        "question_has_filter": question.get("filter") is not None,
        "gold": {"document_id": question["gold_source_id"], "page": question["gold_page"],
                 "alt_valid_pages": [[t["document_id"], t["page"]] for t in targets[1:]]},
        "hit_at_1": 1 in strict_ranks, "hit_at_3": bool(strict_ranks),
        "first_hit_rank": strict_ranks[0] if strict_ranks else None,
        "page_hit_at_1": 1 in page_ranks, "page_hit_at_3": bool(page_ranks),
        "top3": ranked,
    }


def _rate(vals: list[bool]) -> float | None:
    return round(sum(vals) / len(vals), 3) if vals else None


def summarize(traces: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate by strategy and split (plus the filter-question subset). Counts are given with every rate."""
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for t in traces:
        groups[(t["strategy"], t["split"], "all")].append(t)
        if t["question_has_filter"]:
            groups[(t["strategy"], t["split"], "filter_questions")].append(t)
    out: dict[str, Any] = {}
    for (strategy, split, subset), ts in sorted(groups.items()):
        row = {"n": len(ts),
               "hit_at_1": _rate([t["hit_at_1"] for t in ts]), "hit_at_1_count": sum(t["hit_at_1"] for t in ts),
               "hit_at_3": _rate([t["hit_at_3"] for t in ts]), "hit_at_3_count": sum(t["hit_at_3"] for t in ts),
               "page_hit_at_1": _rate([t["page_hit_at_1"] for t in ts]),
               "page_hit_at_3": _rate([t["page_hit_at_3"] for t in ts])}
        scoped = [t for t in ts if t["filter_applied"]]
        if scoped:
            row["all_top3_inside_filter_scope"] = all(r["in_filter_scope"] for t in scoped for r in t["top3"])
        out.setdefault(strategy, {}).setdefault(split, {})[subset] = row
    return out
