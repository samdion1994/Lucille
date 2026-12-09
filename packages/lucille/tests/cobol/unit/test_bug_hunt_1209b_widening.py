"""change-scope --to leaves out what a group move lays over other fields
when the old value overran them too (second 2026-12-09 bug hunt, MCP #7)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO FDD.
       DATA DIVISION.
       FILE SECTION.
       FD  F.
       01  F-REC          PIC X(7).
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05 WS-AMT      PIC 9(5).
           05 WS-ZIP      PIC X(2).
       PROCEDURE DIVISION.
           OPEN I-O F
           WRITE F-REC FROM WS-REC
           READ F INTO WS-REC
           CLOSE F
           GOBACK.
"""


def test_a_sibling_under_a_read_into_is_not_a_pre_existing_truncation(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "P.cbl").write_text(PROGRAM)
    done = subprocess.run(
        [sys.executable, "-m", "lucille.cobol", "change-scope", "WS-AMT"]
        + ["--to", "9(7)", "--root", ".", "--format", "json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode in (0, 1), done.stderr
    found = json.dumps(json.loads(done.stdout))
    assert "WS-ZIP" not in found or 'pre_existing": true' not in found
    assert '"field": "WS-REC.WS-ZIP"' not in found
