"""Integration tests levels 2 and 3 on a real compiler: `generate
--real-files` + `run --record-expectations` on a real input file, and
`lu mock job` over examples/jobflow (IEFBR14, a COBOL step with DB2
mocked, a SORT, a report step, COND= on the real return codes)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

JOBFLOW = Path(__file__).parent.parent.parent.parent / "examples/mock" / "jobflow"


@requires_docker
def test_generate_real_files_then_record_and_compare(tmp_path: Path):
    program = tmp_path / "CUSTEXT.cbl"
    shutil.copyfile(JOBFLOW / "src" / "CUSTEXT.cbl", program)
    cut = tmp_path / "CUSTEXT.cut"
    assert main(["generate", str(program), "-o", str(cut), "--real-files"]) == 0
    text = cut.read_text()
    assert "USE REAL FILE CUST-IN FROM" in text
    assert "EXPECT FILE CUST-OUT MATCHES" in text
    assert main(["run", str(program), "--cut", str(cut), "--record-expectations"]) == 0
    golden = next((tmp_path / "expected").rglob("*.dat"))
    report = tmp_path / "report.json"
    assert (
        main(["run", str(program), "--cut", str(cut), "--json-report", str(report)])
        == 0
    )
    # A changed golden file is a failure that names the record.
    golden.write_bytes(b"X" * 20 + golden.read_bytes()[20:])
    assert (
        main(["run", str(program), "--cut", str(cut), "--json-report", str(report)])
        != 0
    )
    failures = [
        f["message"]
        for case in json.loads(report.read_text())["cases"]
        for f in case.get("failures") or []
    ]
    assert any("record 1 differs" in message for message in failures)


@requires_docker
def test_job_runs_end_to_end_and_compares(tmp_path: Path, capsys):
    report = tmp_path / "job.json"
    code = main(
        [
            "job",
            str(JOBFLOW / "jcl" / "CUSTJOB.jcl"),
            "--src",
            str(JOBFLOW / "src"),
            "--data",
            str(JOBFLOW / "data"),
            "--expected",
            str(JOBFLOW / "expected"),
            "--json-report",
            str(report),
        ]
    )
    document = json.loads(report.read_text())
    assert code == 0, capsys.readouterr().out
    assert document["verdict"] == "passed"
    assert [(s["name"], s["status"], s["rc"]) for s in document["steps"]] == [
        ("CLEANUP", "ran", 0),
        ("EXTRACT", "ran", 0),
        ("SORTHI", "ran", 0),
        ("REPORT", "ran", 0),
    ]
    assert document["datasets"] == [{"name": "PROD.CUST.REPORT", "status": "same"}]


@requires_docker
def test_job_bypasses_steps_on_the_real_return_code(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "PROD.CUST.MASTER").write_bytes(b"00001ALICE     00050")
    report = tmp_path / "job.json"
    code = main(
        [
            "job",
            str(JOBFLOW / "jcl" / "CUSTJOB.jcl"),
            "--src",
            str(JOBFLOW / "src"),
            "--data",
            str(data),
            "--expected",
            str(JOBFLOW / "expected"),
            "--json-report",
            str(report),
        ]
    )
    document = json.loads(report.read_text())
    assert code == 1
    statuses = {s["name"]: (s["status"], s["rc"]) for s in document["steps"]}
    assert statuses["EXTRACT"] == ("ran", 4)
    assert statuses["SORTHI"][0] == statuses["REPORT"][0] == "bypassed"
    assert document["datasets"][0]["status"] == "missing"


IXPROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IXPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IX-FILE ASSIGN TO IXDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS SEQUENTIAL
               RECORD KEY IS IX-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD  IX-FILE.
       01  IX-REC.
           05  IX-KEY  PIC 9(4).
           05  IX-DATA PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-RESULT PIC X(4) VALUE SPACES.
       01  WS-SUM PIC 9(4) VALUE ZERO.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT IX-FILE
           MOVE 1 TO IX-KEY
           MOVE "ONE" TO IX-DATA
           WRITE IX-REC
           MOVE 2 TO IX-KEY
           MOVE "TWO" TO IX-DATA
           WRITE IX-REC
           CLOSE IX-FILE
           OPEN INPUT IX-FILE
           READ IX-FILE
           ADD IX-KEY TO WS-SUM
           READ IX-FILE
           ADD IX-KEY TO WS-SUM
           CLOSE IX-FILE
           IF WS-SUM = 3
               MOVE "PASS" TO WS-RESULT
           ELSE
               MOVE "FAIL" TO WS-RESULT
           END-IF
           CALL "IXSUB" USING WS-RESULT
           STOP RUN.
"""

IXSUB = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IXSUB.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-RESULT PIC X(4).
       PROCEDURE DIVISION USING LK-RESULT.
       MAIN-PARA.
           IF LK-RESULT = "PASS"
               MOVE "DONE" TO LK-RESULT
           END-IF
           GOBACK.
"""


@requires_docker
def test_round_trip_indexed_file_and_real_calls_run(tmp_path: Path):
    program = tmp_path / "IXPROG.cbl"
    program.write_text(IXPROG)
    (tmp_path / "IXSUB.cbl").write_text(IXSUB)
    cut = tmp_path / "IXPROG.cut"
    assert main(["generate", str(program), "-o", str(cut), "--scenarios", "all"]) == 0
    text = cut.read_text()
    assert 'TESTCASE "round trip: IX-FILE real"' in text
    assert "    USE REAL FILE IX-FILE\n" in text
    assert 'TESTCASE "real calls: IXSUB"' in text
    assert 'USE REAL CALL "IXSUB" FROM "IXSUB.cbl"' in text
    assert main(["run", str(program), "--cut", str(cut), "--record-expectations"]) == 0
    coverage = tmp_path / "coverage.json"
    assert (
        main(
            ["run", str(program), "--cut", str(cut), "--branch-coverage", str(coverage)]
        )
        == 0
    )
    (report,) = [
        p
        for p in json.loads(coverage.read_text())["programs"]
        if p["programId"] == "IXPROG"
    ]
    # The round trip reads back what the program wrote: WS-SUM = 3 is taken.
    (branch,) = report["branches"]["items"]
    assert branch["outcomes"][0]["covered"]


KEYED_PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IXUPD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS FD-ACCT-ID
               ALTERNATE RECORD KEY IS FD-GROUP WITH DUPLICATES
               FILE STATUS IS WS-ST.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  ACCT-REC.
           05  FD-ACCT-ID  PIC 9(4).
           05  FD-GROUP    PIC X(2).
           05  FD-BAL      PIC 9(4).
       WORKING-STORAGE SECTION.
       01  WS-ST  PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN I-O ACCT-FILE
           MOVE 2 TO FD-ACCT-ID
           READ ACCT-FILE
           ADD 100 TO FD-BAL
           REWRITE ACCT-REC
           MOVE 9 TO FD-ACCT-ID
           MOVE "ZZ" TO FD-GROUP
           MOVE 1 TO FD-BAL
           WRITE ACCT-REC
           CLOSE ACCT-FILE
           GOBACK.
"""


@requires_docker
def test_indexed_real_file_loads_records_and_saves_them_in_key_order(tmp_path: Path):
    # Random READ / REWRITE / WRITE against FROM records given out of key
    # order, an alternate key kept: the records are loaded through the
    # program's own keys and unloaded by primary key (CardDemo's KSDS files).
    program = tmp_path / "IXUPD.cbl"
    program.write_text(KEYED_PROG)
    (tmp_path / "in.dat").write_bytes(b"0003BB00030002AA00020001AA0001")
    cut = tmp_path / "IXUPD.cut"
    cut.write_text(
        'TESTSUITE "X"\n\nTESTCASE "a"\n'
        '    USE REAL FILE ACCT-FILE FROM "in.dat"\n'
        "    PERFORM MAIN-PARA\n"
        '    SAVE FILE ACCT-FILE TO "out.dat"\n'
    )
    assert main(["run", str(program), "--cut", str(cut)]) == 0
    assert (tmp_path / "out.dat").read_bytes() == (
        b"0001AA00010002AA01020003BB00030009ZZ0001"
    )


CALLER_PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OREC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-AREA.
           05  WS-OP   PIC X.
           05  WS-REC  PIC X(10).
           05  WS-EOF  PIC X.
       LINKAGE SECTION.
       01  PSA-BLOCK.
           05  FILLER   PIC X(8).
           05  NEXT-LEN PIC X(1).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET ADDRESS OF PSA-BLOCK TO NULL
           PERFORM UNTIL NEXT-LEN = LOW-VALUES
               DISPLAY 'WALK'
           END-PERFORM
           OPEN OUTPUT OUT-FILE
           MOVE 'O' TO WS-OP
           CALL 'SUBP' USING WS-AREA
           MOVE 'R' TO WS-OP
           CALL 'SUBP' USING WS-AREA
           PERFORM UNTIL WS-EOF = 'Y'
               WRITE OREC FROM WS-REC
               CALL 'SUBP' USING WS-AREA
           END-PERFORM
           MOVE 'C' TO WS-OP
           CALL 'SUBP' USING WS-AREA
           CLOSE OUT-FILE
           GOBACK.
"""

CALLED_PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IX-FILE ASSIGN TO IXFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS SEQUENTIAL
               RECORD KEY IS FD-ID
               FILE STATUS IS WS-ST.
       DATA DIVISION.
       FILE SECTION.
       FD  IX-FILE.
       01  XREC.
           05  FD-ID   PIC X(4).
           05  FD-DATA PIC X(6).
       WORKING-STORAGE SECTION.
       01  WS-ST PIC XX.
       LINKAGE SECTION.
       01  LK-AREA.
           05  LK-OP   PIC X.
           05  LK-REC  PIC X(10).
           05  LK-EOF  PIC X.
       PROCEDURE DIVISION USING LK-AREA.
           EVALUATE LK-OP
             WHEN 'O' OPEN INPUT IX-FILE
             WHEN 'C' CLOSE IX-FILE
             WHEN OTHER
               READ IX-FILE
                 AT END MOVE 'Y' TO LK-EOF
                 NOT AT END MOVE XREC TO LK-REC
               END-READ
           END-EVALUATE
           GOBACK.
"""


@requires_docker
def test_a_called_programs_indexed_file_is_real_and_a_control_block_walk_ends(
    tmp_path: Path,
):
    # AWS CardDemo's CBSTM03A walks the z/OS TIOT through pointers nothing
    # sets in a test (folded LINKAGE, redirected SET ADDRESS OF: LOW-VALUES,
    # so the walk ends) and reads its VSAM files through the CBSTM03B it
    # calls (USE REAL FILE of a USE REAL CALL program's file).
    (tmp_path / "MAINP.cbl").write_text(CALLER_PROG)
    (tmp_path / "SUBP.cbl").write_text(CALLED_PROG)
    (tmp_path / "in.dat").write_bytes(b"0003BBBBBB0001AAAAAA")
    cut = tmp_path / "MAINP.cut"
    cut.write_text(
        'TESTSUITE "X"\n\nTESTCASE "a"\n'
        '    USE REAL CALL "SUBP" FROM "SUBP.cbl"\n'
        '    USE REAL FILE IX-FILE FROM "in.dat"\n'
        "    USE REAL FILE OUT-FILE\n"
        "    PERFORM MAIN-PARA\n"
        '    SAVE FILE OUT-FILE TO "out.dat"\n'
    )
    assert main(["run", str(tmp_path / "MAINP.cbl"), "--cut", str(cut)]) == 0
    assert (tmp_path / "out.dat").read_bytes() == b"0001AAAAAA0003BBBBBB"


SUMAMT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUMAMT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-AMT    PIC S9(3)V99.
           05  FILLER    PIC X(5).
       FD  OUT-FILE.
       01  OUT-REC.
           05  OUT-TOTAL PIC S9(5)V99.
           05  OUT-LOW   PIC S9(3)V99.
           05  FILLER    PIC X(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF   PIC X VALUE 'N'.
       01  WS-TOTAL PIC S9(5)V99 VALUE 0.
       01  WS-LOW   PIC S9(3)V99 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
                       ADD IN-AMT TO WS-TOTAL
                       IF IN-AMT < WS-LOW
                           MOVE IN-AMT TO WS-LOW
                       END-IF
               END-READ
           END-PERFORM
           MOVE SPACES TO OUT-REC
           MOVE WS-TOTAL TO OUT-TOTAL
           MOVE WS-LOW TO OUT-LOW
           WRITE OUT-REC
           CLOSE IN-FILE OUT-FILE
           GOBACK.
"""

SUMJOB = """\
//SUMJOB   JOB 1
//SUM      EXEC PGM=SUMAMT
//INFILE   DD DSN=PROD.AMOUNTS,DISP=SHR
//OUTFILE  DD DSN=PROD.TOTAL,DISP=(NEW,CATLG),DCB=(RECFM=FB,LRECL=15)
"""


@requires_docker
def test_mainframe_signs_are_read_and_written_as_the_mainframe_does(tmp_path: Path):
    """`--signs mainframe`: a file whose signed amounts end in the
    mainframe's sign characters is read as it is, and what the program
    writes carries them too."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "SUMAMT.cbl").write_text(SUMAMT)
    (tmp_path / "SUMJOB.jcl").write_text(SUMJOB)
    data = tmp_path / "data"
    data.mkdir()
    # +12.34, -5.00, -1.01 as z/OS writes them, transcoded to ASCII.
    (data / "PROD.AMOUNTS").write_bytes(b"0123D     0050}     0010J     ")
    expected = tmp_path / "expected"
    report = tmp_path / "job.json"
    code = main(
        [
            "job",
            str(tmp_path / "SUMJOB.jcl"),
            "--src",
            str(tmp_path / "src"),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--record",
            "--signs",
            "mainframe",
            "--json-report",
            str(report),
        ]
    )
    document = json.loads(report.read_text())
    assert code == 0, document
    assert document["steps"][0]["status"] == "ran"
    # Total +6.33 and lowest -5.00, in the mainframe's form.
    assert (expected / "PROD.TOTAL").read_bytes() == b"000063C0050}   "


PARMRD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PARMRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IX-FILE ASSIGN TO IXDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS SEQUENTIAL
               RECORD KEY IS IX-ALT.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IX-FILE.
       01  IX-REC.
           05  IX-KEY  PIC 9(4).
           05  IX-ALT  PIC X(4).
           05  IX-DATA PIC X(2).
       FD  OUT-FILE.
       01  OUT-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE 'N'.
       01  WS-LEN PIC 99.
       LINKAGE SECTION.
       01  LK-PARM.
           05  LK-LEN  PIC S9(4) COMP.
           05  LK-TEXT PIC X(8).
       PROCEDURE DIVISION USING LK-PARM.
       MAIN-PARA.
           OPEN INPUT IX-FILE OUTPUT OUT-FILE
           MOVE SPACES TO OUT-REC
           MOVE LK-LEN TO WS-LEN
           STRING LK-TEXT WS-LEN DELIMITED BY SIZE INTO OUT-REC
           WRITE OUT-REC
           PERFORM UNTIL WS-EOF = 'Y'
               READ IX-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
                       MOVE IX-REC TO OUT-REC
                       WRITE OUT-REC
               END-READ
           END-PERFORM
           CLOSE IX-FILE OUT-FILE
           MOVE 4 TO RETURN-CODE
           GOBACK.
"""

PATHJOB = """\
//PATHJOB  JOB 1
//DEFINE   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//INDD     DD DSN=PROD.FLAT,DISP=SHR
//SYSIN    DD *
  DEFINE CLUSTER (NAME(PROD.KSDS) KEYS(4 0) RECORDSIZE(10 10) INDEXED)
  REPRO INFILE(INDD) OUTDATASET(PROD.KSDS)
  DEFINE ALTERNATEINDEX (NAME(PROD.KSDS.AIX) -
    RELATE(PROD.KSDS) KEYS(4 4))
  DEFINE PATH (NAME(PROD.KSDS.PATH) PATHENTRY(PROD.KSDS.AIX))
  BLDINDEX INDATASET(PROD.KSDS) OUTDATASET(PROD.KSDS.AIX)
/*
//READ     EXEC PGM=PARMRD,PARM='HELLO'
//IXDD     DD DSN=PROD.KSDS.PATH,DISP=SHR
//OUTDD    DD DSN=PROD.OUT,DISP=(NEW,CATLG),DCB=(RECFM=FB,LRECL=20)
"""


@requires_docker
def test_a_step_gets_its_parm_and_reads_a_path_as_its_base_cluster(tmp_path: Path):
    """The program receives the step's `PARM=` (length, then text), reads
    the base cluster's records through the alternate-index path in its own
    key's order, and its return code 4 is the step's, not a failure."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "PARMRD.cbl").write_text(PARMRD)
    (tmp_path / "PATHJOB.jcl").write_text(PATHJOB)
    data = tmp_path / "data"
    data.mkdir()
    (data / "PROD.FLAT").write_bytes(b"0001ZZZZaa0002AAAAbb")
    expected = tmp_path / "expected"
    report = tmp_path / "job.json"
    main(
        [
            "job",
            str(tmp_path / "PATHJOB.jcl"),
            "--src",
            str(tmp_path / "src"),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--record",
            "--json-report",
            str(report),
        ]
    )
    document = json.loads(report.read_text())
    steps = {s["name"]: s for s in document["steps"]}
    assert (steps["DEFINE"]["status"], steps["DEFINE"]["rc"]) == ("ran", 0), document
    assert (steps["READ"]["status"], steps["READ"]["rc"]) == ("ran", 4), document
    assert "[RC 4] step READ" in steps["READ"]["log"]
    assert "[FAIL]" not in steps["READ"]["log"]
    assert (expected / "PROD.OUT").read_bytes() == (
        b"HELLO   05".ljust(20) + b"0002AAAAbb".ljust(20) + b"0001ZZZZaa".ljust(20)
    )


@requires_docker
def test_real_file_top_level_passthrough_on_shared_line_runs(
    tmp_path: Path, capsys
) -> None:
    """Wave 2 bug fix: top-level USE REAL FILE pass-through sharing a line with
    sibling code runs unspliced without UNSUPPORTED_MOCK_TARGET_LAYOUT."""
    cbl = tmp_path / "RFLAY.cbl"
    cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RFLAY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO "OUTF"
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-F.
       01  OUT-REC PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUT-F
           MOVE "ABCD" TO OUT-REC WRITE OUT-REC
           CLOSE OUT-F
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "RFLAY.cut"
    cut.write_text(
        """\
TESTSUITE "RFLAY"
TESTCASE "USE REAL FILE pass-through sharing a line runs"
    USE REAL FILE OUT-F
    PERFORM MAIN-PARA
    EXPECT WS-FS TO BE "00"
""",
        encoding="utf-8",
    )
    assert main(["run", str(cbl), "--cut", str(cut)]) == 0
    assert "1 run, 0 failed" in capsys.readouterr().out


@requires_docker
def test_job_compares_vb_rdw_dataset_as_variable_records(tmp_path: Path) -> None:
    """Wave 2 bug fix: `lu mock job` compares RECFM=VB RDW datasets with
    variable=True so diffs name the actual differing record and payload."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / "VBP.cbl"
    p.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VBP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VB-F ASSIGN TO VBDD
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-VFS.
       DATA DIVISION.
       FILE SECTION.
       FD  VB-F
           RECORDING MODE IS V
           RECORD IS VARYING FROM 4 TO 20 DEPENDING ON WS-VLEN.
       01  VB-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-VFS  PIC XX VALUE "00".
       01  WS-VLEN PIC 9(4) COMP VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN OUTPUT VB-F
           MOVE "REC1" TO VB-REC
           MOVE 4 TO WS-VLEN
           WRITE VB-REC
           MOVE "REC2-OLD" TO VB-REC
           MOVE 8 TO WS-VLEN
           WRITE VB-REC
           CLOSE VB-F
           GOBACK.
""",
        encoding="utf-8",
    )
    jcl = tmp_path / "JVB.jcl"
    jcl.write_text(
        """\
//JVB      JOB (ACCT),'VB'
//S1       EXEC PGM=VBP
//VBDD     DD DSN=APP.VB,DISP=(NEW,CATLG),DCB=(RECFM=VB,LRECL=24)
""",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    exp_dir = tmp_path / "exp"
    assert (
        main(
            [
                "job",
                str(jcl),
                "--src",
                str(src_dir),
                "--data",
                str(data_dir),
                "--expected",
                str(exp_dir),
                "--record",
            ]
        )
        == 0
    )
    p.write_text(p.read_text(encoding="utf-8").replace("REC2-OLD", "REC2-NEW"))
    rep = tmp_path / "rep.json"
    assert (
        main(
            [
                "job",
                str(jcl),
                "--src",
                str(src_dir),
                "--data",
                str(data_dir),
                "--expected",
                str(exp_dir),
                "--json-report",
                str(rep),
            ]
        )
        == 1
    )
    datasets = json.loads(rep.read_text(encoding="utf-8"))["datasets"]
    vb = next(d for d in datasets if d["name"] == "APP.VB")
    assert vb["status"] == "differs"
    assert vb["detail"] == 'record 2 differs: expected "REC2-OLD", got "REC2-NEW"'


@requires_docker
def test_job_fixed_fd_with_recfm_vb_dd_keeps_non_variable_comparison(
    tmp_path: Path,
) -> None:
    """PR #233 review fix: a fixed-length COBOL FD writing to a JCL DD that
    codes RECFM=VB produces non-RDW records, so explicit spec.variable=False
    must not be overridden by RECFM=VB during diffing."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / "FIXP.cbl"
    p.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIXP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTDD
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-F.
       01  OUT-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN OUTPUT OUT-F
           MOVE "0123456789" TO OUT-REC
           WRITE OUT-REC
           MOVE "ABCDEFGHIJ" TO OUT-REC
           WRITE OUT-REC
           CLOSE OUT-F
           GOBACK.
""",
        encoding="utf-8",
    )
    jcl = tmp_path / "JFIX.jcl"
    jcl.write_text(
        """\
//JFIX     JOB (ACCT),'FIX'
//S1       EXEC PGM=FIXP
//OUTDD    DD DSN=APP.FIX,DISP=(NEW,CATLG),DCB=(RECFM=VB,LRECL=10)
""",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    exp_dir = tmp_path / "exp"
    assert (
        main(
            [
                "job",
                str(jcl),
                "--src",
                str(src_dir),
                "--data",
                str(data_dir),
                "--expected",
                str(exp_dir),
                "--record",
            ]
        )
        == 0
    )
    p.write_text(p.read_text(encoding="utf-8").replace("ABCDEFGHIJ", "ABCDEFGHIX"))
    rep = tmp_path / "rep.json"
    assert (
        main(
            [
                "job",
                str(jcl),
                "--src",
                str(src_dir),
                "--data",
                str(data_dir),
                "--expected",
                str(exp_dir),
                "--json-report",
                str(rep),
            ]
        )
        == 1
    )
    datasets = json.loads(rep.read_text(encoding="utf-8"))["datasets"]
    fix = next(d for d in datasets if d["name"] == "APP.FIX")
    assert fix["status"] == "differs"
    assert (
        fix["detail"]
        == 'record 2 differs: OUT-REC (PIC X(10), bytes 1..10): expected "ABCDEFGHIJ", got "ABCDEFGHIX"'
    )
