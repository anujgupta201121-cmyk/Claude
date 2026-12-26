# Lookvest Demand Index

Which stocks and industries do investors want data on? This answers it without the X API and
without paying for anything. It reads free signals of investor interest, scores every ticker,
rolls the scores up to GICS sectors and sub-industries, and writes a Lookvest report.

```bash
pip install -r requirements.txt
python -m lookvest_demand                               # collect, score, write data/ and reports/
python -m lookvest_demand --x-analytics posts.csv       # add your own X post analytics
python -m lookvest_demand --skip google_trends --snowflake
```

In a notebook (Databricks or Jupyter):

```python
from lookvest_demand import run
tables = run(x_csv="posts.csv", spark=spark)   # spark is optional; appends Delta tables lookvest.demand_*
tables["scores"].head(20)
```

## Sources

| Source | What it measures | Needs |
|---|---|---|
| Stocktwits | Trending tickers, messages per hour, watchers, data requests in messages | nothing |
| Reddit via ApeWisdom | Mention counts across the investing subreddits | nothing |
| Reddit official API | Mentions and data requests from post text | free app: `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET` |
| Wikipedia pageviews | People looking the company up (S&P 500 names) | a contact address in `LOOKVEST_UA` |
| Google Trends | Search interest for "<ticker> stock" | `pytrends` |
| Yahoo Finance | Trending tickers | nothing |
| Your X analytics | Engagement and bookmarks per impression, by ticker | CSV export from X analytics |

A source that refuses a request (HTTP 403/429) is skipped for that run and shown as "no data" in
the report. Nothing here logs in to X or scrapes it.

`LOOKVEST_UA` sets the User-Agent sent with every request. Wikimedia asks for one that names the
tool and a contact address, e.g. `LOOKVEST_UA="my-tool/1.0 (me@example.com)"`.

## How the score works

1. Each source ranks the tickers it sees; a ticker's source score is its percentile (0 to 1).
2. The demand score (0 to 100) is the weighted average across sources (weights in `config.py`).
   A ticker is not marked down for a source that never looked at it, but scores resting on few
   sources are shrunk, so names confirmed by several sources rise to the top.
3. `breadth` says how many sources put the ticker in their top half. Treat "single source" as noise
   until another source agrees.
4. Sector and sub-industry demand is the share of total score. GICS comes from the S&P 500 list;
   tickers outside it use Stocktwits' labels when available, otherwise "Unclassified".

The list sources pick the candidates; the top 40 (`--deep`) then get the slower per-ticker lookups.

## Output

- `reports/lookvest_demand_index.html`: the report
- `data/latest/*.csv`: newest run. `data/runs/<timestamp>/*.parquet`: every run, for trend analysis
- Tables: `signals` (raw, long format), `scores`, `sectors`, `industries`, `asks`, `coverage_gap`, `sources`
- `--snowflake` appends to `LOOKVEST_DEMAND_<TABLE>` using `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`,
  `SNOWFLAKE_PASSWORD` (or `SNOWFLAKE_AUTHENTICATOR`), `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`,
  `SNOWFLAKE_SCHEMA`, `SNOWFLAKE_ROLE`

## Tests

```bash
python -m pytest tests
```
