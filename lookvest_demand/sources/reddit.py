"""Reddit demand.

Two routes, both free:
  * ApeWisdom's public API: mention counts per ticker across the investing subreddits. No key.
  * Reddit's official API, used when REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET are set (a free
    "script" app at reddit.com/prefs/apps). This one also gives post text, so it finds data requests.
"""
from __future__ import annotations

import html
import logging
import os

import pandas as pd
import requests

from ..http import Http
from ..text import WORDLIKE, classify_ask, tickers as find_tickers
from . import asks, signals

log = logging.getLogger("lookvest.reddit")
APE = "https://apewisdom.io/api/v1.0/filter/all-stocks/page/{}"


def apewisdom(http: Http, pages: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows, meta = [], []
    for p in range(1, pages + 1):
        d = http.get_json(APE.format(p))
        if not d:
            break
        for x in d.get("results", []):
            t = str(x["ticker"]).replace(".", "-")
            if t in WORDLIKE:
                continue
            now, prev = float(x.get("mentions") or 0), float(x.get("mentions_24h_ago") or 0)
            rows.append(("reddit", t, "mentions", now))
            rows.append(("reddit", t, "mentions_48h", now + prev))  # steadier than one day on its own
            rows.append(("reddit", t, "upvotes", float(x.get("upvotes") or 0)))
            if prev > 0:
                rows.append(("reddit", t, "mentions_change", round(now / prev - 1, 3)))
            meta.append({"ticker": t, "name": html.unescape(x.get("name") or "")})
        if p >= int(d.get("pages") or 1):
            break
    return signals(rows), pd.DataFrame(meta, columns=["ticker", "name"])


def _token(user_agent: str) -> str | None:
    cid, secret = os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        return None
    try:
        r = requests.post("https://www.reddit.com/api/v1/access_token", auth=(cid, secret),
                          data={"grant_type": "client_credentials"}, headers={"User-Agent": user_agent}, timeout=20)
        r.raise_for_status()
        return r.json().get("access_token")
    except (requests.RequestException, ValueError) as e:
        log.warning("Reddit login failed: %s", e.__class__.__name__)
        return None


def parse_posts(posts: list[dict], universe: set[str]) -> tuple[list, list]:
    """posts are Reddit 'data' dicts. Returns (mention rows, ask rows)."""
    mentions: dict[str, int] = {}
    ask_rows = []
    for p in posts:
        text = f"{p.get('title', '')}\n{p.get('selftext', '')}"
        found = find_tickers(text, universe)
        for t in found:
            mentions[t] = mentions.get(t, 0) + 1
        ask = classify_ask(text)
        if ask:
            url = "https://www.reddit.com" + p.get("permalink", "")
            created = pd.to_datetime(p.get("created_utc", 0), unit="s", utc=True).isoformat()
            for t in found or {""}:
                for topic in ask:
                    ask_rows.append(("reddit", t, topic, (p.get("title") or "")[:400], url, created))
    return [("reddit_api", t, "mentions", float(n)) for t, n in mentions.items()], ask_rows


def official(http: Http, subreddits, universe: set[str], user_agent: str) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """None when no credentials are configured."""
    token = _token(user_agent)
    if not token:
        return None
    posts = []
    for sub in subreddits:
        d = http.get_json(f"https://oauth.reddit.com/r/{sub}/new", params={"limit": 100},
                          headers={"Authorization": f"Bearer {token}"})
        posts += [c["data"] for c in ((d or {}).get("data") or {}).get("children", [])]
    rows, ask_rows = parse_posts(posts, universe)
    return signals(rows), asks(ask_rows)
