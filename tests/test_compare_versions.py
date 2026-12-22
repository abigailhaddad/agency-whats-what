"""A replaced file whose memo doesn't say what changed is compared with the version before it (2026-12-22: DoD's memos
only say 'use the attached text', and rules it already had were summarized as new)."""
import json
from types import SimpleNamespace as NS

import compare_versions as cv
import helpers as h
import newsletter
import summarize
from test_deviation_list import REPLACED, digest
from test_summarize import FakeLLM

RULE = "(a) The head of the agency must not award a multiyear contract that exceeds $900 million unless a law specifically allows it."
AUCTION = "(b) Contracting officers must not use reverse auctions to buy personal protective equipment for deployed forces."
HEAD = "[[Page 1]]\nUse the attached text.\n[[Page 3]]\nAttachment A1 \nDARS Tracking Number: 2026-O0027 \nPage 1 of 2 \n217.170 Multiyear contracts.\n"
OLD = HEAD + RULE + "\n" + AUCTION


def kinds(new):
    return [c["kind"] for c in cv.changes(OLD, new)]


def test_moved_page_breaks_and_renumbering_are_not_changes():
    broken = RULE.replace("contract that", "contract \n[[Page 4]]\nAttachment A1 \nDARS Tracking Number: 2026-O0027 \nPage 2 of 2 \n12\nthat")
    assert kinds(HEAD.replace("217.170", "217.103-170") + broken + "\n" + AUCTION) == []
    assert kinds(HEAD + AUCTION + "\n" + RULE.replace("must", "shall")) == []


def test_a_changed_amount_a_removed_rule_and_an_added_rule_are_found():
    assert kinds(OLD.replace("$900", "$500")) == ["reworded"]
    assert kinds(HEAD + RULE) == ["only in earlier"]
    assert kinds(OLD + "\n(c) Obtain approval from the senior procurement executive before extending any task order.") == ["only in new"]


def test_identical_text_has_no_differences_and_one_changed_word_is_marked():
    hyphen = HEAD + "(a) For a cost-\nreimbursement contract, follow the step-\nby-step procedures of the agency before any award."
    assert cv.changes(hyphen, hyphen) == []
    either = HEAD + "(a) If the invitation allowed fewer than 30 days, or drew only one bid, cancel it and resolicit the requirement."
    assert "[-or-] {+and+}" in cv.listing(cv.changes(either, either.replace("days, or", "days, and")))
    long = either.replace("requirement.", "requirement " + " ".join(f"under rule {i} of the agency" for i in range(30)) + ".")
    assert len(cv.changes(long, long.replace("days, or", "days, and"))) == 1


def test_only_identical_wording_is_called_the_same():
    assert cv.compare(None, "x", OLD, OLD.replace("[[Page 3]]", "[[Page 4]]"))["status"] == "same"
    assert cv.compare(None, "x", OLD, OLD.replace("must", "shall"))["status"] == "empty"
    assert cv.compare(None, "x", OLD, OLD + "\nShort new line")["status"] == "empty"


class Client:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []
        self.messages = NS(create=self.create)

    def create(self, **q):
        self.asked.append(q)
        return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(self.answers.pop(0)))])


GOOD = {"summary": "The limit for a multiyear contract without a specific law drops from $900 million to $500 million.",
        "earlier_quotes": [RULE], "new_quotes": [RULE.replace("$900", "$500")]}
YES, NO = {"why": "", "verdict": "right"}, {"why": "the earlier file had it", "verdict": "overstated"}


def test_a_sentence_needs_quotes_from_each_version_and_a_second_opinion():
    new = OLD.replace("$900", "$500")
    assert cv.compare(Client(GOOD, YES), "DoD", OLD, new)["summary"] == GOOD["summary"]
    swapped = {**GOOD, "earlier_quotes": GOOD["new_quotes"], "new_quotes": GOOD["earlier_quotes"]}
    assert cv.compare(Client(swapped, swapped, swapped), "DoD", OLD, new)["status"] == "failed_checks"
    c = Client(GOOD, NO, GOOD, NO, GOOD, NO)
    assert cv.compare(c, "DoD", OLD, new)["status"] == "failed_checks"
    assert "the earlier file had it" in c.asked[2]["messages"][0]["content"]


def run(monkeypatch, new, memo, earlier, *answers, replaced=True):
    monkeypatch.setattr(summarize, "ask", lambda *a, **k: memo)
    f = {"title": "DoD: class deviation, FAR Part 17", "url": "u", "replaced": replaced}
    llm = FakeLLM()
    out, _ = summarize.summarize_deviations([f], llm, lambda u: new, client=Client(*answers), previous=lambda: lambda u, t: earlier)
    assert not llm.failures
    return out["u"]


def test_which_files_are_compared(monkeypatch):
    empty, new = {"summary": "", "quotes": []}, OLD.replace("$900", "$500")
    said = {"summary": "Use the attached text.", "quotes": ["Use the attached text."]}
    assert run(monkeypatch, new, said, OLD, GOOD, YES)["summary"] == GOOD["summary"]       # DoD: whatever the memo gave
    assert run(monkeypatch, new, said, None) == {"status": "no_earlier_version", "summary": ""}
    assert run(monkeypatch, OLD + "\n", said, OLD)["status"] == "same"
    assert run(monkeypatch, new, said, OLD, replaced=False)["status"] == "shown"            # a new file has no earlier one
    plain = lambda t: t.replace("Attachment A1 \nDARS Tracking Number: 2026-O0027 \n", "")
    assert run(monkeypatch, plain(new), said, plain(OLD))["summary"] == said["summary"]     # another agency's memo said it
    assert run(monkeypatch, plain(new), empty, plain(OLD), GOOD, YES)["summary"] == GOOD["summary"]
    struck = plain(new) + "\nDeletions are annotated by strikethrough"
    assert run(monkeypatch, struck, empty, plain(OLD))["status"] == "empty"


def test_a_failed_lookup_leaves_the_email_standing(monkeypatch):
    monkeypatch.setattr(summarize, "ask", lambda *a, **k: {"summary": "", "quotes": []})

    def down():
        raise OSError("hub is down")
    llm = FakeLLM()
    out, _ = summarize.summarize_deviations([{"title": "DoD: x", "url": "u", "replaced": True}], llm, lambda u: OLD,
                                            client=object(), previous=down)
    assert out["u"]["status"] == "no_earlier_version" and llm.item_fails and not llm.failures


def test_the_previous_version_is_the_latest_one_that_differs(monkeypatch):
    import pdf_text
    rows = [{"url": "u", "text": t, "fetched_at": d} for t, d in (("one", "2026-01"), ("two", "2026-02"), ("three", "2026-03"))]
    monkeypatch.setattr(pdf_text, "load_published", lambda: rows)
    f = cv.previous_versions()
    assert f("u", "three") == "two" and f("u", "four") == "three" and f("other", "x") is None


def test_an_unchanged_file_says_so(tmp_path):
    S = h.settings(tmp_path, [])
    body = newsletter.build(S, h.TODAY, digest(S, [("DoD", "17", REPLACED)]), {}, {"https://x.gov/0.pdf": {"status": "same", "summary": ""}})["body"]
    assert "No wording changes found from the earlier file: [Part 17](https://x.gov/0.pdf) (replaced file)" in body
