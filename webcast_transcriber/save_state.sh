#!/usr/bin/env bash
# Commit the tracking state and the investor-site directory. Transcript text is never committed:
# this repository is public, and transcripts are delivered privately instead.
set -u
cd "$(cd "$(dirname "$0")" && pwd)"
python3 tracker.py state-save
git add state ir_directory.csv
if git diff --cached --quiet; then
  echo "[daily] nothing new to save"
else
  git -c user.name="Lookvest tracker" -c user.email="tracker@users.noreply.github.com" commit -q -m "Tracker state $(date -u +%F)"
  git push -q origin HEAD && echo "[daily] state saved"
fi
