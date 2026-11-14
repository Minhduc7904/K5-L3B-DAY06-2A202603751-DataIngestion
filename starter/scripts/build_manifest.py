"""Build data/manifest.csv and data/manifest_pages.csv from the OpenStax PDFs.

Run from anywhere (needs `pymupdf`):
    python starter/scripts/build_manifest.py

Counting rule (also written into the manifest):
  * Only the chapters listed in SOURCES are used. Chapter boundaries come from the
    PDF's own bookmark outline (top-level "Chapter N ..." entries).
  * Inside a chapter, the body ends at the first page whose first line is an
    end-matter heading (Key Terms / Summary / Assessment Questions / Review
    Questions / References / Endnotes). That page and all later pages are excluded.
  * Body pages are kept in the corpus (in_corpus=1) so sentences that spill onto a
    short last page are not lost. A body page counts toward the 30-page minimum
    only if it has >= MIN_CONTENT_CHARS characters after normalization.
  * Page numbers are 1-based physical PDF page numbers (use them as `gold_page`).
"""
from __future__ import annotations

import csv
import datetime as dt
import re
import sys
import unicodedata
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"

MIN_CONTENT_CHARS = 500
END_HEADINGS = {
    "key terms", "summary", "assessment questions", "review questions",
    "references", "endnotes", "chapter summary",
}

SOURCES = [
    {
        "source_id": "phil",
        "title": "Introduction to Philosophy (OpenStax)",
        "file": "Introduction_to_Philosophy-WEB.pdf",
        "url": "https://openstax.org/books/introduction-philosophy/pages/preface",
        "chapters": [9, 10],
    },
    {
        "source_id": "bizethics",
        "title": "Business Ethics (OpenStax)",
        "file": "business-ethics_-_WEB.pdf",
        "url": "https://openstax.org/books/business-ethics/pages/index",
        "chapters": [6, 7],
    },
    {
        "source_id": "bizlaw",
        "title": "Business Law I Essentials 2e (OpenStax)",
        "file": "Business_Law_I_Essentials_2e_-_WEB.pdf",
        "url": "https://openstax.org/books/business-law-i-essentials-2e/pages/preface",
        "chapters": [6, 7, 9],
    },
]

# Single source of truth for normalization lives in the pipeline code (starter/src/ingestion.py),
# so manifest page/char counts are computed on exactly the text the pipeline ingests.
sys.path.insert(0, str(ROOT / "starter"))
from src.ingestion import normalize_text as normalize_page  # noqa: E402


def chapter_ranges(doc: pymupdf.Document) -> dict[int, tuple[str, int, int]]:
    """chapter number -> (title, first_page, last_page), 1-based, from level-1 bookmarks."""
    toc = [t for t in doc.get_toc() if t[0] == 1]
    out = {}
    for i, (_, title, page) in enumerate(toc):
        m = re.match(r"Chapter (\d+)\b\s*(.*)", title.strip())
        if not m:
            continue
        end = toc[i + 1][2] - 1 if i + 1 < len(toc) else len(doc)
        out[int(m.group(1))] = (m.group(2).strip(), page, end)
    return out


def ranges_str(pages: list[int]) -> str:
    if not pages:
        return ""
    parts, start, prev = [], pages[0], pages[0]
    for p in pages[1:]:
        if p != prev + 1:
            parts.append(f"{start}-{prev}" if start != prev else str(start))
            start = p
        prev = p
    parts.append(f"{start}-{prev}" if start != prev else str(start))
    return ";".join(parts)


def read_license(doc: pymupdf.Document) -> tuple[str, str]:
    for i in range(1, 6):
        text = re.sub(r"\s+", " ", doc[i].get_text())
        m = re.search(r"licensed under a (.+?\(CC[^)]*\))", text)
        if m:
            c = re.search(r"(?:©|�)\s?(\d{4}) ([A-Za-z ]+?)\.", text)
            holder = f"{c.group(2)} ({c.group(1)})" if c else "OpenStax / Rice University"
            return m.group(1).strip(), holder
    raise RuntimeError("license text not found in first pages")


def main() -> int:
    manifest_rows, page_rows = [], []
    for src in SOURCES:
        path = DATA / src["file"]
        if not path.exists():
            print(f"ERROR: missing {path}", file=sys.stderr)
            return 1
        doc = pymupdf.open(path)
        chapters = chapter_ranges(doc)
        license_text, holder = read_license(doc)
        created = (doc.metadata.get("creationDate") or "")[2:10]
        snapshot = f"{created[:4]}-{created[4:6]}-{created[6:8]}" if created else ""
        accessed = dt.date.fromtimestamp(path.stat().st_mtime).isoformat()

        in_corpus, counted, chars_total = [], [], 0
        for ch in src["chapters"]:
            title, first, last = chapters[ch]
            boundary = None
            for p in range(first, last + 1):
                norm = normalize_page(doc[p - 1].get_text())
                first_line = norm.split("\n")[0].strip().lower() if norm else ""
                if boundary is None and first_line in END_HEADINGS:
                    boundary = p
                n = len(norm)
                if boundary is not None:
                    status, reason = "excluded", "end matter (summary/questions/references)"
                elif n < MIN_CONTENT_CHARS:
                    status, reason = "body_short", f"body page < {MIN_CONTENT_CHARS} chars (kept, not counted)"
                else:
                    status, reason = "content", ""
                if status in ("content", "body_short"):
                    in_corpus.append(p)
                    chars_total += n
                if status == "content":
                    counted.append(p)
                page_rows.append({
                    "source_id": src["source_id"], "pdf_page": p, "chapter": ch,
                    "chapter_title": title, "status": status, "chars": n, "reason": reason,
                })
            if boundary is None:
                print(f"WARNING: no end-matter heading found in {src['source_id']} ch{ch}")
        manifest_rows.append({
            "source_id": src["source_id"],
            "title": src["title"],
            "source_path_or_url": src["url"],
            "local_file": f"data/{src['file']}",
            "license_or_permission": license_text,
            "copyright_holder": holder,
            "accessed_at": accessed,
            "snapshot_version": f"PDF creationDate {snapshot}",
            "physical_pages_total": len(doc),
            "chapters_selected": ";".join(
                f"{c} {chapters[c][0]} (pdf {chapters[c][1]}-{chapters[c][2]})" for c in src["chapters"]
            ),
            "in_corpus_page_ranges": ranges_str(in_corpus),
            "in_corpus_pages": len(in_corpus),
            "content_pages_counted": len(counted),
            "char_count": chars_total,
            "counting_rule": (
                "body of selected chapters up to first end-matter heading; "
                f"counted if >={MIN_CONTENT_CHARS} normalized chars; gold_page = physical PDF page"
            ),
        })

    DATA.mkdir(exist_ok=True)
    for name, rows in (("manifest.csv", manifest_rows), ("manifest_pages.csv", page_rows)):
        with open(DATA / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    print(f"{'source':10} {'in_corpus':>9} {'counted':>8} {'chars':>9}  ranges")
    for r in manifest_rows:
        print(f"{r['source_id']:10} {r['in_corpus_pages']:>9} {r['content_pages_counted']:>8} "
              f"{r['char_count']:>9}  {r['in_corpus_page_ranges']}")
    print(f"{'TOTAL':10} {sum(r['in_corpus_pages'] for r in manifest_rows):>9} "
          f"{sum(r['content_pages_counted'] for r in manifest_rows):>8} "
          f"{sum(r['char_count'] for r in manifest_rows):>9}")
    print(f"wrote {DATA / 'manifest.csv'} and {DATA / 'manifest_pages.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
