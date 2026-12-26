"""Collect every source, score, save, report."""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from . import report, score, storage, universe
from .config import Config
from .http import Http
from .sources import ASK_COLS, SIGNAL_COLS, gtrends, reddit, stocktwits, wikipedia, x_analytics, yahoo

log = logging.getLogger("lookvest")


def run(x_csv: str | Path | None = None, cfg: Config | None = None, skip: tuple[str, ...] = (),
        snowflake: bool = False, spark=None, write_report: bool = True) -> dict[str, pd.DataFrame]:
    """Run the whole thing. Returns the tables; also writes data/ and reports/.

    x_csv     path to the post-level CSV exported from your X analytics (optional)
    skip      source names to leave out, e.g. ("google_trends",)
    snowflake append the tables to Snowflake (credentials from SNOWFLAKE_* env vars)
    spark     a Databricks SparkSession; when given, tables are appended as Delta
    """
    cfg = cfg or Config()
    http = Http(cfg.user_agent, cfg.timeout, cfg.pause)
    run_ts = pd.Timestamp.now(tz="UTC").floor("s")
    uni = universe.load(http, cfg.data_dir)
    known = set(uni["ticker"])
    sig, asks, meta, status = [], [], [], []

    def record(name: str, df: pd.DataFrame | None, note: str = ""):
        n = 0 if df is None else df["ticker"].nunique()
        status.append({"source": name, "status": "live" if n else "no data", "tickers": n,
                       "note": note if n else "refused or unreachable on this run"})
        if n:
            sig.append(df)
        log.info("%-22s %s (%d tickers)", name, "ok" if n else "no data", n)

    def want(name: str) -> bool:
        if name in skip:
            status.append({"source": name, "status": "skipped", "tickers": 0, "note": "turned off for this run"})
        return name not in skip

    # 1. Sources that hand us a ranked list: these also decide which tickers get a closer look.
    if want("stocktwits"):
        df, m = stocktwits.trending(http)
        meta.append(m)
        record("stocktwits trending", df, "trending list, equities only")
    if want("reddit"):
        df, m = reddit.apewisdom(http)
        meta.append(m)
        record("reddit (apewisdom)", df, "mention counts across investing subreddits")
        got = reddit.official(http, cfg.subreddits, known, cfg.user_agent)
        if got is None:
            status.append({"source": "reddit (official api)", "status": "not configured", "tickers": 0,
                           "note": "set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET to read post text"})
        else:
            record("reddit (official api)", got[0], "newest posts in " + ", ".join(cfg.subreddits))
            asks.append(got[1])
    if want("yahoo"):
        record("yahoo trending", yahoo.trending(http), "most-viewed tickers")
    x_tickers: set[str] = set()
    if x_csv:
        df = x_analytics.score(x_analytics.load(x_csv, known))
        x_tickers = set(df["ticker"])
        record("x (your analytics)", df, f"from {Path(x_csv).name}")
    else:
        status.append({"source": "x (your analytics)", "status": "not configured", "tickers": 0,
                       "note": "pass the CSV exported from X analytics with --x-analytics"})

    lists = pd.concat(sig, ignore_index=True) if sig else pd.DataFrame(columns=SIGNAL_COLS)
    prelim = score.compute(lists, cfg.weights, {"x_own": x_tickers})
    deep = prelim["ticker"].head(cfg.deep_n).tolist()

    # 2. Per-ticker lookups for the leading candidates.
    eligible = {"x_own": x_tickers}
    if want("stocktwits") and deep:
        df, a = stocktwits.streams(http, deep)
        asks.append(a)
        record("stocktwits streams", df, f"message rate and watchers for the top {len(deep)}")
    if want("wikipedia") and deep:
        titles = uni[uni["ticker"].isin(deep) & (uni["wiki_title"] != "")].set_index("ticker")["wiki_title"].to_dict()
        eligible["wikipedia"] = set(titles)
        record("wikipedia", wikipedia.pageviews(http, titles), f"28 days of pageviews for {len(titles)} S&P 500 names")
    if want("google_trends") and deep:
        picked = deep[:cfg.trends_n]
        eligible["google_trends"] = set(picked)
        record("google trends", gtrends.interest(picked), f"search interest for the top {len(picked)}")

    signals = pd.concat(sig, ignore_index=True) if sig else pd.DataFrame(columns=SIGNAL_COLS)
    asks_df = (pd.concat(asks, ignore_index=True) if asks else pd.DataFrame(columns=ASK_COLS)).drop_duplicates()
    extra = pd.concat(meta, ignore_index=True) if meta else None
    scored = score.classify(score.compute(signals, cfg.weights, eligible), uni, extra)
    tables = {
        "signals": signals,
        "scores": scored,
        "sectors": score.rollup(scored, "sector"),
        "industries": score.rollup(scored, "sub_industry"),
        "asks": asks_df,
        "coverage_gap": score.coverage_gap(scored),
        "sources": pd.DataFrame(status),
    }

    run_dir = storage.save_local(tables, cfg.data_dir, run_ts)
    log.info("saved %s", run_dir)
    if snowflake:
        log.info("snowflake: %s", ", ".join(storage.to_snowflake(tables, run_ts)))
    if spark is not None:
        log.info("delta: %s", ", ".join(storage.to_delta(spark, tables, run_ts)))
    if write_report:
        cfg.report_dir.mkdir(parents=True, exist_ok=True)
        path = cfg.report_dir / "lookvest_demand_index.html"
        path.write_text(report.render(tables, run_ts, cfg.report_top), encoding="utf-8")
        log.info("report %s", path)
    return tables
