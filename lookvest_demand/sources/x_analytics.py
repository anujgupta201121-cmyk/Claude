"""Your own X account: read the post-level CSV you can export for free from X analytics.

Tells you which stocks your audience engages with and bookmarks most, per impression.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..text import tickers as find_tickers
from . import signals

# canonical name -> substrings to look for in the export's column names (they change between X versions)
ALIASES = {
    "text": ["post text", "tweet text", "text"],
    "impressions": ["impressions"],
    "engagements": ["engagements"],
    "bookmarks": ["bookmarks"],
    "likes": ["likes"],
    "replies": ["replies"],
    "reposts": ["reposts", "retweets", "shares"],
}


def _columns(df: pd.DataFrame) -> dict[str, str]:
    lower = {c.lower().strip(): c for c in df.columns}
    out = {}
    for name, keys in ALIASES.items():
        for k in keys:
            hit = next((orig for low, orig in lower.items() if low == k), None) or \
                  next((orig for low, orig in lower.items() if k in low and "rate" not in low), None)
            if hit:
                out[name] = hit
                break
    return out


def load(path: str | Path, universe: set[str] | None = None) -> pd.DataFrame:
    """One row per (post, ticker) with numeric engagement columns."""
    raw = pd.read_csv(path)
    cols = _columns(raw)
    if "text" not in cols or "impressions" not in cols:
        raise ValueError(f"{path}: expected a post text column and an impressions column, got {list(raw.columns)}")
    df = pd.DataFrame({k: raw[v] for k, v in cols.items()})
    for c in df.columns.drop("text"):
        df[c] = pd.to_numeric(df[c].astype(str).str.replace(",", ""), errors="coerce").fillna(0)
    if "engagements" not in df:
        df["engagements"] = df[[c for c in ("likes", "replies", "reposts", "bookmarks") if c in df]].sum(axis=1)
    df["ticker"] = df["text"].map(lambda s: sorted(find_tickers(str(s), universe)))
    return df.explode("ticker").dropna(subset=["ticker"]).reset_index(drop=True)


def score(posts: pd.DataFrame) -> pd.DataFrame:
    """Per ticker: posts, impressions, and engagement/bookmark rate relative to the account's overall rate."""
    if posts.empty:
        return signals([])
    g = posts.groupby("ticker").sum(numeric_only=True)
    g["posts"] = posts.groupby("ticker").size()
    g = g[g["impressions"] > 0]
    total = g.sum()
    rows = []
    for t, r in g.iterrows():
        rows.append(("x_own", t, "posts", float(r["posts"])))
        rows.append(("x_own", t, "impressions", float(r["impressions"])))
        rows.append(("x_own", t, "engagement_lift",
                     round((r["engagements"] / r["impressions"]) / max(total["engagements"] / total["impressions"], 1e-9), 3)))
        if "bookmarks" in g and total["bookmarks"] > 0:
            rows.append(("x_own", t, "bookmark_lift",
                         round((r["bookmarks"] / r["impressions"]) / (total["bookmarks"] / total["impressions"]), 3)))
    return signals(rows)
