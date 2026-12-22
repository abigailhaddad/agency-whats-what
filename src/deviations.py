"""Write what each agency deviation file in a digest changes to digests/<topic>/<week>.deviations.json, once, for both the
website (build_site.py) and the email (newsletter.py). Run after the digest is written; a failure here stops neither.

    python src/deviations.py --topic acquisition 2026-12-21
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import newsletter
from settings import TOPICS, Settings

SETTLED = {"shown", "empty", "same", "failed_checks", "no_earlier_version", "too_long"}    # others are worth another try


def path(S, week: str) -> Path:
    return S.digests / f"{week}.deviations.json"


def saved(S, week: str) -> dict[str, dict]:
    p = path(S, week)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def files_in(md: str, S) -> list[dict]:
    rows = [d for b in newsletter.parse(md, S) for d in newsletter.split_deviations(b["also"])[0]]
    return [f for _, files in newsletter.by_agency(rows) for f in files]


def summaries(S, week: str, files: list[dict], llm) -> tuple[dict, list[dict]]:
    """-> ({url: {status, summary}}, records): the saved ones, and a new try for files that have none."""
    import compare_versions
    import summarize

    have = saved(S, week)
    left = [f for f in files if f["url"] not in have]
    new, rec = summarize.summarize_deviations(left, llm, newsletter.full_text, previous=compare_versions.previous_versions) \
        if left else ({}, [])
    return {**have, **new}, rec + [{"url": u, "from": path(S, week).name, **v} for u, v in have.items()]


def main(argv=None) -> int:
    import topic_mail

    ap = argparse.ArgumentParser()
    ap.add_argument("week")
    ap.add_argument("--topic", required=True, choices=TOPICS)
    a = ap.parse_args(argv)
    S = Settings(a.topic)
    digest = S.digests / f"{a.week}.md"
    files = files_in(digest.read_text(encoding="utf-8"), S) if digest.exists() else []
    if not files:
        print("no agency deviation files in this digest")
        return 0
    try:
        out, rec = summaries(S, a.week, files, topic_mail.LLMCheck())
    except Exception as exc:        # the digest is already written and checked: publish it without these sentences
        print(f"::warning::no deviation sentences for {a.week}: {type(exc).__name__}: {exc}")
        return 0
    quotes = {r["url"]: (r.get("comparison") or {}).get("quotes") or r.get("quotes") for r in rec}
    keep = {u: {**v, "quotes": v.get("quotes") or quotes.get(u) or []} for u, v in sorted(out.items()) if v["status"] in SETTLED}
    path(S, a.week).write_text(json.dumps(keep, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(keep)} of {len(files)} deviation files settled; {sum(bool(v['summary']) for v in keep.values())} have a sentence")
    return 0


if __name__ == "__main__":
    sys.exit(main())
