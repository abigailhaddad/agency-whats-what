"""Fetching, and refusing to take a bot-check or error page for a document.

A refusal (401, 403) or a challenge page is never worked around: it raises, and the caller reports it.
"""
from __future__ import annotations

import re
import time

import requests
from bs4 import BeautifulSoup

UA = {"User-Agent": "agency-whats-what/0.1 (weekly federal publications tracker)"}
PAUSE = 0.5   # seconds between requests


class BlockedPage(RuntimeError):
    pass


_BLOCK_MARKS = ("just a moment...", "verify you are a human", "checking your browser", "attention required! | cloudflare",
                "502 bad gateway", "503 service temporarily unavailable", "504 gateway time-out", "web server is down",
                "you have been blocked", "the requested url was rejected", "access denied")
_CF_ERROR = re.compile(r"\berror code:? 5\d\d\b|\berror 10\d\d\b")


def is_blocked(text: str) -> bool:
    """A bot-check or error page served with status 200 in place of the document (2026-12-07: FederalRegister.gov gave
    a GitHub runner its "Request Access" CAPTCHA page and it was read as the rule). Short pages only: a long document
    may well mention any of these words."""
    t = " ".join(text.split()).lower()
    if len(t) >= 6000:
        return False
    return (("request access" in t and ("captcha" in t or "automated" in t))
            or any(m in t for m in _BLOCK_MARKS) or bool(_CF_ERROR.search(t)))


def get(url: str, headers: dict | None = None, pause: float = PAUSE, **kw) -> requests.Response:
    """GET with retries on timeouts and 429/5xx. Any other error status raises at once."""
    last = None
    for attempt in range(4):
        try:
            r = requests.get(url, headers={**UA, **(headers or {})}, timeout=120, **kw)
        except requests.RequestException as e:
            last = e
            time.sleep(5 * (attempt + 1))
            continue
        last = None
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        time.sleep(pause)
        return r
    if last is not None:
        raise last
    r.raise_for_status()
    return r


def get_page(url: str, **kw) -> BeautifulSoup:
    """A listing or web page, parsed. Raises BlockedPage rather than parse a challenge page."""
    r = get(url, **kw)
    soup = BeautifulSoup(r.text, "html.parser")
    if is_blocked(soup.get_text(" ")):
        raise BlockedPage(f"{url} returned a bot-check or error page")
    return soup


def decode_emails(soup: BeautifulSoup) -> BeautifulSoup:
    """Cloudflare masks addresses as "[email protected]"; put them back.
    data-cfemail is hex: the first byte is an XOR key for the rest."""
    for tag in soup.select("[data-cfemail]"):
        b = bytes.fromhex(tag["data-cfemail"])
        tag.replace_with(bytes(c ^ b[0] for c in b[1:]).decode("utf-8"))
    soup.smooth()
    return soup


def main_text(html: str) -> str:
    """The text of a page's <main> without scripts, navigation and forms."""
    soup = decode_emails(BeautifulSoup(html, "html.parser"))
    main = soup.find("main") or soup
    for tag in main(["script", "style", "nav", "form", "noscript"]):
        tag.decompose()
    return main.get_text("\n", strip=True)
