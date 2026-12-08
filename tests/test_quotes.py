import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from verify import extend
from settings import Settings
from weekly import _quote_md

T = Settings("omb").text

MEMO = ("[[Page 1]] Major updates include: Clarified that the rule in 5 CFR 332.405 applies only under the Rule of "
        "Many; that the three non-selections must be [[Page 2]] for the same series under 5 U.S.C. 3317. Next point.")
LIST = ("[[Page 1]] Send reports by the following dates: \u2022 any reports that are due, by January 29, 2027; and "
        "\u2022 the FY26 report, by September 30, 2027 (the end of FY27). If not, write.")


def test_cut_at_page_break_runs_to_the_end_of_the_sentence():
    q = extend(MEMO, "Clarified that the rule in 5 CFR 332.405 applies only under the Rule of Many; that the three non-selections must be")
    assert q.startswith("Clarified") and q.endswith("5 U.S.C. 3317.")


def test_list_item_starts_at_its_bullet_and_ends_the_sentence():
    q = extend(LIST, "reports that are due, by January 29, 2027; and")
    assert q.startswith("any reports") and q.endswith("(the end of FY27).")


def test_whole_sentence_is_left_alone():
    assert extend(MEMO, "Next point.") == "Next point."


def test_a_quote_that_cannot_be_completed_shows_it_is_cut():
    md = _quote_md({"quote": "fund if resources allow", "page": 6}, T)
    assert md == "> \u201c\u2026fund if resources allow\u2026\u201d (p. 6)"


def test_a_table_is_not_run_on_into_the_next_section():
    doc = "[[Page 1]] Tiers: 80 - 100 Tier 1 Fund 60 - 79 Tier 2 Fund if resources allow Next Section Before scoring, check."
    q = "Tiers: 80 - 100 Tier 1 Fund 60 - 79 Tier 2 Fund if resources allow"
    assert extend(doc, q) == q


def test_a_web_page_quote_cites_no_page_but_a_pdf_does():
    f = {"quote": "Applications stop in June.", "page": 1}
    assert "(p." not in _quote_md(f, T, {"url": "https://www.fedramp.gov/notices/0020"})
    assert "(p. 1)" in _quote_md(f, T, {"url": "https://www.whitehouse.gov/x.pdf"})
    assert "(p. 1)" in _quote_md(f, T, {"url": "https://www.federalregister.gov/d/x", "fr": True})
