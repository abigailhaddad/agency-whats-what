"""Collectors and the run loop, on small copies of the real page structures."""
import json

import pytest
import requests
from bs4 import BeautifulSoup

import helpers as h
import collect
import net

GUIDE = """<main><div class="content-card far-card"><div class="far-header"><h3 class="far-title">
<a href="/far-overhaul/far-part-deviation-guide/far-overhaul-part-9">Part 9 - Contractor Qualifications</a></h3>
<div class="far-meta"><span>Issuance Date: August 21, 2025</span><span>UPDATE: November 17, 2026</span></div></div>
<details><ul><li><a href="/sites/default/files/page_file_uploads/SEC_Part-9and42.pdf">Securities and Exchange Commission (SEC)</a></li>
<li><a href="https://login.staging.acquisition.gov/x/Y.pdf">Odd link</a></li></ul></details></div>
<div class="content-card far-card"><div class="far-header"><h3 class="far-title">
<a href="/far-overhaul/far-part-deviation-guide/far-overhaul-part-42">Part 42 - Contract Administration</a></h3></div>
<details><ul><li><a href="/sites/default/files/page_file_uploads/SEC_Part-9and42.pdf">Securities and Exchange Commission (SEC)</a></li></ul></details></div></main>"""


def page(html):
    return lambda url, **kw: BeautifulSoup(html, "html.parser")


def test_deviation_files_say_which_agency_and_which_parts(monkeypatch):
    monkeypatch.setattr(net, "get_page", page(GUIDE))
    S = h.Settings("acquisition")
    files = {f["url"].rsplit("/", 1)[-1]: f for f in collect.far_deviations(S.source("rfo_deviations"), S)}
    sec = files["SEC_Part-9and42.pdf"]
    assert sec["far_parts"] == [9, 42] and sec["title"] == "Securities and Exchange Commission (SEC): class deviation, FAR Part 9 and 42"
    assert files["Y.pdf"]["no_check"]
    model = collect.far_model(S.source("rfo_model"), S)
    assert [m["date"] for m in model] == ["2026-11-17", None] and "FAR Part 9" in model[0]["title"]


def test_whitehouse_list_takes_the_date_only_from_a_single_file_block(monkeypatch):
    monkeypatch.setattr(net, "get_page", page(
        '<main><p><a href="https://www.whitehouse.gov/wp-content/uploads/2026/12/SAP (a).pdf?cb=9">H.R. 1</a> (December 4, 2026)</p>'
        '<p><a href="/wp-content/uploads/a.pdf">A</a> <a href="/wp-content/uploads/b.pdf">B</a> (May 1, 2026)</p>'
        '<p><a href="nothing@nowhere.not">x</a></p></main>'))
    got = collect.wh_files({"url": "https://www.whitehouse.gov/omb/x/"}, h.Settings("omb"))
    assert [i["date"] for i in got] == ["2026-12-04", None, None]
    assert got[0]["url"] == "https://www.whitehouse.gov/wp-content/uploads/2026/12/SAP%20%28a%29.pdf"


def make(tmp_path, monkeypatch, listing, source=None, marks=None):
    S = h.Settings("omb", tmp_path)
    src = {"id": "memos", "collector": "fake", "kind": "OMB memorandum", "watch": True, "read": True, "min_items": 1,
           **(source or {})}
    S["sources"] = [src]
    monkeypatch.setitem(collect.COLLECTORS, "fake", lambda s, S: [dict(i) for i in listing])
    monkeypatch.setattr(collect, "fingerprint", lambda url, prev: {"sha256": (marks or {}).get(url, "v1")})
    return S


def entry(n, d=None, title=None):
    return {"url": f"https://x.gov/{n}.pdf", "title": title or f"Memo {n}", "date": d}


def test_first_run_is_a_baseline_except_items_dated_since_new_since(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(1, "2026-12-02"), entry(2, "2026-11-01"), entry(3)])
    assert collect.collect(S) == 0
    assert [v["baseline"] for v in h.stored(S).values()] == [False, True, True]


def test_later_runs_report_new_items_and_files_replaced_at_the_same_address(monkeypatch, tmp_path):
    marks = {}
    S = make(tmp_path, monkeypatch, [entry(1), entry(2)], marks=marks)
    collect.collect(S)
    marks["https://x.gov/1.pdf"] = "v2"
    listing = [entry(1), entry(2), entry(3)]
    monkeypatch.setitem(collect.COLLECTORS, "fake", lambda s, S: [dict(i) for i in listing])
    collect.collect(S)
    got = h.stored(S)
    assert got["https://x.gov/1.pdf"]["replaced"] and not got["https://x.gov/1.pdf"]["baseline"]
    assert got["https://x.gov/2.pdf"]["baseline"] and not got["https://x.gov/3.pdf"]["baseline"]
    marks["https://x.gov/3.pdf"] = "v2"        # still waiting for its first digest: stays "new", not "replaced"
    collect.collect(S)
    assert not h.stored(S)["https://x.gov/3.pdf"].get("replaced")


@pytest.mark.parametrize("listing, why", [([], "only 0 items"), ([entry(1)], "only 1 items")])
def test_nothing_or_too_little_listed_is_an_error(monkeypatch, tmp_path, listing, why):
    S = make(tmp_path, monkeypatch, listing, source={"min_items": 2})
    assert collect.collect(S) == 1
    assert why in json.loads((S.data / "collect_errors.json").read_text())[0]["error"]


def test_a_listing_that_shrinks_by_half_is_an_error_and_changes_nothing(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(i) for i in range(10)])
    collect.collect(S)
    before = h.stored(S)
    monkeypatch.setitem(collect.COLLECTORS, "fake", lambda s, S: [entry(1)])
    assert collect.collect(S) == 1 and h.stored(S) == before


def test_one_failing_source_is_recorded_and_the_others_are_stored(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(1)])

    def boom(s, S):
        raise requests.HTTPError("403 Client Error: Forbidden")
    monkeypatch.setitem(collect.COLLECTORS, "boom", boom)
    S["sources"] = S["sources"] + [{"id": "news", "collector": "boom", "kind": "x"}]
    assert collect.collect(S) == 1
    assert h.stored(S) and json.loads((S.data / "collect_errors.json").read_text())[0]["source"] == "news"


def test_a_partial_run_does_not_clear_another_sources_failure(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(1)])
    (S.data).mkdir(parents=True)
    (S.data / "collect_report.json").write_text(json.dumps({"sources": [], "errors": [{"source": "news", "error": "x"}]}))
    assert collect.collect(S, only=["memos"]) == 1
    assert json.loads((S.data / "collect_errors.json").read_text())[0]["source"] == "news"


def test_titles_excluded_by_rule_are_counted(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(1, title="Information Collection; X"), entry(2)],
             source={"exclude_titles": "information collection", "watch": False})
    collect.collect(S)
    assert json.loads((S.data / "collect_report.json").read_text())["sources"][0]["excluded_by_title"] == 1


def test_a_few_unreadable_files_are_listed_many_fail_the_source(monkeypatch, tmp_path):
    S = make(tmp_path, monkeypatch, [entry(i) for i in range(40)])
    bad = {"https://x.gov/1.pdf"}

    def mark(url, prev):
        if url in bad:
            raise net.BlockedPage("not a PDF")
        return {"sha256": "v1"}
    monkeypatch.setattr(collect, "fingerprint", mark)
    assert collect.collect(S) == 0
    assert len(json.loads((S.data / "collect_report.json").read_text())["sources"][0]["unchecked"]) == 1
    bad |= {f"https://x.gov/{i}.pdf" for i in range(10)}
    assert collect.collect(S) == 1


class Resp:
    def __init__(self, status=200, content=b"", text="", headers=None):
        self.status_code, self.content, self.text, self.headers = status, content, text, headers or {}


def test_fingerprint_never_hashes_a_block_page_as_a_file(monkeypatch):
    monkeypatch.setattr(net, "get", lambda url, **kw: Resp(content=b"error code: 525", text="error code: 525"))
    for url in ("https://x.gov/a.pdf", "https://x.gov/page"):
        with pytest.raises(net.BlockedPage):
            collect.fingerprint(url, {})


def test_fingerprint_uses_a_conditional_request_and_keeps_the_hash_on_304(monkeypatch):
    seen = {}

    def get(url, headers=None, **kw):
        seen.update(headers)
        return Resp(status=304)
    monkeypatch.setattr(net, "get", get)
    prev = {"sha256": "abc", "etag": '"1"', "last_modified": "yesterday"}
    assert collect.fingerprint("https://x.gov/a.pdf", prev)["sha256"] == "abc"
    assert seen == {"If-None-Match": '"1"', "If-Modified-Since": "yesterday"}


def test_a_403_is_not_retried_or_worked_around(monkeypatch):
    calls = []

    class Forbidden:
        status_code = 403

        def raise_for_status(self):
            raise requests.HTTPError("403")
    monkeypatch.setattr(net.requests, "get", lambda url, **kw: calls.append(kw) or Forbidden())
    with pytest.raises(requests.HTTPError):
        net.get("https://x.gov/")
    assert len(calls) == 1 and calls[0]["headers"] == net.UA
    assert "abigail" not in net.UA["User-Agent"].lower() and "@" not in net.UA["User-Agent"]


def test_changelog_entries_sharing_one_link_stay_separate(monkeypatch):
    feed = ("<rss><channel>" + "".join(
        f"<item><title>Entry {i}</title><link>https://x.gov/changelog</link><guid>g{i}</guid>"
        "<pubDate>Thu, 03 Dec 2026 00:00:00 GMT</pubDate></item>" for i in range(2)) + "</channel></rss>")
    monkeypatch.setattr(net, "get", lambda url, **kw: Resp(content=feed.encode(), text=feed))
    got = collect.rss({"url": "https://x.gov/rss.xml", "shared_link": True}, h.Settings("acquisition"))
    assert len({i["url"] for i in got}) == 2 and got[0]["date"] == "2026-12-03"


@pytest.mark.parametrize("topic", ["omb", "acquisition"])
def test_every_configured_source_has_a_collector(topic):
    S = h.Settings(topic)
    assert all(s["collector"] in collect.COLLECTORS and s.get("min_items") for s in S["sources"])
