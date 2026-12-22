"""The email says what each agency deviation file changes, grouped by agency (2026-12-21: 17 bare 'class deviation,
FAR Part N' lines told the reader nothing)."""
import re
from pathlib import Path

import helpers as h
import newsletter
import summarize
from test_summarize import FakeLLM

NEW, REPLACED = "Agency deviation", "file replaced: Agency deviation"
FILES = [("DOJ", "9", REPLACED), ("FCC", "41", NEW), ("FCC", "9", NEW), ("FCC", "5 and 6", NEW)]


def digest(S, files):
    rows = "\n".join(
        f"- [{S['titles']['deviation'].format(agencies=a, parts=p)}](https://x.gov/{i}.pdf) ({k}, first seen 2026-12-21)"
        for i, (a, p, k) in enumerate(files))
    return f"# t\n\n## FAR overhaul\n\n### Also new\n\n{rows}\n- [FAR overhaul FAQ](https://x.gov/faq) (Overhaul web page, 2026-12-21)\n"


def test_each_file_says_what_it_changes_under_its_agency(tmp_path):
    S = h.settings(tmp_path, [h.item("https://x.gov/m41", "FAR Part 41 model deviation text: Utility Services")])
    sums = {"https://x.gov/0.pdf": {"status": "shown", "summary": "Records move to SAM.gov."},
            "https://x.gov/1.pdf": {"status": "shown", "summary": "Broadband is no longer a utility service."},
            "https://x.gov/2.pdf": {"status": "empty", "summary": ""},
            "https://x.gov/3.pdf": {"status": "failed_checks", "summary": ""}}
    body = newsletter.build(S, h.TODAY, digest(S, FILES), {}, sums)["body"]
    assert ("- **FCC**\n"
            "  - [Part 41, Utility Services](https://x.gov/1.pdf): Broadband is no longer a utility service.\n"
            "  - The memo names no specific changes: [Part 9](https://x.gov/2.pdf)\n"
            "  - Not summarized: [Parts 5 and 6](https://x.gov/3.pdf)\n"
            "- **DOJ**\n"
            "  - [Part 9](https://x.gov/0.pdf) (replaced file): Records move to SAM.gov.\n") in body
    assert "New files: 3. Replaced files: 1. First seen Dec 21." in body
    assert "- FAR overhaul FAQ (" in body and "class deviation, FAR Part" not in body


def test_without_summaries_no_file_is_said_to_have_no_changes(tmp_path):
    S = h.settings(tmp_path, [])
    body = newsletter.build(S, h.TODAY, digest(S, FILES))["body"]
    assert "names no specific changes" not in body and all(f"https://x.gov/{i}.pdf" in body for i in range(4))


def test_a_cut_list_of_agencies_says_so(tmp_path):
    S = h.settings(tmp_path, [])
    body = newsletter.build(S, h.TODAY, digest(S, [(f"Agency {i:02}", "9", NEW) for i in range(20)]))["body"]
    assert "15 of 20 agencies shown." in body and len(re.findall(r"^- \*\*Agency", body, re.M)) == 15
    assert "[The full list](" in body


def test_deviation_summaries_are_checked_and_told_which_files_are_replacements(monkeypatch):
    asked = []

    def ask(client, headline, texts, problems=None, system=None):
        asked.append((headline, system))
        if "Part 1 " in headline:
            return {"summary": "Every contract must change.", "quotes": ["Section 1.1 is removed."]}   # overstated
        return {"summary": "Section 1.1 is removed.", "quotes": ["Section 1.1 is removed."]}

    def text(url):
        if url == "u2":
            raise OSError("blocked")
        return "Section 1.1 is removed."
    monkeypatch.setattr(summarize, "ask", ask)
    monkeypatch.setattr(summarize, "MAX_DEVIATIONS", 3)
    files = [{"title": f"DOJ: class deviation, FAR Part {i}", "url": f"u{i}", "replaced": i == 0} for i in range(4)]
    llm = FakeLLM()
    out, rec = summarize.summarize_deviations(files, llm, text, client=object())
    assert [out[f"u{i}"]["status"] for i in range(4)] == ["shown", "failed_checks", "no_text", "over_cap"]
    assert out["u1"]["summary"] == "" and len(rec) == 4 and llm.item_fails and not llm.failures
    assert any("Part 0 (replaces an earlier file)" in q for q, _ in asked)
    assert {s for _, s in asked} == {summarize.DEVIATION_SYSTEM}


def test_a_scanned_pdf_is_read_with_ocr(monkeypatch, tmp_path):
    import fetch_text
    import pypdf
    from types import SimpleNamespace as NS
    monkeypatch.setattr(fetch_text, "CACHE", tmp_path)
    monkeypatch.setattr(fetch_text, "_get", lambda url: NS(content=b"%PDF", headers={}))
    monkeypatch.setattr(pypdf, "PdfReader", lambda f: NS(pages=[NS(extract_text=lambda: "")]))
    monkeypatch.setattr(fetch_text, "_ocr", lambda c, numbers: {n: "fixed-price contracts " * 40 for n in numbers})
    assert "fixed-price" in fetch_text.document_text({"url": "https://x.gov/scan.pdf"})
    assert "tesseract-ocr" in (Path(__file__).resolve().parent.parent / ".github/workflows/email.yml").read_text()


def test_marked_up_regulation_text_is_not_summarized():
    memo = "[[Page 1]]\nThe clause at 52.2 is added.\n[[Page 2]]\n"
    nasa = memo + "Changes in the NFS Deviation text below are identified as follows:\nDeletions shown as strike throughs\n1815.101 Best value"
    assert summarize.memo_text(nasa) == memo
    assert summarize.memo_text(memo + "Baseline is the Revolutionary Federal Acquisition Regulation Overhaul") == memo
    dhs = "[[Page 1]]\nDeletions are annotated by strikethrough and additions are in red.\n[[Page 2]]\nA ttachments: 1. Text\n[[Page 3]]\nold new"
    assert "old new" not in summarize.memo_text(dhs) and "ttachments" in summarize.memo_text(dhs)
    plain = "[[Page 1]]\nThe clause is removed.\n[[Page 2]]\nAttachment: none"
    assert summarize.memo_text(plain) == plain


def test_dod_attachment_is_not_summarized_but_is_not_marked_up():
    import summarize
    t = "[[Page 1]]\nUse the attached DFARS Part 217.\n[[Page 3]]\nAttachment A1 \nDARS Tracking Number: 2026-O0027\nInsert the clause"
    assert "Insert the clause" not in summarize.memo_text(t) and "Use the attached" in summarize.memo_text(t)
    assert summarize.without_markup(t) == t


def test_an_agencys_opinion_of_what_it_deletes_is_not_repeated_as_fact():
    memo = "Burdensome, duplicative, or outdated language has been removed from FAR part 17. Section 17.2 is removed as redundant."
    bad = {"summary": "Burdensome and outdated language is removed from FAR part 17.", "quotes": [memo.split(". ")[0]]}
    good = {"summary": "Section 17.2 is removed.", "quotes": ["Section 17.2 is removed as redundant."]}
    assert any("opinion" in p for p in summarize.check(bad, memo, deviation=True))
    assert summarize.check(good, memo, deviation=True) == []
