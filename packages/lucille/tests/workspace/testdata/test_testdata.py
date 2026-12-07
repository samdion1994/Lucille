"""``lu testdata`` (``lucille.workspace.testdata``): the files generated from
a scan database, the fields made to agree across them, and what the command
does to its output folder."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.api import testdata_main
from lucille.workspace.testdata import build as build_module
from lucille.workspace.testdata import cli as cli_module
from lucille.workspace.testdata import plan as plan_module
from lucille.workspace.testdata.plan import Column, Link

ACCTREC = """\
       01  ACCOUNT-RECORD.
           05  ACCT-ID             PIC 9(6).
           05  ACCT-STATUS         PIC X.
               88  ACCT-ACTIVE     VALUE 'A'.
               88  ACCT-CLOSED     VALUE 'C'.
           05  ACCT-BALANCE        PIC S9(7)V99 COMP-3.
           05  ACCT-COUNT          PIC 9(4) COMP.
           05  FILLER              PIC X(26).
"""

TRANREC = """\
       01  TRAN-RECORD.
           05  TRAN-ID             PIC X(8).
           05  TRAN-ACCT-ID        PIC 9(6).
           05  TRAN-AMOUNT         PIC S9(5)V99.
           05  FILLER              PIC X(9).
"""

POSTPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANIN.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS RANDOM
                  RECORD KEY IS FD-ACCT-ID.
           SELECT PARM-FILE ASSIGN TO PARMIN.
       DATA DIVISION.
       FILE SECTION.
       FD  TRAN-FILE.
       01  FD-TRAN-REC             PIC X(30).
       FD  ACCT-FILE.
       01  FD-ACCT-REC.
           05  FD-ACCT-ID          PIC 9(6).
           05  FD-ACCT-DATA        PIC X(34).
       FD  PARM-FILE.
       01  FD-PARM-REC             PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-EOF                  PIC X VALUE 'N'.
       01  WS-ACCT                 PIC 9(6).
       COPY TRANREC.
       COPY ACCTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT TRAN-FILE PARM-FILE
           OPEN I-O ACCT-FILE
           READ PARM-FILE
           READ TRAN-FILE INTO TRAN-RECORD
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           MOVE TRAN-ACCT-ID TO WS-ACCT
           MOVE WS-ACCT TO FD-ACCT-ID
           READ ACCT-FILE INTO ACCOUNT-RECORD
           ADD TRAN-AMOUNT TO ACCT-BALANCE
           REWRITE FD-ACCT-REC FROM ACCOUNT-RECORD
           CLOSE TRAN-FILE ACCT-FILE PARM-FILE
           STOP RUN.
"""

LOADJOB = """\
//LOADJOB  JOB (ACCT),'LOAD',CLASS=A
//STEP1    EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//ACCTDATA DD DISP=SHR,DSN=APP.ACCT.PS
//ACCTVSAM DD DISP=OLD,DSN=APP.ACCT.KSDS
//SYSIN    DD *
   REPRO INFILE(ACCTDATA) OUTFILE(ACCTVSAM)
/*
"""

POSTJOB = """\
//POSTJOB  JOB (ACCT),'POST',CLASS=A
//STEP1    EXEC PGM=POSTPGM
//TRANIN   DD DISP=SHR,DSN=APP.TRAN.DAILY(0)
//ACCTFILE DD DISP=OLD,DSN=APP.ACCT.KSDS
//PARMIN   DD DISP=SHR,DSN=APP.PARM
//SYSOUT   DD SYSOUT=*
"""


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("testdata") / "repo"
    for name, text in {
        "cbl/POSTPGM.cbl": POSTPGM,
        "cpy/ACCTREC.cpy": ACCTREC,
        "cpy/TRANREC.cpy": TRANREC,
        "jcl/LOADJOB.jcl": LOADJOB,
        "jcl/POSTJOB.jcl": POSTJOB,
        # As `lu init` writes it: the stored fields need the copybook folder.
        "lucille.toml": '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["cpy"]\n',
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    return root


@pytest.fixture(scope="module")
def plan(repo: Path) -> plan_module.Plan:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        return plan_module.load(con)


def _run(repo: Path, out: Path, *more: str) -> int:
    return testdata_main(["--db", str(repo / "scan.db"), "--out", str(out), *more])


def _records(path: Path, size: int) -> list[bytes]:
    raw = path.read_bytes()
    assert len(raw) % size == 0
    return [raw[i : i + size] for i in range(0, len(raw), size)]


def test_dataset_name() -> None:
    assert plan_module.dataset_name("app.tran.daily(+1)") == "APP.TRAN.DAILY"
    assert plan_module.dataset_name("APP.CNTL(MEMBER)") is None
    assert plan_module.dataset_name("&&TEMP") is None
    assert plan_module.dataset_name("") is None


def test_plan_layouts(plan: plan_module.Plan) -> None:
    by_name = {layout.dataset: layout for layout in plan.layouts}
    assert sorted(by_name) == ["APP.ACCT.KSDS", "APP.TRAN.DAILY"]
    acct = by_name["APP.ACCT.KSDS"]
    # The record the file is READ INTO, not the FD's key-and-filler one.
    assert (acct.record, acct.length, acct.key) == ("ACCOUNT-RECORD", 40, (0, 6))
    assert (acct.load_from, acct.load_job) == ("APP.ACCT.PS", "LOADJOB")
    assert acct.readers == ["POSTPGM"] and acct.writers == ["POSTPGM"]
    assert acct.dirs == ["cpy"]
    tran = by_name["APP.TRAN.DAILY"]
    assert (tran.record, tran.length, tran.key) == ("TRAN-RECORD", 30, None)
    assert tran.load_from is None


def test_plan_skips_a_record_that_is_one_field(plan: plan_module.Plan) -> None:
    (dataset, why), *rest = plan.skipped
    assert not rest and dataset == "APP.PARM"
    assert "mostly one field (FD-PARM-REC, 80 of 80 bytes)" in why


def test_plan_links_a_field_moved_into_a_key(plan: plan_module.Plan) -> None:
    # Through WS-ACCT: two MOVEs back from the key.
    (link,) = plan.links
    assert link.source == Column("APP.TRAN.DAILY", 8, 6)
    assert link.target == Column("APP.ACCT.KSDS", 0, 6)
    assert link.why.startswith("POSTPGM moves TRAN-ACCT-ID to FD-ACCT-ID, the key")


def test_plan_of_a_scan_without_flows(repo: Path, tmp_path: Path) -> None:
    copy = tmp_path / "noflows.db"
    copy.write_bytes((repo / "scan.db").read_bytes())
    with closing(sqlite3.connect(copy)) as con:
        con.execute("DROP TABLE field_flows")
        found = plan_module.load(con, repo)
    assert not found.layouts and not found.links
    assert {d for d, _ in found.skipped} == {
        "APP.ACCT.KSDS",
        "APP.PARM",
        "APP.TRAN.DAILY",
    }


def test_files_are_ebcdic_keyed_and_linked(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "50") == 0
    accounts = _records(out / "APP.ACCT.PS", 40)
    keys = [r[:6] for r in accounts]
    assert keys == sorted(set(keys)) and len(keys) == 50
    for record in accounts:
        assert record[:6].decode("cp037").isdigit()
        assert record[6:7].decode("cp037") in "AC"  # the level 88 values
        assert record[11] & 0x0F in (0x0C, 0x0D)  # the packed field's sign
        assert record[14:] == b"\x40" * 26  # FILLER is EBCDIC spaces
    transactions = _records(out / "APP.TRAN.DAILY", 30)
    assert len(transactions) == 50
    assert {r[8:14] for r in transactions} <= set(keys)
    csv = (out / "readable" / "APP.ACCT.PS.csv").read_text("utf-8").splitlines()
    assert csv[0].startswith("ACCT-ID,ACCT-STATUS,ACCT-BALANCE") and len(csv) == 51
    assert int(csv[1].split(",")[0]) == int(keys[0].decode("cp037"))


def test_ascii_files_are_what_gnucobol_reads(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "50", "--encoding", "ascii") == 0
    text = capsys.readouterr().out
    assert "encoding: ASCII as GnuCOBOL reads it, not for upload" in text
    assert "code page" not in text
    accounts = _records(out / "APP.ACCT.PS", 40)
    keys = [r[:6] for r in accounts]
    assert keys == sorted(set(keys)) and len(keys) == 50
    for record in accounts:
        assert record[:6].isdigit() and record[6:7] in (b"A", b"C")
        assert record[11] & 0x0F in (0x0C, 0x0D)  # packed stays packed
        assert record[14:] == b" " * 26
    transactions = _records(out / "APP.TRAN.DAILY", 30)
    assert {r[8:14] for r in transactions} <= set(keys)
    page = (out / "README.md").read_text("utf-8")
    assert "--encoding ascii" in page and "not for upload to z/OS" in page
    assert "## Upload" not in page and "quote site" not in page
    assert "what a test reads as `APP.ACCT.KSDS`" in page
    manifest = json.loads((out / cli_module.MANIFEST).read_text("utf-8"))
    assert manifest["encoding"] == "ascii" and manifest["version"] == 1
    assert manifest["code_page"] is None
    assert manifest["files"][0] == {
        "file": "APP.ACCT.PS",
        "dataset": "APP.ACCT.KSDS",
        "records": 50,
        "record_length": 40,
        "key": [0, 6],
        "record": "ACCOUNT-RECORD",
        "program": "POSTPGM",
    }
    assert manifest["paths"] == []  # no DEFINE AIX in this checkout


def test_the_manifest_of_an_upload_folder_says_ebcdic(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "5") == 0
    manifest = json.loads((out / cli_module.MANIFEST).read_text("utf-8"))
    assert manifest["encoding"] == "ebcdic" and manifest["code_page"] == "IBM-037"
    # No path of this machine: the folder can be moved or committed.
    assert str(tmp_path) not in json.dumps(manifest)
    assert [f["file"] for f in manifest["files"]] == ["APP.ACCT.PS", "APP.TRAN.DAILY"]


def test_a_run_that_stops_leaves_no_manifest(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "5", "--encoding", "ascii") == 0
    assert (out / cli_module.MANIFEST).is_file()

    def refuse(self: Path, data: bytes) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", refuse)
    assert _run(repo, out, "--rows", "5") == 2
    # The old manifest would vouch for files this run did not finish.
    assert not (out / cli_module.MANIFEST).exists()


def test_same_seed_same_files(repo: Path, tmp_path: Path) -> None:
    one, two, three = tmp_path / "1", tmp_path / "2", tmp_path / "3"
    assert _run(repo, one) == _run(repo, two) == _run(repo, three, "--seed", "9") == 0
    assert (one / "APP.ACCT.PS").read_bytes() == (two / "APP.ACCT.PS").read_bytes()
    assert (one / "APP.ACCT.PS").read_bytes() != (three / "APP.ACCT.PS").read_bytes()


def test_readme_and_reports(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "5") == 0
    text = capsys.readouterr().out
    assert "wrote 2 files" in text
    assert "APP.ACCT.PS: 5 records of 40 bytes, key bytes 1 to 6" in text
    assert "fields that take their values from another file: 1" in text
    assert "not generated: APP.PARM" in text
    page = (out / "README.md").read_text("utf-8")
    assert page.startswith(cli_module.MARKER)
    assert "upload as `APP.ACCT.PS`, then run job LOADJOB" in page
    assert "| `APP.TRAN.DAILY` | 5 | 30 |  | `TRAN-RECORD` (POSTPGM) |" in page
    assert "quote site recfm=fb lrecl=40\nput APP.ACCT.PS 'APP.ACCT.PS'" in page
    assert "## Left out" in page and "`APP.PARM`" in page
    # Run again over its own output, as JSON.
    assert _run(repo, out, "--rows", "5", "--format", "json") == 0
    report = json.loads(capsys.readouterr().out)
    assert [f["file"] for f in report["files"]] == ["APP.ACCT.PS", "APP.TRAN.DAILY"]
    assert report["files"][0]["key"] == [0, 6]
    assert report["linked"][0]["to"] == ["APP.ACCT.KSDS", 0, 6]
    assert report["not_generated"][0]["dataset"] == "APP.PARM"


def test_refuses_a_folder_with_another_readme(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "README.md").write_text("# mine\n", encoding="utf-8")
    assert _run(repo, out) == 2
    assert "did not write" in capsys.readouterr().err
    assert sorted(p.name for p in out.iterdir()) == ["README.md"]


def test_usage_errors(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(repo, tmp_path / "o", "--rows", "0") == 2
    assert "--rows is 1 to" in capsys.readouterr().err
    assert testdata_main(["--nope"]) == 2
    assert testdata_main(["--db", str(tmp_path), "--repo", str(tmp_path)]) == 2


def test_nothing_to_generate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "empty"
    (root / "jcl").mkdir(parents=True)
    (root / "jcl" / "LOADJOB.jcl").write_text(LOADJOB, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    assert _run(root, tmp_path / "out") == 1
    assert "nothing to generate" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_a_missing_program_is_left_out(repo: Path, tmp_path: Path) -> None:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        plan = plan_module.load(con, tmp_path)  # no sources there
    result = build_module.build(plan, 3, 1)
    assert not result.tables
    assert {d for d, _ in plan.skipped} >= {"APP.ACCT.KSDS", "APP.TRAN.DAILY"}


def _table(plan: plan_module.Plan, dataset: str, rows: int) -> build_module.Table:
    layout = next(x for x in plan.layouts if x.dataset == dataset)
    return build_module.generate(layout, plan.root, rows, 1)


def test_links_that_cannot_be_applied_are_noted(plan: plan_module.Plan) -> None:
    tables = {
        name: _table(plan, name, 4) for name in ("APP.ACCT.KSDS", "APP.TRAN.DAILY")
    }
    result = build_module.Result()
    build_module.link(
        tables,
        [
            # ACCT-STATUS is X, TRAN-ID's first byte is no field of its own.
            Link(Column("APP.TRAN.DAILY", 0, 1), Column("APP.ACCT.KSDS", 6, 1), "a"),
            # 9(6) against X(8)'s neighbour: not the same PICTURE.
            Link(Column("APP.TRAN.DAILY", 0, 8), Column("APP.ACCT.KSDS", 0, 6), "b"),
        ],
        1,
        result,
    )
    assert result.links == []
    assert result.notes == [
        "not linked (not one field in both records): a",
        "not linked (PICTURE or USAGE differ): b",
    ]


def test_a_second_key_column_holds_the_same_set(plan: plan_module.Plan) -> None:
    one, two = _table(plan, "APP.ACCT.KSDS", 6), _table(plan, "APP.ACCT.KSDS", 9)
    two.layout = plan_module.Layout(**{**vars(two.layout), "dataset": "COPY"})
    result = build_module.Result()
    link = Link(Column("COPY", 0, 6), Column("APP.ACCT.KSDS", 0, 6), "c")
    build_module.link({"APP.ACCT.KSDS": one, "COPY": two}, [link], 1, result)
    assert result.links == [link]
    # Cut to the six keys there are, each once.
    assert sorted(two.values(0)) == sorted(one.values(0))


MARKS = """\
       01  MARKS.
           05  MARK-TEXT           PIC X(9) VALUE '!|^[]@#¬¢'.
           05  MARK-AMOUNT         PIC S9(3) VALUE -12.
"""


def test_ebcdic_is_code_page_037() -> None:
    """The characters whose byte differs between EBCDIC code pages are
    written as IBM-037 has them (500 and 1047 put `!`, `|`, `^`, `[`, `]`,
    the not sign and the cent sign elsewhere), and read back the same."""
    from lucille.cobol import api as cobol_api

    options = cobol_api.DataGeneratorOptions(rows=1, seed=1).for_record_image()
    data = cobol_api.CopybookDataGenerator(options).generate_from_source(MARKS)
    ebcdic = cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC)
    raw = data.to_records(ebcdic)
    #                     !  |  ^  [  ]  @  #  ¬  ¢   0  1  -2
    assert raw.hex() == "5a4fb0babb7c7b5f4a" + "f0f1d2"
    assert raw.decode("cp037")[:9] == "!|^[]@#¬¢"
    assert raw.decode("cp500")[:9] != "!|^[]@#¬¢"
    record = cobol_api.parse_copybook_records(MARKS)[0]
    views = cobol_api.build_record_views(record)
    decoded = cobol_api.RecordDecoder(views, ebcdic).decode_bytes(raw)
    assert decoded.error_count == 0
    assert decoded.to_csv().splitlines()[1] == "!|^[]@#¬¢,-12"


def test_code_page_is_stated_and_other_characters_named(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "20", "--format", "json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["code_page"] == "IBM-037" == build_module.CODE_PAGE
    assert [f["variant_characters"] for f in report["files"]] == ["", ""]
    page = (out / "README.md").read_text("utf-8")
    assert "EBCDIC code page 037 (IBM-037" in page
    assert "These files hold no other character" in page
    # Nothing but invariant characters: the same text under code page 500.
    raw = (out / "APP.TRAN.DAILY").read_bytes()
    assert raw.decode("cp037") == raw.decode("cp500")
    report["files"][0]["variant_characters"] = "![|"
    page = cli_module.readme(report)
    assert "- `APP.ACCT.PS`: `! [ |`" in page and "to be checked" in page
    assert "characters that differ on other code pages in: APP.ACCT.PS" in (
        cli_module._text(report)
    )


def test_variant_characters(plan: plan_module.Plan) -> None:
    table = _table(plan, "APP.TRAN.DAILY", 2)
    assert table.variant_characters() == ""
    table.data.rows[0][0] = "A[1]#b ."
    assert table.variant_characters() == "#[]"


FIXPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIXPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT PS-FILE ASSIGN TO PSFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  PS-FILE.
       01  PS-REC                  PIC X(40).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN I-O PS-FILE
           READ PS-FILE
           REWRITE PS-REC
           CLOSE PS-FILE
           STOP RUN.
"""

FIXJOB = """\
//FIXJOB   JOB (ACCT),'FIX',CLASS=A
//STEP1    EXEC PGM=FIXPGM
//PSFILE   DD DISP=OLD,DSN=APP.ACCT.PS
"""


def test_a_load_source_updated_in_place_is_still_generated(
    repo: Path, tmp_path: Path
) -> None:
    """A step that updates the flat file in place does not make it: the file
    must be there first, so it stays the one to generate and load from."""
    import shutil

    root = tmp_path / "repo"
    shutil.copytree(repo, root, ignore=shutil.ignore_patterns("scan.db*"))
    (root / "cbl" / "FIXPGM.cbl").write_text(FIXPGM, encoding="utf-8")
    (root / "jcl" / "FIXJOB.jcl").write_text(FIXJOB, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    with closing(sqlite3.connect(root / "scan.db")) as con:
        modes = con.execute(
            "SELECT DISTINCT mode FROM dataset_touches WHERE dataset = 'APP.ACCT.PS'"
            " AND job = 'FIXJOB'"
        ).fetchall()
        plan = plan_module.load(con)
    assert modes == [("update",)]
    acct = {layout.dataset: layout for layout in plan.layouts}["APP.ACCT.KSDS"]
    assert (acct.load_from, acct.load_job) == ("APP.ACCT.PS", "LOADJOB")


def test_fields_that_hold_digits_are_listed(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    assert _run(repo, out, "--rows", "5", "--format", "json") == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["digits"] == []
    assert "## Fields that hold digits" not in cli_module.readme(rep)
    rep["digits"] = ["APP.TRAN.DAILY: TRAN-ID holds digits (PGM moves it)"]
    page = cli_module.readme(rep)
    assert "## Fields that hold digits" in page
    assert "- APP.TRAN.DAILY: TRAN-ID holds digits (PGM moves it)" in page
    text = cli_module._text(rep)
    assert "fields that hold digits only: 1" in text


def test_the_manifest_lists_each_path_over_a_file_it_holds() -> None:
    from types import SimpleNamespace

    from lucille.workspace.testdata.plan import AlternatePath

    plan: Any = SimpleNamespace(
        paths=[
            AlternatePath("APP.X.PATH", "APP.X", 14, 4, False),
            AlternatePath("APP.Y.PATH", "APP.Y", 0, 8, True),
        ]
    )
    result: Any = SimpleNamespace(
        tables=[SimpleNamespace(layout=SimpleNamespace(dataset="APP.X"))]
    )
    assert cli_module._paths(plan, result) == [
        {"dataset": "APP.X.PATH", "base": "APP.X", "key": [14, 4], "unique": False}
    ]
