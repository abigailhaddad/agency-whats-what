"""Decide which new items get read in full and which get one line. The rules are in the topic's yaml.

one line: a file replaced at the same address (we can't tell what changed, so we don't claim to), a source with
`read: false` (model text, agency deviations, circulars, changelogs), and titles matching `routine_titles`.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlparse

YEAR = re.compile(r"(?<![\d.])(19[9]\d|20\d\d)(?![\d.])")


def triage(item: dict, S) -> tuple[str, str]:
    """-> (read | one_line, reason)"""
    if item.get("replaced"):
        return "one_line", "file replaced"
    if not S.source(item["source"]).get("read", True):
        return "one_line", "source is listed, not read"
    if S.get("routine_titles") and re.search(S["routine_titles"], item.get("title") or "", re.I):
        return "one_line", "routine title"
    return "read", item.get("kind") or item["source"]


def not_new_reason(item: dict) -> str | None:
    """Why an item we first saw recently is still not a new publication, or None if it may be new.

    A dated item whose date is more than 365 days before we first saw it; or an undated item whose title and file name
    name no year later than two calendar years before the year we first saw it. Replaced files are always new.
    These are recorded and listed at the bottom of the digest, never sent to the model.
    """
    first = (item.get("first_seen") or "")[:10]
    if not first or item.get("replaced"):
        return None
    if item.get("date"):
        if date.fromisoformat(item["date"]) < date.fromisoformat(first) - timedelta(days=365):
            return f"dated {item['date']}, more than a year before it was first seen"
        return None
    if item.get("far_parts"):
        return None   # deviation files are named by FAR part, not by year
    name = urlparse(item["url"]).path.rsplit("/", 1)[-1]
    years = [int(y) for y in YEAR.findall(f"{item.get('title') or ''} {name}")]
    if years and max(years) <= int(first[:4]) - 2:
        return f"names no year after {max(years)}"
    return None
