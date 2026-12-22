"""What changed between the file an agency replaced and the new one, for memos that don't say (DoD's only say to use the
attached text). The earlier version's text comes from the Hugging Face table (pdf_text.py), which keeps every version.

Code finds the passages whose wording differs, by content and not by section number, so a renumbered rule is not
reported as one removed and one added. Claude writes one sentence from that list, quoting both versions. Code checks the
quotes, then a second call sees the closest passages in each version and tries to prove the sentence wrong."""
from __future__ import annotations

import difflib
import json
import re

import summarize as sm

MAX_CHANGE_CHARS = 120_000
NEAR = 8            # closest passages from the other version shown to the second call, per quote
REWORDED = 0.45     # closer than this is the same passage reworded; below it, removed or added

HEADER = re.compile(r"\d{1,3}|Page \d+ of \d+|\[\[Page \d+\]\]|(Attachment A\s?\d\s*)?DARS Tracking Number:.*|Attachment A\s?\d|"
                    r"Revolutionary Federal Acquisition Regulation \(FAR\) Overhaul.*|Defense FAR Supplement \(DFARS\).{0,20}Part \d+",
                    re.I)
SECTION = re.compile(r"(PGI )?(\d{1,3}\.\d[\d\-]*)\s+[A-Z“\"(]")
ITEM = re.compile(r"\((?:[a-z]{1,4}|[A-Z]{1,2}|\d{1,2})\)|[•●]")

WRITE = """You write one line in a weekly email about the Federal Acquisition Regulation (FAR) overhaul. An agency \
replaced a file, and you get the passages whose wording differs between the EARLIER file and the NEW one, found by a \
program. The program misses heavy rewrites: a passage marked ONLY IN EARLIER may reappear shortened or moved as ONLY IN \
NEW, so look for that before calling anything removed or added. In WORDS CHANGED, [-dropped-] and {+added+} words are \
marked; a small one (or/and, may/must, not, unless, a number) can change the rule. PGI is DoD's internal guidance, not regulation.

Return:
- summary: ONE sentence, at most 30 words, on the change that most alters what contracting staff or contractors must or \
may do. If a rule existed before in another form, say both what it was and what it is now; never write as if it were \
new. If it was absent before, say it is added; if it is gone, say it is removed. Say only what the rule was and is, not \
what follows from it (no "so", no "shortening"). Skip renumbering, style edits, shall/must swaps, cross-references, dates of signature and extraction noise. If \
nothing of substance differs, or you are not sure the meaning differs, return an empty string.
- earlier_quotes and new_quotes: passages copied EXACTLY (6 to 60 words each) that the sentence rests on, 1 or 2 from \
each version; leave one list empty only if the rule is absent from that version.

Use only these passages. No adjectives of your own judgment, no markdown, brackets or quotation marks in the sentence, \
and do not name the agency."""

DISPROVE = """You check one sentence about how a document changed between an EARLIER and a NEW version. You get the \
passages of each version closest to the ones the sentence rests on, picked by a program from the whole document, and how \
much of each quote it found anywhere in each version. If a rule is in none of a version's passages, treat it as absent \
from that version. Try to prove the sentence wrong: look in NEW for \
anything it calls removed, and in EARLIER for anything it calls added, new or changed. A sentence that presents a rule as \
new when the earlier version had it in some form is overstated. verdict: right, overstated or wrong."""


def _object(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_QUOTES = {"type": "array", "items": {"type": "string"}}
WRITE_SCHEMA = _object(summary={"type": "string"}, earlier_quotes=_QUOTES, new_quotes=_QUOTES)
VERDICT_SCHEMA = _object(why={"type": "string"}, verdict={"type": "string", "enum": ["right", "overstated", "wrong"]})


def words(text: str) -> list[str]:
    text = re.sub(r"-\s*\n\s*", "-", text.lower()).replace("’", "'")
    out = []
    for w in re.findall(r"[a-z0-9$%](?:[a-z0-9$%,.'\-]*[a-z0-9$%])?", text):
        w = {"shall": "must", "subpart": "part", "section": "part"}.get(w, w)
        if re.fullmatch(r"\d{1,3}\.\d[\d.\-]*", w):     # section numbers move
            w = "<ref>"
        out.append(w.replace("-", ""))
    return out


def grams(ws: list[str], n: int) -> set[tuple]:
    return {tuple(ws[i:i + n]) for i in range(max(1, len(ws) - n + 1))}


def body(text: str) -> list[str]:
    """The lines without page headers, footers and line numbers, so a moved page break is not a change."""
    lines = (x.strip() for x in text.replace("\uf8e7", "—").split("\n"))
    return [x for x in lines if x and not HEADER.fullmatch(x)]


def passages(text: str) -> list[dict]:
    """[{where, text, words}]: paragraphs and list items, without page furniture. `where` is the section heading."""
    out, where, cur = [], "", []

    def flush():
        if cur:
            ws = words("\n".join(cur))
            if len(ws) >= 5:
                out.append({"where": where, "text": re.sub(r"\s+", " ", " ".join(cur)).strip(), "words": ws})
            cur.clear()

    for line in body(text):
        if m := SECTION.match(line):
            flush()
            where = (m.group(1) or "") + m.group(2)
        elif ITEM.match(line) or (cur and re.search(r"[.:;—]$", cur[-1]) and re.match(r"[A-Z“]", line)):
            flush()
        cur.append(line)
    flush()
    return out


def nearest(ws: list[str], pool: list[dict], n: int = 1) -> list[tuple[float, dict]]:
    a = grams(ws, 2)
    scored = [(2 * len(a & b) / (len(a) + len(b)), p) for p in pool for b in [p.setdefault("pairs", grams(p["words"], 2))]]
    return sorted(scored, key=lambda x: -x[0])[:n]


def changes(earlier: str, new: str) -> list[dict]:
    """[{kind: reworded | only in earlier | only in new, earlier, new}] in document order."""
    A, B = passages(earlier), passages(new)
    # kept means every phrase is still there: "or" -> "and" changes a rule and is one word in fifty
    in_a, in_b = (grams(words("\n".join(body(t))), 4) for t in (earlier, new))

    def kept(p: dict, other: set) -> bool:
        return grams(p["words"], 4) <= other

    out, used = [], set()
    for p in A:
        if kept(p, in_b):
            continue
        best = nearest(p["words"], B)
        if best and best[0][0] >= REWORDED:
            used.add(id(best[0][1]))
            out.append({"kind": "reworded", "earlier": p, "new": best[0][1]})
        else:
            out.append({"kind": "only in earlier", "earlier": p})
    for p in B:
        if id(p) in used or kept(p, in_a):
            continue
        best = nearest(p["words"], A)
        out.append({"kind": "reworded", "earlier": best[0][1], "new": p} if best and best[0][0] >= REWORDED
                   else {"kind": "only in new", "new": p})
    return out


def marked(a: str, b: str) -> str:
    """The new wording with [-dropped-] and {+added+} words: one "or" that became "and" is easy to miss in two paragraphs."""
    a, b, out = a.split(), b.split(), []
    for op, i, j, k, m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out += a[i:j]
        else:
            out += ([f"[-{' '.join(a[i:j])}-]"] if j > i else []) + ([f"{{+{' '.join(b[k:m])}+}}"] if m > k else [])
    return " ".join(out)


def listing(found: list[dict]) -> str:
    lines = []
    for c in found:
        lines.append(c["kind"].upper())
        lines += [f"  {k.upper()} {c[k]['where']}: {c[k]['text']}" for k in ("earlier", "new") if k in c]
        if len(c) == 3:
            lines.append(f"  WORDS CHANGED: {marked(c['earlier']['text'], c['new']['text'])}")
    return "\n".join(lines)


def searched(quote: str, text: str) -> str:
    """How much of a quote's wording is anywhere in a version, for the second call: it sees only the closest passages."""
    g = grams(words(quote), 4)
    return f"{len(g & grams(words(chr(10).join(body(text))), 4)) / len(g):.0%}"


def _call(client, system: str, user: str, schema: dict) -> dict:
    msg = client.messages.create(model=sm.MODEL, max_tokens=sm.MAX_TOKENS, system=system,
                                 output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
                                 messages=[{"role": "user", "content": user}])
    if msg.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"comparison call ended with {msg.stop_reason}")
    return json.loads("".join(b.text for b in msg.content if b.type == "text"))


def problems(ans: dict, earlier: str, new: str) -> list[str]:
    flat = lambda t: re.sub(r"\W+", "", t).lower()
    out = [f"{k} not in that version: {q[:60]!r}" for k, text in (("earlier_quotes", earlier), ("new_quotes", new))
           for q in ans[k] if not flat(q) or flat(q) not in flat("\n".join(body(text)))]
    quotes = ans["earlier_quotes"] + ans["new_quotes"]
    if not quotes:
        out.append("no quotes")
    # Quotes were checked above, against the right version. Strength words (must, no, new) are left to the second call: a
    # sentence comparing two versions needs words that neither one uses.
    skip = ("quote not in the documents", "says '", "no quotes")
    for p in sm.check({"summary": ans["summary"], "quotes": quotes}, earlier + "\n" + new, deviation=True):
        word = p.removeprefix("judgment word: ")
        if not p.startswith(skip) and not (word != p and word.lower() in " ".join(quotes).lower()):
            out.append(p)
    return out


def compare(client, title: str, earlier: str, new: str, tries: int = 3) -> dict:
    """-> {status, summary, quotes, tries}. shown: a sentence that passed; same: no wording differs; empty: only
    differences without substance; failed_checks / too_long: no sentence."""
    found = changes(earlier, new)
    if not found:
        plain = [sorted(re.findall(r"\w+", " ".join(body(t)).lower())) for t in (earlier, new)]
        return {"status": "same" if plain[0] == plain[1] else "empty", "summary": ""}
    text = listing(found)
    if len(text) > MAX_CHANGE_CHARS:
        return {"status": "too_long", "summary": ""}
    A, B = passages(earlier), passages(new)
    log, note = [], ""
    for _ in range(tries):
        ans = _call(client, WRITE, f"{title}\n\n{text}{note}", WRITE_SCHEMA)
        if not ans["summary"].strip():
            return {"status": "empty", "summary": "", "tries": log + [ans]}
        bad = problems(ans, earlier, new)
        if not bad:
            quotes = ans["earlier_quotes"] + ans["new_quotes"] + [ans["summary"]]
            near = {k: "\n".join(dict.fromkeys(f"{p['where']}: {p['text']}" for q in quotes for _, p in nearest(words(q), pool, NEAR)))
                    for k, pool in (("EARLIER", A), ("NEW", B))}
            search = "\n".join(f"- {searched(q, earlier)} of its phrases are in EARLIER, {searched(q, new)} in NEW: {q}"
                               for q in ans["earlier_quotes"] + ans["new_quotes"])
            v = _call(client, DISPROVE, f"Sentence: {ans['summary']}\n\nWhole-document search for each quote:\n{search}\n\n"
                      + "\n\n".join(f"{k}\n{t}" for k, t in near.items()), VERDICT_SCHEMA)
            ans["verdict"] = v
            if v["verdict"] == "right":
                return {"status": "shown", "summary": ans["summary"].strip(), "tries": log,
                        "quotes": {"earlier": ans["earlier_quotes"], "new": ans["new_quotes"]}, "verdict": v}
            bad = [f"a checker called it {v['verdict']}: {v['why']}"]
        log.append({**ans, "problems": bad})
        note = "\n\nYour last answer failed these checks: " + "; ".join(bad) + ". Fix them, or choose another change."
    return {"status": "failed_checks", "summary": "", "tries": log}


def previous_versions():
    """-> f(url, current text): the text of the version before the current one, or None. Reads the table once."""
    import pdf_text
    rows: dict[str, list] = {}
    for r in pdf_text.load_published():
        rows.setdefault(r["url"], []).append(r)

    def previous(url: str, current: str) -> str | None:
        older = [r for r in rows.get(url, []) if r["text"].strip() != current.strip()]
        return max(older, key=lambda r: r["fetched_at"])["text"] if older else None
    return previous
