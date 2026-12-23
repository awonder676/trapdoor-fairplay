#!/usr/bin/env bash
# Analyse any PGNs in pgn/ that are not in data/games.json yet, then rebuild the reports in reports/.
# Extra arguments go to analyze.py, e.g.  bash run.sh --workers 6
set -euo pipefail
cd "$(dirname "$0")"
chmod +x engine/linux/trapdoor_v1_linux
python3 fairplay/analyze.py "$@"
python3 fairplay/build_report.py
echo "reports are in reports/ (all.html has every game)"
