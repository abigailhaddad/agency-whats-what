"""Get a document's full text with page markers, so quotes can be checked by page.

Federal Register: the raw-text file already has `[[Page N]]` markers (FR page numbers); govinfo.gov's copy is the
fallback. PDFs: one `[[Page N]]` per PDF page. Web pages: a single `[[Page 1]]`.

A bot-check or error page is never returned and never cached. Text is cached under data/raw/ (gitignored), keyed by
the URL and the file's content hash, so a replaced file isn't answered from the old copy.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
from pathlib import Path

import requests
from bs4 import BeautifulSoup

import net
from net import BlockedPage, decode_emails, is_blocked

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "raw"


def _get(url: str) -> requests.Response:
    return net.get(url)


def govinfo_url(url: str) -> str:
    """The Government Publishing Office's copy of a Federal Register document: same text and [[Page N]] markers."""
    y, m, d, num = re.search(r"/documents/(\d{4})/(\d{2})/(\d{2})/([^/]+)/", url).groups()
    return f"https://www.govinfo.gov/content/pkg/FR-{y}-{m}-{d}/html/{num}.htm"


def _fr_text(url: str) -> str:
    text = _get(url).text
    if text.lstrip().lower().startswith("<html"):   # raw text comes wrapped in <html><pre>
        soup = decode_emails(BeautifulSoup(text, "html.parser"))
        text = (soup.find("pre") or soup).get_text()
    if is_blocked(text) or not ("[Federal Register" in text or "[FR Doc" in text):
        raise BlockedPage(f"{url} did not return the document")
    return text


def _pdf_text(content: bytes) -> str:
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    pages = PdfReader(io.BytesIO(content)).pages
    return "\n".join(f"[[Page {i}]]\n{(p.extract_text() or '').strip()}" for i, p in enumerate(pages, 1))


def is_pdf_url(url: str) -> bool:
    return url.lower().split("?")[0].endswith(".pdf")


def document_text(item: dict) -> str:
    """Full text of an item, with [[Page N]] markers. Raises on failure (no silent skips)."""
    key = hashlib.sha1(f"{item['url']} {item.get('sha256') or ''}".encode()).hexdigest()[:16]
    path = CACHE / f"{key}.txt"
    if path.exists():
        return path.read_text(encoding="utf-8")
    if item.get("fr"):
        try:
            text = _fr_text(item["raw_text_url"])
        except (BlockedPage, requests.RequestException):
            text = _fr_text(govinfo_url(item["url"]))   # if this fails too, the item is listed as not read
    else:
        r = _get(item["url"])
        if is_pdf_url(item["url"]) or "pdf" in r.headers.get("content-type", ""):
            if not r.content.startswith(b"%PDF"):
                raise BlockedPage(f"{item['url']} did not return a PDF")
            text = _pdf_text(r.content)
        else:
            body = net.main_text(r.text)
            if is_blocked(body):
                raise BlockedPage(f"{item['url']} returned a bot-check or error page, not the document")
            text = "[[Page 1]]\n" + body
    if is_blocked(text):
        raise BlockedPage(f"{item['url']} returned a bot-check or error page, not the document")
    text = text.replace("\x00", "")  # FR raw text contains NUL bytes
    if item.get("fr") and "[[Page " not in text:
        text = f"[[Page {item['start_page']}]]\n" + text   # one-page FR documents come without a marker
    if len(text.split()) < 50:
        raise ValueError(f"suspiciously short text ({len(text.split())} words) for {item['url']}")
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


def own_summary(item: dict, text: str) -> str:
    """The document's own summary, which findings are ranked against.
    FR: the SUMMARY section. Others: title plus the opening ~120 words."""
    if item.get("fr"):
        flat = re.sub(r"\s+", " ", re.sub(r"\[\[Page \d+\]\]", "", text))
        m = re.search(r"SUMMARY:(.*?)(?:DATES:|ADDRESSES:|FOR FURTHER INFORMATION)", flat)
        if m:
            return m.group(1).strip()
        return item.get("abstract") or item["title"]
    body = re.sub(r"\s+", " ", re.sub(r"\[\[Page \d+\]\]", "", text))
    return f"{item['title']}. " + " ".join(body.split()[:120])
