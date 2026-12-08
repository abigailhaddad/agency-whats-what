"""List what each of a topic's sources publishes into data/<topic>/items.json.

One record per item, keyed by URL. `first_seen` is set once. The first successful run of a source is its baseline:
those items are never reported, except ones dated on or after the topic's `new_since`. Sources marked `watch` also
have each file's (or page's) content hashed, so a file replaced at the same address is reported again.

A source that fails, lists nothing, or lists far fewer than before is an error: it is written to
data/<topic>/collect_errors.json, the run exits 1, and weekly.py holds the digest.

Usage: python src/collect.py --topic omb [--only sap memos]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import net
from settings import TOPICS, Settings

DATE_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(\d{4})")
MAX_UNCHECKED_SHARE = 0.05   # more watched files than this unreadable in one source means the source is broken
SHRUNK_SHARE = 0.5           # a source listing under half of what it listed last time is treated as broken


def parse_date(text: str) -> str | None:
    m = DATE_RE.search(text or "")
    if not m:
        return None
    return datetime.strptime(" ".join(m.groups()), "%B %d %Y").date().isoformat()


def clean_url(base: str, href: str) -> str:
    """Absolute, no fragment, no cache-busting "cb=" parameter, safe to put inside a markdown link."""
    p = urlsplit(urljoin(base, href.strip()))
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != "cb"])
    path = quote(p.path, safe="/%:@!$&'*+,;=-._~")   # encodes spaces and parentheses
    return urlunsplit((p.scheme, p.netloc, path, query, ""))


def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def main_of(soup):
    return soup.find("main") or soup


# --------------------------------------------------------------------------- #
# Collectors: (source config, settings) -> list of {url, title, date, ...}
# --------------------------------------------------------------------------- #
def wh_files(src: dict, S: Settings) -> list[dict]:
    """whitehouse.gov/omb listing pages: each PDF in the page body. The date is the "(Month D, YYYY)" printed in the
    same paragraph or list item, when that block holds only this one file."""
    soup = net.get_page(src["url"])
    out: dict[str, dict] = {}
    for a in main_of(soup).find_all("a", href=True):
        url = clean_url(src["url"], a["href"])
        if "/wp-content/uploads/" not in url or not urlsplit(url).path.lower().endswith(".pdf"):
            continue
        title = one_line(a.get_text(" ", strip=True)).rstrip(",")
        if not title or url.endswith("/adobe.pdf"):   # the "get Adobe Reader here" link on the memoranda page
            continue
        block = a.find_parent(["p", "li", "tr"])
        d = None
        if block is not None and len({clean_url(src["url"], x["href"]) for x in block.find_all("a", href=True)}) == 1:
            d = parse_date(block.get_text(" ", strip=True))
        item = {"url": url, "title": src.get("title_prefix", "") + title, "date": d}
        if url not in out or len(item["title"]) > len(out[url]["title"]):
            out[url] = item
    return list(out.values())


def wh_news(src: dict, S: Settings) -> list[dict]:
    soup = net.get_page(src["url"])
    out = []
    for li in main_of(soup).select("li.wp-block-post"):
        a = li.select_one(".wp-block-post-title a[href]")
        if not a:
            continue
        t = li.find("time")
        out.append({"url": clean_url(src["url"], a["href"]), "title": one_line(a.get_text(" ", strip=True)),
                    "date": t["datetime"][:10] if t and t.get("datetime") else None})
    return out


FR_FIELDS = ["document_number", "type", "title", "publication_date", "comments_close_on", "effective_on", "page_length",
             "html_url", "raw_text_url", "pdf_url", "abstract", "start_page"]


def fr(src: dict, S: Settings) -> list[dict]:
    """The Federal Register API, one query per agency, merged by document number."""
    since = (date.today() - timedelta(days=src["lookback_days"])).isoformat()
    docs: dict[str, dict] = {}
    for agency in src["agencies"]:
        page, got = 1, 0
        while True:
            params = [("conditions[agencies][]", agency), ("conditions[publication_date][gte]", since),
                      ("per_page", "200"), ("page", str(page)), ("order", "newest")]
            params += [("fields[]", f) for f in FR_FIELDS]
            j = net.get("https://www.federalregister.gov/api/v1/documents.json", params=params).json()
            if "count" not in j:
                raise RuntimeError(f"Federal Register API gave no count for {agency}")
            for d in j.get("results", []):
                got += 1
                docs[d["document_number"]] = d
            if not j.get("next_page_url"):
                break
            page += 1
        if got != j["count"]:
            raise RuntimeError(f"Federal Register: got {got} documents for {agency} but the API count is {j['count']}")
    return [{"url": d["html_url"], "title": one_line(d["title"]), "date": d["publication_date"], "kind": d["type"],
             "fr": True, "doc_number": d["document_number"], "pages": d.get("page_length"),
             "start_page": d.get("start_page"), "comments_close": d.get("comments_close_on"),
             "effective": d.get("effective_on"), "abstract": d.get("abstract"),
             "raw_text_url": d.get("raw_text_url"), "pdf_url": d.get("pdf_url")} for d in docs.values()]


def rss(src: dict, S: Settings) -> list[dict]:
    r = net.get(src["url"])
    if net.is_blocked(r.text):
        raise net.BlockedPage(f"{src['url']} returned a bot-check or error page")
    root = ElementTree.fromstring(r.content)
    out = []
    for item in root.iter("item"):
        title = one_line(item.findtext("title"))
        link = (item.findtext("link") or "").strip()
        if not title or not link:
            continue
        pub = item.findtext("pubDate")
        d = parsedate_to_datetime(pub.strip()).date().isoformat() if pub else None
        url = clean_url(src["url"], link)
        if src.get("shared_link"):
            ident = (item.findtext("guid") or f"{d} {title}").strip()
            url += "#" + hashlib.sha1(ident.encode()).hexdigest()[:10]
        out.append({"url": url, "title": title, "date": d})
    return out


def _guide_cards(url: str) -> list[dict]:
    """The FAR part deviation guide: one card per FAR part with its model text page and agency deviation PDFs."""
    soup = net.get_page(url)
    cards = []
    for c in soup.select("div.far-card"):
        a = c.select_one(".far-title a[href]")
        if not a:
            continue
        label = one_line(a.get_text(" ", strip=True))
        m = re.match(r"Part\s+(\d+)\s*[-–—]\s*(.+)", label)
        if not m:
            raise RuntimeError(f"deviation guide: unreadable part heading {label!r}")
        meta = c.select_one(".far-meta")
        cards.append({"part": int(m[1]), "name": m[2].strip(), "url": clean_url(url, a["href"]),
                      "meta": one_line(meta.get_text(" ", strip=True)) if meta else "",
                      "links": [(one_line(x.get_text(" ", strip=True)), clean_url(url, x["href"]))
                                for x in c.select("details a[href]")]})
    return cards


def far_model(src: dict, S: Settings) -> list[dict]:
    out = []
    for c in _guide_cards(src["url"]):
        updated = re.findall(DATE_RE, c["meta"])
        d = max((datetime.strptime(" ".join(x), "%B %d %Y").date().isoformat() for x in updated), default=None)
        out.append({"url": c["url"], "title": S["titles"]["model_text"].format(part=c["part"], name=c["name"]),
                    "date": d, "far_parts": [c["part"]], "guide_dates": c["meta"]})
    return out


def part_list(parts: list[int]) -> str:
    parts = sorted(set(parts))
    return ", ".join(map(str, parts[:-1])) + (" and " if len(parts) > 1 else "") + str(parts[-1])


def far_deviations(src: dict, S: Settings) -> list[dict]:
    """One item per file: which agencies the guide names for it and under which FAR parts it is listed."""
    files: dict[str, dict] = {}
    for c in _guide_cards(src["url"]):
        for agency, url in c["links"]:
            if not urlsplit(url).path.lower().endswith(".pdf"):
                continue
            f = files.setdefault(url, {"url": url, "agencies": [], "far_parts": []})
            if agency and agency not in f["agencies"]:
                f["agencies"].append(agency)
            if c["part"] not in f["far_parts"]:
                f["far_parts"].append(c["part"])
    for f in files.values():
        f["title"] = S["titles"]["deviation"].format(agencies="; ".join(f["agencies"]), parts=part_list(f["far_parts"]))
        f["date"] = None
        if urlsplit(f["url"]).netloc != "www.acquisition.gov":
            f["no_check"] = "the guide links it on another host"
    return list(files.values())


def page_pdfs(src: dict, S: Settings) -> list[dict]:
    """Every PDF linked in the body of the listed pages. Title: the nearest heading above the link, then the link."""
    out: dict[str, dict] = {}
    for page in src["urls"]:
        soup = net.get_page(page)
        for a in main_of(soup).find_all("a", href=True):
            url = clean_url(page, a["href"])
            if not urlsplit(url).path.lower().endswith(".pdf") or url in out:
                continue
            head = a.find_previous(["h2", "h3", "h4", "h5"])
            head_text = one_line(head.get_text(" ", strip=True)) if head else ""
            link = one_line(a.get_text(" ", strip=True))
            name = urlsplit(url).path.rsplit("/", 1)[-1].replace("%20", " ")
            out[url] = {"url": url, "title": f"{head_text or link or name} ({name})", "date": None}
    return list(out.values())


def pages(src: dict, S: Settings) -> list[dict]:
    return [{"url": p["url"], "title": p["title"], "date": None} for p in src["pages"]]


def caac(src: dict, S: Settings) -> list[dict]:
    soup = net.get_page(src["url"])
    out = []
    for tr in main_of(soup).find_all("tr"):
        cells = tr.find_all("td")
        pdf = next((a["href"] for a in tr.find_all("a", href=True) if a["href"].lower().endswith(".pdf")), None)
        if len(cells) < 3 or not pdf:
            continue
        number, subject, when = (one_line(c.get_text(" ", strip=True)) for c in cells[:3])
        try:
            d = datetime.strptime(when, "%b %d, %Y").date().isoformat()
        except ValueError:
            d = None
        out.append({"url": clean_url(src["url"], pdf), "title": f"CAAC Letter {number}: {subject}", "date": d})
    return out


def gsa_policy(src: dict, S: Settings) -> list[dict]:
    """GSA's tables of acquisition letters and class deviations: date effective, number, subject."""
    soup = net.get_page(src["url"])
    out: dict[str, dict] = {}
    for tr in main_of(soup).find_all("tr"):
        cells = tr.find_all("td")
        if len(cells) < 3:
            continue
        a = cells[1].find("a", href=True)
        m = re.fullmatch(r"(\d{4})/(\d{2})/(\d{2})", one_line(cells[0].get_text(" ", strip=True)))
        if not a or not m:
            continue
        number = re.sub(r"\s*\[PDF[^\]]*\]", "", one_line(cells[1].get_text(" ", strip=True)))
        url = clean_url(src["url"], a["href"])
        out[url] = {"url": url, "title": f"{number}: {one_line(cells[2].get_text(' ', strip=True))}",
                    "date": "-".join(m.groups())}
    return list(out.values())


def gsa_news(src: dict, S: Settings) -> list[dict]:
    soup = net.get_page(src["url"])
    out = []
    for card in main_of(soup).select("article.news-release-thumbnail-card"):
        a = card.select_one("h3 a[href]")
        if not a:
            continue
        d = card.select_one(".news-release-thumbnail-card__date")
        out.append({"url": clean_url(src["url"], a["href"]), "title": one_line(a.get_text(" ", strip=True)),
                    "date": parse_date(d.get_text(" ", strip=True)) if d else None})
    return out


COLLECTORS = {f.__name__: f for f in (wh_files, wh_news, fr, rss, far_model, far_deviations, page_pdfs, pages, caac,
                                      gsa_policy, gsa_news)}


# --------------------------------------------------------------------------- #
# Content hashes
# --------------------------------------------------------------------------- #
def fingerprint(url: str, prev: dict) -> dict:
    """{sha256, etag, last_modified} of a file or web page. A conditional request first, when we have a hash already.
    Raises on a bot-check page or a .pdf that isn't a PDF: neither is ever hashed as the document."""
    is_pdf = urlsplit(url).path.lower().endswith(".pdf")
    headers = {}
    if prev.get("sha256") and is_pdf:
        if prev.get("etag"):
            headers["If-None-Match"] = prev["etag"]
        if prev.get("last_modified"):
            headers["If-Modified-Since"] = prev["last_modified"]
    r = net.get(url, headers=headers)
    if r.status_code == 304:
        return {k: prev.get(k) for k in ("sha256", "etag", "last_modified")}
    if is_pdf:
        if not r.content.startswith(b"%PDF"):
            raise net.BlockedPage(f"{url} did not return a PDF")
        body = r.content
    else:
        text = net.main_text(r.text)
        if net.is_blocked(text) or len(text.split()) < 30:
            raise net.BlockedPage(f"{url} did not return the page")
        body = re.sub(r"\s+", " ", text).encode()
    return {"sha256": hashlib.sha256(body).hexdigest(), "etag": r.headers.get("etag"),
            "last_modified": r.headers.get("last-modified")}


# --------------------------------------------------------------------------- #
def run_source(S: Settings, src: dict, store: dict, now: str, progress: bool = False) -> dict:
    """Collect one source into the store. -> its report. Raises when the source can't be trusted this week; the store
    is only changed once everything succeeded."""
    items = COLLECTORS[src["collector"]](src, S)
    listed = len(items)
    if listed < max(1, src.get("min_items", 1)):
        raise RuntimeError(f"only {listed} items listed (expected at least {src.get('min_items', 1)})")
    mine = [v for v in store.values() if v["source"] == src["id"]]
    first_run = not mine
    previous_run = max((v["last_seen"] for v in mine), default=None)
    previously = sum(1 for v in mine if v["last_seen"] == previous_run)
    excluded = 0
    if src.get("exclude_titles"):
        keep = [i for i in items if not re.search(src["exclude_titles"], i["title"], re.I)]
        excluded, items = len(items) - len(keep), keep
    if src.get("include_titles"):
        keep = [i for i in items if re.search(src["include_titles"], i["title"], re.I)]
        excluded, items = excluded + len(items) - len(keep), keep
    if previously and not src.get("lookback_days") and len(items) < previously * SHRUNK_SHARE:
        raise RuntimeError(f"{len(items)} items, under half of the {previously} listed last time")

    changes, unchecked, new, replaced = {}, [], 0, 0
    for n, it in enumerate(items, 1):
        url = it["url"]
        prev = store.get(url)
        if prev and prev["source"] != src["id"]:
            continue   # another source already tracks this address
        it = {**it, "source": src["id"], "kind": it.get("kind") or src["kind"], "last_seen": now,
              "first_seen": prev["first_seen"] if prev else now}
        section = src.get("section", S["sections"][0]["id"])
        if S.get("overhaul_titles") and re.search(S["overhaul_titles"], it["title"], re.I):
            section = "overhaul"
        it["section"] = section
        if prev is None:
            it["baseline"] = first_run and not ((it.get("date") or "") >= S["new_since"])
            new += not it["baseline"]
        record = {**(prev or {}), **it}
        if src.get("watch") and not it.get("no_check"):
            try:
                mark = fingerprint(url, prev or {})
            except Exception as e:   # listed in the report and the digest, never silently skipped
                unchecked.append({"url": url, "title": it["title"], "error": f"{type(e).__name__}: {e}"[:200]})
            else:
                # an item still waiting for its first digest stays "new"; only one already reported (or in the
                # baseline) is reported again as replaced
                waiting = prev and not prev.get("baseline") and not prev.get("digested_at")
                if prev and prev.get("sha256") and mark["sha256"] != prev["sha256"] and not waiting:
                    replaced += 1
                    record.update(replaced=True, replaced_at=now, baseline=False)
                    record.pop("digested_at", None)
                record.update(mark)
        elif it.get("no_check"):
            unchecked.append({"url": url, "title": it["title"], "error": it["no_check"]})
        changes[url] = record
        if progress and src.get("watch") and n % 100 == 0:
            print(f"  {src['id']}: {n}/{len(items)} checked", flush=True)
    failed = [u for u in unchecked if u["error"] != "the guide links it on another host"]
    if src.get("watch") and len(failed) > max(1, len(items) * MAX_UNCHECKED_SHARE):
        raise RuntimeError(f"{len(failed)} of {len(items)} files couldn't be checked, e.g. {failed[0]['error']}")
    store.update(changes)
    gone = sum(1 for v in mine if v["url"] not in changes) if not src.get("lookback_days") else 0
    return {"source": src["id"], "listed": listed, "kept": len(items), "excluded_by_title": excluded,
            "baseline_run": first_run, "new": new, "replaced": replaced, "no_longer_listed": gone,
            "unchecked": unchecked}


def save(path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def collect(S: Settings, only: list[str] | None = None, progress: bool = False) -> int:
    store = json.loads(S.store.read_text(encoding="utf-8")) if S.store.exists() else {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reports, errors = [], []
    for src in S["sources"]:
        if only and src["id"] not in only:
            continue
        try:
            rep = run_source(S, src, store, now, progress)
        except Exception as e:   # one bad source must not lose the others
            print(f"{src['id']}: FAILED ({type(e).__name__}: {e})", file=sys.stderr)
            errors.append({"source": src["id"], "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        reports.append(rep)
        save(S.store, store)   # a long run that dies keeps what it finished
        print(f"{src['id']}: {rep['listed']} listed, {rep['excluded_by_title']} excluded by title, "
              + (f"baseline, {rep['new']} dated since {S['new_since']}" if rep["baseline_run"] else
                 f"{rep['new']} new, {rep['replaced']} replaced, {rep['no_longer_listed']} no longer listed")
              + (f", {len(rep['unchecked'])} not checked for changes" if rep["unchecked"] else ""), flush=True)
    save(S.store, store)
    if only:   # a partial run must not clear what the last full run reported about the other sources
        last = S.data / "collect_report.json"
        before = json.loads(last.read_text(encoding="utf-8")) if last.exists() else {}
        reports += [r for r in before.get("sources", []) if r["source"] not in only]
        errors += [e for e in before.get("errors", []) if e["source"] not in only]
    save(S.data / "collect_report.json", {"run": now, "sources": reports, "errors": errors})
    save(S.data / "collect_errors.json", errors)
    print(f"{S.topic}: {len(store)} items stored; {len(errors)} source(s) failed")
    return 1 if errors else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True, choices=TOPICS)
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args(argv)
    return collect(Settings(a.topic), a.only, progress=True)


if __name__ == "__main__":
    sys.exit(main())
