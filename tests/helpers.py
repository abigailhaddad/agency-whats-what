"""A fake model and fake documents: nothing in the tests touches the network or a paid API."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import claims  # noqa: E402
import confirm  # noqa: E402
import synthesize  # noqa: E402,F401
import weekly  # noqa: E402
from settings import Settings  # noqa: E402

TODAY = "2026-12-14"
PROSE = ("MODELPROSE-summary", "MODELPROSE-headline", "MODELPROSE-change", "MODELPROSE-takeaway")
QUOTE = "Contracting officers may use the new procedure for orders placed after the date of this memorandum."
TEXT = "[[Page 1]]\n" + QUOTE + "\n" + "Further explanation follows in ordinary sentences. " * 20


def item(url, title, source="gsa_letters", section="other", **kw):
    return {"url": url, "title": title, "source": source, "section": section, "kind": "GSA letter",
            "date": "2026-12-10", "first_seen": "2026-12-11T00:00:00+00:00", "last_seen": "2026-12-14T00:00:00+00:00",
            "baseline": False, **kw}


def settings(tmp_path, items, topic="acquisition"):
    S = Settings(topic, tmp_path)
    S.data.mkdir(parents=True, exist_ok=True)
    S.store.write_text(json.dumps({i["url"]: i for i in items}))
    return S


def stored(S):
    return json.loads(S.store.read_text())


class Source:
    def __init__(self, it):
        pass

    def find(self, quote, page):
        return "ok", page, quote


def fake_model(monkeypatch, *, quote=QUOTE, headline="GSA lets contracting officers use a new procedure",
               result_type="succeeded", stop="end_turn", fetch=None, tokens=1000):
    """Stub fetching, the batch, the grouping call, the checker and the second extraction."""
    findings = {"plain_summary": PROSE[0], "could_not_determine": [], "items": [
        {"headline": PROSE[1], "what_changes": PROSE[2], "summary_status": "in", "speaker": "issuer",
         "quote": quote, "page": 1, "section": "s"}]}
    sent = {}

    class Batches:
        def create(self, requests):
            sent["ids"] = [r["custom_id"] for r in requests]
            return NS(id="b")

        def retrieve(self, i):
            return NS(processing_status="ended")

        def results(self, i):
            msg = NS(stop_reason=stop, content=[NS(type="text", text=json.dumps(findings))],
                     usage=NS(input_tokens=10, output_tokens=10))
            return [NS(custom_id=c, result=NS(type=result_type, message=msg)) for c in sent["ids"]]

    client = NS(messages=NS(batches=Batches()))

    def group(S, c, reads, results, model, effort):
        _, docs, _ = synthesize.build_payload(S, reads, results)
        stories = [{"headline": headline, "takeaway": PROSE[3], "doc_ids": [d],
                    "key_findings": [f"{d}.F0"] if results[it["url"]]["findings"]["items"] else []}
                   for d, it in docs.items()]
        return {"stories": stories, "routine": [], "problems": [], "cost_usd": 0.0}

    monkeypatch.setattr(weekly, "make_client", lambda: client)
    monkeypatch.setattr(weekly, "count_input_tokens", lambda c, q: tokens)
    monkeypatch.setattr(weekly, "document_text", fetch or (lambda it: TEXT))
    monkeypatch.setattr(weekly, "synthesize", group)
    monkeypatch.setattr(claims, "judge", lambda c, entries, docs: ({}, 0.0))
    monkeypatch.setattr(confirm.audit, "Source", Source)
    monkeypatch.setattr(confirm, "retry", lambda c, m, e, text, failed: ({}, 0.0))
    return sent
