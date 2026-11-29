#!/usr/bin/env python3
"""freenews — a Google News clone that only shows articles you can read for free.

How it works (the "reverse engineering"):
  Google News exposes public RSS endpoints for every view in the app:
    top stories  https://news.google.com/rss?hl=..&gl=..&ceid=..
    topics       https://news.google.com/rss/headlines/section/topic/<TOPIC>?...
    search       https://news.google.com/rss/search?q=<query>+when:1d&...
  Each <item> carries a <source url="https://publisher.com"> tag, so we know the
  publisher domain without resolving Google's redirect links. Story clusters also
  list related coverage in <description>; when the lead story is paywalled we
  swap in the best free outlet covering the same story.

Usage:
  python3 freenews.py                    # build freenews.html from feeds.json
  python3 freenews.py --allow-metered    # keep soft/metered paywalls (Forbes, etc.)
  python3 freenews.py -q "Phoenix rentals" -q "cap rates"   # add ad-hoc searches
  python3 freenews.py --json out.json    # also dump JSON
Stdlib only. No API keys.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import email.utils
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "https://news.google.com/rss"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# Publisher display names Google uses, for related-coverage entries that lack a URL.
NAME_HINTS = {
    "the wall street journal": "wsj.com", "wsj": "wsj.com", "financial times": "ft.com",
    "bloomberg": "bloomberg.com", "bloomberg.com": "bloomberg.com", "barron's": "barrons.com",
    "the economist": "economist.com", "the new york times": "nytimes.com",
    "the washington post": "washingtonpost.com", "business insider": "businessinsider.com",
    "the athletic": "theathletic.com", "forbes": "forbes.com", "fortune": "fortune.com",
    "marketwatch": "marketwatch.com", "the real deal": "therealdeal.com",
    "the business journals": "bizjournals.com", "los angeles times": "latimes.com",
    "the atlantic": "theatlantic.com", "the new yorker": "newyorker.com", "wired": "wired.com",
    "usa today": "usatoday.com", "newsweek": "newsweek.com", "the boston globe": "bostonglobe.com",
    "investor's business daily": "investors.com", "seeking alpha": "seekingalpha.com",
}


# ---------- paywall list ----------
def load_paywalls(path: Path, allow_metered: bool) -> set[str]:
    blocked, section = set(), "hard"
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if not line:
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        if section == "metered" and allow_metered:
            continue
        blocked.add(line)
    return blocked


def domain_of(url: str) -> str:
    host = urllib.parse.urlparse(url).hostname or ""
    return host.lower().removeprefix("www.")


def is_paywalled(domain: str, blocked: set[str]) -> bool:
    parts = domain.split(".")
    return any(".".join(parts[i:]) in blocked for i in range(len(parts) - 1))


# ---------- feed URLs ----------
def feed_url(sec: dict, region: dict) -> str:
    qs = urllib.parse.urlencode(region)
    t = sec["type"]
    if t == "top":
        return f"{BASE}?{qs}"
    if t == "topic":
        return f"{BASE}/headlines/section/topic/{sec['topic'].upper()}?{qs}"
    if t == "search":
        q = sec["q"] + (f" when:{sec['when']}" if sec.get("when") else "")
        return f"{BASE}/search?q={urllib.parse.quote(q)}&{qs}"
    raise ValueError(f"unknown section type: {t}")


def fetch(url: str, retries: int = 3) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for i in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            if i == retries - 1:
                raise
            time.sleep(1.5 * (i + 1))
    raise RuntimeError("unreachable")


# ---------- parsing ----------
LI_RE = re.compile(r'<li>\s*<a href="([^"]+)"[^>]*>(.*?)</a>.*?<font[^>]*>(.*?)</font>', re.S | re.I)


def parse_feed(xml_bytes: bytes) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items = []
    for it in root.iter("item"):
        src = it.find("source")
        src_name = (src.text or "").strip() if src is not None else ""
        src_url = src.get("url", "") if src is not None else ""
        title = (it.findtext("title") or "").strip()
        if src_name and title.endswith(f" - {src_name}"):
            title = title[: -len(src_name) - 3]
        pub = it.findtext("pubDate")
        ts = email.utils.parsedate_to_datetime(pub).timestamp() if pub else 0
        related = [
            {"link": html.unescape(a), "title": html.unescape(re.sub("<[^>]+>", "", t)),
             "source": html.unescape(s).strip()}
            for a, t, s in LI_RE.findall(it.findtext("description") or "")
        ]
        items.append({
            "title": html.unescape(title), "link": it.findtext("link") or "",
            "source": src_name, "domain": domain_of(src_url), "ts": ts, "related": related,
        })
    return items


# ---------- filtering ----------
def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower())[:80]


def free_version(item: dict, blocked: set[str], name_map: dict[str, str]) -> dict | None:
    """Return the item itself if free, a free related-coverage swap, or None."""
    if not is_paywalled(item["domain"], blocked):
        return item
    for r in item["related"]:
        if r["source"] == item["source"]:
            continue
        dom = name_map.get(r["source"].lower(), "")
        if dom:
            if is_paywalled(dom, blocked):
                continue
        else:  # unknown publisher: skip if its name looks like a blocked brand
            squashed = re.sub(r"[^a-z]", "", r["source"].lower())
            if any(len(b.split(".")[0]) > 3 and b.split(".")[0] in squashed for b in blocked):
                continue
        return {**item, "title": r["title"] or item["title"], "link": r["link"],
                "source": r["source"], "domain": dom, "swapped_from": item["source"]}
    return None


def build(cfg: dict, blocked: set[str], fixture: Path | None) -> tuple[list[dict], dict]:
    region = cfg.get("region", {"hl": "en-US", "gl": "US", "ceid": "US:en"})
    limit = cfg.get("max_per_section", 25)

    def load(sec):
        if fixture:
            slug = re.sub(r"\W+", "_", sec["name"].lower()).strip("_")
            p = fixture / f"{slug}.xml"
            return sec, parse_feed(p.read_bytes()) if p.exists() else []
        try:
            return sec, parse_feed(fetch(feed_url(sec, region)))
        except Exception as e:  # noqa: BLE001
            print(f"  ! {sec['name']}: {e}", file=sys.stderr)
            return sec, []

    with cf.ThreadPoolExecutor(8) as ex:
        raw = list(ex.map(load, cfg["sections"]))

    name_map = dict(NAME_HINTS)
    for _, items in raw:
        for i in items:
            if i["source"] and i["domain"]:
                name_map.setdefault(i["source"].lower(), i["domain"])

    seen: set[str] = set()
    stats = {"total": 0, "kept": 0, "blocked": 0, "swapped": 0}
    out = []
    for sec, items in raw:
        kept = []
        for it in sorted(items, key=lambda x: -x["ts"]):
            stats["total"] += 1
            key = norm_title(it["title"])
            if key in seen:
                continue
            fv = free_version(it, blocked, name_map)
            if not fv:
                stats["blocked"] += 1
                continue
            seen.add(key)
            stats["swapped"] += "swapped_from" in fv
            kept.append(fv)
            if len(kept) >= limit:
                break
        stats["kept"] += len(kept)
        out.append({"name": sec["name"], "items": kept})
    return out, stats


# ---------- render ----------
def ago(ts: float) -> str:
    s = max(0, time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{int(s // n)}{unit} ago"
    return "just now"


def render(sections: list[dict], stats: dict) -> str:
    e = html.escape
    nav = "".join(f'<a href="#s{i}">{e(s["name"])} <b>{len(s["items"])}</b></a>' for i, s in enumerate(sections))
    body = []
    for i, s in enumerate(sections):
        cards = []
        for it in s["items"]:
            swap = f' <span class="swap">free alt to {e(it["swapped_from"])}</span>' if it.get("swapped_from") else ""
            cards.append(
                f'<li><a href="{e(it["link"])}" target="_blank" rel="noopener">{e(it["title"])}</a>'
                f'<div class="meta">{e(it["source"])} · {ago(it["ts"])}{swap}</div></li>')
        body.append(f'<section id="s{i}"><h2>{e(s["name"])}</h2><ol>{"".join(cards) or "<li class=empty>Nothing free right now.</li>"}</ol></section>')
    built = datetime.now(timezone.utc).astimezone().strftime("%b %d, %I:%M %p")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Free News</title>
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="theme-color" content="#1a73e8">
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mute:#666;--line:#e5e5e5;--acc:#1a73e8;--chip:#f1f3f4}}
@media (prefers-color-scheme:dark){{:root{{--bg:#121212;--fg:#eaeaea;--mute:#9a9a9a;--line:#2a2a2a;--acc:#8ab4f8;--chip:#1f1f1f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,-apple-system,sans-serif}}
header{{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:12px 16px;z-index:1}}
h1{{font-size:20px;margin:0 0 4px}}.stats{{color:var(--mute);font-size:13px}}
nav{{display:flex;gap:8px;overflow-x:auto;padding-top:10px}}nav a{{white-space:nowrap;background:var(--chip);color:var(--fg);padding:5px 10px;border-radius:99px;text-decoration:none;font-size:14px}}
nav b{{color:var(--mute);font-weight:500}}input{{width:100%;margin-top:10px;padding:8px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font-size:15px}}
main{{max-width:820px;margin:0 auto;padding:0 16px 40px}}h2{{font-size:17px;margin:28px 0 8px;color:var(--acc)}}
ol{{list-style:none;padding:0;margin:0}}li{{padding:10px 0;border-bottom:1px solid var(--line)}}li a{{color:var(--fg);text-decoration:none;font-weight:550}}li a:hover{{color:var(--acc)}}
.meta{{color:var(--mute);font-size:13px;margin-top:2px}}.swap{{background:var(--chip);border-radius:4px;padding:0 5px;margin-left:4px}}.empty{{color:var(--mute)}}
</style></head><body>
<header><h1>Free News</h1><div class="stats">{stats['kept']} free stories · {stats['blocked']} paywalled dropped · {stats['swapped']} swapped to free outlets · built {built}</div>
<input id="f" placeholder="Filter headlines…" autocomplete="off"><nav>{nav}</nav></header>
<main>{''.join(body)}</main>
<script>document.getElementById('f').addEventListener('input',e=>{{const q=e.target.value.toLowerCase();document.querySelectorAll('li').forEach(li=>li.style.display=li.textContent.toLowerCase().includes(q)?'':'none')}})</script>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=HERE / "feeds.json", type=Path)
    ap.add_argument("-p", "--paywalls", default=HERE / "paywalls.txt", type=Path)
    ap.add_argument("-o", "--out", default=HERE / "freenews.html", type=Path)
    ap.add_argument("-q", "--query", action="append", default=[], help="extra search section (repeatable)")
    ap.add_argument("--when", default="1d", help="time window for -q searches: 1h, 1d, 7d …")
    ap.add_argument("--allow-metered", action="store_true", help="keep metered/soft-paywall sites")
    ap.add_argument("--json", type=Path, help="also write results as JSON")
    ap.add_argument("--fixture", type=Path, help=argparse.SUPPRESS)  # offline testing
    a = ap.parse_args()

    cfg = json.loads(a.config.read_text())
    cfg["sections"] += [{"name": q, "type": "search", "q": q, "when": a.when} for q in a.query]
    blocked = load_paywalls(a.paywalls, a.allow_metered)
    sections, stats = build(cfg, blocked, a.fixture)
    a.out.write_text(render(sections, stats))
    if a.json:
        a.json.write_text(json.dumps({"stats": stats, "sections": sections}, indent=2))
    print(f"{stats['kept']} free / {stats['blocked']} paywalled dropped / {stats['swapped']} swapped -> {a.out}")


if __name__ == "__main__":
    main()
