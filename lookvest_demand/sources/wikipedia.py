"""Wikipedia pageviews (official Wikimedia REST API): how many people looked the company up."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pandas as pd

from ..http import Http
from . import signals

API = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/{}/daily/{}/{}"


def parse(ticker: str, d: dict) -> list:
    views = [i["views"] for i in d.get("items", [])]
    if len(views) < 8:
        return []
    last7, before = views[-7:], views[:-7]
    rows = [("wikipedia", ticker, "views_7d", float(sum(last7)))]
    base = sum(before) / len(before)
    if base > 0:
        rows.append(("wikipedia", ticker, "views_change", round(sum(last7) / 7 / base - 1, 3)))
    return rows


def pageviews(http: Http, titles: dict[str, str], today: datetime | None = None) -> pd.DataFrame:
    """titles: ticker -> Wikipedia article title."""
    end = (today or datetime.now(timezone.utc)) - timedelta(days=1)
    start = end - timedelta(days=27)
    rows = []
    for t, title in titles.items():
        d = http.get_json(API.format(quote(title, safe=""), start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
        if d is None:
            if "wikimedia.org" in http.refused:
                break
            continue
        rows += parse(t, d)
    return signals(rows)
