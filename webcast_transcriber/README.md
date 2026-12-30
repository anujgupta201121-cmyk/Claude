# Lookvest transcript tracker

Finds management podcast interviews and investor-conference webcasts for the companies on the
Lookvest Data Portal, turns the audio into text, and keeps every transcript in one table.

## Setup

```bash
pip install -r requirements.txt
```

```bash
playwright install chromium
```

ffmpeg must be on the PATH (`apt-get install ffmpeg` or `brew install ffmpeg`).

Most bank-conference webcasts ask for a name, email, company and job title before they play.
Set your own details once; the tracker stops rather than registering when they are missing:

```bash
export LOOKVEST_REG_NAME="..." LOOKVEST_REG_EMAIL="..." LOOKVEST_REG_COMPANY="..." LOOKVEST_REG_TITLE="..."
```

## Unattended daily run (every portal ticker)

```bash
bash run_daily.sh 4.5
```

This loads the saved state, then for all ~1,250 listed portal companies: checks the podcast feeds,
searches the podcast episode directory per company, reads press-release conference notices, opens every
investor-relations site in `ir_directory.csv` for new conference webcast links, and transcribes what it
found until the time budget (hours) is used. `python tracker.py pending` then lists the transcripts to
hand over, and `bash save_state.sh` commits the tracking state.

- `ir_directory.csv` is the investor-relations directory (795 of 1,251 companies so far). Add or fix a
  row with `python tracker.py set-ir TICKER URL`; `python tracker.py directory-missing` lists the gaps.
- This repository is public, so transcript text is never committed. `state/` holds only what was found
  and its status. Transcripts are delivered by email to the Management Signal brief.

## Step by step

```bash
python tracker.py discover
```

```bash
python tracker.py run --limit 20
```

```bash
python tracker.py export --out export
```

- `discover` checks the podcast feeds in `feeds.txt` (last 7 days) and press-release feeds for
  "X to present at Y conference" notices, and queues the ones that match a portal company.
- `run` downloads and transcribes what is queued. Conference sessions wait until their date has
  passed; the tracker then looks on the company's investor site for the webcast link. Failures are
  retried on later runs (replays are often posted a day late).
- `export` writes `transcripts.csv`, `transcripts.jsonl` and, with pyarrow, `transcripts.parquet`.
  Load the Parquet or JSONL file into Snowflake (`COPY INTO`) or Databricks (`spark.read.parquet`).
- `status` lists what is queued, done, failed or still needs a webcast link.

Add anything by hand:

```bash
python tracker.py add https://kvgo.com/rbc/coursera-inc-november-2026 --ticker COUR --title "RBC TIMT Conference" --date 2026-11-17
```

Or point it at an investor site and let it find the link:

```bash
python tracker.py add https://investor.coursera.com --find-on --ticker COUR --company Coursera --title "RBC Capital Markets TIMT Conference" --date 2026-11-17
```

One-off transcription without the tracker:

```bash
python transcribe_webcast.py <webcast page, audio URL or local file> --ticker COUR
```

## What to know

- Transcripts are machine-made (faster-whisper, `small.en` by default). Speakers are not labelled,
  and names and figures can be misheard: check a number against the audio before relying on it.
- Speed on 4 CPU cores is roughly 4x real time (a 40-minute session takes about 10 minutes). A GPU,
  or `--model base.en`, is much faster; `--model medium.en` is more accurate.
- Podcast matching requires an executive of the company to be named as the guest. Some episodes
  that only discuss an executive still get through; `match_reason` shows why each item was queued.
- Conference discovery depends on the press-release feeds, which only hold the latest items, so run
  `discover` daily. Companies that announce only on their own site are not found: add those by hand.
- The company list comes from the portal page and is cached in `data/`. Use
  `discover --companies file.csv` (columns `ticker,name,aliases`) to supply your own.
- Data lives in `data/transcripts.db` (SQLite), which is not committed.
