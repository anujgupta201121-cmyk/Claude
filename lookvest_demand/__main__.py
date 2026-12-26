"""python -m lookvest_demand [--x-analytics posts.csv] [--skip google_trends] [--snowflake]"""
import argparse
import logging

from .config import Config
from .pipeline import run


def main():
    p = argparse.ArgumentParser(prog="lookvest_demand", description="Lookvest Demand Index")
    p.add_argument("--x-analytics", metavar="CSV", help="post-level CSV exported from your X analytics")
    p.add_argument("--skip", nargs="*", default=[], choices=["stocktwits", "reddit", "yahoo", "wikipedia", "google_trends"])
    p.add_argument("--deep", type=int, help="how many tickers get per-ticker lookups (default 40)")
    p.add_argument("--snowflake", action="store_true", help="append results to Snowflake (SNOWFLAKE_* env vars)")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname).1s %(name)s: %(message)s")
    cfg = Config()
    if a.deep:
        cfg.deep_n = a.deep
    t = run(a.x_analytics, cfg, tuple(a.skip), a.snowflake)
    print(t["scores"][["ticker", "name", "sub_industry", "score", "breadth"]].head(15).to_string(index=False))


if __name__ == "__main__":
    main()
