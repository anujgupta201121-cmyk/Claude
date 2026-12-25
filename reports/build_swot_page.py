"""Build the Lookvest sixty-day transcript review page from per-ticker JSON files.

Usage: python3 build_swot_page.py <notes_dir> <out_html>
Reads <notes_dir>/<TICKER>.json and optional <notes_dir>/_scores.json.
"""
import html
import json
import sys
from pathlib import Path

ORDER = [
    "RBLX", "AMTM", "AMN", "COUR", "GRAB", "DOCN", "WBTN", "LUNR", "FLY", "AWRE",
    "CNRD", "KRYS", "LQDT", "NCLH", "ADSK", "NTNX", "TITN", "NMRK", "DKNG", "RHI",
    "EFOR", "KELYA", "NAVN", "FUBO", "ETSY", "IAA", "VIK", "GDYN", "CTOS",
]
ACCESS_LABEL = {
    "full": "Read in full",
    "partial": "Partly read",
    "writeup_only": "Write-up only",
    "not_accessible": "Not accessible",
}


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def bullets(items, events):
    out = []
    for item in items or []:
        if isinstance(item, str):
            text, src = item, []
        else:
            text, src = item.get("text", ""), item.get("src", []) or []
        tags = "".join(
            f'<span class="src" title="{esc(events.get(s, s))}">{esc(s)}</span>' for s in src
        )
        out.append(f"<li>{esc(text)} {tags}</li>")
    return "<ul>" + "".join(out) + "</ul>" if out else '<p class="none">Nothing recorded.</p>'


def main():
    notes = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    scores = {}
    score_file = notes / "_scores.json"
    if score_file.exists():
        scores = json.loads(score_file.read_text())

    data, missing = [], []
    for ticker in ORDER:
        path = notes / f"{ticker}.json"
        if not path.exists():
            missing.append(ticker)
            continue
        data.append(json.loads(path.read_text()))

    n_events = sum(len(d.get("events", [])) for d in data)
    n_full = sum(1 for d in data for e in d.get("events", []) if e.get("access") == "full")
    words = sum(int(e.get("words_read") or 0) for d in data for e in d.get("events", []))

    rank_rows = ""
    if scores:
        ranked = sorted(data, key=lambda d: -float(scores.get(d["ticker"], {}).get("score", 0)))
        for d in ranked:
            s = scores.get(d["ticker"], {})
            sc = s.get("score", "")
            rank_rows += (
                f'<tr><td class="tk"><a href="#{esc(d["ticker"])}">{esc(d["ticker"])}</a></td>'
                f'<td class="sc"><span class="score s{int(float(sc)) if sc != "" else 0}">{esc(sc)}</span></td>'
                f'<td>{esc(s.get("why", ""))}</td><td>{esc(s.get("watch", ""))}</td></tr>'
            )

    rows = ""
    for d in data:
        tk = d["ticker"]
        events = {e.get("id", ""): f'{e.get("date", "")} {e.get("event", "")}' for e in d.get("events", [])}
        ev_rows = ""
        for e in d.get("events", []):
            acc = e.get("access", "")
            url = e.get("url") or ""
            name = esc(e.get("event", ""))
            if url.startswith("http"):
                name = f'<a href="{esc(url)}">{name}</a>'
            wr = e.get("words_read")
            ev_rows += (
                f'<tr><td class="id">{esc(e.get("id", ""))}</td><td class="num">{esc(e.get("date", ""))}</td>'
                f"<td>{name}<div class=\"sp\">{esc(e.get('speakers', ''))}</div></td>"
                f'<td><span class="chip {esc(acc)}">{esc(ACCESS_LABEL.get(acc, acc))}</span></td>'
                f'<td class="num">{f"{int(wr):,}" if wr else ""}</td><td class="note">{esc(e.get("note", ""))}</td></tr>'
            )
        gaps = "".join(f"<li>{esc(g)}</li>" for g in d.get("gaps", []) or [])
        s = scores.get(tk, {})
        score_html = (
            f'<span class="score s{int(float(s["score"]))}">{esc(s["score"])}/10</span>' if s.get("score") is not None and s else ""
        )
        rows += f"""
<tbody class="name" id="{esc(tk)}" data-key="{esc((tk + ' ' + d.get('company', '')).lower())}">
<tr class="head"><td colspan="4">
  <div class="headline"><span class="ticker">{esc(tk)}</span><span class="co">{esc(d.get('company', ''))}</span>{score_html}</div>
  <p class="snap">{esc(d.get('snapshot', ''))}</p>
  <p class="idn">{esc(d.get('identity_note', ''))}</p>
</td></tr>
<tr class="quad">
  <td data-h="Current strengths">{bullets(d.get('strengths'), events)}</td>
  <td data-h="Current weaknesses">{bullets(d.get('weaknesses'), events)}</td>
  <td data-h="Opportunities for upside">{bullets(d.get('upside'), events)}</td>
  <td data-h="Risks for downside">{bullets(d.get('risks'), events)}</td>
</tr>
<tr class="evid"><td colspan="4"><details><summary>What was read for {esc(tk)}: {sum(1 for e in d.get('events', []) if e.get('access') == 'full')} of {len(d.get('events', []))} events in full</summary>
  <div class="scroll"><table class="ev"><thead><tr><th>Id</th><th>Date</th><th>Event</th><th>Access</th><th>Words read</th><th>Note</th></tr></thead><tbody>{ev_rows}</tbody></table></div>
  {('<h4>Gaps and conflicts</h4><ul class="gaps">' + gaps + '</ul>') if gaps else ''}
</details></td></tr>
</tbody>"""

    missing_html = (
        f'<p class="warn">Not yet covered: {esc(", ".join(missing))}.</p>' if missing else ""
    )
    rank_html = (
        f"""<section class="rank"><h2>Attractiveness ranking</h2>
<p class="lede">Scored 1 to 10 on the possibility of upside, weighed against the downside in the same transcripts. This is a judgement from management commentary only: it uses no valuation model, price target or position sizing, and it is not investment advice.</p>
<div class="scroll"><table class="rk"><thead><tr><th>Ticker</th><th>Score</th><th>Why</th><th>What would change it</th></tr></thead><tbody>{rank_rows}</tbody></table></div></section>"""
        if rank_rows
        else ""
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sixty-day transcript review</title>
<meta name="claude:search" content="Lookvest research table covering 29 listed companies. For each one it lists current strengths, current weaknesses, opportunities for upside and risks for downside drawn from earnings calls, conference sessions and interviews over 60 days, plus a 1 to 10 attractiveness ranking and a record of which transcripts were read in full. A filterable green-themed SWOT table.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,500;12..96,700&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
/* Layout idea: a forest-green masthead, then one wide four-column table where each company is a banded block. */
:root {{
  --paper: #f4f7f2; --card: #ffffff; --ink: #14221a; --muted: #55685c; --line: #d5e0d6;
  --green: #0f6b3f; --green-deep: #0a3d26; --mint: #e3f1e6;
  --good: #1c7a45; --bad: #a8432f; --warn: #946a0c;
  --display: "Bricolage Grotesque", "Segoe UI", system-ui, sans-serif;
  --body: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, Menlo, monospace;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --paper: #0d1611; --card: #132019; --ink: #e6efe8; --muted: #9bb0a2; --line: #26392d;
    --green: #4fc487; --green-deep: #0a2a1b; --mint: #183124;
    --good: #5fd08f; --bad: #f0907a; --warn: #e0b85a; color-scheme: dark;
  }}
}}
:root[data-theme="dark"] {{
  --paper: #0d1611; --card: #132019; --ink: #e6efe8; --muted: #9bb0a2; --line: #26392d;
  --green: #4fc487; --green-deep: #0a2a1b; --mint: #183124;
  --good: #5fd08f; --bad: #f0907a; --warn: #e0b85a; color-scheme: dark;
}}
* {{ box-sizing: border-box; }}
html {{ -webkit-text-size-adjust: 100%; }}
body {{ margin: 0; background: var(--paper); color: var(--ink); font: 400 15px/1.5 var(--body); }}
a {{ color: var(--green); }}
a:focus-visible, input:focus-visible, summary:focus-visible {{ outline: 2px solid var(--green); outline-offset: 2px; }}
.mast {{ background: var(--green-deep); color: #eaf6ee; padding: 28px 20px 24px; }}
.wrap {{ max-width: 1500px; margin: 0 auto; padding: 0 20px; }}
.mast .wrap {{ padding: 0; display: flex; flex-wrap: wrap; gap: 20px 40px; align-items: flex-end; justify-content: space-between; }}
.brand {{ font: 700 13px/1 var(--display); letter-spacing: .22em; text-transform: uppercase; color: #7fe0a8; display: flex; align-items: center; gap: 10px; }}
.brand i {{ width: 12px; height: 12px; background: #7fe0a8; border-radius: 3px 9px 3px 9px; display: inline-block; }}
h1 {{ font: 700 clamp(28px, 4vw, 44px)/1.05 var(--display); margin: 12px 0 8px; text-wrap: balance; }}
.sub {{ margin: 0; color: #b9d8c4; max-width: 62ch; }}
.stats {{ display: flex; gap: 28px; flex-wrap: wrap; }}
.stats div {{ min-width: 90px; }}
.stats b {{ display: block; font: 700 26px/1.1 var(--display); font-variant-numeric: tabular-nums; }}
.stats span {{ font-size: 12px; color: #b9d8c4; }}
main {{ padding: 24px 0 60px; }}
h2 {{ font: 700 22px/1.2 var(--display); margin: 0 0 6px; }}
.lede {{ color: var(--muted); max-width: 75ch; margin: 0 0 14px; }}
.warn {{ color: var(--warn); font-weight: 500; }}
.tools {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 22px 0 12px; }}
.tools input {{ font: inherit; padding: 9px 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--card); color: var(--ink); min-width: min(320px, 100%); }}
.jump {{ display: flex; flex-wrap: wrap; gap: 6px; }}
.jump a {{ font: 500 12px/1 var(--mono); padding: 6px 8px; border: 1px solid var(--line); border-radius: 6px; text-decoration: none; background: var(--card); }}
.scroll {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; }}
table.swot {{ min-width: 980px; background: var(--card); border: 1px solid var(--line); }}
table.swot > thead th {{ position: sticky; top: 0; z-index: 2; background: var(--green); color: #fff; font: 600 13px/1.2 var(--display); letter-spacing: .04em; text-align: left; padding: 11px 14px; width: 25%; }}
:root[data-theme="dark"] table.swot > thead th {{ color: #06200f; }}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) table.swot > thead th {{ color: #06200f; }} }}
tbody.name > tr.head td {{ background: var(--mint); border-top: 3px solid var(--green); padding: 14px 14px 10px; }}
.headline {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px 14px; }}
.ticker {{ font: 700 22px/1 var(--display); letter-spacing: .02em; }}
.co {{ color: var(--muted); font-weight: 500; }}
.snap {{ margin: 8px 0 2px; max-width: 110ch; }}
.idn {{ margin: 0; color: var(--muted); font-size: 12.5px; }}
tr.quad td {{ vertical-align: top; padding: 12px 14px 14px; border-right: 1px solid var(--line); font-size: 13.5px; }}
tr.quad td:last-child {{ border-right: 0; }}
tr.quad td:nth-child(1) {{ box-shadow: inset 3px 0 0 var(--good); }}
tr.quad td:nth-child(2) {{ box-shadow: inset 3px 0 0 var(--bad); }}
tr.quad td:nth-child(3) {{ box-shadow: inset 3px 0 0 var(--green); }}
tr.quad td:nth-child(4) {{ box-shadow: inset 3px 0 0 var(--warn); }}
tr.quad ul {{ margin: 0; padding-left: 16px; display: grid; gap: 7px; }}
.none {{ color: var(--muted); margin: 0; }}
.src {{ font: 500 10.5px/1 var(--mono); color: var(--muted); border: 1px solid var(--line); border-radius: 4px; padding: 1px 4px; margin-left: 2px; white-space: nowrap; }}
tr.evid td {{ padding: 0 14px 14px; }}
details {{ border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px; background: var(--paper); }}
summary {{ cursor: pointer; font-weight: 500; color: var(--green); }}
table.ev, table.rk {{ font-size: 13px; margin-top: 10px; min-width: 760px; }}
table.ev th, table.rk th {{ text-align: left; font: 600 12px/1.2 var(--display); color: var(--muted); border-bottom: 1px solid var(--line); padding: 6px 8px; }}
table.ev td, table.rk td {{ padding: 7px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }}
.num, .id {{ font-family: var(--mono); font-variant-numeric: tabular-nums; white-space: nowrap; }}
.sp, .note {{ color: var(--muted); font-size: 12px; }}
.chip {{ font: 500 11.5px/1 var(--body); padding: 4px 7px; border-radius: 999px; border: 1px solid var(--line); white-space: nowrap; }}
.chip.full {{ color: var(--good); border-color: var(--good); }}
.chip.partial, .chip.writeup_only {{ color: var(--warn); border-color: var(--warn); }}
.chip.not_accessible {{ color: var(--bad); border-color: var(--bad); }}
h4 {{ font: 600 13px/1.2 var(--display); margin: 14px 0 4px; }}
.gaps {{ margin: 0; padding-left: 18px; font-size: 12.5px; color: var(--muted); }}
.rank {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 18px 18px 8px; margin-bottom: 8px; }}
table.rk .tk {{ font: 700 14px/1.2 var(--display); }}
.score {{ display: inline-block; min-width: 34px; text-align: center; font: 700 13px/1 var(--mono); padding: 5px 7px; border-radius: 6px; background: var(--mint); color: var(--ink); border: 1px solid var(--line); }}
.score.s8, .score.s9, .score.s10 {{ background: var(--green); color: #fff; border-color: var(--green); }}
.score.s6, .score.s7 {{ border-color: var(--green); color: var(--green); }}
.score.s1, .score.s2, .score.s3 {{ border-color: var(--bad); color: var(--bad); background: transparent; }}
footer {{ color: var(--muted); font-size: 12.5px; margin-top: 26px; max-width: 90ch; }}
@media (max-width: 700px) {{
  table.swot {{ min-width: 0; display: block; }}
  table.swot > tbody, table.swot > tbody > tr, table.swot > tbody > tr > td {{ display: block; width: auto; }}
  details {{ overflow-x: auto; }}
  table.swot > thead {{ display: none; }}
  tr.quad {{ display: grid; }}
  tr.quad td {{ border-right: 0; border-bottom: 1px solid var(--line); }}
  tr.quad td::before {{ content: attr(data-h); display: block; font: 600 12px/1.2 var(--display); letter-spacing: .04em; text-transform: uppercase; color: var(--muted); margin-bottom: 6px; }}
  tbody.name, tbody.name > tr.head, tbody.name > tr.evid, tbody.name > tr > td {{ display: block; }}
}}
</style>
</head>
<body>
<header class="mast"><div class="wrap">
  <div>
    <div class="brand"><i></i>Lookvest</div>
    <h1>Sixty-day transcript review</h1>
    <p class="sub">What management said on earnings calls, at conferences and in interviews between October 26 and December 25, 2026, sorted into strengths, weaknesses, upside and risk for each name.</p>
  </div>
  <div class="stats">
    <div><b>{len(data)}</b><span>companies</span></div>
    <div><b>{n_full}/{n_events}</b><span>events read in full</span></div>
    <div><b>{words:,}</b><span>words read</span></div>
  </div>
</div></header>
<main><div class="wrap">
{missing_html}
{rank_html}
<div class="tools">
  <input id="filter" type="search" placeholder="Filter by ticker or company" aria-label="Filter by ticker or company">
  <nav class="jump" aria-label="Jump to a company">{''.join(f'<a href="#{esc(d["ticker"])}">{esc(d["ticker"])}</a>' for d in data)}</nav>
</div>
<div class="scroll">
<table class="swot">
<thead><tr><th>Current strengths</th><th>Current weaknesses</th><th>Opportunities for upside</th><th>Risks for downside</th></tr></thead>
{rows}
</table>
</div>
<footer>Each point carries the id of the event it came from; open "What was read" under a company to see the event, its link, whether the transcript was read in full and how many words. Points come from management commentary and analyst questions on those events and are not independently audited. Not investment advice.</footer>
</div></main>
<script>
const f = document.getElementById('filter');
f.addEventListener('input', () => {{
  const q = f.value.trim().toLowerCase();
  document.querySelectorAll('tbody.name').forEach(b => {{ b.hidden = q && !b.dataset.key.includes(q); }});
}});
</script>
</body>
</html>
"""
    out_path.write_text(page)
    print(f"wrote {out_path} | companies={len(data)} missing={missing} events={n_events} full={n_full} words={words}")


if __name__ == "__main__":
    main()
