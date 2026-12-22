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


def unreadable(page: str) -> bool:
    """A page with no text, or whose text layer is scrambled: font codes ("/i255/5 /6") or words run together
    (2026-12-21: 34 agency memos, most of them DOE's, came out this way and were read as saying nothing)."""
    words = page.split()
    if len(words) < 5:
        return True
    glued = sum(len(w) > 25 and "http" not in w and "www." not in w and ".gov" not in w and not re.search(r"([._\-*=])\1{4}", w)
                for w in words)
    codes = len(re.findall(r"/i?\d+", page))
    return glued / len(words) > 0.2 or codes > len(words)


def _ocr(content: bytes, numbers: list[int]) -> dict[int, str]:
    """{page number: text} read from the page images with tesseract."""
    import subprocess
    import tempfile
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "scan.pdf"
        pdf.write_bytes(content)
        for n in numbers:
            subprocess.run(["pdftoppm", "-r", "200", "-gray", "-png", "-singlefile", "-f", str(n), "-l", str(n), str(pdf),
                            str(Path(tmp) / "page")], check=True, timeout=300, capture_output=True)
            r = subprocess.run(["tesseract", str(Path(tmp) / "page.png"), "-"], check=True, capture_output=True, text=True,
                               timeout=300)
            out[n] = r.stdout.strip()
    return out


def pdf_pages(content: bytes) -> tuple[list[str], list[int]]:
    """-> (each page's text, the numbers of the pages read with OCR). The PDF's own text wherever it is readable."""
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    pages = [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(content)).pages]
    bad = [i for i, t in enumerate(pages, 1) if unreadable(t)]
    if not bad:
        return pages, []
    used = []
    for n, text in _ocr(content, bad).items():
        if len(text.split()) >= 5:      # a blank or picture page stays as it was
            pages[n - 1] = text
            used.append(n)
    return pages, used


def _pdf_text(content: bytes) -> str:
    return "\n".join(f"[[Page {i}]]\n{t}" for i, t in enumerate(pdf_pages(content)[0], 1))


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
