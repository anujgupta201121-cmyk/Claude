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
PORTAL_URL = "http://lookvestpublic.s3-website-us-east-1.amazonaws.com/data.html"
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
    if "ir_url" not in [r[1] for r in con.execute("PRAGMA table_info(transcripts)")]:
        con.execute("ALTER TABLE transcripts ADD COLUMN ir_url TEXT")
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
        page = fetch(PORTAL_URL)
        m = re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S)
        rows = json.loads(m.group(1))["co"]
        out = [{"ticker": str(r[2]).upper(), "name": r[1], "aliases": list(r[4] or []) if len(r) > 4 else []}
               for r in rows if len(r) > 2 and r[2]]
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
        return {href: a.href, text: (a.innerText || '').trim().slice(0, 80), ctx: t.slice(0, 400)};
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


def run(con, limit: int, model: str, max_attempts: int, out_dir: Path) -> None:
    import transcribe_webcast as tw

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
        src = r["media_url"] or r["page_url"]
        base = tw.slugify(f"{r['event_date'] or ''}-{r['show_or_event'] or ''}-{r['title'] or r['id']}")
        log(f"#{r['id']} {r['ticker']} {r['title'][:70] if r['title'] else src}")
        try:
            res = tw.process(src, out_dir, ticker=r["ticker"] or "", company=r["company"] or "", model=model, base=base)
            con.execute(
                "UPDATE transcripts SET status='done', attempts=attempts+1, error=NULL, duration=?, model=?, words=?, "
                "transcript=?, segments_json=?, media_url=COALESCE(media_url, ?), transcribed_utc=? WHERE id=?",
                (res["meta"]["duration"], model, res["meta"]["words"], res["text"], json.dumps(res["segments"]),
                 res["meta"].get("media_url"), now(), r["id"]))
        except (Exception, SystemExit) as exc:
            log(f"  failed: {str(exc)[:200]}")
            con.execute("UPDATE transcripts SET status='failed', attempts=attempts+1, error=? WHERE id=?",
                        (str(exc)[:500], r["id"]))
        con.commit()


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
    d.add_argument("--only", choices=["podcasts", "conferences"])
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
    args = ap.parse_args()

    con = db()
    if args.cmd == "discover":
        match = build_matcher(load_companies(args.companies))
        n = 0
        if args.only != "conferences":
            n += discover_podcasts(con, match, args.days)
        if args.only != "podcasts":
            n += discover_conferences(con, match)
        log(f"{n} new item(s) queued")
    elif args.cmd == "add":
        ok = queue(con, source_type="manual", ticker=args.ticker.upper(), company=args.company, title=args.title,
                   show_or_event=args.title, event_date=args.date or None, page_url=args.url,
                   not_before=args.date or None, match_reason="added by hand",
                   ir_url=args.url if args.find_on else None, status="needs_url" if args.find_on else "queued")
        log("queued" if ok else "already tracked")
    elif args.cmd == "run":
        run(con, args.limit, args.model, args.max_attempts, Path(args.out))
    elif args.cmd == "export":
        export(con, Path(args.out))
    elif args.cmd == "status":
        status(con)


if __name__ == "__main__":
    main()
