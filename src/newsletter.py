#!/usr/bin/env python3
"""A week's digest as an email: headlines, document links, and one checked sentence per story (summarize.py).

    python src/newsletter.py --topic omb 2026-12-14 --mode dry-run|draft|send [--example] [--preview-to a@b] [--out out]

Built from the published digests/<topic>/<date>.md; each email stands alone. A list cut by the email's cap says
"N of M shown". A send is held (draft saved, exit 3) when the digest run had problems.
"""
import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from settings import TOPICS, Settings  # noqa: E402

DOC = re.compile(r"^(?:- )?\[(?P<title>.+)\]\((?P<url>https?://[^)\s]+)\) \((?P<kind>[^()]+), (?P<date>(?:first seen )?\d{4}-\d{2}-\d{2})\)$")
COMMENT = re.compile(r"^- \[(?P<title>.+)\]\((?P<url>https?://[^)\s]+)\) \(closes (?P<date>\d{4}-\d{2}-\d{2})\)$")
STORY = re.compile(r"^### \d+\. (.+)$")
DATE_IN_TEXT = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b"
                          r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
DEVIATION = re.compile(r"^(?P<agency>.+): class deviation, FAR Part (?P<parts>\d[\d, and]*)$")   # titles.deviation
MAX_STORY_DOCS = 6


def parse(md: str, S) -> list[dict]:
    """-> blocks in page order: {kind: section|comments, heading, stories, also, comments, note}"""
    T, headings = S.text, {s["heading"]: s["id"] for s in S["sections"] if s["heading"]}
    blocks, block, mode = [], None, None

    def new_block(kind: str, heading: str) -> dict:
        b = {"kind": kind, "heading": heading, "stories": [], "also": [], "comments": [], "note": ""}
        blocks.append(b)
        return b

    for line in md.split("\n"):
        if line.startswith("## "):
            h = line[3:]
            if h == T["comments_heading"]:
                block, mode = new_block("comments", h), "comments"
            elif h in headings:
                block, mode = new_block("section", h), None
            else:
                block, mode = None, None
        elif line.startswith("### "):
            if block is None or block["kind"] != "section":
                block = new_block("section", "")
            m = STORY.match(line)
            if m:
                block["stories"].append({"headline": m[1].strip(), "docs": []})
                mode = "story"
            else:
                mode = "also" if line[4:] == T["also_new"] else None
        elif line.startswith("<details") or line == "---" or line.startswith("**"):
            block, mode = None, None
        elif block is not None and mode:
            if mode == "comments":
                if c := COMMENT.match(line):
                    block["comments"].append(c.groupdict())
                elif line.endswith(" shown."):
                    block["note"] = line
            elif d := DOC.match(line):
                (block["stories"][-1]["docs"] if mode == "story" else block["also"]).append(d.groupdict())
    return blocks


def label(d: dict) -> str:
    day = date.fromisoformat(d["date"].removeprefix("first seen "))
    return f"[{d['kind']}, {day:%b} {day.day}]({d['url']})"


def _cut(rows: list, cap: int, T: dict) -> tuple[list, list[str]]:
    if len(rows) <= cap:
        return rows, []
    return rows[:cap], [T["shown"].format(shown=cap, total=len(rows)), ""]


def split_deviations(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """-> (agency deviation files, everything else). A title we can't read stays in the ordinary list."""
    found = [d for d in rows if d["kind"].endswith("Agency deviation") and DEVIATION.match(d["title"])]
    return found, [d for d in rows if d not in found]


def by_agency(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """[(agency, its files in FAR part order)], agencies with a new file first, then by name."""
    out: dict[str, list[dict]] = {}
    for d in rows:
        m = DEVIATION.match(d["title"])
        out.setdefault(m["agency"], []).append({**d, "parts": m["parts"], "replaced": d["kind"] != "Agency deviation"})
    for files in out.values():
        files.sort(key=lambda f: [int(n) for n in re.findall(r"\d+", f["parts"])])
    return sorted(out.items(), key=lambda a: (all(f["replaced"] for f in a[1]), a[0]))


def part_names(S) -> dict[str, str]:
    """{"41": "Acquisition of Utility Services"}, from the FAR part guide's own headings in the store."""
    if not S.store.exists():
        return {}
    pattern = re.compile(r"^FAR Part (\d+) model deviation text: (.+)$")
    found = (pattern.match(v["title"]) for v in json.loads(S.store.read_text(encoding="utf-8")).values())
    return {m[1]: m[2] for m in found if m}


def deviation_lines(rows: list[dict], cap: int, T: dict, summaries: dict, names: dict) -> tuple[list[str], bool]:
    """Under each agency, one line per file saying what it changes; files with nothing to say share a line.
    -> (lines, was the list of agencies cut)"""
    def link(f: dict) -> str:
        text = f"Part {f['parts']}" if f["parts"].isdigit() else f"Parts {f['parts']}"
        text += f", {names[f['parts']]}" if f["parts"] in names else ""
        return f"[{text}]({f['url']})" + (" " + T["email_deviation_replaced"] if f["replaced"] else "")

    agencies = by_agency(rows)
    shown, note = _cut(agencies, cap, {"shown": T["email_deviation_shown"]})
    lines = []
    for name, files in shown:
        lines.append(f"- **{name}**")
        status = {f["url"]: summaries.get(f["url"], {}) for f in files}
        said = [f for f in files if status[f["url"]].get("summary")]
        general = [f for f in files if status[f["url"]].get("status") == "empty"]
        same = [f for f in files if status[f["url"]].get("status") == "same"]
        rest = [f for f in files if f not in said + general + same]
        lines += [f"  - {link(f)}: {status[f['url']]['summary']}" for f in said]
        for key, group in (("email_deviation_same", same), ("email_deviation_general", general), ("email_deviation_unread", rest)):
            if group:
                lines.append("  - " + T[key].format(links="; ".join(link(f) for f in group)))
    days = sorted({d["date"].removeprefix("first seen ") for d in rows})
    seen = ", ".join(f"{date.fromisoformat(x):%b} {date.fromisoformat(x).day}" for x in days)
    n_new = sum(d["kind"] == "Agency deviation" for d in rows)
    intro = T["email_deviation_count"].format(new=n_new, replaced=len(rows) - n_new, seen=seen)
    return [intro, "", *note, *lines, ""], bool(note)


def full_text(url: str) -> str:
    """The document's full text, fetched the way the weekly digest fetched it (src/fetch_text.py)."""
    import requests

    import fetch_text

    item = {"url": url, "fr": False}
    if m := re.search(r"federalregister\.gov/documents/\d{4}/\d{2}/\d{2}/([^/]+)/", url):
        meta = requests.get(f"https://www.federalregister.gov/api/v1/documents/{m[1]}.json"
                            "?fields[]=raw_text_url&fields[]=start_page", timeout=60).json()
        item.update(fr=True, raw_text_url=meta["raw_text_url"], start_page=meta["start_page"])
    return fetch_text.document_text(item)


def build(S, week: str, md: str, summaries: dict | None = None,
          deviation_summaries: dict | None = None) -> dict | None:
    """-> {subject, body}, or None for a week with nothing new."""
    import topic_mail

    if md.startswith("NOTHING NEW"):
        return None
    T, cap = S.text, S["email_list_cap"]
    blocks = parse(md, S)
    page = S["site"] + week
    L, cut_any, first = [], False, True
    summaries = summaries or {}

    def entry(s: dict) -> str:
        docs = s["docs"][:MAX_STORY_DOCS]
        links = " · ".join(label(d) for d in docs)
        if len(docs) < len(s["docs"]):
            links += " " + T["shown"].format(shown=len(docs), total=len(s["docs"]))
        return f"**{s['headline']}** {links}"

    def summary(s: dict) -> str:
        return summaries.get(s["headline"], "")

    for b in blocks:
        if b["kind"] == "comments":
            if not b["comments"]:
                continue
            rows, total = b["comments"][:cap], len(b["comments"])
            if m := re.match(r"\d+ of (\d+) shown", b["note"]):
                total = int(m[1])
            L += ["## " + b["heading"], ""]
            if len(rows) < total:
                L += [T["shown"].format(shown=len(rows), total=total), ""]
                cut_any = True
            L += [T["comment_line"].format(**c) for c in rows] + [""]
            continue
        if b["heading"]:
            L += ["## " + b["heading"], ""]
        stories = b["stories"]
        if stories and first:
            L += ["### " + T["email_top"], "", entry(stories[0]), ""] + ([summary(stories[0]), ""] if summary(stories[0]) else [])
            stories, first = stories[1:], False
        if stories:
            L += ["### " + T["email_story_heading"], ""] + [f"- {entry(s)}" + (f"\n  {summary(s)}" if summary(s) else "") for s in stories] + [""]
        deviations, also = split_deviations(b["also"])
        if deviations:
            lines, cut = deviation_lines(deviations, cap, T, deviation_summaries or {}, part_names(S))
            cut_any = cut_any or cut
            L += ["### " + T["email_deviation_heading"], "", *lines]
        if also:
            rows, note = _cut(also, cap, T)
            cut_any = cut_any or bool(note)
            L += ["### " + T["also_new"], ""] + note + [f"- {d['title']} ({label(d)})" for d in rows] + [""]
    if cut_any:
        L += [T["email_more"].format(url=page), ""]
    L += [T["email_full"].format(url=page), "", topic_mail.footer(S["how"], S["repo"], claude=True)]

    candidates = [s["headline"] for b in blocks for s in b["stories"]] + [d["title"] for b in blocks for d in b["also"]]
    # No dates in subjects. If the top item's headline has one, use the plain subject rather than a lower item's.
    headline = next((h for h in candidates[:1] if not DATE_IN_TEXT.search(h)), None)
    subject = (T["email_subject"].format(name=S["name"], headline=headline) if headline
               else T["email_subject_plain"].format(name=S["name"]))
    return {"subject": subject, "body": "\n".join(L) + "\n"}


def has_items(blocks: list[dict]) -> bool:
    return any(b["stories"] or b["also"] for b in blocks)


def problems(S, md: str, raw: dict) -> list[str]:
    """Why this digest must not be emailed."""
    out = list(raw.get("failures") or []) + list((raw.get("synthesis") or {}).get("problems") or [])
    if raw.get("held"):
        out.append("the digest run was held")
    if not md.startswith("NOTHING NEW"):
        blocks = parse(md, S)
        unread = set(raw.get("unread") or {})
        if not has_items(blocks) and set(raw.get("new") or []) != unread:
            out.append("no items could be read from the digest")
        if any(not s["docs"] for b in blocks for s in b["stories"]):
            out.append("a story has no document link")
        listed = {d["url"] for b in blocks for d in b["also"]} | {d["url"] for b in blocks for s in b["stories"] for d in s["docs"]}
        lost = set(raw.get("new") or []) - listed - unread
        if lost:
            out.append(f"{len(lost)} item(s) in the run are missing from the email, e.g. {sorted(lost)[0]}")
    return out


def main(argv=None) -> int:
    import topic_mail

    ap = argparse.ArgumentParser()
    ap.add_argument("week")
    ap.add_argument("--topic", required=True, choices=TOPICS)
    ap.add_argument("--mode", choices=["dry-run", "draft", "send"], default="dry-run")
    ap.add_argument("--example", action="store_true")
    ap.add_argument("--resend", action="store_true", help="a second send of a week already sent: new edition, Updated: subject, an apology note first")
    ap.add_argument("--preview-to", action="append")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.example and a.mode == "send":
        ap.error("--example never sends")
    S = Settings(a.topic)
    md = (S.digests / f"{a.week}.md").read_text(encoding="utf-8")
    raw_path = S.digests / f"{a.week}.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.exists() else {}
    llm = topic_mail.LLMCheck()
    for p in problems(S, md, raw):
        llm.failed("digest", RuntimeError(p))
    import compare_versions
    import summarize

    stories = [x for b in parse(md, S) for x in b["stories"]]
    sums, rec = summarize.summarize([{"headline": x["headline"], "docs": x["docs"]} for x in stories], llm, full_text,
                                    allow={"omb", "opm", "white", "house", "administration", "president"}) \
        if not md.startswith("NOTHING NEW") else ({}, [])
    rows = [d for b in parse(md, S) for d in split_deviations(b["also"])[0]]
    files = [f for _, fs in by_agency(rows)[:S["email_list_cap"]] for f in fs]
    dev_sums, dev_rec = summarize.summarize_deviations(files, llm, full_text, previous=compare_versions.previous_versions) if files else ({}, [])
    email = build(S, a.week, md, sums, dev_sums)
    if email is None or not has_items(parse(md, S)):
        return topic_mail.quiet_exit(llm.problems if a.mode == "send" else [], f"{a.topic}-whats-what")
    subject = (S.text["email_example_prefix"] if a.example else "") + email["subject"]
    resend = a.resend or bool(os.environ.get("RESEND"))
    if resend:
        subject = S.text["resend_prefix"] + subject
        email["body"] = S.text["resend_note"] + "\n\n" + email["body"]
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "email.md").write_text(f"Subject: {subject}\n\n{email['body']}", encoding="utf-8")
        (Path(a.out) / "summaries.json").write_text(json.dumps(rec + dev_rec, indent=1, ensure_ascii=False), encoding="utf-8")
    try:
        r = topic_mail.send(S["name"], subject, email["body"], edition=a.week + ("-resend" if resend else "") + ("-example" if a.example else ""),
                            mode=a.mode, preview_to=a.preview_to, llm=llm)
    except topic_mail.HeldSend as held:
        print(f"HELD: {held}", file=sys.stderr)
        return topic_mail.HELD_EXIT
    print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
