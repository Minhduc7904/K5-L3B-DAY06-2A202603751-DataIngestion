"""Read and normalize source data.

Step 1: `load_pdf` / `load_corpus` read physical PDF pages and keep their source,
page number and chapter. Empty pages and read errors are recorded, never skipped silently.
Step 2: `normalize_text` / `normalize_pages` clean the raw text (single source of truth, also
used by starter/scripts/build_manifest.py so manifest counts match what the pipeline ingests).
"""
from __future__ import annotations

import csv
import logging
import re
import unicodedata
from pathlib import Path

import pymupdf

from .models import DocumentPage

log = logging.getLogger(__name__)

# starter/src/ingestion.py -> repo root is two levels above starter/src
REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"

Issue = dict[str, object]


def _extract_blocks(page: "pymupdf.Page") -> list[dict]:
    """Layout blocks of a page in reading order: raw text, largest font size, all-bold flag.

    Kept in page.metadata["blocks"] so structure-aware chunking can find headings and
    paragraphs without re-opening the PDF. Same order as page.get_text().
    """
    blocks: list[dict] = []
    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:  # 0 = text block; skip images
            continue
        spans = [s for line in b["lines"] for s in line["spans"] if s["text"].strip()]
        if not spans:
            continue
        text = "\n".join("".join(s["text"] for s in line["spans"]) for line in b["lines"])
        blocks.append({
            "text": text,
            "size": round(max(s["size"] for s in spans), 1),
            "bold": all((s["flags"] & 16) or "bold" in s["font"].lower() for s in spans),
        })
    return blocks


def load_pdf(
    path: Path,
    document_id: str,
    source: str,
    pages: list[int] | None = None,
    issues: list[Issue] | None = None,
) -> list[DocumentPage]:
    """Extract raw text of physical PDF pages (1-based numbers) and keep traceability.

    pages=None reads every page. Pages with no extractable text are still returned
    (metadata["empty"]=True) so they can be audited; each empty page or read failure is
    appended to `issues` and logged. OCR, when needed, would be a separate step.
    Text here is RAW: footers and odd whitespace are removed later by normalize_text.
    """
    issues = issues if issues is not None else []
    path = Path(path)
    if not path.exists():
        issues.append({"document_id": document_id, "page": None, "kind": "missing_file", "detail": str(path)})
        raise FileNotFoundError(f"PDF not found: {path}")

    out: list[DocumentPage] = []
    with pymupdf.open(path) as doc:
        total = len(doc)
        wanted = list(range(1, total + 1)) if pages is None else list(pages)
        for page_no in wanted:
            if not 1 <= page_no <= total:
                issues.append({"document_id": document_id, "page": page_no, "kind": "page_out_of_range",
                               "detail": f"{path.name} has {total} pages"})
                log.error("%s: page %s out of range (1-%s)", document_id, page_no, total)
                continue
            try:
                text = doc[page_no - 1].get_text()
                blocks = _extract_blocks(doc[page_no - 1])
            except Exception as exc:  # corrupt page: record and continue with the rest
                issues.append({"document_id": document_id, "page": page_no, "kind": "read_error", "detail": repr(exc)})
                log.error("%s p%s: read error %r", document_id, page_no, exc)
                continue
            empty = not text.strip()
            if empty:
                issues.append({"document_id": document_id, "page": page_no, "kind": "empty_page",
                               "detail": "no extractable text (scan/blank/figure-only?)"})
                log.warning("%s p%s: no extractable text", document_id, page_no)
            out.append(DocumentPage(
                document_id=document_id,
                source=source,
                page=page_no,
                text=text,
                metadata={"empty": empty, "raw_chars": len(text), "total_pages": total, "blocks": blocks},
            ))
    return out


def load_corpus(data_dir: Path = DATA_DIR) -> tuple[list[DocumentPage], list[Issue]]:
    """Read ONLY the in-corpus pages listed in manifest_pages.csv (status != excluded).

    Adds `chapter`, `chapter_title` and `page_status` to each page's metadata, using the
    manifest built by starter/scripts/build_manifest.py. Returns (pages, issues).
    """
    manifest = data_dir / "manifest.csv"
    page_list = data_dir / "manifest_pages.csv"
    if not manifest.exists() or not page_list.exists():
        raise FileNotFoundError("Run starter/scripts/build_manifest.py first (manifest files missing).")

    with open(manifest, encoding="utf-8-sig", newline="") as f:
        sources = {r["source_id"]: r for r in csv.DictReader(f)}
    wanted: dict[str, list[dict]] = {}
    with open(page_list, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["status"] != "excluded":
                wanted.setdefault(r["source_id"], []).append(r)

    issues: list[Issue] = []
    pages: list[DocumentPage] = []
    for sid, rows in wanted.items():
        src = sources[sid]
        pdf_path = REPO_ROOT / src["local_file"]
        nums = [int(r["pdf_page"]) for r in rows]
        loaded = load_pdf(pdf_path, document_id=sid, source=src["local_file"], pages=nums, issues=issues)
        info = {int(r["pdf_page"]): r for r in rows}
        for p in loaded:
            r = info[p.page]
            p.metadata.update({"chapter": int(r["chapter"]), "chapter_title": r["chapter_title"],
                               "page_status": r["status"], "title": src["title"]})
        pages.extend(loaded)
    return pages, issues


# Running footers of OpenStax pages: "272     9 • Title", "9.2 • Title     273",
# "Access for free at openstax.org". They repeat on every page and carry no content.
_FOOTER_LEFT = re.compile(r"^\d+\s{3,}.*•.*$")
_FOOTER_RIGHT = re.compile(r"^.*\S\s•\s.*\s{3,}\d+$")
_FOOTER_ACCESS = re.compile(r"^Access for free at openstax\.org$", re.I)
_FOOTER_ZONE = 4  # footers only ever sit in the last lines of a page


def normalize_text(text: str) -> str:
    """Step 2: clean ONE page of raw text; keep line structure and typographic punctuation.

    - Unicode NFKC (no-break space -> space, ligatures -> letters); curly quotes, dashes and
      bullets are kept on purpose (useful for meaning, harmless for embeddings).
    - Soft hyphen -> '-', then a word hyphenated at a line break is re-joined
      ("over-\\nsimplify" -> "over-simplify"); the hyphen belongs to the compound word here.
    - Running footers (page number, section title, "Access for free ...") are dropped, but
      only from the last lines of the page, so real content is never removed.
    - Whitespace is collapsed per line and empty lines are removed. Lines are NOT merged
      otherwise: paragraph detection is left to the chunking step.
    """
    text = unicodedata.normalize("NFKC", text).replace("­", "-")
    lines = text.split("\n")
    footer_start = max(0, len(lines) - _FOOTER_ZONE)
    kept: list[str] = []
    for i, line in enumerate(lines):
        s = line.strip()
        if i >= footer_start and (
            _FOOTER_ACCESS.match(s) or _FOOTER_LEFT.match(s) or _FOOTER_RIGHT.match(s)
        ):
            continue
        s = re.sub(r"\s+", " ", s)
        if s:
            kept.append(s)
    return re.sub(r"(?<=\w)-\n(?=\w)", "-", "\n".join(kept))


def normalize_pages(pages: list[DocumentPage], issues: list[Issue] | None = None) -> list[DocumentPage]:
    """Return new pages with normalized text; metadata gains `norm_chars`.

    A page that is non-empty raw but empty after normalization is recorded in `issues`
    (kind="empty_after_normalization") instead of being dropped silently.
    """
    issues = issues if issues is not None else []
    out: list[DocumentPage] = []
    for p in pages:
        norm = normalize_text(p.text)
        if not norm and not p.metadata.get("empty"):
            issues.append({"document_id": p.document_id, "page": p.page,
                           "kind": "empty_after_normalization", "detail": "only footer/whitespace"})
            log.warning("%s p%s: empty after normalization", p.document_id, p.page)
        # normalize each layout block too (this also drops footer-only blocks)
        blocks = []
        for b in p.metadata.get("blocks", []):
            t = normalize_text(b["text"])
            if t:
                blocks.append({**b, "text": t})
        out.append(DocumentPage(p.document_id, p.source, p.page, norm,
                                {**p.metadata, "norm_chars": len(norm), "blocks": blocks}))
    return out


def export_pages(pages: list[DocumentPage], issues: list[Issue], out_dir: Path,
                 name: str = "pages_raw.jsonl") -> tuple[Path, Path]:
    """Write loaded pages to JSONL (one page per line) and the issue list to CSV."""
    import json
    from dataclasses import asdict

    out_dir.mkdir(parents=True, exist_ok=True)
    pages_path = out_dir / name
    with open(pages_path, "w", encoding="utf-8") as f:
        for p in pages:
            f.write(json.dumps(asdict(p), ensure_ascii=False) + "\n")
    issues_path = out_dir / "ingest_issues.csv"
    with open(issues_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["document_id", "page", "kind", "detail"])
        w.writeheader()
        w.writerows(issues)
    return pages_path, issues_path


def _main() -> None:
    """CLI (run from starter/):
        python -m src.ingestion                      # summary
        python -m src.ingestion --show phil 291      # print one page's raw text + metadata
        python -m src.ingestion --export             # write results/pages_raw.jsonl + ingest_issues.csv
    """
    import argparse
    from collections import Counter

    ap = argparse.ArgumentParser(description="Step 1: read corpus pages from the PDFs")
    ap.add_argument("--show", nargs=2, metavar=("DOCUMENT_ID", "PAGE"), help="print one page")
    ap.add_argument("--export", nargs="?", const="results", metavar="DIR",
                    help="write pages_<raw|normalized>.jsonl and ingest_issues.csv (default dir: results/)")
    ap.add_argument("--normalize", action="store_true", help="apply step 2 (normalize_text) before show/export")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    corpus, problems = load_corpus()
    if args.normalize:
        raw_chars = sum(p.metadata["raw_chars"] for p in corpus)
        corpus = normalize_pages(corpus, problems)
        print(f"normalized: {raw_chars} raw chars -> {sum(p.metadata['norm_chars'] for p in corpus)} chars")

    if args.show:
        doc_id, page_no = args.show[0], int(args.show[1])
        match = [p for p in corpus if p.document_id == doc_id and p.page == page_no]
        if not match:
            raise SystemExit(f"No in-corpus page {doc_id} p{page_no} (see data/manifest_pages.csv)")
        p = match[0]
        print(f"document_id={p.document_id} source={p.source} page={p.page}")
        meta = {k: v for k, v in p.metadata.items() if k != "blocks"}
        print(f"metadata={meta} n_blocks={len(p.metadata.get('blocks', []))}")
        print("-" * 70)
        print(p.text)
        return

    print(f"pages loaded: {len(corpus)}")
    print("per document:", dict(Counter(p.document_id for p in corpus)))
    print("per (doc, chapter):", dict(sorted(Counter((p.document_id, p.metadata['chapter']) for p in corpus).items())))
    print(f"empty pages: {sum(p.metadata['empty'] for p in corpus)}  issues recorded: {len(problems)}")
    print(f"total raw chars: {sum(p.metadata['raw_chars'] for p in corpus)}")

    if args.export is not None:
        out_dir = Path(args.export)
        if not out_dir.is_absolute():
            out_dir = Path.cwd() / out_dir
        pages_path, issues_path = export_pages(
            corpus, problems, out_dir, "pages_normalized.jsonl" if args.normalize else "pages_raw.jsonl")
        print(f"exported: {pages_path}\n          {issues_path}")


if __name__ == "__main__":
    _main()
