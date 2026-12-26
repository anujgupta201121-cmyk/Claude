"""Ticker -> company, GICS sector and sub-industry, Wikipedia page. Source: Wikipedia's S&P 500 list."""
from __future__ import annotations

import io
import logging
from pathlib import Path
from urllib.parse import unquote

import pandas as pd

from .http import Http

log = logging.getLogger("lookvest.universe")
URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
COLS = ["ticker", "name", "sector", "sub_industry", "wiki_title"]


def parse(html: str) -> pd.DataFrame:
    t = pd.read_html(io.StringIO(html), extract_links="body")[0]
    link = t["Security"].str[1].fillna("")
    return pd.DataFrame({
        "ticker": t["Symbol"].str[0].str.replace(".", "-", regex=False),
        "name": t["Security"].str[0],
        "sector": t["GICS Sector"].str[0],
        "sub_industry": t["GICS Sub-Industry"].str[0],
        "wiki_title": link.map(lambda u: unquote(u.rsplit("/wiki/", 1)[-1]) if "/wiki/" in u else ""),
    })


def load(http: Http, data_dir: Path, refresh: bool = False) -> pd.DataFrame:
    cache = data_dir / "universe.csv"
    if cache.exists() and not refresh:
        return pd.read_csv(cache, keep_default_na=False)
    r = http.get(URL)
    if r is None:
        log.warning("could not load the S&P 500 list; industries will be unclassified")
        return pd.DataFrame(columns=COLS)
    df = parse(r.text)
    data_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(cache, index=False)
    return df
