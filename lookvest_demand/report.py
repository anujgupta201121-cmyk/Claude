"""The Lookvest Demand Index report: one self-contained HTML file."""
from __future__ import annotations

from html import escape as e

import pandas as pd

SRC = [("s_stocktwits", "ST", "Stocktwits"), ("s_reddit", "RD", "Reddit"), ("s_wikipedia", "WK", "Wikipedia"),
       ("s_google_trends", "GT", "Google Trends"), ("s_yahoo", "YH", "Yahoo"), ("s_x_own", "X", "Your X posts")]

CSS = """
:root{--paper:#F3F5EC;--card:#FBFCF7;--ink:#0D2418;--mute:#5C6F62;--rule:#D5DCCB;--green:#1E8A4B;--deep:#0F3D25;
--lime:#C8F250;--track:#E3E9D9}
@media(prefers-color-scheme:dark){:root{--paper:#08130D;--card:#0E1D14;--ink:#E4F0E2;--mute:#8FA596;--rule:#1E3326;
--green:#3DBE72;--deep:#0F3D25;--lime:#C8F250;--track:#16291D}}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);
font:15px/1.5 "Avenir Next","Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.num,.tk,.stamp,.no,th{font-family:ui-monospace,"SF Mono","JetBrains Mono",Menlo,monospace;font-variant-numeric:tabular-nums}
.wrap{max-width:1120px;margin:0 auto;padding:0 28px 80px}
header{background:var(--deep);color:#EAF6E6;position:relative;overflow:hidden}
header .wrap{padding:44px 28px 40px;display:grid;grid-template-columns:1fr auto;gap:24px;align-items:end}
header:after{content:"";position:absolute;right:-90px;top:-130px;width:380px;height:380px;border-radius:50%;
border:54px solid var(--lime);opacity:.14}
.brand{font-weight:800;font-size:clamp(44px,8vw,92px);line-height:.86;letter-spacing:-.045em;margin:0}
.brand i{font-style:normal;color:var(--lime)}
.sub{margin:16px 0 0;font-size:17px;max-width:46ch;color:#BFD8C2}
.stamp{font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;text-align:right;color:#BFD8C2;line-height:1.9;
position:relative;z-index:1}
.stamp b{color:var(--lime);font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:0;margin:-1px 0 0;border-bottom:1px solid var(--rule)}
.tile{padding:22px 20px 20px 0;border-right:1px solid var(--rule);margin-right:20px}.tile:last-child{border:0}
.tile .k{font-size:11.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--mute)}
.tile .v{font-size:34px;font-weight:750;letter-spacing:-.03em;line-height:1.15;margin-top:4px}
.tile .d{font-size:13px;color:var(--mute)}
section{margin-top:56px}
h2{display:flex;align-items:baseline;gap:14px;font-size:26px;letter-spacing:-.02em;margin:0 0 4px}
.no{font-size:12px;background:var(--lime);color:#0D2418;padding:3px 8px;border-radius:3px;font-weight:600;transform:translateY(-4px)}
.lede{color:var(--mute);margin:0 0 20px;max-width:72ch}
table{width:100%;border-collapse:collapse}
th{font-size:10.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--mute);font-weight:500;text-align:left;
padding:8px 10px 8px 0;border-bottom:1.5px solid var(--ink)}
td{padding:9px 10px 9px 0;border-bottom:1px solid var(--rule);vertical-align:middle}
tbody tr:hover td{background:var(--card)}
.r{text-align:right}.rank{color:var(--mute);width:34px}.tk{font-weight:700;font-size:15px}
.nm{font-size:13px;color:var(--mute);display:block;line-height:1.3}
.barcell{width:34%}.bar{height:10px;background:var(--track);border-radius:0 4px 4px 0}
.bar span{display:block;height:100%;background:var(--green);border-radius:0 4px 4px 0;min-width:2px}
.pips{white-space:nowrap}.pip{display:inline-block;font:600 9.5px/1 ui-monospace,Menlo,monospace;padding:4px 4px;margin-right:3px;
border:1px solid var(--rule);border-radius:3px;color:var(--mute);opacity:.55}
.pip.on{background:var(--ink);color:var(--paper);border-color:var(--ink);opacity:1}
.tag{font-size:12px;color:var(--mute);white-space:nowrap}td.r .num{white-space:nowrap}.tag.one{font-style:italic}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:44px}
.quote{border-left:3px solid var(--green);padding:2px 0 2px 14px;margin:0 0 16px}
.quote p{margin:0 0 3px}.quote small{color:var(--mute)}.quote a{color:inherit}
.empty{border:1px dashed var(--rule);padding:18px 20px;border-radius:6px;color:var(--mute);background:var(--card)}
.st{font-weight:600}.st:before{content:"●";margin-right:6px;color:var(--mute)}.st.live:before{color:var(--green)}
footer{margin-top:64px;padding-top:18px;border-top:1.5px solid var(--ink);font-size:12.5px;color:var(--mute);
display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap}
@media(max-width:760px){header .wrap,.cols{grid-template-columns:1fr}.stamp{text-align:left}
.tiles{grid-template-columns:1fr 1fr}.hide{display:none}.barcell{width:26%}}
"""


def _bar(value: float, top: float, tip: str) -> str:
    pct = 0 if not top else max(0.0, min(100.0, value / top * 100))
    return f'<div class="bar" title="{e(tip)}"><span style="width:{pct:.1f}%"></span></div>'


def _pips(row) -> str:
    out = []
    for col, short, name in SRC:
        v = row.get(col)
        if col not in row.index:
            continue
        state = "not checked" if pd.isna(v) else f"top {max(1, round((1 - v) * 100))}%"
        on = " on" if pd.notna(v) and v >= 0.5 else ""
        out.append(f'<span class="pip{on}" title="{e(name)}: {state}">{short}</span>')
    return "".join(out)


def _momentum(v) -> str:
    if pd.isna(v):
        return '<span class="tag">–</span>'
    arrow = "▲" if v > 0.05 else "▼" if v < -0.05 else "■"
    return f'<span class="num">{arrow} {v * 100:+.0f}%</span>'


def _stocks(scores: pd.DataFrame, top: int) -> str:
    if scores.empty:
        return '<div class="empty">No source returned data on this run.</div>'
    rows = []
    for i, r in scores.head(top).iterrows():
        tip = f"{r['ticker']}: demand score {r['score']:.0f} of 100, strong on {r['n_sources']} of {r['n_checked']} sources checked"
        tag = f'<span class="tag{" one" if r["n_sources"] <= 1 else ""}">{e(r["breadth"])}</span>'
        rows.append(
            f'<tr><td class="rank num">{i + 1:02d}</td>'
            f'<td><span class="tk">{e(r["ticker"])}</span><span class="nm">{e(r["name"])}</span></td>'
            f'<td class="hide"><span class="nm">{e(r["sub_industry"])}</span></td>'
            f'<td class="barcell">{_bar(r["score"], 100, tip)}</td><td class="num r"><b>{r["score"]:.0f}</b></td>'
            f'<td class="pips hide">{_pips(r)}</td><td class="hide">{tag}</td><td class="r hide">{_momentum(r["momentum"])}</td></tr>')
    return ('<table><thead><tr><th>#</th><th>Stock</th><th class="hide">Industry</th><th>Demand score</th><th class="r">/100</th>'
            '<th class="hide">Sources firing</th><th class="hide">Agreement</th><th class="r hide" title="Average recent change in mentions, pageviews and searches">Trend</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _rollup(df: pd.DataFrame, by: str, label: str, top: int = 12) -> str:
    if df.empty:
        return '<div class="empty">Nothing to roll up yet.</div>'
    df = df.head(top)
    peak = df["demand_share"].max()
    rows = "".join(
        f'<tr><td>{e(str(r[by]))}<span class="nm">{e(r["top_tickers"])}</span></td>'
        f'<td class="barcell">{_bar(r["demand_share"], peak, f"{r[by]}: {r.demand_share:.1%} of demand across {r.tickers} tickers")}</td>'
        f'<td class="num r"><b>{r["demand_share"] * 100:.1f}%</b></td><td class="num r hide">{r["tickers"]}</td></tr>'
        for _, r in df.iterrows())
    return (f'<table><thead><tr><th>{label}</th><th>Share of demand</th><th class="r">%</th>'
            f'<th class="r hide">Tickers</th></tr></thead><tbody>{rows}</tbody></table>')


def _asks(asks: pd.DataFrame) -> str:
    if asks.empty:
        return ('<div class="empty">No explicit data requests were found on this run. This section fills in from Stocktwits '
                'messages and, once Reddit API keys are set, from Reddit post text.</div>')
    by_topic = asks.groupby("topic")["url"].nunique().sort_values(ascending=False).head(10)
    peak = by_topic.max()
    trows = "".join(f'<tr><td>{e(t.capitalize())}</td><td class="barcell">{_bar(n, peak, f"{t}: {n} posts")}</td>'
                    f'<td class="num r"><b>{n}</b></td></tr>' for t, n in by_topic.items())
    quotes = []
    for _, r in asks.drop_duplicates("url").head(6).iterrows():
        text = " ".join(str(r["text"]).split())
        text = text[:220] + ("…" if len(text) > 220 else "")
        link = f'<a href="{e(str(r["url"]))}" rel="noopener nofollow">{e(r["source"])}</a>' if str(r["url"]).startswith("https://") else e(r["source"])
        quotes.append(f'<div class="quote"><p>{e(text)}</p><small><span class="tk">{e(str(r["ticker"]) or "–")}</span> · '
                      f'{e(r["topic"])} · {link}</small></div>')
    return ('<div class="cols"><div><table><thead><tr><th>Data people ask for</th><th>Posts</th><th class="r">n</th></tr></thead>'
            f'<tbody>{trows}</tbody></table></div><div>{"".join(quotes)}</div></div>')


def _gap(gap: pd.DataFrame, configured: bool) -> str:
    if not configured:
        return ('<div class="empty">Add your X analytics export to see which in-demand stocks you have not covered, and which '
                'of your posts earn the most bookmarks per impression: <span class="num">python -m lookvest_demand '
                '--x-analytics posts.csv</span></div>')
    if gap.empty:
        return '<div class="empty">You have already posted about every stock that two or more sources agree on.</div>'
    rows = "".join(f'<tr><td><span class="tk">{e(r["ticker"])}</span><span class="nm">{e(r["name"])}</span></td>'
                   f'<td>{e(r["sub_industry"])}</td><td class="num r"><b>{r["score"]:.0f}</b></td><td>{e(r["breadth"])}</td></tr>'
                   for _, r in gap.iterrows())
    return ('<table><thead><tr><th>Stock</th><th>Industry</th><th class="r">Demand</th><th>Agreement</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def _sources(src: pd.DataFrame) -> str:
    rows = "".join(f'<tr><td>{e(r["source"])}</td><td><span class="st {"live" if r["status"] == "live" else ""}">{e(r["status"])}</span></td>'
                   f'<td class="num r">{r["tickers"]}</td><td class="hide"><span class="nm">{e(r["note"])}</span></td></tr>'
                   for _, r in src.iterrows())
    return ('<table><thead><tr><th>Source</th><th>Status</th><th class="r">Tickers</th><th class="hide">Notes</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def render(t: dict[str, pd.DataFrame], run_ts: pd.Timestamp, top: int = 30) -> str:
    scores, sectors, src = t["scores"], t["sectors"], t["sources"]
    live = int((src["status"] == "live").sum())
    lead = scores.iloc[0] if len(scores) else None
    lead_sector = sectors.iloc[0] if len(sectors) else None
    broad = int((scores["n_sources"] >= 3).sum()) if len(scores) else 0
    x_on = bool(((src["source"] == "x (your analytics)") & (src["status"] == "live")).any())
    tiles = [
        ("Top stock", e(lead["ticker"]) if lead is not None else "–", e(lead["name"]) if lead is not None else ""),
        ("Top sector", f'{lead_sector["demand_share"] * 100:.0f}%' if lead_sector is not None else "–",
         e(str(lead_sector["sector"])) if lead_sector is not None else ""),
        ("Stocks scored", f"{len(scores)}", f"{broad} confirmed by 3+ sources"),
        ("Sources live", f"{live}/{len(src)}", "see section 05"),
    ]
    tiles_html = "".join(f'<div class="tile"><div class="k">{k}</div><div class="v num">{v}</div><div class="d">{d}</div></div>'
                         for k, v, d in tiles)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Lookvest Demand Index</title><style>{CSS}</style></head><body>
<header><div class="wrap"><div><h1 class="brand">Look<i>vest</i></h1>
<p class="sub">Demand Index. The stocks and industries investors are asking about, looking up and talking about right now.</p></div>
<div class="stamp">Run <b>{run_ts:%d %b %Y}</b><br>{run_ts:%H:%M} UTC<br>{live} of {len(src)} sources live</div></div></header>
<div class="wrap"><div class="tiles">{tiles_html}</div>
<section><h2><span class="no">01</span>Stocks in demand</h2>
<p class="lede">Each source ranks the tickers it sees; the score is the weighted average of those ranks. A filled chip means the stock
is in that source's top half. "Single source" names are usually noise or a pump, so trust the ones several sources agree on.</p>
{_stocks(scores, top)}</section>
<section><h2><span class="no">02</span>Industries in demand</h2>
<p class="lede">Share of total demand score by GICS group, with the tickers driving each. ETFs and unclassified tickers are left out.</p>
<div class="cols"><div>{_rollup(sectors, "sector", "Sector")}</div><div>{_rollup(t["industries"], "sub_industry", "Sub-industry")}</div></div></section>
<section><h2><span class="no">03</span>What data they ask for</h2>
<p class="lede">Posts that request data outright, or ask a question about a data topic.</p>{_asks(t["asks"])}</section>
<section><h2><span class="no">04</span>Your coverage gap on X</h2>
<p class="lede">In-demand stocks that two or more sources agree on and that your account has not posted about.</p>{_gap(t["coverage_gap"], x_on)}</section>
<section><h2><span class="no">05</span>Sources</h2>
<p class="lede">All free, no X API. A source that refuses a request is skipped for the run, not worked around.</p>{_sources(src)}</section>
<footer><span><b>Lookvest</b> Demand Index</span><span class="num">generated {run_ts:%Y-%m-%d %H:%M:%S} UTC</span></footer>
</div></body></html>"""
