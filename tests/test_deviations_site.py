"""The sentences on what each deviation file changes are written once and used by the website and the email."""
import json

import build_site
import deviations
import helpers as h
import newsletter
import summarize
from test_deviation_list import FILES, digest

SUMS = {f"https://x.gov/{i}.pdf": {"status": "shown", "summary": f"Rule {i} is removed.", "quotes": []} for i in range(4)}


def setup(tmp_path, sums=SUMS):
    S = h.settings(tmp_path, [])
    S.digests.mkdir(parents=True, exist_ok=True)
    md = digest(S, FILES)
    (S.digests / f"{h.TODAY}.md").write_text(md, encoding="utf-8")
    if sums is not None:
        deviations.path(S, h.TODAY).write_text(json.dumps(sums), encoding="utf-8")
    return S, md


def test_the_site_groups_files_by_agency_with_the_emails_lines(tmp_path):
    S, md = setup(tmp_path)
    out = build_site.group_deviations(md, S, h.TODAY)
    email = newsletter.build(S, h.TODAY, md, {}, SUMS)["body"]
    lines = [x for x in email.split("\n") if x.startswith(("- **", "  - "))]
    assert len(lines) == 6 and all(x in out for x in lines)
    assert "class deviation, FAR Part" not in out and "- [FAR overhaul FAQ](https://x.gov/faq)" in out
    assert out.index("### Agency class deviations") < out.index("### Also new")
    page = build_site.collect(S.digests, S)[0][0]["html"]
    assert "Rule 2 is removed." in page and "<strong>FCC</strong>" in page


def test_the_page_does_not_call_claudes_sentences_quotes(tmp_path):
    S, md = setup(tmp_path)
    md = md.replace("# t\n", "# t\n\n24 new items this week. " + S.text["quotes_line"] + "\n", 1)
    out = build_site.group_deviations(md, S, h.TODAY)
    assert "everything indented" not in out and S.text["quotes_line_grouped"] in out
    real = (build_site.ROOT / "digests/acquisition/2026-12-21.md").read_text(encoding="utf-8")
    assert S.text["quotes_line"] in real        # the digest's own wording, so the swap can't quietly stop working


def test_without_sentences_or_after_an_error_the_plain_list_is_published(tmp_path, monkeypatch, capsys):
    S, md = setup(tmp_path, None)
    assert build_site.group_deviations(md, S, h.TODAY) == md
    deviations.path(S, h.TODAY).write_text("not json")
    items, _ = build_site.collect(S.digests, S)
    assert items[0]["html"].count("class deviation, FAR Part") == 4 and "::warning::" in capsys.readouterr().out


def test_saved_sentences_are_not_written_again(tmp_path, monkeypatch):
    S, md = setup(tmp_path, {k: v for k, v in SUMS.items() if "/3" not in k})
    asked = []
    monkeypatch.setattr(summarize, "summarize_deviations", lambda files, *a, **k: (asked.extend(f["url"] for f in files), ({}, []))[1])
    out, rec = deviations.summaries(S, h.TODAY, deviations.files_in(md, S), None)
    assert asked == ["https://x.gov/3.pdf"] and out["https://x.gov/0.pdf"]["summary"] == "Rule 0 is removed."


def test_a_failure_never_stops_the_digest(tmp_path, monkeypatch, capsys):
    S, _ = setup(tmp_path, None)
    monkeypatch.setattr(deviations, "Settings", lambda topic: S)
    monkeypatch.setattr(deviations, "summaries", lambda *a: 1 / 0)
    assert deviations.main(["--topic", "acquisition", h.TODAY]) == 0
    assert "::warning::" in capsys.readouterr().out and not deviations.path(S, h.TODAY).exists()
    monkeypatch.setattr(deviations, "summaries", lambda *a: ({"u": {"status": "api_error", "summary": ""}, "v": {"status": "empty", "summary": ""}}, []))
    deviations.main(["--topic", "acquisition", h.TODAY])
    assert list(deviations.saved(S, h.TODAY)) == ["v"]       # an API error is tried again by the email
