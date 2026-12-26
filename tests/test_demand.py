import json
from pathlib import Path

import pandas as pd

from lookvest_demand import report, score
from lookvest_demand.sources import reddit, signals, stocktwits, wikipedia, x_analytics, yahoo
from lookvest_demand.text import classify_ask, tickers

FIX = Path(__file__).parent / "fixtures"


def test_tickers_cashtags_and_bare_words():
    uni = {"NVDA", "ALL", "NOW", "BRK-B"}
    assert tickers("Is $NVDA or NVDA a buy NOW? ALL in on $BRK.B and $btc.x", uni) == {"NVDA", "BRK-B"}
    assert tickers("$NOW earnings", uni) == {"NOW"}  # a cashtag counts even for a word-like ticker
    assert tickers("$LUNC.X to the moon") == set()  # crypto


def test_classify_ask():
    assert classify_ask("Does anyone have data on $PLTR government contracts?") == ["general data"]
    assert "short interest" in classify_ask("what is the short interest on $GME right now?")
    assert "earnings" in classify_ask("Looking for a chart of $AMZN earnings by segment")
    assert classify_ask("$TSLA to the moon!!") is None
    assert classify_ask("earnings were great, holding") is None  # mentions a topic but asks nothing


def test_stocktwits_trending_drops_crypto(monkeypatch):
    d = json.loads((FIX / "stocktwits_trending.json").read_text())

    class Fake:
        def get_json(self, url, **kw):
            return d
    sig, meta = stocktwits.trending(Fake())
    assert len(sig) and not sig["ticker"].str.contains(r"\.X|-X$").any()
    assert {"ticker", "sector", "sub_industry"} <= set(meta.columns)


def test_stocktwits_stream_rate_and_asks():
    msgs = [{"id": i, "created_at": f"2026-12-26T0{5 - i}:00:00Z", "body": b} for i, b in enumerate(
        ["$NVDA up", "anyone have a chart of $NVDA data center revenue?", "lol"])]
    rows, asks = stocktwits.parse_stream("NVDA", {"symbol": {"watchlist_count": 10}, "messages": msgs})
    got = {m: v for _, _, m, v in rows}
    assert got == {"watchers": 10.0, "msgs_per_hour": 1.0, "ask_share": 0.333}
    assert [a[2] for a in asks] == ["revenue & margins"]


def test_reddit_posts():
    posts = [{"title": "Where can I find data on NVDA insider selling?", "selftext": "", "permalink": "/r/x/1", "created_utc": 0},
             {"title": "$AMD and NVDA calls", "selftext": "", "permalink": "/r/x/2", "created_utc": 0}]
    rows, asks = reddit.parse_posts(posts, {"NVDA", "AMD"})
    assert {(t, v) for _, t, _, v in rows} == {("NVDA", 2.0), ("AMD", 1.0)}
    assert asks[0][1:3] == ("NVDA", "insider trades")


def test_wikipedia_and_yahoo_parsers():
    items = [{"views": 100}] * 21 + [{"views": 200}] * 7
    assert wikipedia.parse("NVDA", {"items": items}) == [("wikipedia", "NVDA", "views_7d", 1400.0),
                                                         ("wikipedia", "NVDA", "views_change", 1.0)]
    y = {"finance": {"result": [{"quotes": [{"symbol": "NVDA"}, {"symbol": "^GSPC"}, {"symbol": "AMD"}]}]}}
    assert yahoo.parse(y) == [("yahoo", "NVDA", "trending_rank_score", 1.0), ("yahoo", "AMD", "trending_rank_score", 0.5)]


def test_x_analytics():
    posts = x_analytics.load(FIX / "x_analytics.csv")
    assert sorted(posts["ticker"].unique()) == ["AMD", "NVDA", "TSLA"]
    s = x_analytics.score(posts).pivot(index="ticker", columns="metric", values="value")
    assert s.loc["NVDA", "impressions"] == 18000 and s.loc["NVDA", "posts"] == 2
    assert s.loc["NVDA", "bookmark_lift"] > 1 > s.loc["TSLA", "bookmark_lift"]


def _signals():
    return signals([
        ("stocktwits", "NVDA", "msgs_per_hour", 90), ("stocktwits", "GME", "msgs_per_hour", 60), ("stocktwits", "KO", "msgs_per_hour", 2),
        ("reddit", "NVDA", "mentions", 50), ("reddit", "KO", "mentions", 1), ("reddit", "NVDA", "mentions_change", 0.4),
        ("wikipedia", "NVDA", "views_7d", 9000), ("wikipedia", "KO", "views_7d", 3000),
    ])


def test_scoring_rewards_agreement_and_respects_eligibility():
    w = {"stocktwits": 1, "reddit": 1, "wikipedia": 1}
    s = score.compute(_signals(), w).set_index("ticker")
    assert list(s.index) == ["NVDA", "KO", "GME"]  # KO is weak but seen everywhere; GME is on one source only
    assert s.loc["NVDA", "score"] == 100 and s.loc["NVDA", "breadth"] == "broad" and s.loc["NVDA", "momentum"] == 0.4
    assert s.loc["GME", "breadth"] == "single source"
    # GME has no Wikipedia page in the universe: it should not be marked down for that
    s2 = score.compute(_signals(), w, {"wikipedia": {"NVDA", "KO"}}).set_index("ticker")
    assert s2.loc["GME", "score"] > s.loc["GME", "score"]
    assert s2.loc["GME", "score"] < 66.7  # ...but one source out of three is still thin evidence


def test_classify_rollup_and_report():
    uni = pd.DataFrame({"ticker": ["NVDA", "KO"], "name": ["Nvidia", "Coca-Cola"], "sector": ["Information Technology", "Consumer Staples"],
                        "sub_industry": ["Semiconductors", "Soft Drinks"], "wiki_title": ["Nvidia", "The_Coca-Cola_Company"]})
    scored = score.classify(score.compute(_signals(), {}), uni, pd.DataFrame({"ticker": ["GME"], "name": ["GameStop"]}))
    assert scored.set_index("ticker").loc["GME", "sector"] == "Unclassified"
    sectors = score.rollup(scored, "sector")
    assert sectors.iloc[0]["sector"] == "Information Technology" and abs(sectors["demand_share"].sum() - 1) < 1e-3
    asks = pd.DataFrame([("stocktwits", "NVDA", "earnings", "<script>alert(1)</script> eps?", "https://stocktwits.com/message/1", "")],
                        columns=["source", "ticker", "topic", "text", "url", "created_at"])
    t = {"scores": scored, "sectors": sectors, "industries": score.rollup(scored, "sub_industry"), "asks": asks,
         "coverage_gap": score.coverage_gap(scored),
         "sources": pd.DataFrame([{"source": "reddit", "status": "live", "tickers": 3, "note": ""}])}
    html = report.render(t, pd.Timestamp("2026-12-26", tz="UTC"))
    assert "Lookvest" in html and "NVDA" in html and "<script>alert" not in html
