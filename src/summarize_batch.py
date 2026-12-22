#!/usr/bin/env python3
"""One checked sentence for every agency deviation file in the PDF text table, at the half-price batch rate.

    python src/summarize_batch.py --dir out/pdf_text --estimate      count the tokens and price it; sends nothing
    python src/summarize_batch.py --dir out/pdf_text --cap 12        run it, stopping before a round that could pass $12

Same prompt and checks as the weekly email (summarize.py). A sentence that fails a check goes into the next round with
what failed, up to ROUNDS. Everything is saved in DIR (batches.json, summaries.jsonl), so an interrupted run resumes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import summarize as sm  # noqa: E402
from pdf_text import load_published, merge, tracked  # noqa: E402
from read import PRICES  # noqa: E402

ROUNDS = 4
OUT_TOKENS = 260        # an answer's typical length, a little over the 175 measured on 2026-12-21
MAX_BATCH_BYTES = 200_000_000


def cost(tokens_in: int, tokens_out: int) -> float:
    pin, pout = PRICES[sm.MODEL]
    return (tokens_in * pin + tokens_out * pout) / 1e6 * 0.5


def text_hash(r: dict) -> str:
    return hashlib.sha256(r["text"].encode()).hexdigest()[:16]


def load(d: Path) -> list[dict]:
    log = d / "new.jsonl"
    new = [json.loads(x) for x in log.read_text(encoding="utf-8").split("\n") if x] if log.exists() else []
    replaced = {it["url"] for it in tracked(["acquisition"]) if it.get("replaced")}
    rows = [r for r in merge(load_published(), new) if r["source"] == "rfo_deviations"]
    return [{**r, "text": sm.memo_text(r["text"]), "id": r["sha256"][:40] + f"-{i}", "replaced": r["url"] in replaced} for i, r in enumerate(rows)]


def params(r: dict, problems: list[str] | None = None) -> dict:
    return sm.request(sm.deviation_headline(r["title"], r["replaced"]), [(r["title"], r["text"])], problems,
                      sm.DEVIATION_SYSTEM)


def estimate_tokens(reqs: list[dict], per_char: float) -> int:
    return int(sum(len(q["system"]) + len(q["messages"][0]["content"]) for q in reqs) * per_char)


def tokens_per_char(client, rows: list[dict], n: int = 25) -> float:
    """Measured with the free token counter on files spread across the length range."""
    rows = sorted(rows, key=lambda r: len(r["text"]))
    sample = rows[::max(1, len(rows) // n)]
    chars = tokens = 0
    for r in sample:
        q = params(r)
        tokens += client.messages.count_tokens(**{k: q[k] for k in ("model", "system", "messages", "output_config")}).input_tokens
        chars += len(q["system"]) + len(q["messages"][0]["content"])
    return tokens / chars


def judge(r: dict, ans: dict, tries: list) -> dict | None:
    """The finished record for this file, or None if it needs another try."""
    problems = sm.check(ans, r["text"], deviation=True) if ans["summary"] else []
    tries.append({**ans, "problems": problems})
    if problems:
        return None
    return {"status": "shown" if ans["summary"] else "empty", "summary": ans["summary"],
            "quotes": ans["quotes"] if ans["summary"] else []}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--cap", type=float, default=12.0)
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--only", help="a file of URLs, one per line: summarize just these")
    ap.add_argument("--estimate", action="store_true")
    a = ap.parse_args(argv)
    d = Path(a.dir)
    rows = {r["id"]: r for r in load(d)}
    if a.only:
        only = set(Path(a.only).read_text().split())
        rows = {i: r for i, r in rows.items() if r["url"] in only}
        if missing := only - {r["url"] for r in rows.values()}:
            raise SystemExit(f"not in the table: {sorted(missing)}")
    client = sm.make_client()
    per_char = tokens_per_char(client, list(rows.values()))
    first = estimate_tokens([params(r) for r in rows.values()], per_char)
    print(f"{len(rows)} deviation files, about {first:,} input tokens; first round ${cost(first, len(rows) * OUT_TOKENS):.2f} "
          "at batch prices, before retries", flush=True)
    if a.estimate:
        return 0

    state_file = d / "batches.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else []
    tries: dict[str, list] = {i: [] for i in rows}
    done: dict[str, dict] = {}
    spent = 0.0
    for rnd in range(a.rounds):
        left = [i for i in rows if i not in done]
        if not left:
            break
        if rnd < len(state):
            batches, sent = state[rnd]["batches"], state[rnd]["texts"]
        else:
            reqs = {i: params(rows[i], tries[i][-1]["problems"] if tries[i] else None) for i in left}
            est = cost(estimate_tokens(list(reqs.values()), per_char), len(reqs) * OUT_TOKENS)
            if spent + est > a.cap:
                print(f"STOPPED before round {rnd + 1}: ${spent:.2f} spent, the round could cost ${est:.2f}, cap ${a.cap:.2f}")
                break
            batches, chunk, size = [], [], 0
            for i, q in reqs.items():
                n = len(json.dumps(q))
                if chunk and size + n > MAX_BATCH_BYTES:
                    batches.append(client.messages.batches.create(requests=chunk).id)
                    chunk, size = [], 0
                chunk.append({"custom_id": i, "params": q})
                size += n
            batches.append(client.messages.batches.create(requests=chunk).id)
            sent = {i: text_hash(rows[i]) for i in reqs}
            state.append({"batches": batches, "texts": sent})
            state_file.write_text(json.dumps(state))
            print(f"round {rnd + 1}: {len(reqs)} files, estimated ${est:.2f}, {batches}", flush=True)
        for b in batches:
            while client.messages.batches.retrieve(b).processing_status != "ended":
                time.sleep(30)
            for res in client.messages.batches.results(b):
                i = res.custom_id
                if res.result.type == "succeeded":
                    spent += cost(res.result.message.usage.input_tokens, res.result.message.usage.output_tokens)
                if i in done or sent.get(i) != text_hash(rows[i]):
                    continue        # already settled, or the file's text has been extracted again since: ask again
                if res.result.type != "succeeded":
                    tries[i].append({"summary": "", "quotes": [], "problems": [], "error": res.result.type})
                    continue
                m = res.result.message
                try:
                    rec = judge(rows[i], sm.answer(m), tries[i])
                except Exception as e:   # a refusal, a cut-off answer, unreadable JSON: tried again, then reported
                    tries[i].append({"summary": "", "quotes": [], "problems": [], "error": f"{type(e).__name__}: {e}"})
                    continue
                if rec:
                    done[i] = rec
        print(f"after round {rnd + 1}: {len(done)} of {len(rows)} done, ${spent:.2f} spent", flush=True)

    with (d / "summaries.jsonl").open("w", encoding="utf-8") as f:
        for i, r in rows.items():
            rec = done.get(i, {"status": "failed", "summary": "", "quotes": []})
            f.write(json.dumps({"url": r["url"], "sha256": r["sha256"], "title": r["title"], **rec, "tries": tries[i]},
                               ensure_ascii=False) + "\n")
    print(Counter(done.get(i, {"status": "failed"})["status"] for i in rows), f"${spent:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
