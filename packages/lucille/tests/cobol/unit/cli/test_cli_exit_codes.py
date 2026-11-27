"""lucille cobol: closed pipes, decode framing, exit codes and DD maps."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli import main
from tests._platform import run_with_stdout_closed
from tests.cobol.unit.cli._cli_helpers import (
    DATA,
    SAMPLES,
)

REPO_ROOT = Path(__file__).resolve().parents[4]


ENTERPRISE = REPO_ROOT / "tests/cobol" / "samples" / "enterprise"


# -- CLI: a closed stdout ---------------------------------------------------


def test_closed_stdout_pipe_exits_quietly(tmp_path: Path) -> None:
    # `lucille cobol parse ... | head` printed a BrokenPipeError traceback.
    src = ENTERPRISE / "BATCHSEQ.cbl"
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    code, stderr = run_with_stdout_closed(
        [
            sys.executable,
            "-c",
            "import sys; sys.argv[0] = 'lucille cobol'; "
            "from lucille.cobol.cli.parse import main; main()",
            "--no-config",
            "batch",
            *([str(src)] * 20),
        ],
        env=env,
    )
    assert "Traceback" not in stderr
    assert "BrokenPipeError" not in stderr
    assert code == 141


def test_a_windows_closed_pipe_counts_as_the_reader_going_away(monkeypatch):
    # Windows raises OSError(EINVAL) for a write to a closed pipe, not
    # BrokenPipeError; it counts only when stdout's own reader is gone. A
    # stdout pipe that is still read does not make any EINVAL a closed reader.
    import errno

    from lucille.core import closed_stdout

    einval = OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")
    assert not closed_stdout.reader_went_away(OSError(errno.ENOENT, "gone"))
    assert not closed_stdout.reader_went_away(OSError(errno.EINVAL, "bad", "a:b.cbl"))
    read_end, write_end = os.pipe()
    try:
        with open(write_end, "w") as pipe:
            monkeypatch.setattr(closed_stdout.sys, "stdout", pipe)
            monkeypatch.setattr(closed_stdout, "_windows_pipe_closed", lambda fd: False)
            assert not closed_stdout.reader_went_away(einval)  # still read
            monkeypatch.setattr(closed_stdout, "_windows_pipe_closed", lambda fd: True)
            assert closed_stdout.reader_went_away(einval)
            monkeypatch.setattr(closed_stdout.sys, "platform", "linux")
            assert not closed_stdout.reader_went_away(einval)
    finally:
        os.close(read_end)


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P6.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRANS-FILE ASSIGN TO TRANSIN.
       DATA DIVISION.
       FILE SECTION.
       FD TRANS-FILE RECORDING MODE IS F{record_clause}.
       01 HDR-REC.
          05 HDR-TYPE PIC X.
          05 HDR-DATE PIC 9(8).
       01 DTL-REC.
          05 DTL-TYPE PIC X.
          05 DTL-ID PIC 9(6).
          05 DTL-AMT PIC 9(9).
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-A PIC X(3).
       PROCEDURE DIVISION.
           STOP RUN.
"""


SOURCE = PROGRAM.format(record_clause="")


def test_cli_decode_frames_at_lrecl_issue_362(tmp_path, capsys):
    program = tmp_path / "p6.cbl"
    data = tmp_path / "p6.dat"
    program.write_text(SOURCE)
    data.write_bytes(DATA)
    saved = sys.argv
    sys.argv = [
        "lucille cobol",
        "decode",
        str(data),
        "--copybook",
        str(program),
        "--record",
        "HDR-REC",
    ]
    try:
        main()
    except SystemExit as exc:
        assert not exc.code
    finally:
        sys.argv = saved
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        "HDR-TYPE,HDR-DATE",
        "H,20261014",
        "D,12345600",
        "D,65432100",
    ]
    assert "trailing" not in err


GOOD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOOD.
       PROCEDURE DIVISION.
           GOBACK.
"""


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    with patch.object(sys, "argv", ["lucille cobol", "--no-config", *argv]):
        try:
            main()
            code = 0
        except SystemExit as exc:
            code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_scan_of_nothing_but_failures_exits_2_issue_325(tmp_path: Path, capsys) -> None:
    code, out, err = _run(
        ["scan", str(tmp_path / "nope.cbl"), "--workers", "1", "--compact"], capsys
    )
    assert code == 2
    assert json.loads(out)["summary"]["failed_file_count"] == 1
    assert "1 of 1 file(s) could not be scanned" in err


def test_scan_with_one_failure_exits_2_issue_325(tmp_path: Path, capsys) -> None:
    good = tmp_path / "GOOD.cbl"
    good.write_text(GOOD)
    code, _, _ = _run(
        ["scan", str(good), str(tmp_path / "nope.cbl"), "--workers", "1"], capsys
    )
    assert code == 2


def test_clean_scan_exits_0_issue_325(tmp_path: Path, capsys) -> None:
    good = tmp_path / "GOOD.cbl"
    good.write_text(GOOD)
    code, _, err = _run(["scan", str(good), "--workers", "1"], capsys)
    assert code == 0
    assert "could not be scanned" not in err


@pytest.mark.parametrize("fmt", ["json", "dot", "mermaid"])
def test_codebase_graph_missing_path_is_not_a_program_issue_325(
    tmp_path: Path, capsys, fmt: str
) -> None:
    typo = tmp_path / "typo-dir"
    code, out, err = _run(
        ["codebase-graph", str(typo), "--format", fmt, "--workers", "1"], capsys
    )
    assert code == 2
    assert f"no such file or directory: {typo}" in err
    assert "TYPO-DIR" not in out


def test_clean_codebase_graph_exits_0_issue_325(tmp_path: Path, capsys) -> None:
    (tmp_path / "GOOD.cbl").write_text(GOOD)
    code, out, _ = _run(["codebase-graph", str(tmp_path), "--workers", "1"], capsys)
    assert code == 0
    assert json.loads(out)["errors"] == []


def test_field_impact_stops_at_the_sort_with_a_caveat_issue_339(
    monkeypatch, capsys, tmp_path
) -> None:
    jcl = tmp_path / "job.jcl"
    jcl.write_text(
        "//J1       JOB (ACCT),'X',CLASS=A\n"
        "//STEP1    EXEC PGM=WRITER\n"
        "//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR\n"
        "//OUTFILE  DD DSN=A.IN,DISP=(NEW,CATLG)\n"
        "//STEP2    EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=A.IN,DISP=SHR\n"
        "//SORTOUT  DD DSN=A.OUT,DISP=(NEW,CATLG)\n"
        "//SYSIN    DD DSN=PROD.CNTL(REFMT),DISP=SHR\n"
        "//STEP3    EXEC PGM=READER\n"
        "//FEEIN    DD DSN=A.OUT,DISP=SHR\n"
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lucille cobol",
            "--no-config",
            "field-impact",
            "WS-AMT",
            str(SAMPLES / "WRITER.cbl"),
            str(SAMPLES / "READER.cbl"),
            "--program",
            "WRITER",
            "--jcl",
            str(jcl),
            "--workers",
            "1",
        ],
    )
    main()
    out = json.loads(capsys.readouterr().out)
    assert "A.OUT" not in out["datasets"]
    assert any("PROD.CNTL(REFMT)" in c for c in out["caveats"]), out["caveats"]
    assert any("reformats A.IN into A.OUT" in c for c in out["caveats"])


DECK = """\
//MYJOB    JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=PAYRTN
//INFILE   DD DSN=PROD.PAY.INPUT,DISP=SHR
//STEP2    EXEC PGM=IKJEFT01
//DBIN     DD DSN=PROD.DB.IN,DISP=SHR
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYDB2) PLAN(PAYPLAN)
  RUN PROGRAM(PAYRPT) PLAN(PAYPLAN)
/*
//STEP3    EXEC PGM=DFSRRC00,PARM='DLI,IMSPGM,IMSPSB'
//IMSIN    DD DSN=PROD.IMS.IN,DISP=SHR
//STEP4    EXEC PGM=IKJEFT01
//SYSTSIN  DD DSN=PROD.CNTL(RUNRDR),DISP=SHR
"""


def _cli(monkeypatch, capsys, tmp_path, *argv: str) -> tuple[int, dict, str]:
    path = tmp_path / "j1.jcl"
    path.write_text(DECK)
    monkeypatch.setattr(
        sys, "argv", ["lucille cobol", "--no-config", "jcl", str(path), *argv]
    )
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_dd_map_program_under_ikjeft01_issue_493(monkeypatch, capsys, tmp_path) -> None:
    code, out, _ = _cli(
        monkeypatch, capsys, tmp_path, "--dd-map", "--program", "PAYDB2"
    )
    assert code == 0
    # Only STEP2's DDs, and only STEP2's datasets for them: STEP4's SYSTSIN
    # dataset is not PAYDB2's.
    assert out["dd_map"] == {"DBIN": ["PROD.DB.IN"], "SYSTSIN": []}


def test_bindings_program_under_dfsrrc00_issue_493(
    monkeypatch, capsys, tmp_path
) -> None:
    code, out, _ = _cli(
        monkeypatch, capsys, tmp_path, "--bindings", "--program", "IMSPGM"
    )
    assert code == 0
    assert [(b["step"], b["ddname"]) for b in out["bindings"]] == [("STEP3", "IMSIN")]


def test_program_matching_nothing_exits_1_issue_493(
    monkeypatch, capsys, tmp_path
) -> None:
    code, out, err = _cli(monkeypatch, capsys, tmp_path, "--program", "NOPE")
    assert code == 2
    assert out["steps"] == []
    assert "--program NOPE: no step" in err
