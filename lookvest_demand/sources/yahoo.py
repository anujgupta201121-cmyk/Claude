"""Yahoo Finance trending tickers (most-viewed right now)."""
from __future__ import annotations

import pandas as pd

from ..http import Http
from . import signals

URL = "https://query1.finance.yahoo.com/v1/finance/trending/US"


def parse(d: dict) -> list:
    res = ((d.get("finance") or {}).get("result") or [{}])[0]
    syms = [q["symbol"] for q in res.get("quotes", []) if q.get("symbol", "").isalpha()]
    n = len(syms)
    return [("yahoo", s, "trending_rank_score", round(1 - i / n, 3)) for i, s in enumerate(syms)]


def trending(http: Http, count: int = 50) -> pd.DataFrame:
    d = http.get_json(URL, params={"count": count})
    return signals(parse(d) if d else [])
