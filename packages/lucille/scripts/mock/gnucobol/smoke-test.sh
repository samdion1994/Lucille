#!/usr/bin/env bash
# Checks a relocatable Linux GnuCOBOL tree (build-linux.sh) on its own:
# copies it to a fresh folder, points cobc's baked-in paths at it the way
# lu mock does (lucille.mock.runtime.native_toolchain._env), then compiles
# and runs a program that uses packed decimal (GMP) and an indexed file
# (Berkeley DB), with `--coverage` so gcov support is checked too.
#
# Usage: scripts/mock/gnucobol/smoke-test.sh <tree>
set -euo pipefail

SRC_TREE="$(cd "${1:?usage: smoke-test.sh <tree>}" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp -R "$SRC_TREE" "$WORK/tree"
T="$WORK/tree"

# Not `cobc --help | grep -q`: under pipefail, grep quitting early can kill
# cobc with SIGPIPE and fail the check on a cobc that has --coverage.
HELP="$("$T/bin/cobc" --help)"
case "$HELP" in *--coverage*) ;; *) echo "cobc has no --coverage" >&2; exit 1 ;; esac

export COB_CONFIG_DIR="$T/share/gnucobol/config"
export COB_COPY_DIR="$T/share/gnucobol/copy"
export COB_CFLAGS="-pipe -I$T/include"
export COB_LDFLAGS="-L$T/lib"
export COB_LIBS="-L$T/lib -lcob"
export LD_LIBRARY_PATH="$T/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

cat >"$WORK/SMOKE.cbl" <<'COBOL'
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SMOKE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT KF ASSIGN TO "smoke.dat"
               ORGANIZATION INDEXED ACCESS DYNAMIC
               RECORD KEY KF-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD KF.
       01 KF-REC.
          05 KF-KEY   PIC X(4).
          05 KF-AMT   PIC S9(7)V99 COMP-3.
       WORKING-STORAGE SECTION.
       01 WS-TOTAL    PIC S9(7)V99 COMP-3 VALUE 0.
       01 WS-OUT      PIC -(7)9.99.
       PROCEDURE DIVISION.
           OPEN OUTPUT KF
           MOVE "0001" TO KF-KEY  MOVE 12.34 TO KF-AMT  WRITE KF-REC
           MOVE "0002" TO KF-KEY  MOVE 0.66 TO KF-AMT   WRITE KF-REC
           CLOSE KF
           OPEN INPUT KF
           MOVE "0002" TO KF-KEY
           READ KF KEY IS KF-KEY
           ADD KF-AMT TO WS-TOTAL
           MOVE "0001" TO KF-KEY
           READ KF KEY IS KF-KEY
           ADD KF-AMT TO WS-TOTAL
           CLOSE KF
           MOVE WS-TOTAL TO WS-OUT
           DISPLAY "TOTAL " FUNCTION TRIM(WS-OUT)
           STOP RUN.
COBOL

cd "$WORK"
"$T/bin/cobc" -x -std=mvs --coverage -o smoke SMOKE.cbl
OUT="$(./smoke)"
[ "$OUT" = "TOTAL 13.00" ] || { echo "unexpected output: $OUT" >&2; exit 1; }
echo "smoke test passed: $OUT"
