"""Build a static website and RSS feed from the digest markdown files.

Every digest this repo writes to digests/<topic>/YYYY-MM-DD.md becomes a page; the
site also has an index page (newest first) and feed.xml (RSS 2.0, full text of
the newest --feed-items digests). The same file is used in each digest repo;
what differs between topics (title, description, URLs, words) comes from config/<topic>.yaml.

Run locally:
    python src/build_site.py --topic omb --out _site

Which files become pages:
  * only digests/<topic>/<YYYY-MM-DD>.md. Anything else (held/, proof/, data/,
    samples/, .json) is not published; the script prints what it skipped.
  * a digest whose first line is "NOTHING NEW" is skipped, the same rule the
    weekly workflow uses for not publishing a week with nothing new.

The markdown is rendered with markdown-it-py (CommonMark plus tables, with
newlines as line breaks, so <details> blocks, tables and line breaks render
the way they used to in the GitHub issue; bare emails/URLs are not auto-linked), then
sanitized with nh3, because digests quote titles and text from outside sources
and nothing else sanitizes them before they reach a plain static page.

A digest's date is its first commit time in git (when it was published), or
noon UTC on the filename date if git has no record of it (e.g. not yet
committed). The checkout needs full history (fetch-depth: 0) for this.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import re
import subprocess
import sys
from email.utils import format_datetime
from pathlib import Path

import nh3
from markdown_it import MarkdownIt

from settings import TOPICS, Settings

ROOT = Path(__file__).resolve().parent.parent
DIGEST_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")

# breaks=True: a single newline is a line break, as in GitHub issue bodies, so a page reads like the issue
MD = MarkdownIt("commonmark", {"html": True, "breaks": True}).enable(["table", "strikethrough"])

CSS = """
:root { --fg:#1b1b1b; --muted:#5c5c5c; --bg:#fff; --line:#ddd; --link:#0b57d0; }
@media (prefers-color-scheme: dark) { :root { --fg:#e8e8e8; --muted:#a8a8a8; --bg:#141414; --line:#333; --link:#8ab4f8; } }
body { font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--fg); background: var(--bg);
       max-width: 52rem; margin: 0 auto; padding: 1.5rem 16px 3rem; }
a { color: var(--link); }
nav, footer, .meta { color: var(--muted); font-size: .9rem; }
nav { margin-bottom: 1.5rem; } footer { margin-top: 3rem; border-top: 1px solid var(--line); padding-top: 1rem; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; font-size: .9rem; }
th, td { border: 1px solid var(--line); padding: .3rem .5rem; vertical-align: top; }
blockquote { margin-left: 0; padding-left: 1rem; border-left: 3px solid var(--line); color: var(--muted); }
details { margin: 1rem 0; } summary { cursor: pointer; font-weight: 600; }
ul.digests { list-style: none; padding: 0; } ul.digests li { margin: .4rem 0; }
"""


def render(markdown_text: str) -> str:
    raw = MD.render(markdown_text)
    clean = nh3.clean(
        raw,
        attributes={**nh3.ALLOWED_ATTRIBUTES, "th": {"style"}, "td": {"style"}},
        filter_style_properties={"text-align"},   # markdown-it writes table alignment as style
    )
    return clean.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")


def group_deviations(markdown_text: str, S, day: str) -> str:
    """The digest with its one-line-per-file list of agency deviations replaced by the email's: grouped by agency, with
    what each file changes. Unchanged if the sentences weren't written (deviations.py)."""
    import deviations
    import newsletter

    sums = deviations.saved(S, day)
    lines = markdown_text.split("\n")
    docs = {i: m.groupdict() for i, x in enumerate(lines) if x.startswith("- ") and (m := newsletter.DOC.match(x))}
    rows = newsletter.split_deviations(list(docs.values()))[0]
    if not sums or not rows:
        return markdown_text
    T = S.text
    # the digest's first line says everything indented is a quote; these sentences are indented and are not
    lines = [x.replace(T["quotes_line"], T["quotes_line_grouped"]) for x in lines]
    at = [i for i, d in docs.items() if d in rows]
    heading = next((i for i in range(at[0], -1, -1) if lines[i].startswith("#")), at[0])
    grouped = newsletter.deviation_lines(rows, len(rows), T, sums, newsletter.part_names(S))[0]
    end = next((i for i in range(at[0], len(lines)) if lines[i].startswith("#")), len(lines))
    rest = [x for i, x in enumerate(lines[heading:end], heading) if i not in at]
    if not any(x.strip() for x in rest[1:]):        # the list held nothing else
        rest = []
    return "\n".join(lines[:heading] + ["### " + T["email_deviation_heading"], "", *grouped] + rest + lines[end:])


def first_heading(markdown_text: str) -> str | None:
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def published_at(path: Path, day: str) -> dt.datetime:
    """First commit that added the file; falls back to noon UTC on the filename date."""
    try:
        out = subprocess.run(
            ["git", "log", "--diff-filter=A", "--follow", "--format=%cI", "--", path.name],
            cwd=path.resolve().parent, capture_output=True, text=True, check=True,
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        out = []
    if out:
        return dt.datetime.fromisoformat(out[-1]).astimezone(dt.timezone.utc)   # oldest add is last
    return dt.datetime.fromisoformat(day).replace(hour=12, tzinfo=dt.timezone.utc)


def collect(digests: Path, S=None) -> tuple[list[dict], list[str]]:
    """Digests to publish, newest first, and a list of 'path: reason' for everything skipped."""
    items, skipped = [], []
    for p in sorted(digests.rglob("*.md")):
        rel = p.relative_to(digests).as_posix()
        m = DIGEST_NAME.match(p.name)
        if p.parent != digests or not m:
            skipped.append(f"{rel}: not a digests/YYYY-MM-DD.md file")
            continue
        text = p.read_text(encoding="utf-8")
        if text.lstrip().startswith("NOTHING NEW"):
            skipped.append(f"{rel}: NOTHING NEW (no issue is opened for these either)")
            continue
        day = m.group(1)
        if S:
            try:
                text = group_deviations(text, S, day)
            except Exception as exc:        # the plain list is still right
                print(f"::warning::{rel}: deviations not grouped: {type(exc).__name__}: {exc}")
        items.append({
            "day": day,
            "file": rel,
            "title": first_heading(text) or day,
            "html": render(text),
            "published": published_at(p, day),
        })
    items.sort(key=lambda d: d["day"], reverse=True)
    return items, skipped


def page(title: str, body: str, a: argparse.Namespace) -> str:
    e, T = html.escape, a.text
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<link rel="alternate" type="application/rss+xml" title="{e(a.title)}" href="feed.xml">
<style>{CSS}</style>
</head>
<body>
<nav><a href="index.html">{e(a.title)}</a> · <a href="feed.xml">{e(T["site_rss"])}</a></nav>
{body}
<footer>{e(a.description)} {e(T["site_footer_source"])} <a href="{e(a.repo_url)}">{e(a.repo_url.removeprefix("https://"))}</a>.
{e(T["site_subscribe"])} <a href="feed.xml">{e(T["site_rss"])}</a>.</footer>
</body>
</html>
"""


def digest_page(d: dict, prev: dict | None, nxt: dict | None, a: argparse.Namespace) -> str:
    e, T = html.escape, a.text
    links = []
    if nxt:
        links.append(f'{e(T["site_newer"])} <a href="{nxt["day"]}.html">{e(nxt["title"])}</a>')
    if prev:
        links.append(f'{e(T["site_older"])} <a href="{prev["day"]}.html">{e(prev["title"])}</a>')
    src = f'{a.repo_url}/blob/main/digests/{a.topic}/{d["file"]}'
    meta = (f'<p class="meta">{e(T["site_published"].format(date=d["published"].strftime("%Y-%m-%d")))} '
            f'<a href="{e(src)}">{e(T["site_source"])}</a>.</p>')
    nav = f'<p class="meta">{" · ".join(links)}</p>' if links else ""
    return page(d["title"], f"<article>\n{d['html']}\n</article>\n{meta}\n{nav}", a)


def index_page(items: list[dict], a: argparse.Namespace) -> str:
    e, T = html.escape, a.text
    rows = "\n".join(f'<li><a href="{d["day"]}.html">{e(d["title"])}</a></li>' for d in items)
    count = T["site_count_one"] if len(items) == 1 else T["site_count_many"].format(n=len(items))
    body = (f"<h1>{e(a.title)}</h1>\n<p>{e(a.description)}</p>\n"
            f'<p class="meta">{e(count)} <a href="feed.xml">{e(T["site_rss"])}</a>.</p>\n'
            f'<ul class="digests">\n{rows}\n</ul>')
    return page(a.title, body, a)


def feed_xml(items: list[dict], a: argparse.Namespace) -> str:
    x = lambda s: html.escape(s, quote=False)   # noqa: E731  XML text escaping
    base = a.site_url.rstrip("/") + "/"
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        f"<title>{x(a.title)}</title>",
        f"<link>{x(base)}</link>",
        f"<description>{x(a.description)}</description>",
        "<language>en-us</language>",
        f'<atom:link href="{html.escape(base + "feed.xml")}" rel="self" type="application/rss+xml"/>',
    ]
    if items:   # newest digest's time, not "now", so an unchanged site builds byte-identical
        out.append(f"<lastBuildDate>{format_datetime(max(d['published'] for d in items), usegmt=True)}</lastBuildDate>")
    for d in items[: a.feed_items]:
        url = f"{base}{d['day']}.html"
        out += [
            "<item>",
            f"<title>{x(d['title'])}</title>",
            f"<link>{x(url)}</link>",
            f'<guid isPermaLink="true">{x(url)}</guid>',
            f"<pubDate>{format_datetime(d['published'], usegmt=True)}</pubDate>",
            f"<description>{x(d['html'])}</description>",
            "</item>",
        ]
    out += ["</channel>", "</rss>", ""]
    return "\n".join(out)


def build(a: argparse.Namespace) -> list[dict]:
    items, skipped = collect(Path(a.digests), a.settings)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for i, d in enumerate(items):
        nxt = items[i - 1] if i > 0 else None
        prev = items[i + 1] if i + 1 < len(items) else None
        (out / f"{d['day']}.html").write_text(digest_page(d, prev, nxt, a), encoding="utf-8")
    (out / "index.html").write_text(index_page(items, a), encoding="utf-8")
    (out / "feed.xml").write_text(feed_xml(items, a), encoding="utf-8")
    print(f"Published {len(items)} digest(s) to {out}/; feed has {min(len(items), a.feed_items)}.")
    for s in skipped:
        print(f"  skipped {s}")
    return items


def parse_args(argv: list[str] | None = None, root: Path = ROOT) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--topic", required=True, choices=TOPICS)
    p.add_argument("--digests")
    p.add_argument("--out", default=str(ROOT / "_site"))
    p.add_argument("--feed-items", type=int, default=20)
    a = p.parse_args(argv)
    S = Settings(a.topic, root)
    a.digests, a.settings = a.digests or str(S.digests), S
    a.title, a.description, a.site_url, a.repo_url, a.text = S["name"], S["description"], S["site"], S["repo"], S.text
    return a


if __name__ == "__main__":
    build(parse_args())
    sys.exit(0)
