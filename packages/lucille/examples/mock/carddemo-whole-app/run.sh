#!/usr/bin/env bash
# Run CardDemo's daily batch cycle with `lu mock app` and record what executed.
#
#   ./run.sh CARDDEMO_DIR [WORK_DIR]
#
# CARDDEMO_DIR is a clone of aws-samples/aws-mainframe-modernization-carddemo.
# Needs `lu` and GnuCOBOL 3.2 or later (`lu mock setup --check`).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$(cd "$1" && pwd)/app"
WORK="${2:-$PWD/carddemo-run}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
PYTHON="${PYTHON:-python3}"

# The daily cycle from CardDemo's README, with TRANFILE for the first load of
# the transaction file and TRANREPT added.
ORDER=CLOSEFIL,DEFGDGB,ACCTFILE,CARDFILE,XREFFILE,CUSTFILE,TRANFILE,TRANCATG
ORDER=$ORDER,TRANTYPE,DISCGRP,TCATBALF,DUSRSECJ,POSTTRAN,INTCALC,TRANBKP
ORDER=$ORDER,COMBTRAN,CREASTMT,TRANREPT,TRANIDX,OPENFIL

rm -rf "$WORK/inputs" "$WORK/expected" "$WORK/trace"

echo "1. entry points"
(cd "$APP/.." && lu entry-points --db "$WORK/connections.db" --repo . | tail -1)

echo "2. map the application"
lu mock app init "$APP" --jcl "$APP/jcl" --src "$APP/cbl" \
  --copybook-path "$APP/cpy" --proclib "$APP/proc" \
  -o "$WORK/app.toml" --inputs "$WORK/inputs" --expected "$WORK/expected" \
  --order "$ORDER" --no-probes --force | sed -n 1,3p

echo "3. CardDemo's sample data in place of generated inputs"
"$PYTHON" "$HERE/prepare_data.py" "$APP" "$WORK/inputs"

echo "4. run every job and record what executed"
lu mock app run "$WORK/app.toml" --record --json-report "$WORK/record.json" \
  --trace "$WORK/trace" -q | grep -E "^APP|^  job|execution path" || true

echo "5. one readable path"
"$PYTHON" "$HERE/path_summary.py" "$WORK/trace" > "$WORK/path.md"
echo "wrote $WORK/path.md"
