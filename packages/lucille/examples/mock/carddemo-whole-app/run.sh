#!/usr/bin/env bash
# Run CardDemo's daily batch cycle with `lu mock app` and record what executed.
#
#   ./run.sh CARDDEMO_DIR [WORK_DIR]
#
# CARDDEMO_DIR is a clone of aws-samples/aws-mainframe-modernization-carddemo.
# Needs `lu` and GnuCOBOL 3.2 or later (`lu mock setup --check`).
set -euo pipefail

APP="$(cd "$1" && pwd)/app"
WORK="${2:-$PWD/carddemo-run}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"

# The daily cycle from CardDemo's README, with TRANFILE for the first load of
# the transaction file and TRANREPT added.
ORDER=CLOSEFIL,DEFGDGB,ACCTFILE,CARDFILE,XREFFILE,CUSTFILE,TRANFILE,TRANCATG
ORDER=$ORDER,TRANTYPE,DISCGRP,TCATBALF,DUSRSECJ,POSTTRAN,INTCALC,TRANBKP
ORDER=$ORDER,COMBTRAN,CREASTMT,TRANREPT,TRANIDX,OPENFIL

rm -rf "$WORK/inputs" "$WORK/expected" "$WORK/trace" "$WORK/data"

# The run's clock, inside the dates TRANREPT's SORT keeps (its SYMNAMES say
# 2022-01-01 to 2022-07-06): the posting step stamps each transaction with
# the current date, and the report selects on it.
export LUCILLE_MOCK_CURRENT_DATE="2022/07/06 10:30:00.00"

# CardDemo ships its sample data in EBCDIC, one file per dataset name. One
# dataset the cycle reads has no file there and goes in a second folder: the
# date range the report program reads.
PREFIX=AWS.M2.CARDDEMO
mkdir -p "$WORK/data"
printf '%s\n' "2022-01-01 2099-12-31" > "$WORK/data/$PREFIX.DATEPARM"

echo "1. entry points"
(cd "$APP/.." && lu entry-points --db "$WORK/connections.db" --repo . | tail -1)

echo "2. map the application, on CardDemo's own data"
lu mock app init "$APP" --jcl "$APP/jcl" --src "$APP/cbl" \
  --copybook-path "$APP/cpy" --proclib "$APP/proc" \
  -o "$WORK/app.toml" --inputs "$WORK/inputs" --expected "$WORK/expected" \
  --order "$ORDER" --no-probes --force \
  --data "$APP/data/EBCDIC" --data "$WORK/data" --signs mainframe | sed -n 1,4p | cut -c1-110

echo "3. run every job and record what executed"
lu mock app run "$WORK/app.toml" --record --json-report "$WORK/record.json" \
  --trace "$WORK/trace" -q | grep -E "^APP|^  job|execution path|lines that ran" || true
