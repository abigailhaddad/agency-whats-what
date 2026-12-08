"""The weekly run's hold rules and digest layout, with a stubbed model."""
import json
from pathlib import Path

import pytest

import helpers as h
import newsletter
import weekly

ROOT = Path(__file__).resolve().parent.parent
A, B, C = (h.item(f"https://x.gov/{x}", f"Letter {x.upper()}") for x in "abc")


def fetch_failing(*bad):
    def fetch(it):
        if it["url"] in bad:
            raise RuntimeError("HTTP 503")
        return h.TEXT
    return fetch


def run(monkeypatch, tmp_path, items, **kw):
    S = h.settings(tmp_path, items)
    h.fake_model(monkeypatch, **kw)
    return S, weekly.run(S, today=h.TODAY)


def md_of(S):
    return (S.digests / f"{h.TODAY}.md").read_text()


def test_one_unfetchable_document_is_listed_with_why_and_does_not_hold(monkeypatch, tmp_path):
    S, code = run(monkeypatch, tmp_path, [A, B, C], fetch=fetch_failing(B["url"]))
    assert code == 0
    assert "- [Letter B](https://x.gov/b): the document couldn't be fetched" in md_of(S)
    assert all(v["digested_at"] for v in h.stored(S).values())
    assert newsletter.problems(S, md_of(S), json.loads((S.digests / f"{h.TODAY}.json").read_text())) == []


@pytest.mark.parametrize("kw, items", [
    ({"fetch": fetch_failing(A["url"], B["url"])}, [A, B, C]),          # more than half unreadable
    ({"result_type": "errored"}, [A]),                                   # a model request failed
    ({"stop": "max_tokens"}, [A]),                                       # unusable output
    ({"tokens": 50_000_000}, [A]),                                       # over the cost cap
])
def test_real_breakage_holds_and_publishes_nothing(monkeypatch, tmp_path, kw, items):
    S, code = run(monkeypatch, tmp_path, items, **kw)
    assert code == weekly.HELD_EXIT
    assert not (S.digests / f"{h.TODAY}.md").exists() and (S.digests / "held" / f"{h.TODAY}.json").exists()
    assert not any(v.get("digested_at") for v in h.stored(S).values())


def test_a_source_that_was_not_collected_holds(monkeypatch, tmp_path):
    S = h.settings(tmp_path, [A])
    (S.data / "collect_errors.json").write_text(json.dumps([{"source": "caac", "error": "only 0 items"}]))
    h.fake_model(monkeypatch)
    assert weekly.run(S, today=h.TODAY) == weekly.HELD_EXIT


def test_a_refusal_is_listed_not_held(monkeypatch, tmp_path):
    S, code = run(monkeypatch, tmp_path, [A], stop="refusal")
    assert code == 0 and "the model declined to read it" in md_of(S)


def test_too_long_to_read_is_listed(monkeypatch, tmp_path):
    S, code = run(monkeypatch, tmp_path, [A], fetch=lambda it: "word " * 200_000)
    assert code == 0 and "too long to read (200,000 words)" in md_of(S)


def test_overhaul_comes_first_and_replaced_and_listed_items_are_not_read(monkeypatch, tmp_path):
    dev = h.item("https://x.gov/dev.pdf", "DOE: class deviation, FAR Part 9", source="rfo_deviations",
                 section="overhaul", date=None)
    swapped = h.item("https://x.gov/rfo.pdf", "Searchable RFO", source="rfo_documents", section="overhaul",
                     date=None, replaced=True, replaced_at="2026-12-13T00:00:00+00:00")
    rule = h.item("https://x.gov/rule", "Revolutionary FAR Overhaul Part 9", source="fr", section="overhaul", fr=True,
                  kind="Proposed Rule", comments_close="2027-01-11")
    S = h.settings(tmp_path, [A, dev, swapped, rule])
    sent = h.fake_model(monkeypatch)
    assert weekly.run(S, today=h.TODAY) == 0
    md = md_of(S)
    assert len(sent["ids"]) == 2                                       # the letter and the rule only
    assert (md.index("## FAR overhaul") < md.index("(Proposed Rule, 2026-12-10)") < md.index("## Open comment periods")
            < md.index("## Other acquisition items") < md.index("[Letter A]"))
    assert "(file replaced: GSA letter, first seen 2026-12-13)" in md
    assert "(closes 2027-01-11)" in md
    blocks = newsletter.parse(md, S)
    assert [b["heading"] for b in blocks] == ["FAR overhaul", "Open comment periods", "Other acquisition items"]
    assert len(blocks[0]["also"]) == 2 and len(blocks[0]["stories"]) == 1


def test_omb_has_no_section_headings_and_the_email_still_reads_it(monkeypatch, tmp_path):
    memo = h.item("https://x.gov/m.pdf", "M-27-02 A memo", source="memos", section="main", kind="OMB memorandum")
    S = h.settings(tmp_path, [memo], topic="omb")
    h.fake_model(monkeypatch)
    assert weekly.run(S, today=h.TODAY) == 0
    email = newsletter.build(S, h.TODAY, md_of(S))
    assert "[OMB memorandum, Dec 10](https://x.gov/m.pdf)" in email["body"]
    assert email["subject"].startswith("OMB what's what: ")


def test_nothing_new_is_marked_and_not_emailed(monkeypatch, tmp_path):
    S, code = run(monkeypatch, tmp_path, [dict(A, baseline=True)])
    assert code == 0 and md_of(S).startswith("NOTHING NEW") and newsletter.build(S, h.TODAY, md_of(S)) is None


def test_old_items_are_not_read(monkeypatch, tmp_path):
    S = h.settings(tmp_path, [dict(A, date="2019-01-01")])
    sent = h.fake_model(monkeypatch)
    weekly.run(S, today=h.TODAY)
    assert "ids" not in sent and "Not treated as new (1)" in md_of(S)


@pytest.mark.parametrize("topic", ["omb", "acquisition"])
def test_nothing_says_opm_for_these_topics(topic):
    import read
    import synthesize
    S = h.Settings(topic)
    it = {"url": "u", "title": "t", "kind": "k", "source": "fr", "date": "2026-12-10"}
    req = read.build_request(S, it, "text", "summary", "claude-sonnet-5-5", "high")
    payload, _, _ = synthesize.build_payload(S, [it], {"u": {"findings": {"plain_summary": "s", "items": []},
                                                             "verification": []}})
    words = " ".join([req["system"], req["messages"][0]["content"], payload, json.dumps(S.text), S["name"],
                      S["description"]])
    assert "OPM" not in words and "Office of Personnel" not in words and "{" not in req["system"]


def test_every_yaml_word_is_used():
    import yaml
    code = "".join(p.read_text() for p in (ROOT / "src").glob("*.py"))
    keys = yaml.safe_load((ROOT / "config" / "common.yaml").read_text())["text"]
    assert not [k for k in keys if f'"{k}"' not in code and f"'{k}'" not in code]


def test_files_that_cannot_be_checked_are_counted_and_the_cut_is_said(monkeypatch, tmp_path):
    S = h.settings(tmp_path, [A])
    (S.data / "collect_report.json").write_text(json.dumps({"sources": [{"unchecked": [
        {"url": f"https://x.gov/{i}.pdf", "title": f"Broken {i}", "error": "404"} for i in range(8)]}]}))
    h.fake_model(monkeypatch)
    assert weekly.run(S, today=h.TODAY) == 0
    md = md_of(S)
    assert "couldn't be checked for changes this week:** 8" in md and "5 of 8 shown." in md and "Broken 6" not in md
