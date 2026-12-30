#!/usr/bin/env python3
"""Lookvest transcript tracker.

Finds management podcast interviews and investor-conference webcasts for the
companies on the Lookvest Data Portal, transcribes them, and keeps every
transcript in one SQLite table that exports to CSV / JSONL / Parquet for
Snowflake or Databricks.

    python tracker.py discover            # find new podcast episodes and conference webcasts
    python tracker.py add URL --ticker COUR --title "RBC TIMT Conference" --date 2026-11-17
    python tracker.py run --limit 10      # download and transcribe what is queued
    python tracker.py status
    python tracker.py export --out export # CSV + JSONL (+ Parquet if pyarrow is installed)

Run `discover` then `run` once a day (cron, Databricks job, GitHub Action).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("LOOKVEST_TRACKER_DB", HERE / "data" / "transcripts.db"))
PORTAL_URLS = ["https://lookvest.com/data.html", "http://lookvestpublic.s3-website-us-east-1.amazonaws.com/data.html"]
IR_DIRECTORY = HERE / "ir_directory.csv"
COMPANY_CACHE = HERE / "data" / "portal_companies.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

# Press-release feeds that carry "X to present at Y conference" notices.
PR_FEEDS = [
    "https://www.prnewswire.com/rss/financial-services-latest-news/conference-call-announcements-list.rss",
    "https://www.globenewswire.com/RssFeed/subjectcode/13-Calendar%20of%20Events/feedTitle/GlobeNewswire%20-%20Calendar%20of%20Events",
]
CONF_TITLE = re.compile(r"\b(present|participat|speak|fireside|investor day|analyst day|investor conference|conference)\b", re.I)
EARNINGS_TITLE = re.compile(r"\b(earnings|results|quarter|dividend|annual meeting|year[- ]end)\b", re.I)
WEBCAST_HOSTS = re.compile(
    r"kvgo\.com|knowledgevision\.com|wsw\.com|veracast\.com|event\.webcasts\.com|edge\.media-server\.com|"
    r"events\.q4inc\.com|app\.webinar\.net|onlinexperiences\.com|gowebcasting\.com|viavid\.webcasts\.com|"
    r"cc\.webcasts\.com|event\.choruscall\.com|webcast\.openbriefing\.com|ir\.[a-z0-9.-]+/events", re.I)
EXEC_WORDS = re.compile(r"\b(CEO|CFO|COO|CTO|chief|president|founder|chair(man|woman)?|executive)\b", re.I)
# Company names that are also ordinary words: only match these next to an executive title.
COMMON_WORDS = {"target", "gap", "block", "match", "unity", "chase", "visa", "post", "progressive", "best buy",
                "five below", "express", "guess", "coach", "dominion", "frontier", "spirit", "wolverine",
                "snap", "zoom", "box", "sprout", "upwork", "open", "discover", "amazon", "apple", "meta",
                "alphabet", "oracle", "shell", "ball", "crown", "match group", "life time", "toast", "carnival",
                "royal", "delta", "united", "american", "southwest", "ally", "sofi", "affirm", "chime", "root",
                "lemonade", "hims", "figs", "on", "crocs", "vital", "celsius", "monster", "dutch bros", "sweetgreen",
                "cava", "wingstop", "first watch", "planet fitness", "peloton", "nike", "ford", "general motors"}
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
MONTH_ABBR = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
DATE_RE = re.compile(rf"\b({MONTHS}|{MONTH_ABBR}|Sept)\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(20\d\d))?", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_links (url TEXT PRIMARY KEY, ticker TEXT, first_seen TEXT);
CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL,          -- podcast | conference | manual
    ticker TEXT, company TEXT,
    show_or_event TEXT, title TEXT,
    event_date TEXT,                    -- ISO date of the session / publication
    page_url TEXT UNIQUE NOT NULL,      -- episode page or webcast page
    media_url TEXT,                     -- direct audio when known
    ir_url TEXT,                        -- investor-relations page that will host the webcast link
    match_reason TEXT,
    discovered_utc TEXT NOT NULL,
    not_before TEXT,                    -- do not try before this date (future conferences)
    status TEXT NOT NULL DEFAULT 'queued',  -- queued | done | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    duration TEXT, model TEXT, words INTEGER,
    transcript TEXT, segments_json TEXT,
    transcribed_utc TEXT
);
"""


def log(msg: str) -> None:
    print(f"[tracker] {msg}", file=sys.stderr, flush=True)


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("PRAGMA table_info(transcripts)")]
    if "ir_url" not in cols:
        con.execute("ALTER TABLE transcripts ADD COLUMN ir_url TEXT")
    if "stored_at" not in cols:
        con.execute("ALTER TABLE transcripts ADD COLUMN stored_at TEXT")
    if "emailed_utc" not in cols:
        con.execute("ALTER TABLE transcripts ADD COLUMN emailed_utc TEXT")
    return con


def fetch(url: str, timeout: int = 40) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- companies
def load_companies(path: str | None = None) -> list[dict]:
    """Portal companies with a ticker. Falls back to the last cached copy, or a CSV (ticker,name,aliases)."""
    if path:
        with open(path, newline="") as f:
            return [{"ticker": r["ticker"].strip().upper(), "name": r["name"].strip(),
                     "aliases": [a.strip() for a in (r.get("aliases") or "").split("|") if a.strip()]}
                    for r in csv.DictReader(f) if r.get("ticker")]
    try:
        m = None
        for url in PORTAL_URLS:
            try:
                m = re.search(r'<script type="application/json" id="data">(.*?)</script>', fetch(url), re.S)
            except Exception:
                continue
            if m:
                break
        rows = json.loads(m.group(1))["co"]  # [id, name, ticker, industry, search text]
        out = [{"ticker": str(r[2]), "name": r[1], "aliases": []} for r in rows if len(r) > 2 and r[2]]
        COMPANY_CACHE.parent.mkdir(parents=True, exist_ok=True)
        COMPANY_CACHE.write_text(json.dumps(out))
        log(f"portal list loaded: {len(out)} listed companies")
        return out
    except Exception as exc:
        if COMPANY_CACHE.exists():
            log(f"portal fetch failed ({exc}); using cached list")
            return json.loads(COMPANY_CACHE.read_text())
        raise SystemExit(f"Could not load the portal company list ({exc}) and there is no cached copy. "
                         f"Pass --companies FILE.csv with columns ticker,name,aliases.")


SUFFIX = re.compile(r",?\s+(inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|limited|plc|n\.v\.|s\.a\.|"
                    r"holdings?|group|class [abc]|& co\.?)$", re.I)


def build_matcher(companies: list[dict]):
    """Returns match(text_title, text_body) -> (company, reason) or None."""
    entries = []
    for c in companies:
        names = {c["name"], *c["aliases"]}
        short = set()
        for n in names:
            s = n
            for _ in range(3):
                s = SUFFIX.sub("", s).strip()
            short.add(s)
        for n in {x for x in names | short if len(x) >= 3}:
            entries.append((n, re.compile(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", re.I), c))
    entries.sort(key=lambda e: -len(e[0]))

    TITLES = r"(?:AI |co-|global |group |interim |deputy |executive )*(?:CEO|CFO|COO|CTO|CPO|CMO|chief [a-z]+ officer|president|founder|co-founder|chair(?:man|woman)?|executive chair(?:man)?)"

    def is_guest(n: str, text: str) -> bool:
        """True when the text names an executive OF this company: 'Acme CEO', 'Acme's CFO', 'CEO of Acme'."""
        e = re.escape(n)
        return bool(re.search(rf"(?<![A-Za-z0-9]){e}(?:'s|’s)?,? (?:{TITLES})\b", text, re.I)
                    or re.search(rf"\b(?:{TITLES})(?: and [a-z-]+)? (?:of|at) (?:the )?{e}(?![A-Za-z0-9])", text, re.I))

    def match(title: str, body: str = "", strict: bool = False):
        """strict (podcasts): an executive of the company must be named. Otherwise (press releases):
        the company named earliest in the title, which is the issuer rather than the host bank."""
        if strict:
            for n, rx, c in entries:
                if rx.search(title) and is_guest(n, title):
                    return c, f"title: {n} executive"
            # In show notes the executive must be introduced as the guest, not merely mentioned.
            cue = r"(?:joins?|joined by|guest|sits? down with|speaks? (?:with|to)|talks? (?:with|to)|interviews?|conversation with|welcomes?)"
            for n, rx, c in entries:
                if rx.search(body) and is_guest(n, body):
                    for m in rx.finditer(body):
                        if re.search(cue, body[max(0, m.start() - 160): m.end() + 120], re.I):
                            return c, f"description: {n} executive is the guest"
            return None
        best = None
        for n, rx, c in entries:
            m = rx.search(title)
            if not m:
                continue
            if (n.lower() in COMMON_WORDS or len(n) <= 4) and m.group(0) != n:
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), c, f"title: {n}")
        if best:
            return best[1], best[2]
        t = re.search(r"\((?:NYSE|NASDAQ|Nasdaq|NYSE American|TSX)\s*:\s*([A-Z.]{1,6})\s*\)", title + " " + body)
        if t:
            for c in companies:
                if c["ticker"] == t.group(1):
                    return c, f"ticker: {t.group(1)}"
        return None

    return match


# ---------------------------------------------------------------- discovery
def strip_tags(s: str) -> str:
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s or "", flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_date(s: str) -> dt.date | None:
    try:
        return email.utils.parsedate_to_datetime(s).date()
    except Exception:
        try:
            return dt.date.fromisoformat((s or "")[:10])
        except Exception:
            return None


def resolve_feed(line: str) -> tuple[str, str]:
    """feeds.txt line -> (show name, rss url). A line is either 'Show name' or 'Show name | rss url'."""
    if "|" in line:
        name, url = [x.strip() for x in line.rsplit("|", 1)]
        return name, url
    q = urllib.parse.urlencode({"term": line, "entity": "podcast", "limit": 1})
    for attempt in range(4):  # the directory allows about 20 lookups a minute
        try:
            res = json.loads(fetch(f"https://itunes.apple.com/search?{q}"))
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(20)
    time.sleep(3)
    if not res.get("results"):
        raise ValueError("not found in the Apple Podcasts directory")
    return res["results"][0]["collectionName"], res["results"][0]["feedUrl"]


def queue(con, **row) -> bool:
    row.setdefault("discovered_utc", now())
    cols = ", ".join(row)
    cur = con.execute(f"INSERT OR IGNORE INTO transcripts ({cols}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    return cur.rowcount > 0


def discover_podcasts(con, match, days: int) -> int:
    feeds_file = HERE / "feeds.txt"
    cache_file = HERE / "data" / "feed_urls.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    cutoff = dt.date.today() - dt.timedelta(days=days)
    added = 0
    for line in feeds_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            name, url = cache[line] if line in cache else resolve_feed(line)
            if line not in cache:
                cache[line] = [name, url]
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(cache, indent=1))
            root = ET.fromstring(fetch(url, 60).encode("utf-8"))
        except Exception as exc:
            log(f"feed skipped: {line[:50]} ({str(exc)[:80]})")
            continue
        seen = 0
        for item in root.iter("item"):
            pub = parse_date(item.findtext("pubDate") or "")
            if not pub or pub < cutoff:
                continue
            seen += 1
            title = strip_tags(item.findtext("title") or "")
            desc = strip_tags(item.findtext("description") or "")[:3000]
            hit = match(title, desc, strict=True)
            if not hit:
                continue
            enc = item.find("enclosure")
            media = enc.get("url") if enc is not None else None
            page = (item.findtext("link") or "").strip() or media
            if not page:
                continue
            c, reason = hit
            if queue(con, source_type="podcast", ticker=c["ticker"], company=c["name"], show_or_event=name,
                     title=title, event_date=pub.isoformat(), page_url=page, media_url=media,
                     match_reason=reason, not_before=pub.isoformat()):
                added += 1
                log(f"queued podcast: {c['ticker']} | {name} | {title[:70]}")
        log(f"feed checked: {name} ({seen} episodes in window)")
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cache, indent=1))
    return added


def discover_podcast_directory(con, companies: list[dict], match, days: int, budget_min: float) -> int:
    """Search the Apple Podcasts episode directory for every company ('<name> CEO'), newest first."""
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    state_file = HERE / "data" / "directory_cursor.json"
    start = json.loads(state_file.read_text())["next"] if state_file.exists() else 0
    order = companies[start:] + companies[:start]  # resume where the last run stopped
    t0, added, done = time.time(), 0, 0
    for c in order:
        if (time.time() - t0) / 60 > budget_min:
            break
        done += 1
        q = urllib.parse.urlencode({"term": f"{c['name']} CEO", "entity": "podcastEpisode", "limit": 40})
        try:
            res = json.loads(fetch(f"https://itunes.apple.com/search?{q}")).get("results", [])
        except Exception:
            time.sleep(20)
            continue
        time.sleep(3.1)  # about 20 lookups a minute are allowed
        one = build_matcher([c])
        for r in res:
            if (r.get("releaseDate") or "")[:10] < cutoff:
                continue
            title, desc = r.get("trackName") or "", strip_tags(r.get("description") or "")[:3000]
            hit = one(title, desc, strict=True)
            media, page = r.get("episodeUrl"), r.get("trackViewUrl") or r.get("episodeUrl")
            if not hit or not page:
                continue
            # Keep interviews, drop news read-outs: at least 12 minutes long and worded as a conversation.
            if (r.get("trackTimeMillis") or 0) < 12 * 60 * 1000:
                continue
            if not re.search(r"\b(with|interview|conversation|joins?|joined by|guest|sits? down|speaks? (to|with)|talks? (to|with)|on (how|why|the)|Q&A|fireside)\b", title + " " + desc[:600], re.I):
                continue
            if media and con.execute("SELECT 1 FROM transcripts WHERE media_url=?", (media,)).fetchone():
                continue
            if queue(con, source_type="podcast", ticker=c["ticker"], company=c["name"], show_or_event=r.get("collectionName"),
                     title=title, event_date=r["releaseDate"][:10], page_url=page, media_url=media,
                     match_reason="directory search | " + hit[1], not_before=r["releaseDate"][:10]):
                added += 1
                log(f"queued podcast: {c['ticker']} | {r.get('collectionName')} | {title[:70]}")
    nxt = (start + done) % max(len(companies), 1)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"next": nxt}))
    log(f"podcast directory: {done} of {len(companies)} companies searched this run, {added} queued")
    return added


def discover_youtube(con, companies: list[dict], match, days: int, searches: int) -> int:
    """Channel uploads plus a rotating per-company search, using the YouTube Data API."""
    if not os.environ.get("YOUTUBE_API_KEY"):
        log("youtube: YOUTUBE_API_KEY not set, skipped")
        return 0
    import youtube as yt

    added, vids = 0, []
    chan_file = HERE / "youtube_channels.txt"
    for line in chan_file.read_text().splitlines() if chan_file.exists() else []:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            cid = yt.resolve_channel(line)
            got = yt.channel_uploads(cid, days) if cid else []
            vids += got
            log(f"youtube channel checked: {line} ({len(got)} videos in window)")
        except Exception as exc:
            log(f"youtube channel skipped: {line} ({str(exc)[:80]})")
    # Each search costs 100 of the 10,000 daily quota units, so companies are covered in rotation.
    cur_file = HERE / "data" / "youtube_cursor.json"
    start = json.loads(cur_file.read_text())["next"] if cur_file.exists() else 0
    order = (companies[start:] + companies[:start])[:searches]
    for c in order:
        try:
            vids += yt.search(f"{c['name']} CEO interview", days, 8)
        except Exception as exc:
            log(f"youtube search stopped: {str(exc)[:100]}")
            break
    cur_file.parent.mkdir(parents=True, exist_ok=True)
    cur_file.write_text(json.dumps({"next": (start + len(order)) % max(len(companies), 1)}))
    for v in {v["id"]: v for v in vids}.values():
        if v["minutes"] < 8:
            continue
        hit = match(v["title"], v["description"], strict=True)
        if not hit:
            continue
        c, reason = hit
        if queue(con, source_type="youtube", ticker=c["ticker"], company=c["name"], show_or_event=v["channel"],
                 title=v["title"], event_date=v["published"], page_url=f"https://www.youtube.com/watch?v={v['id']}",
                 match_reason="youtube | " + reason, not_before=v["published"]):
            added += 1
            log(f"queued youtube: {c['ticker']} | {v['channel']} | {v['title'][:70]}")
    log(f"youtube: {len(order)} company searches, {added} queued")
    return added


def record_for(r) -> dict:
    return {k: r[k] for k in ("source_type", "ticker", "company", "show_or_event", "title", "event_date", "page_url",
                              "media_url", "match_reason", "duration", "model", "words", "transcribed_utc", "transcript")}


def store_pending(con) -> int:
    """Write every finished transcript that is not yet in S3 / Databricks."""
    import storage
    if not storage.configured():
        return 0
    n = 0
    for r in con.execute("SELECT * FROM transcripts WHERE status='done' AND stored_at IS NULL AND transcript IS NOT NULL").fetchall():
        try:
            where = storage.put(record_for(r))
            con.execute("UPDATE transcripts SET stored_at=? WHERE id=?", (" | ".join(where), r["id"]))
            con.commit()
            n += 1
        except Exception as exc:
            log(f"  storage failed for #{r['id']}: {str(exc)[:200]}")
    log(f"stored {n} transcript(s) in {', '.join(storage.configured())}")
    return n


def load_directory(companies: list[dict]) -> list[dict]:
    if not IR_DIRECTORY.exists():
        return []
    want = {c["ticker"] for c in companies}
    with open(IR_DIRECTORY, newline="") as f:
        return [r for r in csv.DictReader(f) if r["ir_url"] and r["ticker"] in want]


def discover_ir_sites(con, companies: list[dict], concurrency: int, recent_days: int = 10) -> int:
    """Open every investor-relations site in the directory and queue new conference webcast links."""
    import ir_sites

    rows = load_directory(companies)
    names = {c["ticker"]: c["name"] for c in companies}
    log(f"investor sites: crawling {len(rows)} of {len(companies)} companies")
    results = ir_sites.crawl_directory(rows, concurrency, lambda i, n: log(f"  {i}/{n} investor sites read"))
    today, added, ok = dt.date.today(), 0, 0
    for res in results:
        ok += res["ok"]
        t = res["ticker"]
        baseline = not con.execute("SELECT 1 FROM seen_links WHERE ticker=? LIMIT 1", (t,)).fetchone()
        for e in res["events"]:
            if con.execute("SELECT 1 FROM seen_links WHERE url=?", (e["url"],)).fetchone():
                continue
            con.execute("INSERT INTO seen_links VALUES (?,?,?)", (e["url"], t, now()))
            d = dt.date.fromisoformat(e["date"]) if e["date"] else None
            # Dated: take sessions from the last `recent_days` and upcoming ones. Undated: only links that
            # appear after the first crawl of that site (the first crawl records the back catalogue).
            if (d and d >= today - dt.timedelta(days=recent_days)) or (d is None and not baseline):
                if queue(con, source_type=e.get("kind", "conference"), ticker=t, company=names.get(t, ""), show_or_event=e["title"],
                         title=e["title"], event_date=e["date"], page_url=e["url"], match_reason="investor site",
                         not_before=e["date"] or today.isoformat()):
                    added += 1
                    log(f"queued {e.get('kind', 'conference')}: {t} | {e['date']} | {e['title'][:80]}")
    con.commit()
    log(f"investor sites: {ok} of {len(rows)} read, {added} queued")
    return added


def event_date_from(text: str, published: dt.date) -> dt.date | None:
    """First date in the release that falls after its publication date."""
    for m in DATE_RE.finditer(text):
        month = [x.lower() for x in MONTH_ABBR.split("|")].index(m.group(1).lower()[:3]) + 1
        year = int(m.group(3)) if m.group(3) else published.year
        try:
            d = dt.date(year, month, int(m.group(2)))
        except ValueError:
            continue
        if not m.group(3) and d < published:
            d = d.replace(year=year + 1)
        if published < d <= published + dt.timedelta(days=120):  # the dateline itself is not the event
            return d
    return None


def discover_conferences(con, match) -> int:
    added = 0
    for feed in PR_FEEDS:
        try:
            root = ET.fromstring(fetch(feed).encode("utf-8"))
        except Exception as exc:
            log(f"press-release feed skipped: {feed[:60]} ({str(exc)[:60]})")
            continue
        for item in root.iter("item"):
            title = strip_tags(item.findtext("title") or "")
            if not CONF_TITLE.search(title) or EARNINGS_TITLE.search(title):
                continue
            hit = match(title, "")
            if not hit:
                continue
            link = (item.findtext("link") or "").strip()
            pub = parse_date(item.findtext("pubDate") or "") or dt.date.today()
            try:
                page = fetch(link)
            except Exception as exc:
                log(f"release not fetched: {link[:70]} ({str(exc)[:50]})")
                continue
            text = strip_tags(page)
            start = max(text.find("/PRNewswire/"), text.find("(GLOBE NEWSWIRE)"), text.find("(BUSINESS WIRE)"))
            if start < 0:
                start = max(text.rfind(title[:40]), 0)
            body = text[start: start + 6000]
            links = [html.unescape(u) for u in dict.fromkeys(re.findall(r'href="(https?://[^"]+)"', page))]
            ir = next((u for u in links if re.search(r"//(investors?|ir)\.|/investors?(-relations)?(/|$)", u, re.I)), None)
            urls = [u for u in links if WEBCAST_HOSTS.search(u)]
            c, reason = hit
            ev = event_date_from(body, pub)
            # Most releases only say "webcast available on our investor site". Those are stored as
            # needs_url with the investor-site link; `run` looks for the webcast link there after the session.
            for u in urls or [link]:
                if queue(con, source_type="conference", ticker=c["ticker"], company=c["name"], show_or_event=title,
                         title=title, event_date=ev.isoformat() if ev else None, page_url=u,
                         match_reason=reason + ("" if urls else " | no webcast link in release"),
                         not_before=(ev or pub).isoformat(), ir_url=ir,
                         status="queued" if urls else "needs_url"):
                    added += 1
                    log(f"queued conference: {c['ticker']} | {title[:80]} | {ev}")
    return added


# ---------------------------------------------------------------- run / export
STOP = set("the a an to at of and in on for its will with annual global conference present presents participate "
           "speak fireside chat investor investors th st nd rd inc corp company group upcoming host webcast".split())


def resolve_webcast(ir_url: str, title: str, company: str) -> str | None:
    """Open the investor site (and its events page) and return the webcast link for this event."""
    from playwright.sync_api import sync_playwright

    comp = {w.lower() for w in re.findall(r"[A-Za-z]+", company)}
    keys = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z.&]+", title) if w.lower() not in STOP and w.lower() not in comp]
    grab = """() => Array.from(document.querySelectorAll('a[href]')).map(a => {
        let n = a, t = '';
        for (let i = 0; i < 4 && n; i++) { t = n.innerText || ''; if (t.length > 60) break; n = n.parentElement; }
        const h = typeof a.href === 'string' ? a.href : ((a.href && a.href.baseVal) || '');
        return {href: h, text: (a.innerText || '').trim().slice(0, 80), ctx: t.slice(0, 400)};
    })"""
    with sync_playwright() as pw:
        launch = {"headless": True}
        if os.environ.get("LOOKVEST_CHROMIUM"):
            launch["executable_path"] = os.environ["LOOKVEST_CHROMIUM"]
        browser = pw.chromium.launch(**launch)
        page = browser.new_context(user_agent=UA).new_page()
        todo, seen, cands = [ir_url], set(), []
        while todo and len(seen) < 5:
            url = todo.pop(0)
            if url in seen:
                continue
            seen.add(url)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                page.wait_for_timeout(4_000)
                links = page.evaluate(grab)
            except Exception as exc:
                log(f"  investor page not loaded: {url[:70]} ({str(exc)[:60]})")
                continue
            for l in links:
                if WEBCAST_HOSTS.search(l["href"]) and "/events" not in urllib.parse.urlparse(l["href"]).path.rstrip("/")[-8:]:
                    score = sum(k in l["ctx"].lower() or k in l["href"].lower() for k in keys)
                    cands.append((score, l["href"]))
                elif re.search(r"events?( (&|and) presentations?)?$|^events|past events|webcasts?", l["text"], re.I) \
                        and urllib.parse.urlparse(l["href"]).netloc == urllib.parse.urlparse(page.url).netloc:
                    todo.append(l["href"])
        browser.close()
    cands.sort(reverse=True)
    if cands and cands[0][0] > 0:
        return cands[0][1]
    return None


def run(con, limit: int, model: str, max_attempts: int, out_dir: Path, budget_min: float = 1e9) -> None:
    import transcribe_webcast as tw

    t0 = time.time()
    if os.environ.get("LOOKVEST_REG_EMAIL") and os.environ.get("LOOKVEST_REG_NAME"):
        con.execute("UPDATE transcripts SET status='queued' WHERE status='needs_registration'")
        con.commit()

    today = dt.date.today().isoformat()
    for r in con.execute("SELECT * FROM transcripts WHERE status='needs_url' AND ir_url IS NOT NULL AND attempts < ? "
                         "AND (not_before IS NULL OR not_before <= ?)", (max_attempts, today)).fetchall():
        log(f"#{r['id']} {r['ticker']} looking for the webcast link on {r['ir_url'][:60]}")
        try:
            link = resolve_webcast(r["ir_url"], r["title"] or "", r["company"] or "")
        except Exception as exc:
            link, _ = None, log(f"  resolver error: {str(exc)[:120]}")
        if link and not con.execute("SELECT 1 FROM transcripts WHERE page_url=?", (link,)).fetchone():
            log(f"  found: {link[:100]}")
            con.execute("UPDATE transcripts SET page_url=?, status='queued' WHERE id=?", (link, r["id"]))
        else:
            con.execute("UPDATE transcripts SET attempts=attempts+1, error='webcast link not found on investor site' WHERE id=?", (r["id"],))
        con.commit()
    rows = con.execute(
        "SELECT * FROM transcripts WHERE status IN ('queued','failed') AND attempts < ? "
        "AND (not_before IS NULL OR not_before <= ?) ORDER BY event_date DESC LIMIT ?", (max_attempts, today, limit)).fetchall()
    log(f"{len(rows)} item(s) to process")
    for r in rows:
        if (time.time() - t0) / 60 > budget_min:
            log("time budget used up; the rest stays queued for the next run")
            break
        if r["source_type"] == "earnings" and os.environ.get("LOOKVEST_SKIP_EARNINGS"):
            continue
        src = r["media_url"] or r["page_url"]
        base = tw.slugify(f"{r['event_date'] or ''}-{r['show_or_event'] or ''}-{r['title'] or r['id']}")
        log(f"#{r['id']} {r['ticker']} {r['title'][:70] if r['title'] else src}")
        try:
            if r["source_type"] == "youtube":
                import youtube as yt
                segs = yt.transcript(r["page_url"].split("v=")[-1])
                if not segs:
                    raise RuntimeError("no YouTube transcript available (or YouTube refused this machine)")
                text = yt.as_paragraphs(segs)
                last = segs[-1]["start"]
                res = {"text": text, "segments": [], "meta": {"duration": tw.fmt_ts(last), "words": len(text.split()), "media_url": None}}
                used_model = "youtube captions"
            else:
                res = tw.process(src, out_dir, ticker=r["ticker"] or "", company=r["company"] or "", model=model, base=base)
                used_model = model
            con.execute(
                "UPDATE transcripts SET status='done', attempts=attempts+1, error=NULL, duration=?, model=?, words=?, "
                "transcript=?, segments_json=?, media_url=COALESCE(media_url, ?), transcribed_utc=? WHERE id=?",
                (res["meta"]["duration"], used_model, res["meta"]["words"], res["text"], None,
                 res["meta"].get("media_url"), now(), r["id"]))
        except tw.RegistrationNeeded:
            log("  registration form: waiting for LOOKVEST_REG_* details")
            con.execute("UPDATE transcripts SET status='needs_registration', error='registration form; set LOOKVEST_REG_* details' WHERE id=?", (r["id"],))
        except (Exception, SystemExit) as exc:
            log(f"  failed: {str(exc)[:200]}")
            con.execute("UPDATE transcripts SET status='failed', attempts=attempts+1, error=? WHERE id=?",
                        (str(exc)[:500], r["id"]))
        con.commit()


def _after_run(con):
    try:
        store_pending(con)
    except Exception as exc:
        log(f"storage step failed: {str(exc)[:200]}")


EXPORT_COLS = ["id", "source_type", "ticker", "company", "show_or_event", "title", "event_date", "page_url",
               "media_url", "match_reason", "discovered_utc", "status", "duration", "model", "words",
               "transcribed_utc", "transcript"]


def export(con, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rows = [dict(r) for r in con.execute(f"SELECT {', '.join(EXPORT_COLS)} FROM transcripts WHERE status='done' ORDER BY id")]
    with open(out / "transcripts.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EXPORT_COLS)
        w.writeheader()
        w.writerows(rows)
    with open(out / "transcripts.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
        pq.write_table(pa.Table.from_pylist(rows) if rows else pa.table({c: [] for c in EXPORT_COLS}), out / "transcripts.parquet")
        extra = " + transcripts.parquet"
    except ImportError:
        extra = " (install pyarrow for Parquet)"
    log(f"exported {len(rows)} transcript(s) to {out}/transcripts.csv, transcripts.jsonl{extra}")


def status(con) -> None:
    for r in con.execute("SELECT status, source_type, COUNT(*) n FROM transcripts GROUP BY 1,2 ORDER BY 1,2"):
        print(f"{r['status']:10} {r['source_type']:11} {r['n']}")
    print()
    for r in con.execute("SELECT id, status, ticker, event_date, source_type, show_or_event, title, words, error "
                         "FROM transcripts ORDER BY COALESCE(event_date,'') DESC, id DESC LIMIT 40"):
        tail = f"{r['words']:,} words" if r["words"] else (r["error"] or "")[:60]
        print(f"#{r['id']:<4} {r['status']:9} {(r['ticker'] or ''):6} {r['event_date'] or '          '} "
              f"{r['source_type']:10} {(r['title'] or '')[:58]:58} {tail}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Lookvest transcript tracker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="find new podcast episodes and conference webcasts")
    d.add_argument("--days", type=int, default=7, help="podcast look-back in days")
    d.add_argument("--companies", help="CSV with ticker,name,aliases (default: the Lookvest Data Portal list)")
    d.add_argument("--only", choices=["feeds", "directory", "press", "ir", "youtube"])
    d.add_argument("--youtube-searches", type=int, default=80, help="per-company YouTube searches per run (100 quota units each)")
    d.add_argument("--directory-minutes", type=float, default=70, help="time budget for the per-company podcast search")
    d.add_argument("--concurrency", type=int, default=6, help="investor sites opened at once")
    dy = sub.add_parser("daily", help="everything: discover across all portal tickers, transcribe, export")
    dy.add_argument("--companies")
    dy.add_argument("--only", choices=["feeds", "directory", "press", "ir", "youtube"])
    dy.add_argument("--youtube-searches", type=int, default=80)
    dy.add_argument("--days", type=int, default=7)
    dy.add_argument("--hours", type=float, default=4.0, help="total time budget")
    dy.add_argument("--directory-minutes", type=float, default=70)
    dy.add_argument("--concurrency", type=int, default=6)
    dy.add_argument("--model", default="small.en")
    dy.add_argument("--out", default=str(HERE / "data" / "transcripts"))
    a = sub.add_parser("add", help="queue one webcast or episode by hand")
    a.add_argument("url")
    a.add_argument("--ticker", default="")
    a.add_argument("--company", default="")
    a.add_argument("--title", default="")
    a.add_argument("--date", default="", help="session date, YYYY-MM-DD")
    a.add_argument("--find-on", action="store_true", help="URL is an investor-relations page: find the webcast link for --title on it")
    r = sub.add_parser("run", help="download and transcribe queued items")
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--model", default="small.en")
    r.add_argument("--max-attempts", type=int, default=5, help="replays are often posted a day late, so failures are retried")
    r.add_argument("--out", default=str(HERE / "data" / "transcripts"))
    e = sub.add_parser("export", help="write CSV / JSONL / Parquet for Snowflake or Databricks")
    e.add_argument("--out", default=str(HERE / "data" / "export"))
    sub.add_parser("status")
    sub.add_parser("store", help="write finished transcripts to S3 / Databricks (see storage.py)")
    sub.add_parser("state-save", help="write the tracking state (no transcript text) to state/")
    sub.add_parser("state-load", help="rebuild the database from state/")
    pe = sub.add_parser("pending", help="transcripts not yet handed to the Management Signal brief, as JSON")
    pe.add_argument("--out", default=str(HERE / "data" / "handoff"))
    me = sub.add_parser("mark-sent", help="mark transcripts as handed over")
    me.add_argument("ids", nargs="+", type=int)
    dm = sub.add_parser("directory-missing", help="portal tickers with no investor site on file")
    dm.add_argument("--limit", type=int, default=40)
    si = sub.add_parser("set-ir", help="record an investor site: set-ir TICKER URL")
    si.add_argument("ticker")
    si.add_argument("url")
    args = ap.parse_args()

    con = db()
    if args.cmd in ("discover", "daily"):
        t_start = time.time()
        companies = load_companies(args.companies)
        match = build_matcher(companies)
        only = getattr(args, "only", None)
        n = 0
        for name, fn in (("feeds", lambda: discover_podcasts(con, match, args.days)),
                         ("youtube", lambda: discover_youtube(con, companies, match, args.days, args.youtube_searches)),
                         ("press", lambda: discover_conferences(con, match)),
                         ("ir", lambda: discover_ir_sites(con, companies, args.concurrency)),
                         ("directory", lambda: discover_podcast_directory(con, companies, match, args.days, args.directory_minutes))):
            if only in (None, name):
                try:
                    n += fn()
                except Exception as exc:  # one source failing must not stop the others
                    log(f"{name} discovery failed: {str(exc)[:200]}")
        log(f"{n} new item(s) queued")
        if args.cmd == "daily":
            left = args.hours * 60 - (time.time() - t_start) / 60
            run(con, 10_000, args.model, 5, Path(args.out), budget_min=max(left, 5))
            _after_run(con)
            export(con, HERE / "data" / "export")
            status(con)
    elif args.cmd == "add":
        ok = queue(con, source_type="manual", ticker=args.ticker.upper(), company=args.company, title=args.title,
                   show_or_event=args.title, event_date=args.date or None, page_url=args.url,
                   not_before=args.date or None, match_reason="added by hand",
                   ir_url=args.url if args.find_on else None, status="needs_url" if args.find_on else "queued")
        log("queued" if ok else "already tracked")
    elif args.cmd == "run":
        run(con, args.limit, args.model, args.max_attempts, Path(args.out))
        _after_run(con)
    elif args.cmd == "store":
        store_pending(con)
    elif args.cmd == "export":
        export(con, Path(args.out))
    elif args.cmd == "status":
        status(con)
    elif args.cmd == "state-save":
        # Everything needed to avoid repeats tomorrow, and nothing else: transcript text is NOT written here.
        sd = HERE / "state"
        sd.mkdir(exist_ok=True)
        keep = [c for c in [r[1] for r in con.execute("PRAGMA table_info(transcripts)")] if c not in ("transcript", "segments_json", "id")]
        with open(sd / "items.jsonl", "w") as f:
            for r in con.execute(f"SELECT {', '.join(keep)} FROM transcripts ORDER BY page_url"):
                f.write(json.dumps(dict(r), sort_keys=True) + "\n")
        with open(sd / "seen_links.jsonl", "w") as f:
            for r in con.execute("SELECT * FROM seen_links ORDER BY url"):
                f.write(json.dumps(dict(r)) + "\n")
        cur = HERE / "data" / "directory_cursor.json"
        (sd / "directory_cursor.json").write_text(cur.read_text() if cur.exists() else '{"next": 0}')
        log("state saved")
    elif args.cmd == "state-load":
        sd = HERE / "state"
        n = 0
        if (sd / "items.jsonl").exists():
            for line in open(sd / "items.jsonl"):
                r = json.loads(line)
                # Transcribed but never handed over: the text was lost with the last machine, so redo it.
                if r.get("status") == "done" and not r.get("emailed_utc"):
                    r.update(status="queued", attempts=0)
                n += queue(con, **r)
        if (sd / "seen_links.jsonl").exists():
            con.executemany("INSERT OR IGNORE INTO seen_links VALUES (:url, :ticker, :first_seen)",
                            [json.loads(l) for l in open(sd / "seen_links.jsonl")])
            con.commit()
        if (sd / "directory_cursor.json").exists():
            (HERE / "data").mkdir(exist_ok=True)
            (HERE / "data" / "directory_cursor.json").write_text((sd / "directory_cursor.json").read_text())
        log(f"state loaded: {n} tracked items")
    elif args.cmd == "pending":
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        items = []
        for r in con.execute("SELECT * FROM transcripts WHERE status='done' AND emailed_utc IS NULL ORDER BY event_date DESC"):
            kind = {"podcast": "Podcast", "youtube": "Interview", "earnings": "Earnings call"}.get(r["source_type"], "Conference")
            f = out / f"{r['id']}.txt"
            f.write_text(
                f"LOOKVEST TRANSCRIPT\nTicker: {r['ticker']}\nCompany: {r['company']}\nType: {kind}\n"
                f"Event or show: {r['show_or_event']}\nTitle: {r['title']}\nDate: {r['event_date']}\n"
                f"Source URL: {r['page_url']}\nDuration: {r['duration']}\nWords: {r['words']}\n"
                f"Machine transcript from audio ({r['model']}). Speakers are not labelled; names and figures can be misheard.\n\n"
                f"{r['transcript']}")
            items.append({"id": r["id"], "ticker": r["ticker"], "company": r["company"], "type": kind,
                          "event": r["show_or_event"], "title": r["title"], "date": r["event_date"],
                          "source_url": r["page_url"], "words": r["words"], "file": str(f)})
        print(json.dumps(items, indent=1))
    elif args.cmd == "mark-sent":
        con.executemany("UPDATE transcripts SET emailed_utc=? WHERE id=?", [(now(), i) for i in args.ids])
        con.commit()
    elif args.cmd == "directory-missing":
        have = {}
        if IR_DIRECTORY.exists():
            with open(IR_DIRECTORY, newline="") as f:
                have = {r["ticker"]: r for r in csv.DictReader(f)}
        missing = [c for c in load_companies() if not have.get(c["ticker"], {}).get("ir_url")]
        print(json.dumps({"missing_total": len(missing), "next": missing[:args.limit]}, indent=1))
    elif args.cmd == "set-ir":
        rows = []
        if IR_DIRECTORY.exists():
            with open(IR_DIRECTORY, newline="") as f:
                rows = list(csv.DictReader(f))
        hit = next((r for r in rows if r["ticker"] == args.ticker), None)
        if hit:
            hit.update(ir_url=args.url, method="web search")
        else:
            name = next((c["name"] for c in load_companies() if c["ticker"] == args.ticker), "")
            rows.append({"ticker": args.ticker, "name": name, "website": "", "ir_url": args.url, "method": "web search"})
        with open(IR_DIRECTORY, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["ticker", "name", "website", "ir_url", "method"])
            w.writeheader()
            w.writerows(rows)
        log(f"{args.ticker} investor site recorded")


if __name__ == "__main__":
    main()
