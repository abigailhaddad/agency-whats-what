"""Independent audit of a digest: re-check every quote, page and number against the source.

Why a second pass: verify.py runs inside the pipeline on the text the pipeline fetched.
This re-fetches each source and extracts text a different way, so a bug in fetching or
extraction can't hide itself:

  Federal Register   the document's PDF, page by page (pdfminer), FR page = start_page + index
                     (the pipeline reads the raw-text endpoint)
  PDFs (CHCO etc.)   pdfminer (the pipeline uses pypdf)
  HTML (news)        all visible text on the page (the pipeline reads only <main>)

Quotes are matched on letters and digits only (case, spacing, hyphens, quote marks and line
breaks ignored), so this pass is looser than verify.py on formatting and cannot raise a false
alarm over whitespace.

Writes digests/<topic>/proof/<date>.md: per finding, our quote and page next to the source's own
text and a link. Usage: python src/audit.py --topic omb digests/omb/2026-12-14.json [--append-to digests/omb/2026-12-14.md]
Exit 1 if any quote disagrees, so the workflow step is visibly red.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re

import sys
from pathlib import Path

from bs4 import BeautifulSoup

import net
from net import BlockedPage, decode_emails, is_blocked
from settings import TOPICS, Settings
from verify import quote_variants

ROOT = Path(__file__).resolve().parent.parent


def get(url: str):
    return net.get(url)


def pdf_pages(content: bytes) -> list[str]:
    from pdfminer.high_level import extract_text
    import pdfminer.pdfpage as pp
    n = sum(1 for _ in pp.PDFPage.get_pages(io.BytesIO(content)))
    return [extract_text(io.BytesIO(content), page_numbers=[i]) for i in range(n)]


def source_pages(item: dict) -> tuple[dict[int, str], str]:
    """{page number: text}, and a label for how it was extracted. A bot-check page is an error, not a source."""
    if item.get("fr"):
        pages = pdf_pages(_pdf(item["pdf_url"]))
        return {item["start_page"] + i: t for i, t in enumerate(pages)}, "Federal Register PDF, pdfminer"
    r = get(item["url"])
    if item["url"].lower().split("?")[0].endswith(".pdf") or "pdf" in r.headers.get("content-type", ""):
        if not r.content.startswith(b"%PDF"):
            raise BlockedPage(f"{item['url']} did not return a PDF")
        return {i + 1: t for i, t in enumerate(pdf_pages(r.content))}, "PDF, pdfminer"
    text = decode_emails(BeautifulSoup(r.text, "html.parser")).get_text("\n")
    if is_blocked(text):
        raise BlockedPage(f"{item['url']} returned a bot-check or error page")
    return {1: text}, "HTML, whole page text"


def _pdf(url: str) -> bytes:
    content = get(url).content
    if not content.startswith(b"%PDF"):
        raise BlockedPage(f"{url} did not return a PDF")
    return content


def loose(s: str) -> tuple[str, list[int]]:
    """Letters and digits only, lowercased, plus each kept character's index in s.

    The section sign counts as the word it stands for: the Federal Register's text file
    writes "Sec." / "Secs." where its PDF prints "§" / "§§" (2026-11-16 FLTCIP notice)."""
    keep = []
    i = 0
    while i < len(s):
        if s.startswith("§§", i):
            keep += [(c, i) for c in "secs"]
            i += 2
            continue
        if s[i] == "§":
            keep += [(c, i) for c in "sec"]
        elif s[i].isalnum():
            keep.append((s[i].lower(), i))
        i += 1
    return "".join(c for c, _ in keep), [i for _, i in keep]


FR_FOOTER = re.compile(r"\n[ \t]*VerDate Sep<.*\Z", re.S)   # printer's slug and the vertical margin text after it
FR_HEADER = re.compile(r"^[ \t]*Federal\s+Register\s*/\s*Vol\.[^\n]*?(?:Rules\s+and\s+Regulations|Proposed\s+Rules|Notices)[ \t]*$", re.M)


def strip_page_number(t: str) -> str:
    """A page's text without its printed furniture: a bare page number line at its end or start, and the
    Federal Register's footer slug and running header (2026-12-03 FOIA rule, pp. 77767-8)."""
    t = FR_HEADER.sub("", FR_FOOTER.sub("\n", t))
    t = re.sub(r"\n[\s\x0c]*\d{1,5}[\s\x0c]*$", "\n", t)
    return re.sub(r"^[\s\x0c]*\d{1,5}[ \t]*\n", "", t)


class Source:
    def __init__(self, item: dict):
        self.item = item
        self.pages, self.how = source_pages(item)
        self.loose = {p: loose(t) for p, t in self.pages.items()}
        # For quotes that run across a page break: each page without a bare printed page number at its end
        # (a PDF footer, "The tooling \n\n2 \n\x0c") or its start (a header), so the join reads straight on.
        self.loose_join = {p: loose(strip_page_number(t))[0] for p, t in self.pages.items()}

    def find(self, quote: str, page: int | None):
        """-> (status, found_page, excerpt). status: ok | wrong_page | not_found | too_short"""
        for v in quote_variants(quote)[1:]:          # a page-break marker copied into the quote (see verify.py)
            if self.find(v, page)[0] in ("ok", "wrong_page"):
                return self.find(v, page)
        q, _ = loose(quote)
        if len(q) < 30:
            return "too_short", None, ""
        hits = [(p, lt.find(q)) for p, (lt, _) in self.loose.items()]
        hits = [(p, i) for p, i in hits if i >= 0]
        if not hits:
            # a quote that runs across a page break: join each page to the next
            nums = sorted(self.loose)
            for a, b in zip(nums, nums[1:]):
                for la, lb in ((self.loose[a][0], self.loose[b][0]), (self.loose_join[a], self.loose_join[b])):
                    i = (la + lb).find(q)
                    if i >= 0 and i < len(la):
                        hits = [(a, min(i, len(self.loose[a][0]) - 1))]
                        break
                if hits:
                    break
        if not hits:
            return "not_found", None, ""
        p, i = next(((p, i) for p, i in hits if p == page), hits[0])
        text, idx = self.pages[p], self.loose[p][1]
        a = max(0, idx[i] - 150)
        b = min(len(text), idx[min(i + len(q), len(idx)) - 1] + 150)
        excerpt = re.sub(r"\s+", " ", text[a:b]).strip()
        return ("ok" if p == page or page in (p, p + 1) else "wrong_page"), p, excerpt

def audit(raw: dict, items_by_url: dict, T: dict) -> tuple[str, dict]:
    L = ["# " + T["proof_title"], "", T["proof_intro"], ""]
    stats = dict(quotes=0, ok=0, wrong_page=0, not_found=0, too_short=0, errors=0)

    for url, res in raw["results"].items():
        item = items_by_url[url]
        L += ["", f"## [{item['title']}]({url})"]
        try:
            src = Source(item)
        except Exception as e:  # never silently skipped
            stats["errors"] += 1
            L.append(f"- ❌ could not re-fetch the source for audit: {type(e).__name__}: {e}")
            continue
        L.append(f"Source re-extracted as: {src.how}; {len(src.pages)} page(s).")
        for f in res["findings"]["items"]:
            status, found, excerpt = src.find(f["quote"], f["page"])
            stats["quotes"] += 1
            stats[status] += 1
            mark = {"ok": "✅", "too_short": "➖"}.get(status, "❌")
            L += [f"- {mark} cited p. {f['page']}; audit: {status}"
                  + (f" (found p. {found})" if found and found != f["page"] else ""),
                  f"  - ours: “{f['quote'].strip()}”",
                  f"  - source p. {found if found else '?'}: “{excerpt}”" if excerpt else "  - source: no match"]
    return "\n".join(L) + "\n", stats


def summary_line(s: dict, T: dict) -> str:
    bad = s["wrong_page"] + s["not_found"] + s["errors"]
    return (T["audit_line"].format(ok=s["ok"], quotes=s["quotes"])
            + (T["audit_bad"].format(n=bad) if bad else "")
            + (T["audit_short"].format(n=s["too_short"]) if s["too_short"] else "") + ".")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("digest_json")
    ap.add_argument("--topic", required=True, choices=TOPICS)
    ap.add_argument("--append-to")
    a = ap.parse_args()
    S = Settings(a.topic)
    path = Path(a.digest_json).resolve()
    raw = json.loads(path.read_text())
    if not raw["results"]:
        print("nothing to audit")
        return 0
    by_url = {v["url"]: v for v in json.loads(S.store.read_text()).values()}
    text, stats = audit(raw, by_url, S.text)
    line = summary_line(stats, S.text)
    out = path.parent / "proof" / (path.stem + ".md")
    out.parent.mkdir(exist_ok=True)
    out.write_text(f"{line}\n\n" + text, encoding="utf-8")
    print(line, f"\nproof: {out}", stats)
    if a.append_to:
        with open(Path(a.append_to).resolve(), "a", encoding="utf-8") as fh:
            repo = os.environ.get("GITHUB_REPOSITORY")   # absolute link so it works on the published site page
            link = (f"https://github.com/{repo}/blob/main/digests/{a.topic}/proof/{out.name}" if repo
                    else f"proof/{out.name}")
            fh.write(f"\n{line}{S.text['audit_proof'].format(name=out.name, link=link)}\n")
    return 1 if (stats["wrong_page"] or stats["not_found"] or stats["errors"]) else 0


if __name__ == "__main__":
    sys.exit(main())
