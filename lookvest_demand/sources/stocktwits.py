"""Stocktwits public endpoints: trending list, plus message rate and watchers per ticker."""
from __future__ import annotations

import pandas as pd

from ..http import Http
from ..text import classify_ask
from . import asks, signals

API = "https://api.stocktwits.com/api/2"


def trending(http: Http) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (signals, meta). meta carries Stocktwits' own sector/industry for tickers outside the S&P 500."""
    d = http.get_json(f"{API}/trending/symbols.json")
    rows, meta = [], []
    for s in (d or {}).get("symbols", []):
        if s.get("instrument_class") == "CRYPTO" or s.get("exchange") == "CRYPTO":
            continue
        t = s["symbol"].replace(".", "-")
        rows.append(("stocktwits", t, "trending_score", float(s.get("trending_score") or 0)))
        if s.get("watchlist_count") is not None:
            rows.append(("stocktwits", t, "watchers", float(s["watchlist_count"])))
        meta.append({"ticker": t, "name": s.get("title") or "", "sector": s.get("sector") or "",
                     "sub_industry": s.get("industry") or ""})
    return signals(rows), pd.DataFrame(meta, columns=["ticker", "name", "sector", "sub_industry"])


def parse_stream(ticker: str, d: dict) -> tuple[list, list]:
    rows, ask_rows = [], []
    sym, msgs = d.get("symbol") or {}, d.get("messages") or []
    if sym.get("watchlist_count") is not None:
        rows.append(("stocktwits", ticker, "watchers", float(sym["watchlist_count"])))
    ts = pd.to_datetime([m["created_at"] for m in msgs], utc=True) if msgs else []
    if len(ts) >= 2:
        hours = max((ts.max() - ts.min()).total_seconds() / 3600, 1 / 60)
        rows.append(("stocktwits", ticker, "msgs_per_hour", round((len(ts) - 1) / hours, 2)))
    n_ask = 0
    for m in msgs:
        body = m.get("body") or ""
        found = classify_ask(body)
        if found:
            n_ask += 1
            url = f"https://stocktwits.com/message/{m.get('id')}"
            for topic in found:
                ask_rows.append(("stocktwits", ticker, topic, body[:400], url, m.get("created_at")))
    if msgs:
        rows.append(("stocktwits", ticker, "ask_share", round(n_ask / len(msgs), 3)))
    return rows, ask_rows


def streams(http: Http, tickers: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows, ask_rows = [], []
    for t in tickers:
        d = http.get_json(f"{API}/streams/symbol/{t.replace('-', '.')}.json")
        if d is None:
            if "api.stocktwits.com" in http.refused:
                break
            continue
        r, a = parse_stream(t, d)
        rows += r
        ask_rows += a
    return signals(rows), asks(ask_rows)
