"""lucille cobol: field impact across JCL bindings and SORT steps."""

import json
import sys
from pathlib import Path

import pytest

from lucille.cobol.cli import main
from tests.cobol.unit.cli._cli_helpers import (
    SAMPLES,
)

GDG_JOB = """\
//JOB1     JOB (ACCT),'X'
//STEP1    EXEC PGM=WRITER
//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR
//OUTFILE  DD DSN=PROD.AMT.GDG(+1),DISP=(NEW,CATLG)
//STEP2    EXEC PGM=READER
//FEEIN    DD DSN=PROD.AMT.GDG(0),DISP=SHR
//SYSPRINT DD SYSOUT=*
"""


def _main(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr(sys, "argv", ["lucille cobol", "--no-config", *argv])
    main()


def _jcl_bindings(monkeypatch, capsys, tmp_path: Path, text: str) -> dict:
    jcl = tmp_path / "job.jcl"
    jcl.write_text(text)
    _main(monkeypatch, "jcl", str(jcl), "--bindings")
    return json.loads(capsys.readouterr().out)


def test_jcl_bindings_output_feeds_field_impact_issue_547(
    monkeypatch, capsys, tmp_path
) -> None:
    data = _jcl_bindings(monkeypatch, capsys, tmp_path, GDG_JOB)
    path = tmp_path / "b.json"
    path.write_text(json.dumps(data))
    _main(
        monkeypatch,
        "field-impact",
        "WS-AMT",
        str(SAMPLES / "WRITER.cbl"),
        str(SAMPLES / "READER.cbl"),
        "--program",
        "WRITER",
        "--bindings",
        str(path),
        "--workers",
        "1",
    )
    out = json.loads(capsys.readouterr().out)
    assert "PROD.AMT.GDG" in out["datasets"]
    assert not any("FEEIN" in u for u in out["graph"]["unjoined"])


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"bindings": "A.B"}, '"bindings" must be a list'),
        ({"bindings": [["WRT", "OUTDD", "A.B"]]}, '"bindings"[0] is not an object'),
        ({"bindings": [{"program": "W", "dataset": "A"}]}, 'has no "ddname"'),
        ({"bindings": [{"program": 1, "ddname": "D", "dataset": "A"}]}, '"program"'),
        ({"passthroughs": [{"input": "A"}]}, 'needs a string "output"'),
        (
            {"passthroughs": [{"input": "A", "output": "B", "aggregate_ranges": [1]}]},
            '"aggregate_ranges"',
        ),
    ],
)
def test_malformed_rows_are_a_one_line_error_issue_547(
    monkeypatch, capsys, tmp_path, payload: dict, message: str
) -> None:
    path = tmp_path / "b.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(SystemExit) as exc:
        _main(
            monkeypatch,
            "field-impact",
            "WS-AMT",
            str(SAMPLES / "WRITER.cbl"),
            "--bindings",
            str(path),
            "--workers",
            "1",
        )
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("error: --bindings") and message in err
    assert "Traceback" not in err


@pytest.mark.parametrize(
    "reader",
    [
        "//READB    EXEC PGM=READER\n//FEEIN    DD DSN=*.RUNB.S1.OUTFILE,DISP=SHR\n",
        "",  # the in-PROC S2 step below reads *.S1.OUTFILE
    ],
)
def test_field_impact_joins_through_a_proc_referback_issue_565(
    monkeypatch, capsys, tmp_path, reader: str
) -> None:
    in_proc = (
        ""
        if reader
        else "//S2       EXEC PGM=READER\n//FEEIN    DD DSN=*.S1.OUTFILE,DISP=SHR\n"
    )
    jcl = tmp_path / "j2.jcl"
    jcl.write_text(
        "//J2       JOB (ACCT),'X',CLASS=A\n"
        "//MYPROC   PROC OUTDS=\n"
        "//S1       EXEC PGM=WRITER\n"
        "//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR\n"
        "//OUTFILE  DD DSN=&OUTDS,DISP=(NEW,CATLG)\n" + in_proc + "//         PEND\n"
        "//RUNA     EXEC MYPROC,OUTDS=PROD.A.FILE\n"
        "//RUNB     EXEC MYPROC,OUTDS=PROD.B.FILE\n" + reader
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
    assert "PROD.B.FILE" in out["datasets"]
    assert not any("FEEIN" in u for u in out["graph"]["unjoined"])
    hits = [h for h in out["hits"] if h["program"] == "READER"]
    assert any("PROD.B.FILE" in json.dumps(h) for h in hits), hits


def test_field_impact_reaches_the_second_run_program_issue_584(
    monkeypatch, capsys, tmp_path
) -> None:
    jcl = tmp_path / "job.jcl"
    jcl.write_text(
        "//JOB1     JOB (ACCT),'X',CLASS=A\n"
        "//STEP1    EXEC PGM=WRITER\n"
        "//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR\n"
        "//OUTFILE  DD DSN=PROD.AMT.FILE,DISP=(NEW,CATLG)\n"
        "//STEP2    EXEC PGM=IKJEFT01\n"
        "//SYSTSPRT DD SYSOUT=*\n"
        "//FEEIN    DD DSN=PROD.AMT.FILE,DISP=SHR\n"
        "//MASTER   DD DSN=PROD.MASTER,DISP=SHR\n"
        "//SYSTSIN  DD *\n"
        " DSN SYSTEM(DB2P)\n"
        " RUN PROGRAM(PGMX) PLAN(PLANX)\n"
        " RUN PROGRAM(READER) PLAN(PLANB)\n"
        " END\n"
        "/*\n"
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
    assert "PROD.AMT.FILE" in out["datasets"]
    assert not any(u.startswith("READER:") for u in out["graph"]["unjoined"])


JOIN_CONTROL = (
    "  JOINKEYS FILE=F1,FIELDS=(1,5,A)\n"
    "  JOINKEYS FILE=F2,FIELDS=(1,5,A)\n"
    "  REFORMAT FIELDS=(F1:1,5)\n"
    "  SORT FIELDS=COPY\n"
)


JCL_HEAD = """\
//J1       JOB (ACCT),'X',CLASS=A
//STEP1    EXEC PGM=WRITER
//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR
//OUTFILE  DD DSN=PROD.AMT.FILE,DISP=(NEW,CATLG)
"""


JCL_TAIL = """\
//STEP3    EXEC PGM=READER
//FEEIN    DD DSN=PROD.JOINED,DISP=SHR
"""


def _impact(monkeypatch, capsys, tmp_path: Path, jcl: str) -> dict:
    path = tmp_path / "job.jcl"
    path.write_text(jcl)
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
            str(path),
            "--workers",
            "1",
        ],
    )
    main()
    return json.loads(capsys.readouterr().out)


def test_field_impact_follows_outfil_files_issue_585(
    monkeypatch, capsys, tmp_path
) -> None:
    out = _impact(
        monkeypatch,
        capsys,
        tmp_path,
        JCL_HEAD
        + "//STEP2    EXEC PGM=SORT\n"
        + "//SORTIN   DD DSN=PROD.AMT.FILE,DISP=SHR\n"
        + "//SORTOF01 DD DSN=PROD.JOINED,DISP=(NEW,CATLG)\n"
        + "//SYSIN    DD *\n  SORT FIELDS=(1,5,CH,A)\n  OUTFIL FILES=01\n/*\n"
        + JCL_TAIL,
    )
    assert "READER" in out["programs"]
    assert "PROD.JOINED" in out["datasets"]


def test_field_impact_stops_at_a_join_with_a_caveat_issue_585(
    monkeypatch, capsys, tmp_path
) -> None:
    out = _impact(
        monkeypatch,
        capsys,
        tmp_path,
        JCL_HEAD
        + "//STEP2    EXEC PGM=SORT\n"
        + "//SORTJNF1 DD DSN=PROD.AMT.FILE,DISP=SHR\n"
        + "//SORTJNF2 DD DSN=PROD.OTHER,DISP=SHR\n"
        + "//SORTOUT  DD DSN=PROD.JOINED,DISP=(NEW,CATLG)\n"
        + "//SYSIN    DD *\n"
        + JOIN_CONTROL
        + "/*\n"
        + JCL_TAIL,
    )
    assert "PROD.JOINED" not in out["datasets"]
    assert any(
        "reformats PROD.AMT.FILE into PROD.JOINED" in c for c in out["caveats"]
    ), out["caveats"]


def test_field_impact_reports_an_unread_sort_step_issue_585(
    monkeypatch, capsys, tmp_path
) -> None:
    out = _impact(
        monkeypatch,
        capsys,
        tmp_path,
        JCL_HEAD
        + "//STEP2    EXEC PGM=SORT\n"
        + "//SORTIN   DD DSN=PROD.AMT.FILE,DISP=SHR\n"
        + "//SORTOUT  DD SYSOUT=*\n"
        + "//SYSIN    DD *\n  SORT FIELDS=COPY\n/*\n"
        + JCL_TAIL,
    )
    assert any(
        "SORT step STEP2 in job J1: outputs not recognised" in c for c in out["caveats"]
    ), out["caveats"]
