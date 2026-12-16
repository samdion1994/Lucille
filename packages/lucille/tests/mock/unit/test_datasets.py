"""`lu mock datasets` and `app init`'s outside inputs: records built from
the copybooks that map each file, through lucille cobol's fixture scenarios
(`lucille.mock.jobstream.datasets`). No compile: `generate --real-files` only
writes data."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.cli.main import main
from lucille.mock.engine.suite_engine import ENGINE
from lucille.mock.jobstream.app import map_application, write_job_datasets
from lucille.mock.jobstream.datasets import (
    program_files,
    reader_of,
    write_program_datasets,
)
from lucille.mock.jobstream.runner import launched_program

_COPYBOOK = """\
       01 :P:-REC.
          05 :P:-ID          PIC X(6).
          05 :P:-AMT         PIC 9(5).
          05 FILLER          PIC X(69).
"""

_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTAMT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO CUSTIN.
           SELECT OUT-FILE ASSIGN TO CUSTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       COPY CUSTREC REPLACING ==:P:== BY ==IN==.
       FD OUT-FILE.
       COPY CUSTREC REPLACING ==:P:== BY ==OUT==.
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           PERFORM UNTIL WS-EOF = 'Y'
               MOVE IN-REC TO OUT-REC
               IF IN-AMT > 50000
                   MOVE ZERO TO OUT-AMT
               END-IF
               WRITE OUT-REC
               READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           END-PERFORM
           CLOSE IN-FILE OUT-FILE
           GOBACK.
"""

_JOB = """\
//NIGHTLY  JOB (ACCT),'NIGHTLY',CLASS=A
//STEP010  EXEC PGM=DFSRRC00,PARM='DLI,CUSTAMT,PCUSTAMT'
//IMS      DD DSN=IMS.PSBLIB,DISP=SHR
//CUSTIN   DD DSN=PROD.CUST.MASTER,DISP=SHR
//CUSTOUT  DD DSN=PROD.CUST.CHECKED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//STEP020  EXEC PGM=VENDLOAD
//VENDIN   DD DSN=PROD.VEND.FEED,DISP=SHR
//VENDOUT  DD DSN=PROD.VEND.LOADED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
"""


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "copy").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "CUSTAMT.cbl").write_text(_PROGRAM)
    (tmp_path / "copy" / "CUSTREC.cpy").write_text(_COPYBOOK)
    (tmp_path / "jcl" / "NIGHTLY.jcl").write_text(_JOB)
    return tmp_path


def _amounts(data: bytes) -> list[int]:
    return [int(data[i + 6 : i + 11]) for i in range(0, len(data), 80)]


def test_program_files_cover_both_arms_of_the_input_test(shop: Path) -> None:
    files = program_files(
        shop / "src" / "CUSTAMT.cbl", ENGINE, copybook_paths=[shop / "copy"], rows=3
    )
    assert files.error is None
    assert files.ddnames == {"IN-FILE": "CUSTIN", "OUT-FILE": "CUSTOUT"}
    data = files.for_dd("custin")
    assert data is not None and len(data) % 80 == 0
    amounts = _amounts(data)
    # lucille cobol's scenarios pin the comparison's witnesses on both sides.
    assert any(a > 50000 for a in amounts) and any(a <= 50000 for a in amounts)
    assert files.for_dd("CUSTOUT") is None  # written, not read


def test_happy_only_is_random_records_from_the_layout(shop: Path) -> None:
    every = program_files(
        shop / "src" / "CUSTAMT.cbl", ENGINE, copybook_paths=[shop / "copy"], rows=3
    )
    happy = program_files(
        shop / "src" / "CUSTAMT.cbl",
        ENGINE,
        copybook_paths=[shop / "copy"],
        rows=3,
        scenarios="happy",
    )
    assert len(happy.records["IN-FILE"]) == 3 * 80
    assert len(every.records["IN-FILE"]) > len(happy.records["IN-FILE"])


def test_write_program_datasets_names_files_by_dd(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    written, notes = write_program_datasets(
        shop / "src" / "CUSTAMT.cbl", out, ENGINE, copybook_paths=[shop / "copy"]
    )
    assert [w.name for w in written] == ["CUSTIN"] and notes == []
    again, notes = write_program_datasets(
        shop / "src" / "CUSTAMT.cbl", out, ENGINE, copybook_paths=[shop / "copy"]
    )
    assert again == [] and "exists" in notes[0]


def test_write_job_datasets_by_dsn_from_the_first_reader(
    shop: Path, tmp_path: Path
) -> None:
    out = tmp_path / "data"
    written, _ = write_job_datasets(shop, [shop / "jcl"], out, ENGINE, rows=3)
    by_name = {w.name: w for w in written}
    # IMS.PSBLIB is the region's library, not an input of the program.
    assert set(by_name) == {"PROD.CUST.MASTER", "PROD.VEND.FEED"}
    assert by_name["PROD.CUST.MASTER"].how == "all"
    assert "CUSTAMT CUSTIN" in by_name["PROD.CUST.MASTER"].source
    assert by_name["PROD.VEND.FEED"].how == "lines"  # VENDLOAD has no source
    master = (out / "PROD.CUST.MASTER").read_bytes()
    assert any(a > 50000 for a in _amounts(master))


def test_app_init_writes_outside_inputs_from_scenarios(shop: Path) -> None:
    app = map_application(shop, engine=ENGINE, rows=3)
    # The IMS step runs its program; the region's library is no input.
    assert [p.name for p in app.programs] == ["CUSTAMT"]
    inputs = {i.dataset: i for i in app.inputs}
    assert set(inputs) == {"PROD.CUST.MASTER", "PROD.VEND.FEED"}
    assert inputs["PROD.CUST.MASTER"].generate == "scenarios"
    assert (shop / "app" / "inputs" / "PROD.CUST.MASTER").is_file()
    assert inputs["PROD.VEND.FEED"].generate == "lines"
    plain = map_application(shop, engine=ENGINE, rows=3, scenario_inputs=False)
    assert {i.dataset: i.generate for i in plain.inputs}["PROD.CUST.MASTER"] == "layout"


def test_cli_datasets(shop: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "ds"
    code = main(
        [
            "datasets",
            str(shop / "src" / "CUSTAMT.cbl"),
            "-o",
            str(out),
            "--copybook-path",
            str(shop / "copy"),
            "--random",
        ]
    )
    assert code == 0
    assert "random from the layout" in capsys.readouterr().out
    assert len((out / "CUSTIN").read_bytes()) == 10 * 80
    assert main(["datasets", str(tmp_path / "nope.jcl")]) == 2


def test_launched_program_reads_an_ims_region() -> None:
    step = SimpleNamespace(program="DFSRRC00", effective_programs=lambda: ["custamt"])
    assert launched_program(step) == "CUSTAMT"
    two = SimpleNamespace(program="DFSRRC00", effective_programs=lambda: [])
    assert launched_program(two) == "DFSRRC00"


def test_reader_of() -> None:
    assert reader_of("JOB.STEP010 (CUSTAMT CUSTIN)") == ("CUSTAMT", "CUSTIN")
    assert reader_of("garbage") is None


_STAGED_JOB = """\
//NIGHTLY  JOB (ACCT),'NIGHTLY',CLASS=A
//STEP010  EXEC PGM=IEBGENER
//SYSPRINT DD SYSOUT=*
//SYSIN    DD DUMMY
//SYSUT1   DD DSN=PROD.CUST.MASTER,DISP=SHR
//SYSUT2   DD DSN=PROD.CUST.STAGED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//STEP020  EXEC PGM=CUSTAMT
//CUSTIN   DD DSN=PROD.CUST.STAGED,DISP=SHR
//CUSTOUT  DD DSN=PROD.CUST.CHECKED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
"""


def test_app_init_probes_a_program_an_earlier_step_feeds(shop: Path) -> None:
    from lucille.mock.jobstream.app import load_app_toml, write_app_toml

    (shop / "jcl" / "NIGHTLY.jcl").write_text(_STAGED_JOB)
    app = map_application(shop, engine=ENGINE, rows=3)
    program = {p.name: p for p in app.programs}["CUSTAMT"]
    # CUSTIN is fed by STEP010, not from outside: it gets probe records
    # that take both arms of CUSTAMT's own test on IN-AMT.
    assert set(program.probes) == {"CUSTIN"}
    probe = program.probes["CUSTIN"]
    assert probe == shop / "app" / "probes" / "CUSTAMT.CUSTIN"
    amounts = _amounts(probe.read_bytes())
    assert any(a > 50000 for a in amounts) and any(a <= 50000 for a in amounts)
    write_app_toml(app, shop / "app.toml")
    loaded = load_app_toml(shop / "app.toml")
    assert {p.name: p.probes for p in loaded.programs}["CUSTAMT"] == {
        "CUSTIN": probe.resolve()
    }
    plain = map_application(shop, engine=ENGINE, rows=3, probes=False)
    assert all(not p.probes for p in plain.programs)


def test_app_init_does_not_probe_a_dd_read_from_outside(shop: Path) -> None:
    app = map_application(shop, engine=ENGINE, rows=3)
    assert all(not p.probes for p in app.programs)
