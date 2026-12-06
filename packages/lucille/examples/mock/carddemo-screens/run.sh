#!/usr/bin/env bash
# Run CardDemo's online screens with `lu mock screens`, one user session per
# scenario, and print how long each took and which programs ran.
#
#   ./run.sh CARDDEMO_DIR [WORK_DIR]
#
# CARDDEMO_DIR is a clone of aws-samples/aws-mainframe-modernization-carddemo.
# Needs `lu`, python3 and GnuCOBOL 3.2 or later (`lu mock setup --check`).
# The clone is not changed: its app/ folder is copied into WORK_DIR.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
CARDDEMO="$(cd "$1" && pwd -P)"
WORK="${2:-$PWD/carddemo-screens-run}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd -P)"

if [ "$WORK" = / ] || [ "$CARDDEMO" = / ]; then
  echo "neither CARDDEMO_DIR nor WORK_DIR may be /" >&2
  exit 2
fi

# The folders below are emptied first: refuse a WORK_DIR that holds the clone.
for target in carddemo testdata data reports; do
  case "$CARDDEMO/" in
    "$WORK/$target/"*)
      echo "WORK_DIR $WORK would remove $CARDDEMO; choose another" >&2
      exit 2
      ;;
  esac
done
case "$WORK/" in
  "$CARDDEMO/"*)
    echo "WORK_DIR $WORK is inside the clone $CARDDEMO; choose another" >&2
    exit 2
    ;;
esac

echo "1. copy CardDemo's app/ and write its lucille.toml"
rm -rf "$WORK/carddemo" "$WORK/testdata" "$WORK/data" "$WORK/reports"
mkdir -p "$WORK/carddemo" "$WORK/reports"
cp -R "$CARDDEMO/app" "$WORK/carddemo/app"
# lucille.toml says where the copybooks are, so the scan keeps the fields
# programs COPY in, which lu testdata builds records from.
(cd "$WORK/carddemo" && lu init --no-hooks --no-warm --file AGENTS.md >/dev/null)

echo "2. test data for the CICS files, as GnuCOBOL reads them"
(cd "$WORK/carddemo" && lu testdata --encoding ascii --out "$WORK/testdata" \
  --repo . | tail -1)

echo "3. CardDemo's user file (no batch program writes it), decoded from EBCDIC"
python3 - "$WORK/carddemo/app/data/EBCDIC/AWS.M2.CARDDEMO.USRSEC.PS" \
  "$WORK/usrsec.txt" <<'PY'
import sys
data = open(sys.argv[1], "rb").read().decode("cp037")
with open(sys.argv[2], "w", encoding="latin-1") as out:
    for at in range(0, len(data), 80):
        out.write(data[at : at + 80] + "\n")
PY

echo "4. run the scenarios"
cp "$HERE"/scenarios/*.screens "$WORK/"
cp -R "$HERE/data" "$WORK/data"
python3 "$HERE/bench.py" "$WORK" "$WORK/carddemo/app/cbl" "$HERE"/scenarios/*.screens
