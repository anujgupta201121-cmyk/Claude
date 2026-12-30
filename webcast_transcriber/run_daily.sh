#!/usr/bin/env bash
# Lookvest transcript tracker: one unattended daily run.
#   load state -> discover across every portal ticker -> transcribe -> export
# Afterwards hand the new transcripts over (tracker.py pending / mark-sent) and run save_state.sh.
set -u
cd "$(cd "$(dirname "$0")" && pwd)"
HOURS="${1:-3}"
python3 tracker.py state-load
python3 tracker.py daily --hours "$HOURS" 2>&1 | grep -v " transcribed$" | tail -n 300
