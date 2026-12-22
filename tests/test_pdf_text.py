"""The Hugging Face table of PDF text: new versions are added, old ones kept, failures listed, never a shorter table."""
import json

import pytest

import pdf_text


def it(url, sha=None, **kw):
    return {"url": url, "topic": "omb", "source": "memos", "kind": "OMB memorandum", "title": "A memo",
            "first_seen": "2026-12-08T00:00:00+00:00", "sha256": sha, **kw}


def r(url, sha, text="[[Page 1]]\nhello"):
    return {"topic": "omb", "source": "memos", "kind": "OMB memorandum", "title": "A memo", "agencies": [],
            "far_parts": [9], "url": url, "date": None, "first_seen": "2026-12-08", "fetched_at": "2026-12-21",
            "sha256": sha, "pages": 1, "pages_without_text": 0, "pages_ocr": 0, "text_method": "pdf", "words": 1, "text": text}


def test_a_replaced_file_is_fetched_again_and_the_old_version_stays():
    have = [r("a", "1"), r("b", "1"), r("c", "9")]
    work = pdf_text.todo([it("a", "2"), it("b", "1"), it("c"), it("d")], have)
    assert [w["url"] for w in work] == ["a", "d"]      # replaced, and never fetched; c isn't watched but we have it
    rows = pdf_text.merge(have, [r("a", "2"), r("b", "1")])
    assert [(x["url"], x["sha256"]) for x in rows] == [("a", "1"), ("a", "2"), ("b", "1"), ("c", "9")]


def test_failures_are_listed_and_the_rest_are_written(monkeypatch, tmp_path):
    def row(x):
        if x["url"] == "https://x.gov/bad.pdf":
            raise OSError("404")
        return r(x["url"], "1")
    monkeypatch.setattr(pdf_text, "row", row)
    failed = pdf_text.fetch([it("https://x.gov/bad.pdf"), it("https://x.gov/ok.pdf")], tmp_path)
    assert [f["url"] for f in failed] == ["https://x.gov/bad.pdf"] and "404" in failed[0]["error"]
    assert json.loads((tmp_path / "new.jsonl").read_text())["url"] == "https://x.gov/ok.pdf"


def test_the_table_and_card_are_written_and_never_get_shorter(tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    pdf_text.publish([r("a", "1")], [{"url": "z", "title": "t", "error": "e"}], 2, tmp_path, False, 0)
    assert pq.read_table(tmp_path / "upload" / pdf_text.TABLE).to_pylist()[0]["far_parts"] == [9]
    card = (tmp_path / "upload" / "README.md").read_text()
    assert "1 rows covering 1 of the 2 PDF" in card and "1 could not be downloaded" in card
    with pytest.raises(RuntimeError):
        pdf_text.publish([r("a", "1")], [], 2, tmp_path, False, 5)


def test_ocr_only_for_pages_whose_own_text_is_missing_or_scrambled(monkeypatch):
    import pypdf
    from types import SimpleNamespace as NS
    good = "The definition of utility service is updated in this part. " * 5
    scrambled = "/0 /1 /2 /3/3/i255/5 /6 /7 /8/2 /9 /8/10/11 /i255 /12 /8/11 /5 /8/11 /13/3 /i255/2 /11 /5 /i255/5 /6"
    glued = "ThismemorandumapprovesaclassdeviationtoFederalAcquisition Regulation(FAR)Part48forpurposesofimplementing " * 4
    texts = [good, scrambled, glued, ""]
    monkeypatch.setattr(pypdf, "PdfReader", lambda f: NS(pages=[NS(extract_text=lambda t=t: t) for t in texts]))
    asked = []

    def ocr(content, numbers):
        asked.append(numbers)
        return {n: "" if n == 4 else "read from the page image here" for n in numbers}
    monkeypatch.setattr(pdf_text.fetch_text, "_ocr", ocr)
    e = pdf_text.extract(b"%PDF")
    assert asked == [[2, 3, 4]]
    assert (e["text_method"], e["pages"], e["pages_ocr"], e["pages_without_text"]) == ("pdf+ocr", 4, 2, 1)
    assert "/i255" not in e["text"] and good.strip() in e["text"]
    texts[:] = [good]
    assert pdf_text.extract(b"%PDF")["text_method"] == "pdf" and len(asked) == 1
    links = "See https://www.acquisition.gov/far-overhaul/far-part-deviation-guide/far-overhaul-part-9 for the text"
    assert not pdf_text.fetch_text.unreadable(links) and not pdf_text.fetch_text.unreadable("Scope ................................ 4 and more words")


def test_batch_summaries_retry_what_failed_and_stop_at_the_cap(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    import summarize_batch as sb
    rows = [{**r(u, u * 40, "[[Page 1]]\nSection 1.1 is removed."), "source": "rfo_deviations", "id": u,
             "replaced": False} for u in "ab"]
    sent = []

    class Batches:
        def create(self, requests):
            sent.append(requests)
            return NS(id=str(len(sent) - 1))

        def retrieve(self, b):
            return NS(processing_status="ended")

        def results(self, b):
            for q in sent[int(b)]:
                bad = q["custom_id"] == "b" and int(b) == 0
                text = json.dumps({"summary": "Every section is removed." if bad else "Section 1.1 is removed.",
                                   "quotes": ["Section 1.1 is removed."]})
                yield NS(custom_id=q["custom_id"], result=NS(type="succeeded", message=NS(
                    stop_reason="end_turn", content=[NS(type="text", text=text)],
                    usage=NS(input_tokens=1000, output_tokens=100))))
    client = NS(messages=NS(batches=Batches(), count_tokens=lambda **k: NS(input_tokens=500)))
    monkeypatch.setattr(sb, "load", lambda d: rows)
    monkeypatch.setattr(sb.sm, "make_client", lambda: client)
    sb.main(["--dir", str(tmp_path)])
    assert [len(x) for x in sent] == [2, 1] and "says 'Every'" in sent[1][0]["params"]["messages"][0]["content"]
    out = [json.loads(x) for x in (tmp_path / "summaries.jsonl").read_text().splitlines()]
    assert [o["status"] for o in out] == ["shown", "shown"] and len(out[1]["tries"]) == 2
    sb.main(["--dir", str(tmp_path)])
    assert len(sent) == 2                       # resumed from the saved batch ids; nothing sent twice
    (tmp_path / "batches.json").unlink()
    sb.main(["--dir", str(tmp_path), "--cap", "0"])
    assert len(sent) == 2


def test_text_extracted_again_is_asked_about_again(monkeypatch, tmp_path):
    import summarize_batch as sb
    row = {**r("a", "a" * 40, "scrambled"), "source": "rfo_deviations"}
    before = sb.text_hash(row)
    assert before != sb.text_hash({**row, "text": "readable"})


def test_a_change_memo_may_say_no_longer_for_removed_but_still_not_overstate():
    import summarize as sm
    text = "Section 9.1 is removed. The clause at 52.2 is added."
    ok = {"summary": "Section 9.1 no longer applies, and a new clause is now at 52.2.",
          "quotes": ["Section 9.1 is removed.", "The clause at 52.2 is added."]}
    assert sm.check(ok, text, deviation=True) == [] and sm.check(ok, text)
    for bad in ("Every section is removed.", "Contractors must use 52.2.", "The clause at 52.2 is not added."):
        assert sm.check({"summary": bad, "quotes": ["Section 9.1 is removed."]}, text, deviation=True), bad
