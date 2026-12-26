"""Google Trends search interest, via pytrends. Google rate-limits this hard; a refusal skips the source."""
from __future__ import annotations

import logging
import time

import pandas as pd

from . import signals

log = logging.getLogger("lookvest.gtrends")
ANCHOR = "SPY stock"  # in every batch, so batches can be put on one scale


def interest(tickers: list[str], geo: str = "US", timeframe: str = "today 1-m") -> pd.DataFrame:
    try:
        from pytrends.request import TrendReq
    except ImportError:
        log.warning("pytrends not installed; skipping Google Trends")
        return signals([])
    rows = []
    anchor_ticker = ANCHOR.split()[0]
    todo = [t for t in tickers if t != anchor_ticker]
    try:
        py = TrendReq(hl="en-US", tz=0, timeout=(10, 25))
        for i in range(0, len(todo), 4):
            batch = todo[i:i + 4]
            py.build_payload([f"{t} stock" for t in batch] + [ANCHOR], timeframe=timeframe, geo=geo)
            df = py.interest_over_time()
            if df.empty:
                continue
            anchor = df[ANCHOR].mean() or 1.0
            cols = {t: f"{t} stock" for t in batch}
            if i == 0 and anchor_ticker in tickers:
                cols[anchor_ticker] = ANCHOR
            for t, col in cols.items():
                s = df[col]
                rows.append(("google_trends", t, "search_interest", round(float(s.mean() / anchor), 3)))
                base = s.iloc[:-7].mean()
                if base > 0:
                    rows.append(("google_trends", t, "search_change", round(float(s.iloc[-7:].mean() / base - 1), 3)))
            time.sleep(1.5)
    except Exception as e:  # pytrends raises its own types for 429s and schema changes
        log.warning("Google Trends stopped early (%s); keeping %d rows", e.__class__.__name__, len(rows))
    return signals(rows)
