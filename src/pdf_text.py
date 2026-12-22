#!/usr/bin/env python3
"""The text of every PDF the two topics track, as one Hugging Face table (one row per version of a file).

    python src/pdf_text.py --dir out/pdf_text            download and extract what the table doesn't have yet
    python src/pdf_text.py --dir out/pdf_text --push     ...then upload the table and its card (needs HF_TOKEN)

An agency can replace a PDF at the same address. The new version is a new row; the old row stays. Rows are written to
DIR/new.jsonl as they finish, so an interrupted run picks up where it stopped. A file that can't be downloaded or read
is listed in failures.json next to the table and tried again next time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_text  # noqa: E402
import net  # noqa: E402
import summarize  # noqa: E402
from settings import TOPICS, Settings  # noqa: E402

REPO_ID = "abigailhaddad/omb-far-overhaul-documents"
TABLE, FAILURES = "data/documents.parquet", "failures.json"
COLUMNS = ["topic", "source", "kind", "title", "agencies", "far_parts", "url", "date", "first_seen", "fetched_at",
           "sha256", "pages", "pages_without_text", "pages_ocr", "text_method", "words", "marked_up", "text"]


def tracked(topics=TOPICS) -> list[dict]:
    """Every PDF in the topics' stores. An address both topics track is listed once, under the first."""
    out: dict[str, dict] = {}
    for topic in topics:
        S = Settings(topic)
        for it in json.loads(S.store.read_text(encoding="utf-8")).values():
            if fetch_text.is_pdf_url(it["url"]):
                out.setdefault(it["url"], {**it, "topic": topic})
    return list(out.values())


def todo(items: list[dict], have: list[dict]) -> list[dict]:
    """Items whose current version isn't in the table. The store has a hash only for files it watches for changes; the
    others are fetched once."""
    versions, urls = {(r["url"], r["sha256"]) for r in have}, {r["url"] for r in have}
    return [it for it in items
            if ((it["url"], it["sha256"]) not in versions if it.get("sha256") else it["url"] not in urls)]


def extract(content: bytes) -> dict:
    pages, ocr = fetch_text.pdf_pages(content)
    pages = [t.replace("\x00", "").encode("utf-8", "replace").decode() for t in pages]
    return {"pages": len(pages), "pages_without_text": sum(not t for t in pages), "pages_ocr": len(ocr),
            "text_method": "pdf" if not ocr else "ocr" if len(ocr) == len(pages) else "pdf+ocr",
            "words": sum(len(t.split()) for t in pages),
            "text": "\n".join(f"[[Page {i}]]\n{t}" for i, t in enumerate(pages, 1))}


def row(it: dict) -> dict:
    r = net.get(it["url"])
    if not r.content.startswith(b"%PDF"):
        raise net.BlockedPage("did not return a PDF")
    return {"topic": it["topic"], "source": it["source"], "kind": it.get("kind"), "title": it["title"],
            "agencies": it.get("agencies") or [], "far_parts": it.get("far_parts") or [], "url": it["url"],
            "date": it.get("date"), "first_seen": (it.get("replaced_at") or it["first_seen"])[:10],
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(r.content).hexdigest(), **extract(r.content)}


def fetch(items: list[dict], out: Path, limit: int | None = None) -> list[dict]:
    """Extract the items into out/new.jsonl. One thread per website, so no site gets parallel requests. -> failures"""
    hosts: dict[str, list[dict]] = {}
    for it in items[:limit]:
        hosts.setdefault(urlsplit(it["url"]).netloc, []).append(it)
    lock, failures, done = threading.Lock(), [], Counter()

    def one_host(mine: list[dict]) -> None:
        for it in mine:
            try:
                r, err = row(it), None
            except Exception as e:   # reported, never silently skipped
                r, err = None, f"{type(e).__name__}: {e}"[:300]
            with lock:
                if r:
                    with (out / "new.jsonl").open("a", encoding="utf-8") as f:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                else:
                    failures.append({"url": it["url"], "title": it["title"], "error": err})
                done["n"] += 1
                if done["n"] % 100 == 0:
                    print(f"  {done['n']}/{len(items)}, {len(failures)} failed", flush=True)

    with ThreadPoolExecutor(max(1, len(hosts))) as pool:
        list(pool.map(one_host, hosts.values()))
    return failures


def merge(have: list[dict], new: list[dict]) -> list[dict]:
    rows = {(r["url"], r["sha256"]): r for r in have}
    for r in new:
        rows.setdefault((r["url"], r["sha256"]), r)
    for r in rows.values():
        r["marked_up"] = summarize.without_markup(r["text"]) != r["text"]
    return sorted(rows.values(), key=lambda r: (r["topic"], r["source"], r["url"], r["fetched_at"]))


def load_published() -> list[dict]:
    """The table on Hugging Face; [] only if the dataset or table doesn't exist yet (any other error stops the run, so
    a network problem can't replace the full table with a short one)."""
    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import EntryNotFoundError, RepositoryNotFoundError
    try:
        path = hf_hub_download(REPO_ID, TABLE, repo_type="dataset", token=os.environ.get("HF_TOKEN") or None)
    except (EntryNotFoundError, RepositoryNotFoundError):
        return []
    return pq.read_table(path).to_pylist()


def card(rows: list[dict], failures: list[dict], tracked_n: int) -> str:
    T = Counter((r["topic"], r["kind"]) for r in rows)
    table = "\n".join(f"| {t} | {k} | {n:,} |" for (t, k), n in sorted(T.items()))
    ocr = sum(r["text_method"] != "pdf" for r in rows)
    partial = sum(r["pages_without_text"] > 0 for r in rows)
    return f"""---
license: other
license_name: us-government-public-records
pretty_name: "FAR overhaul and OMB documents: PDF text"
language:
- en
configs:
- config_name: documents
  default: true
  data_files: {TABLE}
---

# FAR overhaul and OMB documents: PDF text

The extracted text of the PDFs tracked by two weekly digests: the Federal Acquisition Regulation (FAR) overhaul
(agency class deviations, CAAC letters, guidance; mostly from acquisition.gov) and the Office of Management and Budget
(memos, circulars, bulletins, Statements of Administration Policy; from whitehouse.gov). The PDFs themselves are not
here; `url` links to each one. [Code](https://github.com/abigailhaddad/agency-whats-what)

As of {datetime.now(timezone.utc):%Y-%m-%d}: {len(rows):,} rows covering {len({r['url'] for r in rows}):,} of the {tracked_n:,} PDF
addresses tracked. {len(failures):,} could not be downloaded or read in the last run and are listed in `{FAILURES}`.

| topic | kind | rows |
|---|---|---|
{table}

One row per version of a file: when an agency replaces a PDF at the same address, the new version is added and the old
row stays. Versions from before December 2026 were not collected. Only PDFs linked from the pages the digests watch are
included, not web pages or Word files.

| column | meaning |
|---|---|
| `topic`, `source`, `kind` | which digest and which of its sources the file came from |
| `title` | the title on the listing page; for class deviations, built from the agency and FAR part the guide lists it under |
| `agencies`, `far_parts` | class deviations only, as listed in acquisition.gov's guide |
| `url` | where the PDF was downloaded |
| `date` | the date on the listing page, if it gives one (class deviations have none) |
| `first_seen` | when the weekly check first saw this version. 2026-12-08 is the first run, not a publication date |
| `sha256`, `fetched_at` | the PDF's hash and when it was downloaded |
| `pages`, `pages_without_text`, `pages_ocr` | page count, pages that gave no text, and pages read with OCR |
| `text_method` | `pdf` (the file's own text, read with pypdf), `ocr` (every page read with Tesseract; expect errors) or `pdf+ocr` |
| `marked_up` | the file includes regulation text with deletions shown as strikethrough. **The strikethrough is lost here, so deleted and added words look the same.** Found by the wording agencies use to announce it, so a file could be missed |
| `words`, `text` | word count and full text, with a `[[Page N]]` marker before each page |

{ocr:,} rows have pages read with OCR, because the page is a scan or its text layer is scrambled. {partial:,} rows have at least one page with no text. Tables, footnotes and
strikethrough do not survive text extraction, so check the PDF before quoting.
"""


def publish(rows: list[dict], failures: list[dict], tracked_n: int, out: Path, push: bool, had: int) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    if len(rows) < had:
        raise RuntimeError(f"{len(rows)} rows, fewer than the {had} already published")
    types = {"agencies": pa.list_(pa.string()), "far_parts": pa.list_(pa.int64()), "pages": pa.int64(),
             "pages_without_text": pa.int64(), "pages_ocr": pa.int64(), "words": pa.int64(), "marked_up": pa.bool_()}
    schema = pa.schema([(c, types.get(c, pa.string())) for c in COLUMNS])
    up = out / "upload"
    (up / "data").mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), up / TABLE, compression="zstd")
    (up / FAILURES).write_text(json.dumps(failures, indent=1, ensure_ascii=False), encoding="utf-8")
    (up / "README.md").write_text(card(rows, failures, tracked_n), encoding="utf-8")
    if push:
        from huggingface_hub import HfApi
        api = HfApi(token=os.environ["HF_TOKEN"])
        api.create_repo(REPO_ID, repo_type="dataset", private=True, exist_ok=True)   # leaves an existing repo's visibility
        api.upload_folder(repo_id=REPO_ID, repo_type="dataset", folder_path=str(up),
                          commit_message=f"{len(rows)} documents")
        print(f"pushed {len(rows)} rows to {REPO_ID}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.dir)
    out.mkdir(parents=True, exist_ok=True)
    published = load_published()
    log = out / "new.jsonl"

    def local() -> list[dict]:
        return [json.loads(x) for x in log.read_text(encoding="utf-8").split("\n") if x] if log.exists() else []

    items = tracked()
    work = todo(items, published + local())
    print(f"{len(items)} PDFs tracked, {len(published)} rows published, {len(work)} to fetch", flush=True)
    failures = fetch(work, out, a.limit)
    rows = merge(published, local())
    publish(rows, failures, len(items), out, a.push, len(published))
    print(f"{len(rows)} rows, {len(failures)} failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
