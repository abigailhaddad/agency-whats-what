"""The weekly run for one topic: new items -> triage -> one batch of reads -> verify -> grouping -> digest.

The digest prints story headlines, document links and verbatim quotes. The headlines are the only model-written
sentences; a second model checks each against its documents (claims.py).

HELD (exit 3): nothing is published and nothing is marked reported when a source couldn't be collected, a model call
failed, the cost cap would leave documents unread, more than half of the documents couldn't be read, or a check broke.
One document that can't be fetched, that the model declines, or that is too long is listed with its link and the
reason, and does not hold.

Usage: python src/weekly.py --topic omb [--cap 3] [--dry-run] [--from-json digests/omb/<date>.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from anthropic.types.message_create_params import MessageCreateParamsNonStreaming  # noqa: E402
from anthropic.types.messages.batch_create_params import Request  # noqa: E402

from claims import check_stories  # noqa: E402
from confirm import Held, confirm, note  # noqa: E402
from fetch_text import document_text, is_pdf_url, own_summary  # noqa: E402
from read import PRICES, build_request, count_input_tokens, make_client, parse_message  # noqa: E402
from settings import TOPICS, Settings  # noqa: E402
from synthesize import build_payload, synthesize  # noqa: E402
from triage import not_new_reason, triage  # noqa: E402
from verify import check  # noqa: E402

HELD_EXIT = 3   # topic-mail's code for a held run
# Full document texts are the bulk of the tokens, so they are read on Sonnet 5.5; the grouping into stories and the
# headline check are small and run on Opus 5.5.
READ_MODEL, READ_EFFORT = "claude-sonnet-5-5", "high"
SYNTH_MODEL, SYNTH_EFFORT = "claude-opus-5-5", "medium"
EST_OUTPUT_PER_REQUEST = 12000


def pick_items(store: dict) -> list[dict]:
    return [v for v in store.values() if not v.get("baseline") and not v.get("digested_at")]


def poll(client, batch_id: str, max_hours: float = 5.0):
    deadline = time.time() + max_hours * 3600
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if b.processing_status == "ended":
            return b
        if time.time() > deadline:
            raise TimeoutError(f"batch {batch_id} not finished after {max_hours} h")
        print(f"  batch {b.processing_status}: {b.request_counts.processing} processing", flush=True)
        time.sleep(60)


# --------------------------------------------------------------------------- #
# Rendering: every word comes from config/*.yaml; the only model text is each story's headline and the quotes
# --------------------------------------------------------------------------- #
def _flat_quote(s: str) -> str:
    """Quotes keep their line breaks (and sometimes a [[Page N]] marker) for checking; collapse both for display."""
    s = re.sub(r"\[\[Page \d+\]\]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _quote_md(f: dict, T: dict, doc: dict | None = None) -> str:
    q = _flat_quote(f["quote"]).replace("``", "“").replace("''", "”")
    start = "…" if q[:1].islower() else ""
    end = "" if re.search(r"""[.!?]["”')\]]*$""", q) else "…"
    # A web page has no pages (its text is marked as one "page" only for checking), so don't cite one
    web = doc is not None and not doc.get("fr") and not is_pdf_url(doc["url"]) and f["page"] == 1
    return T["quote_web" if web else "quote"].format(quote=f"{start}{q}{end}", page=f["page"])


def _title(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("[", "(").replace("]", ")")).strip()


def _doc_fields(it: dict, T: dict) -> dict:
    kind, when = it.get("kind") or it["source"], it.get("date")
    if it.get("replaced"):
        kind, when = T["replaced_kind"].format(kind=kind), None
    if not when:
        when = T["first_seen"].format(date=(it.get("replaced_at") or it["first_seen"])[:10])
    return {"title": _title(it.get("title") or it["url"]), "url": it["url"],
            "kind": re.sub(r"[()]", "", kind), "date": when}


MONTHS = ("January February March April May June July August September October November December").split()


def long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def mentions_date(headline: str, iso: str) -> bool:
    d = date.fromisoformat(iso)
    month = MONTHS[d.month - 1]
    return bool(re.search(rf"\b(?:{month}|{month[:3]}\.?)\s+{d.day}\b", headline)) or iso in headline


def with_effective_date(headline: str, docs: list[dict], today: str, T: dict) -> str:
    """A change that isn't in effect yet says so in its headline. The date is the Federal Register's own field; the
    model is also told to give dates it finds in other documents."""
    later = sorted(it["effective"] for it in docs if (it.get("effective") or "") > today)
    if later and not mentions_date(headline, later[0]):
        return T["effective_suffix"].format(headline=headline.rstrip("."), date=long_date(later[0]))
    return headline


def open_comments(S, store: dict, today: str) -> list[dict]:
    order = [s["id"] for s in S["sections"]]
    out = [v for v in store.values() if v.get("fr") and (v.get("comments_close") or "") >= today
           and (v.get("kind") in S["comment_types"] or v.get("section") == "overhaul")]
    out.sort(key=lambda v: (order.index(v["section"]) if v.get("section") in order else len(order),
                            v["comments_close"], v["title"]))
    return [{"title": _title(v["title"]), "url": v["url"], "date": v["comments_close"]} for v in out]


def render(S, raw: dict, items: dict) -> str:
    """The digest, from the saved run (raw) and the items it names. No other input, so it can be regenerated."""
    T, today = S.text, raw["date"]
    syn = raw["synthesis"]
    new = [items[u] for u in raw["new"]]
    docs = {d: items[u] for d, u in syn["doc_urls"].items()}
    order = [s["id"] for s in S["sections"]]
    source_order = [s["id"] for s in S["sources"]]

    def section_of(its: list[dict]) -> str:
        found = [it.get("section") for it in its if it.get("section") in order]
        return min(found, key=order.index) if found else order[-1]

    stories = {s: [] for s in order}
    in_story = set()
    for story in syn["stories"]:
        its = [docs[d] for d in story["doc_ids"]]
        if its:
            stories[section_of(its)].append(story)
            in_story |= {it["url"] for it in its}
    unread = raw.get("unread") or {}
    plain = [it for it in new if it["url"] not in in_story and it["url"] not in unread]
    plain.sort(key=lambda it: (source_order.index(it["source"]) if it["source"] in source_order else 99,
                               it.get("date") or "", it["title"]))
    title = "# " + T["title"].format(name=S["name"], date=today)
    old = []
    if raw.get("old"):
        old = ["", f"<details><summary>{T['not_new_summary'].format(n=len(raw['old']))}</summary>", ""]
        old += [f"- [{_title(items[u]['title'])}]({u}): {why}" for u, why in raw["old"]]
        old += ["", T["not_new_note"], "</details>"]
    if not new:
        return "\n".join(["NOTHING NEW", "", title, "", T["nothing_new"], *old]) + "\n"
    L = [title, "", (T["count_one"] if len(new) == 1 else T["count_many"].format(n=len(new))) + " " + T["quotes_line"]]
    if note(raw.get("left_out") or [], T):
        L += ["", note(raw["left_out"], T)]
    n = 0
    fmap = {f"{d}.F{i}": f for d, it in docs.items()
            for i, f in enumerate(raw["results"].get(it["url"], {}).get("findings", {}).get("items", []))}
    for sec in S["sections"]:
        mine = [it for it in plain if section_of([it]) == sec["id"]]
        if stories[sec["id"]] or mine:
            if sec["heading"]:
                L += ["", "## " + sec["heading"]]
            for story in stories[sec["id"]]:
                n += 1
                L += ["", f"### {n}. {_title(story['headline'])}", ""]
                for d in story["doc_ids"]:
                    L += [T["doc_line"].format(**_doc_fields(docs[d], T)), ""]
                for fid in story["key_findings"]:
                    L += [_quote_md(fmap[fid], T, docs[fid.rsplit(".F", 1)[0]]), ""]
            if mine:
                L += ["", "### " + T["also_new"], ""]
                L += [T["also_line"].format(**_doc_fields(it, T)) for it in mine]
        if sec["id"] == S["comments_after"] and raw.get("comments"):
            shown = raw["comments"][:S["comment_list_cap"]]
            L += ["", "## " + T["comments_heading"], ""]
            if len(shown) < len(raw["comments"]):
                L += [T["shown"].format(shown=len(shown), total=len(raw["comments"])), ""]
            L += [T["comment_line"].format(**c) for c in shown]
    if unread:
        L += ["", T["unread_heading"], ""]
        L += [T["unread_line"].format(title=_title(items[u]["title"]), url=u, why=why) for u, why in unread.items()]
    if raw.get("unchecked"):
        shown = raw["unchecked"][:S["unchecked_list_cap"]]
        L += ["", T["unchecked_heading"].format(n=len(raw["unchecked"])), ""]
        if len(shown) < len(raw["unchecked"]):
            L += [T["shown"].format(shown=len(shown), total=len(raw["unchecked"])), ""]
        L += [T["unchecked_line"].format(title=_title(u["title"]), url=u["url"]) for u in shown]
    L += old
    L += ["", "---", T["footer_models"].format(read_model=READ_MODEL, synth_model=SYNTH_MODEL,
                                               cost=f"{raw['cost_usd'] + syn['cost_usd']:.2f}")]
    problems = (raw.get("failures") or []) + (syn.get("problems") or [])
    if problems:
        L += ["", T["problems_heading"], ""] + [f"- {x}" for x in problems]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
def synthesis(S, raw: dict, reads: list[dict]) -> tuple[dict, dict, dict]:
    """The grouping call. -> (what is saved, doc_id -> item, finding_id -> finding)."""
    read_items = [it for it in reads if it["url"] in raw["results"]]
    _, docs, fmap = build_payload(S, read_items, raw["results"])
    if read_items:
        s = synthesize(S, make_client(), read_items, raw["results"], model=SYNTH_MODEL, effort=SYNTH_EFFORT)
        saved = {k: s[k] for k in ("stories", "routine", "problems", "cost_usd")}
    else:
        saved = {"stories": [], "routine": [], "problems": [], "cost_usd": 0.0}
    saved["doc_urls"] = {d: it["url"] for d, it in docs.items()}
    return saved, docs, fmap


def hold(S, today: str, why: str, raw: dict | None = None) -> int:
    print(f"HELD: {why}", file=sys.stderr)
    held = S.digests / "held"
    held.mkdir(parents=True, exist_ok=True)
    (held / f"{today}.json").write_text(json.dumps({**(raw or {}), "held": why}, indent=1, ensure_ascii=False),
                                        encoding="utf-8")
    return HELD_EXIT


def run(S, cap: float = 3.0, dry_run: bool = False, today: str | None = None) -> int:
    today = today or os.environ.get("DIGEST_DATE") or date.today().isoformat()
    date.fromisoformat(today)   # a malformed DIGEST_DATE fails here, before anything is written
    store = json.loads(S.store.read_text(encoding="utf-8"))
    errors_file, report_file = S.data / "collect_errors.json", S.data / "collect_report.json"
    errors = json.loads(errors_file.read_text()) if errors_file.exists() else []
    if errors:
        return hold(S, today, "sources could not be collected: "
                    + "; ".join(f"{e['source']}: {e['error']}" for e in errors))
    report = json.loads(report_file.read_text()) if report_file.exists() else {}
    unchecked = [{"url": u["url"], "title": u["title"]} for s in report.get("sources", []) for u in s["unchecked"]]

    items = pick_items(store)
    old = [(it, why) for it in items if (why := not_new_reason(it))]
    items = [it for it in items if it["url"] not in {o["url"] for o, _ in old}]
    out = S.digests / f"{today}.md"
    if not items and out.exists():
        print(f"{out.name} already exists and nothing is new; leaving it")
        return 0
    reads = [it for it in items if triage(it, S)[0] == "read"]
    print(f"{len(items)} new items: {len(reads)} to read, {len(items) - len(reads)} listed; {len(old)} old")

    T = S.text
    texts, unread, fetch_failed = {}, {}, []
    for it in reads:
        try:
            text = document_text(it)
        except Exception as e:  # listed in the digest, never silently dropped
            print(f"  couldn't fetch {it['url']}: {type(e).__name__}: {e}", file=sys.stderr)
            unread[it["url"]] = T["unread_fetch"]
            fetch_failed.append(it["url"])
            continue
        if len(text.split()) > S["max_read_words"]:
            unread[it["url"]] = T["unread_long"].format(words=f"{len(text.split()):,}")
            continue
        texts[it["url"]] = text
    if len(fetch_failed) * 2 > len(reads):
        return hold(S, today, f"{len(fetch_failed)} of {len(reads)} documents couldn't be fetched")

    raw = {"date": today, "new": [it["url"] for it in items], "old": [(it["url"], why) for it, why in old],
           "comments": open_comments(S, store, today), "unchecked": unchecked, "unread": unread, "results": {},
           "failures": [], "left_out": [], "claim_flags": [], "cost_usd": 0.0}
    by_url = {v["url"]: v for v in store.values()}
    client, cost = None, 0.0
    if texts:
        client = make_client()
        reqs = {}
        for i, it in enumerate([it for it in reads if it["url"] in texts]):
            reqs[f"read-{i}"] = (it, build_request(S, it, texts[it["url"]], own_summary(it, texts[it["url"]]),
                                                   READ_MODEL, READ_EFFORT))
        n_in = sum(count_input_tokens(client, q) for _, q in reqs.values())
        pin, pout = PRICES[READ_MODEL]
        est = (n_in * pin + len(reqs) * EST_OUTPUT_PER_REQUEST * pout) / 1e6 * 0.5
        print(f"{len(reqs)} requests, {n_in:,} input tokens; estimated batch cost ${est:.2f} (cap ${cap:.2f})")
        if dry_run:
            return 0
        if est > cap:
            return hold(S, today, f"estimated cost ${est:.2f} is over the ${cap:.2f} cap; nothing was sent. "
                                  "Raise the cap and rerun.", raw)
        batch = client.messages.batches.create(requests=[
            Request(custom_id=cid, params=MessageCreateParamsNonStreaming(**q)) for cid, (_, q) in reqs.items()])
        print("batch", batch.id, flush=True)
        poll(client, batch.id)
        broken, seen = [], set()
        for res in client.messages.batches.results(batch.id):
            it, _ = reqs[res.custom_id]
            seen.add(res.custom_id)
            if res.result.type != "succeeded":
                broken.append(f"request for {it['title']!r} {res.result.type}")
                continue
            if res.result.message.stop_reason == "refusal":
                unread[it["url"]] = T["unread_refused"]
                continue
            try:
                r = parse_message(res.result.message, READ_MODEL, batch=True)
                cost += r["cost_usd"]
                r["verification"] = check(texts[it["url"]], r["findings"]["items"])
                raw["results"][it["url"]] = r
            except Exception as e:
                broken.append(f"output for {it['title']!r} unusable: {type(e).__name__}: {e}")
        broken += [f"no result for {reqs[c][0]['title']!r}" for c in reqs if c not in seen]
        raw["cost_usd"] = round(cost, 4)
        if broken:
            return hold(S, today, "model reads failed: " + "; ".join(broken), raw)
    elif dry_run:
        return 0
    try:
        if raw["results"]:
            raw["left_out"], retry_cost = confirm(client, READ_MODEL, READ_EFFORT, raw["results"], texts, by_url)
            raw["cost_usd"] = round(cost + retry_cost, 4)
        syn, docs, _ = synthesis(S, raw, reads)
        if syn["stories"]:
            raw["claim_flags"], story_cost = check_stories(client, syn["stories"], docs, texts)
            syn["cost_usd"] = round(syn["cost_usd"] + story_cost, 4)
        for story in syn["stories"]:
            story["headline"] = with_effective_date(story["headline"], [docs[d] for d in story["doc_ids"]], today, T)
        raw["synthesis"] = syn
        md = render(S, raw, by_url)
    except Held as e:
        return hold(S, today, str(e), raw)
    except Exception as e:
        return hold(S, today, f"grouping or rendering failed: {type(e).__name__}: {e}", raw)

    S.digests.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    out.with_suffix(".json").write_text(json.dumps(raw, indent=1, ensure_ascii=False), encoding="utf-8")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for it in items + [o for o, _ in old]:
        store[it["url"]]["digested_at"] = now
    S.store.write_text(json.dumps(store, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(f"wrote {out}; cost ${raw['cost_usd'] + raw['synthesis']['cost_usd']:.2f}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True, choices=TOPICS)
    ap.add_argument("--cap", type=float, default=3.0, help="max estimated $ (batch prices) for the reads")
    ap.add_argument("--dry-run", action="store_true", help="count tokens and stop before the batch")
    ap.add_argument("--from-json", help="re-render a digest from its saved .json (no model calls, no fetching)")
    a = ap.parse_args(argv)
    S = Settings(a.topic)
    if a.from_json:
        path = Path(a.from_json)
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = {v["url"]: v for v in json.loads(S.store.read_text(encoding="utf-8")).values()}
        path.with_suffix(".md").write_text(render(S, raw, items), encoding="utf-8")
        print("re-rendered", path)
        return 0
    return run(S, a.cap, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
