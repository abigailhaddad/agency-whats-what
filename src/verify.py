"""Check each finding's quote against the document text and the cited page.

Normalizes only whitespace, line breaks, hyphens at line breaks, curly vs
straight quotes, and dash variants. Page = the last [[Page N]] marker before
the quote's position (a quote ending on the next page also counts).
Same logic as explore/verify_quotes.py, which was tested on a real quote, a
wrong page and a fabricated quote.
"""
from __future__ import annotations

import difflib
import re


def norm(s: str) -> str:
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    s = s.replace("``", '"').replace("''", '"')
    s = re.sub(r"[‐-―−]", "-", s)
    s = re.sub(r"-\s*\n\s*", "-", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"-\s+", "-", s)   # "3.8- percent" (model copied a line-break gap) == "3.8-percent"
    return s.strip()


class PagedText:
    def __init__(self, raw: str):
        pieces, pages, page = [], [], None
        for chunk in re.split(r"(\[\[Page \d+\]\])", raw):
            m = re.fullmatch(r"\[\[Page (\d+)\]\]", chunk)
            if m:
                page = int(m.group(1))
                continue
            n = norm(chunk)
            if n:
                pieces.append(n)
                pages.append(page)
        self.starts, off = [], 0
        for p in pieces:
            self.starts.append(off)
            off += len(p) + 1
        # Text before the first [[Page N]] marker is on page N-1 (FR raw text puts
        # the marker where a new page begins; the document starts on the page before).
        first = next((p for p in pages if p is not None), None)
        self.pages = [p if p is not None else (first - 1 if first else None) for p in pages]
        self.full = " ".join(pieces)

    def page_of(self, pos: int):
        i = max(k for k, s in enumerate(self.starts) if s <= pos)
        return self.pages[i]


_MARK = re.compile(r"\[\[Page \d+\]\]")


def quote_variants(q: str) -> list[str]:
    """The quote as given, then (only if the model copied a page-break marker into it, as it does when a quote
    runs across a page: "…The tooling [[Page 3]] 3 supports triage…") with the marker removed, and with the
    marker and the printed page number after it removed. Everything else must still match word for word."""
    out = [q]
    if _MARK.search(q):
        out += [norm(_MARK.sub(" ", q)), norm(re.sub(r"\[\[Page \d+\]\]\s*\d{1,5}\b", " ", q))]
    return list(dict.fromkeys(v for v in out if v))


_ROWS = re.compile(r"\d+\s*[-\u2013]\s*\d+\s+[A-Z]")
_LEADERS = re.compile(r"(?:\.\s?){5,}")


def _raw_span(raw_text: str, quote: str) -> str | None:
    """The document's own lines (line breaks intact) that the quote runs over, or None if it can't be located."""
    raw = _MARK.sub(" ", raw_text)
    for a, b in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2013", "-"), ("\u2014", "-")):
        raw = raw.replace(a, b)
    tokens = norm(_MARK.sub(" ", quote)).split()
    if not tokens:
        return None
    pattern = r"\s*".join(re.escape(t).replace("\\-", "-\\s*") for t in tokens)
    m = re.search(pattern, raw)
    if not m:
        return None
    start = raw.rfind("\n", 0, m.start()) + 1
    end = raw.find("\n", m.end())
    return raw[start:end if end >= 0 else len(raw)]


def looks_like_table(raw_text: str, quote: str) -> bool:
    """Table rows, flattened tables and contents pages. Models quote them as if they were prose."""
    q = norm(_MARK.sub(" ", quote))
    if len(_ROWS.findall(q)) >= 2 or q.count("|") >= 2 or _LEADERS.search(q):
        return True
    words_ = q.split()
    sentences = _sentence_ends(q)
    if len(words_) >= 8 and not sentences and sum(any(c.isdigit() for c in w) for w in words_) / len(words_) > 0.35:
        return True
    span = _raw_span(raw_text, quote)
    if span is None:
        return False
    lines = [x.strip() for x in span.split("\n") if x.strip()]
    columns = sum(1 for x in lines if len(re.findall(r"\S {3,}\S", x)) >= 2 or _LEADERS.search(x) or x.count("|") >= 2)
    if columns >= 2:
        return True
    short = sum(1 for x in lines if len(x.split()) <= 3)
    return len(lines) >= 4 and short / len(lines) >= 0.6 and not sentences


def check(raw_text: str, items: list[dict]) -> list[dict]:
    """Return one result per item: status in {ok, wrong_page, not_found, table} and detail.

    A verbatim quote found only on another page is corrected, not failed: the item's "page" is set to where
    the quote is (the cited page was the model's mistake; the quote itself checks out), status ok, and the
    detail records the correction. wrong_page is kept for callers that pass items without a page."""
    doc = PagedText(raw_text)
    out = []
    for it in items:
        q0 = norm(it.get("quote") or "")
        if not q0:
            out.append({"status": "not_found", "detail": "empty quote"})
            continue
        q = next((v for v in quote_variants(q0) if doc.full.find(v) >= 0), q0)
        pos = doc.full.find(q)
        if pos >= 0 and looks_like_table(raw_text, it["quote"]):
            out.append({"status": "table", "detail": "quoted from a table or contents list"})
            continue
        if pos >= 0:
            first = None
            while pos >= 0:   # the same passage can appear on two pages: right if ANY occurrence is on the cited page
                a, b = doc.page_of(pos), doc.page_of(pos + len(q) - 1)
                first = first or a
                if it.get("page") in (a, b):
                    out.append({"status": "ok"})
                    break
                pos = doc.full.find(q, pos + 1)
            else:
                if first is not None and it.get("page") is not None:
                    cited = it["page"]
                    it["page"] = first   # cite where the quote actually is
                    out.append({"status": "ok", "detail": f"page corrected: cited {cited}, found on {first}"})
                else:
                    out.append({"status": "wrong_page", "detail": f"cited {it.get('page')}, found on {first}"})
            continue
        best, step = 0.0, max(20, len(q) // 4)
        for s in range(0, max(1, len(doc.full) - len(q)), step):
            r = difflib.SequenceMatcher(None, q, doc.full[s:s + len(q)]).quick_ratio()
            if r > best:
                best, pos_best = r, s
        if best:
            best = difflib.SequenceMatcher(None, q, doc.full[pos_best:pos_best + len(q)]).ratio()
        out.append({"status": "not_found", "detail": f"closest passage similarity {best:.2f}"})
    return out


_END = re.compile(r"""[.!?]["')\]]*(?=\s+["'(\[\u2022]*[A-Z]|\s*$)""")
_ABBREV = re.compile(r"(?:\b(?:U\.S|U\.S\.C|C\.F\.R|Sec|Secs|Pub|No|Dr|Mr|Ms|Vol|Stat|e\.g|i\.e|etc|v)|\b[A-Z])$")
_HEADING = re.compile(r"^[ \t]*(?:(?:PART|SUBPART|Subpart|Section|SEC\.|Appendix|APPENDIX)\s+[\w.]+|[IVX]+\.\s+[A-Z]|[A-Z][A-Z0-9 ,&\-]{8,})[^.\n]*$", re.M)
MAX_EXTEND = 500   # characters added on either side; a table or list with no sentence end stays as quoted


def _sentence_ends(s: str) -> list[int]:
    return [m.end() for m in _END.finditer(s) if not (s[m.start()] == "." and _ABBREV.search(s[:m.start()]))]


def extend(raw_text: str, quote: str) -> str:
    """The quote grown to whole sentences from the document's own text, or unchanged if it already is one or no
    sentence boundary is near. Models stop quotes at page breaks and list separators ("...must be", "; and")."""
    full = PagedText(raw_text).full
    q = norm(quote)
    q = next((x for x in quote_variants(q) if x in full), None)
    if not q or looks_like_table(raw_text, quote):   # rows of a table: no sentences to complete
        return quote
    a = full.find(q)
    b = a + len(q)
    new_a, new_b = a, b
    if not re.search(r"""[.!?]["')\]]*$""", q):
        after = [e for e in _sentence_ends(full) if b < e <= b + MAX_EXTEND]
        if after:
            new_b = after[0]
    if q[:1].islower():
        window = full[max(0, a - MAX_EXTEND):a]
        marks = [m.end() for m in re.finditer("\u2022\\s*", window)] + _sentence_ends(window.rstrip())
        if marks:
            new_a = a - len(window) + max(marks)
    if (new_a, new_b) == (a, b):
        return quote
    # never run on into a table or past a heading into another section
    for added in (full[new_a:a], full[b:new_b]):
        if added.strip() and looks_like_table(raw_text, added.strip()):
            return quote
    whole = _raw_span(raw_text, full[new_a:new_b].strip()) or ""
    own = _raw_span(raw_text, q) or ""
    if any(_HEADING.match(line) and line not in own for line in whole.split("\n")):
        return quote
    return full[new_a:new_b].strip()
