"""One test (or a few) for each of the ten failures found in the OPM digest on 2026-12-07."""
import json
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import helpers as h
import audit
import claims
import confirm
import fetch_text
import net
import newsletter
import verify
import weekly

REAL_SOURCE = audit.Source

topic_mail = pytest.importorskip("topic_mail")
ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"


def published(monkeypatch, tmp_path, items, **kw):
    S = h.settings(tmp_path, items)
    h.fake_model(monkeypatch, **kw)
    assert weekly.run(S, today=h.TODAY) == 0
    md = (S.digests / f"{h.TODAY}.md").read_text()
    raw = json.loads((S.digests / f"{h.TODAY}.json").read_text())
    return S, md, raw


# 1 -- no model prose except headlines; each headline checked, rewritten once, else the document's title
def test_lesson_01_digest_prints_no_model_prose_but_headlines(monkeypatch, tmp_path):
    _, md, _ = published(monkeypatch, tmp_path, [h.item("https://x.gov/a", "Letter A")])
    assert "GSA lets contracting officers use a new procedure" in md and h.QUOTE in md
    assert not [p for p in h.PROSE if p in md]


def test_lesson_01_unsupported_headline_is_rewritten_once_then_replaced_by_the_title(monkeypatch):
    rewrites = []
    monkeypatch.setattr(claims, "judge", lambda c, entries, docs: ({e["id"]: "overstated" for e in entries}, 0.0))
    monkeypatch.setattr(claims, "rewrite",
                        lambda c, e, d: (rewrites.append(e) or {"T": {"id": "T", "text": "Still must", "detail": ""}}, 0.0))
    stories = [{"headline": "Officers must use it", "takeaway": "x", "doc_ids": ["D0"]}]
    claims.check_stories(None, stories, {"D0": {"url": "u", "title": "Letter A"}}, {"u": "text"})
    assert stories[0]["headline"] == "Letter A" and len(rewrites) == 1


# 2 -- an unconfirmed quote is retried once, then left out and said so; hold only on breakage or over half
def test_lesson_02_unconfirmed_quote_is_left_out_and_the_digest_says_so(monkeypatch, tmp_path):
    items = [h.item("https://x.gov/a", "Letter A"), h.item("https://x.gov/b", "Letter B")]
    texts = {"https://x.gov/a": h.TEXT, "https://x.gov/b": "[[Page 1]]\n" + "Other words entirely here. " * 20}
    _, md, raw = published(monkeypatch, tmp_path, items, fetch=lambda it: texts[it["url"]])
    assert "1 passage left out" in md and "[Letter B](https://x.gov/b) (1)" in md and len(raw["left_out"]) == 1


def test_lesson_02_more_than_half_failing_holds_and_marks_nothing(monkeypatch, tmp_path):
    S = h.settings(tmp_path, [h.item("https://x.gov/a", "Letter A")])
    h.fake_model(monkeypatch, quote="A sentence that is nowhere in the document at all.")
    assert weekly.run(S, today=h.TODAY) == weekly.HELD_EXIT
    assert not (S.digests / f"{h.TODAY}.md").exists() and "digested_at" not in h.stored(S)["https://x.gov/a"]


# 3 -- whole sentences, never past a table; no quoting tables
TABLE = ("[[Page 1]]\nThe scoring tiers are listed below for each applicant.\nScore\nTier\nAction\n80 - 100\nTier 1\n"
         "Fund\n60 - 79\nTier 2\nFund if resources\nallow\nNEXT SECTION OF THE GUIDE\nBefore scoring, check eligibility.\n")


def test_lesson_03_a_flattened_table_is_rejected_as_a_quote():
    q = "Score Tier Action 80 - 100 Tier 1 Fund 60 - 79 Tier 2 Fund if resources allow"
    assert verify.check(TABLE, [{"quote": q, "page": 1}])[0]["status"] == "table"
    cells = "[[Page 1]]\nPart\nTitle\nStatus\nOwner\nFifteen\nNegotiation\nDraft\nCouncil\n"
    assert verify.check(cells, [{"quote": "Part Title Status Owner Fifteen Negotiation", "page": 1}])[0]["status"] == "table"
    contents = "[[Page 1]]\n1.101 Purpose of the system ........ 4\n1.102 Authority ........ 5\n"
    assert verify.looks_like_table(contents, "1.101 Purpose of the system ........ 4")


def test_lesson_03_ordinary_wrapped_prose_is_not_a_table():
    raw = ("[[Page 1]]\nThe contracting officer shall document the basis for the award decision in the contract\n"
           "file, including 3 of the 5 factors under FAR 15.305 and the price of $1,200,000.\n")
    assert verify.check(raw, [{"quote": "The contracting officer shall document the basis for the award decision in "
                                        "the contract file", "page": 1}])[0]["status"] == "ok"


def test_lesson_03_a_cut_sentence_is_completed_but_never_into_a_table_or_the_next_section():
    raw = ("[[Page 1]]\nOfficers may use the form when the value\nis below the threshold. Next.\n")
    assert verify.extend(raw, "Officers may use the form when the value").endswith("below the threshold.")
    q = "60 - 79 Tier 2 Fund if resources"
    assert verify.extend(TABLE, q) == q
    heading = "[[Page 1]]\nOfficers may use the form for orders and\nSUBPART OF THE NEXT RULE\nNothing here applies. End.\n"
    assert verify.extend(heading, "Officers may use the form for orders and") == "Officers may use the form for orders and"


def test_lesson_03_the_reader_is_told_not_to_quote_tables():
    import read
    assert "Never quote a table" in read.INSTRUCTIONS and "Do not quote a table" in confirm.RETRY


# 4 -- a change not yet in effect gives its date in the headline
def test_lesson_04_headline_gives_the_effective_date(monkeypatch, tmp_path):
    rule = h.item("https://x.gov/r", "A rule", source="fr", fr=True, effective="2027-01-05", comments_close=None)
    _, md, _ = published(monkeypatch, tmp_path, [rule], headline="GSA changes the procedure")
    assert "### 1. GSA changes the procedure (takes effect January 5, 2027)" in md


def test_lesson_04_no_suffix_when_given_or_already_in_effect():
    T = h.Settings("omb").text
    docs = [{"effective": "2027-01-05"}]
    assert weekly.with_effective_date("From Jan. 5, officers change", docs, h.TODAY, T) == "From Jan. 5, officers change"
    assert weekly.with_effective_date("Officers change", [{"effective": "2026-12-01"}], h.TODAY, T) == "Officers change"


# 5 -- bot-check and error pages served with status 200 are never documents, never cached; govinfo for FR
BLOCKS = ["error code: 525", "<h1>502 Bad Gateway</h1><p>cloudflare</p>",
          "<h2>Request Access</h2><p>Your request has been flagged as potentially automated. Complete the CAPTCHA.</p>",
          "<title>Just a moment...</title>", "Web server is down Error code 521"]
FR_ITEM = {"source": "fr", "fr": True, "url": "https://www.federalregister.gov/documents/2026/12/03/2026-1/x",
           "raw_text_url": "https://www.federalregister.gov/documents/full_text/text/2026/12/03/2026-1.txt"}
DOC = ("<html><body><pre>[Federal Register Volume 91]\n[[Page 7]]\n" + "More text of the rule follows here. " * 12
       + "\n[FR Doc. 2026-1 Filed]</pre></body></html>")


class R:
    def __init__(self, text):
        self.text, self.headers, self.content = text, {}, text.encode()


def serve(monkeypatch, tmp_path, pages):
    seen = []

    def get(url):
        seen.append(url)
        return R(pages["govinfo" if "govinfo" in url else "fr"])

    monkeypatch.setattr(fetch_text, "_get", get)
    monkeypatch.setattr(fetch_text, "CACHE", tmp_path)
    return seen


@pytest.mark.parametrize("page", BLOCKS)
def test_lesson_05_block_pages_are_not_documents(monkeypatch, tmp_path, page):
    assert net.is_blocked(BeautifulSoup(page, "html.parser").get_text(" "))
    serve(monkeypatch, tmp_path, {"fr": page, "govinfo": page})
    for it in (FR_ITEM, {"source": "gsa_news", "url": "https://x.gov/news"},
               {"source": "memos", "url": "https://x.gov/m.pdf"}):
        with pytest.raises((net.BlockedPage, ValueError)):
            fetch_text.document_text(it)
    assert not list(tmp_path.iterdir())


def test_lesson_05_federal_register_falls_back_to_govinfo(monkeypatch, tmp_path):
    seen = serve(monkeypatch, tmp_path, {"fr": BLOCKS[2], "govinfo": DOC})
    assert "text of the rule" in fetch_text.document_text(FR_ITEM)
    assert seen[1] == "https://www.govinfo.gov/content/pkg/FR-2026-12-03/html/2026-1.htm"


def test_lesson_05_a_long_document_mentioning_an_error_is_not_a_block_page():
    assert not net.is_blocked("The server returned 502 Bad Gateway during testing. " * 200)


# 6 -- masked emails decoded; Federal Register page-break headers and footers stripped
def test_lesson_06_masked_emails_are_decoded_in_web_text():
    addr, key = "farpolicy@gsa.gov", 0x2b
    hexed = bytes([key] + [b ^ key for b in addr.encode()]).hex()
    html = f'<main><p>Write to <a data-cfemail="{hexed}">[email&#160;protected]</a>.</p></main>'
    assert addr in net.main_text(html)


def test_lesson_06_fr_header_and_footer_are_stripped():
    end = "the time limits, GSA will \n\nVerDate Sep<11>2014  15:09 Dec 02, 2026 Jkt 271001 E:\\FR\\FM\\03DER1\n1\nS\n\x0c"
    start = "77768 \n\nFederal  Register / Vol.  91,  No.  231 / Thursday,  December  3,  2026 / Rules  and  Regulations \nnot consider it."
    joined = audit.loose(audit.strip_page_number(end))[0] + audit.loose(audit.strip_page_number(start))[0]
    assert "gsawillnotconsiderit" in joined


# 7 -- every quote confirmed on its page by a second extraction, with a proof file
def test_lesson_07_proof_file_and_a_failing_quote_fails_the_audit(monkeypatch, tmp_path):
    S, _, raw = published(monkeypatch, tmp_path, [h.item("https://x.gov/a.pdf", "Letter A")])
    monkeypatch.setattr(audit, "Source", REAL_SOURCE)   # the weekly run above stubbed it
    monkeypatch.setattr(audit, "source_pages", lambda it: ({1: h.QUOTE}, "PDF, pdfminer"))
    monkeypatch.setattr(audit, "Settings", lambda topic: S)
    path = S.digests / f"{h.TODAY}.json"
    monkeypatch.setattr("sys.argv", ["audit", str(path), "--topic", "acquisition", "--append-to", str(path.with_suffix(".md"))])
    assert audit.main() == 0
    proof = (S.digests / "proof" / f"{h.TODAY}.md").read_text()
    assert "1 of 1 quotes confirmed" in proof and h.QUOTE in proof
    assert "1 of 1 quotes confirmed" in path.with_suffix(".md").read_text()
    monkeypatch.setattr(audit, "source_pages", lambda it: ({1: "entirely different words on this page"}, "PDF"))
    assert audit.main() == 1


def test_lesson_07_the_audit_runs_before_the_commit():
    text = (WF / "weekly.yml").read_text()
    assert text.index("Independent audit") < text.index("Commit digest and state")
    assert "continue-on-error" not in text and "|| true" not in text


# 8 -- output is regenerated from saved data, never hand-edited; hold builds without publishing
def test_lesson_08_a_digest_regenerates_identically_from_its_saved_run(monkeypatch, tmp_path):
    S, md, raw = published(monkeypatch, tmp_path, [h.item("https://x.gov/a", "Letter A"),
                                                  h.item("https://x.gov/b", "A change log", source="fedramp_changelog")])
    assert weekly.render(S, raw, h.stored(S)) == md


def test_lesson_08_hold_input_builds_but_does_not_commit():
    for name in ("weekly-omb.yml", "weekly-acquisition.yml"):
        assert "hold:" in (WF / name).read_text()
    text = (WF / "weekly.yml").read_text()
    assert "!inputs.check_only && !inputs.hold" in text and "failure() || inputs.hold" in text
    before_commit = text.split("- name: Commit digest and state")[0]
    assert "inputs.hold" not in before_commit.split("- name: Collect")[1].split("- name: Keep the unpublished")[0]


# 9 -- email is separate from the site; sends only after a scheduled run with SEND_ENABLED; manual default dry-run
def test_lesson_09_email_cannot_stop_the_site_and_only_scheduled_runs_send():
    site, email = (WF / "site.yml").read_text(), (WF / "email.yml").read_text()
    assert "Weekly email" not in site and "newsletter" not in site.lower()
    for text in (site, email):
        assert "Weekly OMB what's what" in text and "Weekly FAR overhaul and acquisition rules" in text
    assert "workflow_run.event == 'schedule'" in email and "send-enabled: ${{ vars.SEND_ENABLED }}" in email
    assert "default: dry-run" in email and "default-mode: dry-run" in email
    for name in ("weekly-omb.yml", "weekly-acquisition.yml", "weekly.yml"):
        assert "newsletter" not in (WF / name).read_text() and "BUTTONDOWN" not in (WF / name).read_text()


# 10 -- "N of M shown"; emails stand alone; no dates in subjects; no quotes in emails; topic-mail's footer
def test_lesson_10_email_rules(monkeypatch, tmp_path):
    items = [h.item("https://x.gov/a", "Letter A")] + [
        h.item(f"https://x.gov/f{i}.pdf", f"DOE: class deviation {i}", source="rfo_deviations", section="overhaul",
               date=None) for i in range(40)]
    items += [h.item(f"https://x.gov/r{i}", f"Proposed rule {i}", source="fr", fr=True, kind="Proposed Rule",
                     baseline=True, comments_close="2027-01-04") for i in range(25)]
    S, md, raw = published(monkeypatch, tmp_path, items, headline="GSA delays the change to January 5")
    assert "20 of 25 shown." in md
    e = newsletter.build(S, h.TODAY, md)
    assert "15 of 40 shown." in e["body"] and "15 of 25 shown." in e["body"]
    assert h.QUOTE not in e["body"] and "“" not in e["body"]
    assert not newsletter.DATE_IN_TEXT.search(e["subject"])
    assert e["body"].rstrip().endswith(topic_mail.footer(S["how"], S["repo"], claude=True))
    assert e["body"].index("## FAR overhaul") < e["body"].index("## Other acquisition items")
    assert not topic_mail.checks.list_problems(e["body"])
    assert newsletter.build(S, h.TODAY, md) == e      # nothing depends on an earlier send
    assert newsletter.problems(S, md, raw) == []


def test_lesson_10_a_story_with_many_documents_says_how_many_are_shown(tmp_path):
    S = h.Settings("acquisition")
    docs = "\n\n".join(f"[Doc {i}](https://x.gov/{i}) (Rule, 2026-12-10)" for i in range(9))
    md = f"# t\n\n## FAR overhaul\n\n### 1. Council proposes changes\n\n{docs}\n"
    assert "6 of 9 shown." in newsletter.build(S, h.TODAY, md)["body"]


def test_lesson_10_main_passes_problems_to_topic_mail_so_a_send_is_held(monkeypatch, tmp_path):
    S, md, raw = published(monkeypatch, tmp_path, [h.item("https://x.gov/a", "Letter A")])
    raw["failures"] = ["a model call failed"]
    (S.digests / f"{h.TODAY}.json").write_text(json.dumps(raw))
    seen = {}

    def send(topic, subject, body, **kw):
        seen.update(topic=topic, mode=kw["mode"], problems=list(kw["llm"].problems))
        return "stub: nothing sent"
    monkeypatch.setattr(topic_mail, "send", send)    # never reaches Buttondown
    monkeypatch.setattr(newsletter, "Settings", lambda topic: S)
    monkeypatch.setattr(newsletter, "full_text", lambda url: 1 / 0)     # with a key set, it retried x.gov for 50 seconds
    assert newsletter.main(["--topic", "acquisition", h.TODAY]) == 0
    assert seen["mode"] == "dry-run" and seen["topic"] == "FAR overhaul and acquisition rules" and seen["problems"]


def test_lesson_10_subject_never_borrows_a_lower_items_headline(tmp_path):
    S = h.Settings("acquisition", tmp_path)
    doc = "[T](https://example.gov/a) (FedRAMP notice, 2026-12-01)"
    md = "\n".join(["# t", "", "## Other acquisition items", "", "### 1. Applications stop June 11, 2027", "", doc,
                    "", "### 2. GSA seeks partners", "", doc, ""])
    assert newsletter.build(S, "2026-12-14", md)["subject"] == S.text["email_subject_plain"].format(name=S["name"])
