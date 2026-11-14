"""Evidence that re-ingesting does not create duplicates (run from starter/):  python scripts/check_idempotence.py

Takes a snapshot of the `chunks` table, runs the whole ingest again, takes a second snapshot and compares:
row counts, distinct (strategy, chunk_id) pairs, and a SHA-256 over every (strategy, chunk_id, content_hash).
Writes results/idempotence_check.json. Takes about 4-5 minutes (it re-embeds all chunks on the CPU).
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

STARTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STARTER))
from src.run import ingest  # noqa: E402
from src.store import PgVectorStore, database_url_from_env  # noqa: E402


def snapshot(store: PgVectorStore) -> dict:
    with store._connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT strategy, chunk_id, content_hash FROM chunks ORDER BY strategy, chunk_id")
        rows = cur.fetchall()
    digest = hashlib.sha256("\n".join("|".join(r) for r in rows).encode("utf-8")).hexdigest()
    per = {}
    for s, cid, _ in rows:
        per.setdefault(s, set()).add(cid)
    return {"rows": len(rows), "distinct_strategy_chunk_id": len({(r[0], r[1]) for r in rows}),
            "per_strategy": {s: len(v) for s, v in sorted(per.items())}, "sha256_of_ids_and_content_hashes": digest}


def main() -> None:
    store = PgVectorStore(database_url_from_env(), 768)
    before = snapshot(store)
    rep = ingest(700, 70, 1000)  # same parameters as the original ingest
    after = snapshot(store)
    result = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": "snapshot -> full re-ingest (upsert on stable chunk_id) -> snapshot -> compare",
        "before": before, "after": after,
        "reingest_report": {s: {k: r[k] for k in ("chunks", "upserted", "deleted_obsolete")} for s, r in rep["strategies"].items()},
        "no_duplicates": after["rows"] == after["distinct_strategy_chunk_id"],
        "identical_to_before": before == after,
    }
    out = STARTER / "results" / "idempotence_check.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    if not (result["no_duplicates"] and result["identical_to_before"]):
        raise SystemExit("IDEMPOTENCE CHECK FAILED")


if __name__ == "__main__":
    main()
