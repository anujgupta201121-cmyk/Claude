"""Turn raw signals into one demand score per ticker, then roll up to industries."""
from __future__ import annotations

import pandas as pd

# The metric(s) that say "how much interest" for each source. reddit_api folds into reddit.
PRIMARY = {
    "stocktwits": ["msgs_per_hour", "trending_score"],
    "reddit": ["mentions_48h", "mentions"],
    "wikipedia": ["views_7d"],
    "google_trends": ["search_interest"],
    "yahoo": ["trending_rank_score"],
    "x_own": ["bookmark_lift", "engagement_lift"],
}
MOMENTUM = ["mentions_change", "views_change", "search_change"]
ETFS = {"SPY", "QQQ", "IWM", "DIA", "VOO", "VTI", "TQQQ", "SQQQ", "SOXL", "SOXS", "TLT", "GLD", "SLV", "XLF", "XLE",
        "XLK", "ARKK", "SMH", "IBIT", "VXX", "UVXY", "SCHD", "JEPI", "RSP", "EEM", "HYG", "USO", "GDX", "KRE", "XBI"}
STRONG = 0.5  # a source "fires" for a ticker when the ticker is in its top half


def source_scores(signals: pd.DataFrame) -> pd.DataFrame:
    """ticker x source table of 0..1 scores: the ticker's percentile within that source."""
    s = signals.assign(source=signals["source"].replace({"reddit_api": "reddit"}))
    cols = {}
    for src, metrics in PRIMARY.items():
        parts = []
        for m in metrics:
            v = s[(s["source"] == src) & (s["metric"] == m)].groupby("ticker")["value"].max()
            if len(v):
                parts.append(v.rank(pct=True))
        if parts:
            cols[src] = pd.concat(parts, axis=1).max(axis=1)
    return pd.DataFrame(cols)


def compute(signals: pd.DataFrame, weights: dict[str, float], eligible: dict[str, set] | None = None) -> pd.DataFrame:
    """One row per ticker: score (0-100), per-source scores, how many sources agree, momentum.

    eligible[source] limits which tickers a source is allowed to count against. A ticker that a
    source never looked at is not marked down for being absent from it.
    """
    per = source_scores(signals)
    if per.empty:
        return pd.DataFrame(columns=["ticker", "score", "n_sources", "momentum", "breadth"])
    w = pd.Series({c: weights.get(c, 1.0) for c in per.columns})
    counts = pd.DataFrame(True, index=per.index, columns=per.columns)
    for src, allowed in (eligible or {}).items():
        if src in counts:
            counts[src] = counts.index.isin(list(allowed))
    counts |= per.notna()
    denom = counts.mul(w, axis=1).sum(axis=1)
    out = per.add_prefix("s_").round(3)
    # Shrink scores that rest on few sources: a ticker only one feed can see should not outrank
    # one that several feeds confirm. Your own X posts are optional evidence, never a penalty.
    core = [c for c in per.columns if c != "x_own"]
    possible = w[core].sum() + (per["x_own"].notna() * w["x_own"] if "x_own" in per else 0)
    confidence = (denom / possible).clip(upper=1) ** 0.5
    out["score"] = (per.fillna(0).mul(w, axis=1).sum(axis=1) / denom * confidence * 100).round(1)
    out["n_sources"] = (per >= STRONG).sum(axis=1)
    out["n_checked"] = counts.sum(axis=1)
    mom = signals[signals["metric"].isin(MOMENTUM)].groupby("ticker")["value"].mean().clip(-1, 5)
    out["momentum"] = mom.reindex(out.index).round(3)
    out["breadth"] = out["n_sources"].map(lambda n: "broad" if n >= 3 else "two sources" if n == 2 else "single source")
    return out.rename_axis("ticker").reset_index().sort_values("score", ascending=False, ignore_index=True)


def classify(scores: pd.DataFrame, universe: pd.DataFrame, extra_meta: pd.DataFrame | None = None) -> pd.DataFrame:
    """Attach name, sector and sub-industry. S&P 500 GICS first, then whatever the sources told us."""
    meta = universe[["ticker", "name", "sector", "sub_industry"]]
    if extra_meta is not None and len(extra_meta):
        meta = pd.concat([meta, extra_meta.reindex(columns=meta.columns)], ignore_index=True)
    meta = meta.fillna("").replace("", pd.NA).groupby("ticker", as_index=False).first()
    out = scores.merge(meta, on="ticker", how="left")
    etf = out["ticker"].isin(ETFS)
    out.loc[etf, ["sector", "sub_industry"]] = ["ETF / Index", "ETF / Index"]
    out["name"] = out["name"].fillna("")
    out["sector"] = out["sector"].fillna("Unclassified")
    out["sub_industry"] = out["sub_industry"].fillna(out["sector"])
    return out


def rollup(scored: pd.DataFrame, by: str) -> pd.DataFrame:
    """Share of total demand per sector or sub-industry, with the tickers driving it."""
    if scored.empty:
        return pd.DataFrame(columns=[by, "demand_share", "tickers", "avg_score", "top_tickers"])
    df = scored[~scored["sector"].isin(["ETF / Index", "Unclassified"])]
    df = df if len(df) else scored
    g = df.sort_values("score", ascending=False).groupby(by)
    out = pd.DataFrame({
        "demand_share": (g["score"].sum() / df["score"].sum()).round(4),
        "tickers": g.size(),
        "avg_score": g["score"].mean().round(1),
        "top_tickers": g["ticker"].apply(lambda s: ", ".join(s.head(4))),
    })
    return out.sort_values("demand_share", ascending=False).reset_index()


def coverage_gap(scored: pd.DataFrame, top: int = 15) -> pd.DataFrame:
    """High-demand tickers you have not posted about on X (needs the x_own source)."""
    if "s_x_own" not in scored:
        return pd.DataFrame()
    cols = ["ticker", "name", "sub_industry", "score", "breadth"]
    return scored[scored["s_x_own"].isna() & (scored["n_sources"] >= 2)].head(top)[cols].reset_index(drop=True)
