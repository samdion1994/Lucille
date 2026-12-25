"""Regression tests (no compiler) for the `lu mock` batch findings of the
2026-12-09 bug hunt (project files bug-hunt-1209/mock-batch). The compile
and run checks are in tests/mock/integration/test_bug_hunt_1209.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.analysis.assertion_labels import summarize_assertion_quality
from lucille.mock.analysis.dependencies import _file_real_reason
from lucille.mock.analysis.io_copy import DataLayout, into_move
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.profiles import apply_profiles
from lucille.mock.engine.run_suite import _not_optional, _takes, indexed_fixture_notes
from lucille.mock.project.config import MockProfile, load_config
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine, expand_host_structures
from lucille.mock.splicer.real_files import (
    EMPTY_FIXTURE,
    IndexedFile,
    IndexedKey,
    insert_case_staging,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bug_hunt_1209"


def test_host_structure_and_indicator_array_are_written_out() -> None:
    groups = {
        "DCLCUST": ("CUST-ID", "CUST-NAME", "CUST-BAL"),
        "WS-IND-ARR": ("WS-IND",),
    }
    sql = "SELECT ID, NAME, BAL INTO :DCLCUST :WS-IND-ARR FROM CUST WHERE ID = '1'"
    assert expand_host_structures(sql, groups, {"WS-IND": 3}) == (
        "SELECT ID, NAME, BAL INTO :DCLCUST.CUST-ID :WS-IND(1), "
        ":DCLCUST.CUST-NAME :WS-IND(2), :DCLCUST.CUST-BAL :WS-IND(3) "
        "FROM CUST WHERE ID = '1'"
    )
    # elementary host variables and a VARCHAR stay as they are
    plain = "SELECT A INTO :X FROM T"
    assert expand_host_structures(plain, groups, {}) == plain
    varchar = "SELECT A INTO :V FROM T"
    assert (
        expand_host_structures(varchar, {"V": ("V-LEN", "V-TEXT")}, {}, {"V": 1})
        == varchar
    )


def test_nested_host_structure_is_written_out_to_its_elementary_items() -> None:
    groups = {"DCLCUST": ("CUST-ID", "CUST-ADDR"), "CUST-ADDR": ("STREET", "CITY")}
    sql = "SELECT ID, STREET, CITY INTO :DCLCUST FROM CUST"
    assert expand_host_structures(sql, groups, {}) == (
        "SELECT ID, STREET, CITY INTO :DCLCUST.CUST-ID, :CUST-ADDR.STREET, "
        ":CUST-ADDR.CITY FROM CUST"
    )


def test_a_nested_varchar_stays_one_host_variable() -> None:
    groups = {"DCLCUST": ("CUST-ID", "CUST-NAME"), "CUST-NAME": ("LEN", "TEXT")}
    sql = "SELECT ID, NAME INTO :DCLCUST FROM CUST"
    assert expand_host_structures(sql, groups, {}, {"DCLCUST.CUST-NAME": 1}) == (
        "SELECT ID, NAME INTO :DCLCUST.CUST-ID, :DCLCUST.CUST-NAME FROM CUST"
    )


def test_into_inside_a_literal_is_not_the_into_list() -> None:
    groups = {"DCLCUST": ("CUST-ID", "CUST-NAME")}
    sql = "SELECT ID, NAME INTO :DCLCUST FROM CUST WHERE NOTE = 'X INTO :DCLCUST'"
    assert expand_host_structures(sql, groups, {}) == (
        "SELECT ID, NAME INTO :DCLCUST.CUST-ID, :DCLCUST.CUST-NAME FROM CUST "
        "WHERE NOTE = 'X INTO :DCLCUST'"
    )
    values = "VALUES ('A INTO :DCLCUST') INTO :X"
    assert expand_host_structures(values, groups, {}) == values


def test_host_structure_fills_each_column() -> None:
    engine = Db2SqliteEngine()
    engine.load_ddl(
        "CREATE TABLE CUST (ID CHAR(4) NOT NULL, NAME CHAR(10), BAL DECIMAL(9,2));"
    )
    engine.seed_rows("CUST", [{"ID": "0002", "NAME": "BOB", "BAL": None}])
    sql = expand_host_structures(
        "SELECT ID, NAME, BAL INTO :DCLCUST :IND FROM CUST WHERE ID = '0002'",
        {"DCLCUST": ("CUST-ID", "CUST-NAME", "CUST-BAL"), "IND": ("WS-IND",)},
        {"WS-IND": 3},
    )
    result = engine.execute_sql(sql, {})
    assert result.sqlcode == 0, result.message
    assert result.outputs["DCLCUST.CUST-ID"] == "0002"
    assert result.outputs["DCLCUST.CUST-NAME"] == "BOB".ljust(10)
    assert result.indicators["WS-IND(3)"] == -1
    assert result.indicators["WS-IND(1)"] == 0


def test_real_sql_orders_and_compares_character_data_in_ebcdic() -> None:
    engine = Db2SqliteEngine()
    engine.load_ddl("CREATE TABLE CUST (ID CHAR(4) NOT NULL PRIMARY KEY);")
    engine.seed_rows("CUST", [{"ID": "1001"}, {"ID": "A001"}, {"ID": "a001"}])
    rows = engine._conn.execute('SELECT "ID" FROM "CUST" ORDER BY "ID"').fetchall()
    assert [r[0] for r in rows] == ["a001", "A001", "1001"]
    count = engine._conn.execute(
        """SELECT COUNT(*) FROM "CUST" WHERE "ID" > '9999'"""
    ).fetchone()
    assert count == (0,)


def test_read_into_mock_fills_the_record_too() -> None:
    from lucille.cobol.ast import IOReadStatement

    statement = IOReadStatement.__new__(IOReadStatement)
    statement.into_target = "WS-IN"
    statement.file_name = "IN-FILE"
    layout = DataLayout(
        file_records={"IN-FILE": "IN-REC"},
        subtrees={
            "WS-IN": frozenset({"WS-IN", "WS-IN-KEY"}),
            "IN-REC": frozenset({"IN-REC", "IN-KEY"}),
        },
    )
    assert into_move(statement, layout, ["IN-KEY"]) == "MOVE IN-REC TO WS-IN"
    assert into_move(statement, layout, ["WS-IN-KEY"]) == "MOVE WS-IN TO IN-REC"
    assert into_move(statement, layout, ["WS-IN-KEY", "IN-KEY"]) is None
    # a body that only reads the INTO item does not fill it
    reads = ["DISPLAY WS-IN-KEY", "MOVE WS-IN-KEY TO WS-OTHER"]
    assert into_move(statement, layout, reads) == "MOVE IN-REC TO WS-IN"
    fills = ['MOVE "K1" TO WS-IN-KEY']
    assert into_move(statement, layout, fills) == "MOVE WS-IN TO IN-REC"
    # a statement inside an IF, or before ON SIZE ERROR, counts too
    inside = ['IF WS-FLAG = 1 MOVE "K1" TO WS-IN-KEY END-IF']
    assert into_move(statement, layout, inside) == "MOVE WS-IN TO IN-REC"
    size = ["ADD 1 TO WS-IN-KEY ON SIZE ERROR MOVE 0 TO WS-ERR"]
    assert into_move(statement, layout, size) == "MOVE WS-IN TO IN-REC"
    only_reads = ["IF WS-IN-KEY = 1 DISPLAY WS-IN-KEY END-IF"]
    assert into_move(statement, layout, only_reads) == "MOVE IN-REC TO WS-IN"
    # CodeRabbit (third review): a verb inside a literal starts nothing
    quoted = ['MOVE "please DISPLAY this" TO WS-IN-KEY']
    assert into_move(statement, layout, quoted) == "MOVE WS-IN TO IN-REC"


def test_profile_paths_are_relative_to_the_profile(tmp_path: Path) -> None:
    root = FIXTURES / "04-profile-csv-and-paths" / "real-call"
    suite = parse_cut((root / "tests" / "MAINP.cut").read_text())
    profile = MockProfile("real", cut_path=root / "profiles" / "sub" / "real.cut")
    problems, _notes, active = apply_profiles(
        suite, {"real": profile}, (root / "tests").resolve()
    )
    assert problems == [] and active == ["real"]
    (real,) = [d for d in suite.test_cases[0].mocks if d.real_source]
    assert real.real_source == "../SUBP.cbl"


def test_profile_csv_rows_read_from_the_profile_folder() -> None:
    root = FIXTURES / "04-profile-csv-and-paths"
    suite = parse_cut((root / "tests" / "BATCH2.cut").read_text())
    profile = MockProfile("infile", cut_path=root / "profiles" / "infile.cut")
    apply_profiles(suite, {"infile": profile}, (root / "tests").resolve())
    (read,) = [d for d in suite.test_cases[0].mocks if d.csv_rows]
    assert Path(read.csv_rows[0].base) == (root / "profiles").resolve()


def test_profile_before_each_real_sql_reaches_the_cases(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "t").mkdir()
    (tmp_path / "p" / "db.cut").write_text(
        'TESTSUITE "p"\nBEFORE-EACH\n    USE REAL SQL FROM "schema.sql"\n'
        'END-BEFORE\nTESTCASE "x"\n    PERFORM MAIN-PARA\n'
    )
    suite = parse_cut(
        'TESTSUITE "s"\nUSE PROFILE "db"\nTESTCASE "a"\n    PERFORM MAIN-PARA\n'
    )
    profile = MockProfile("db", cut_path=tmp_path / "p" / "db.cut")
    assert apply_profiles(suite, {"db": profile}, (tmp_path / "t").resolve())[0] == []
    sql = suite.test_cases[0].real_sql
    assert sql is not None and sql.ddl == "../p/schema.sql"
    # the path is the profile's own: it may leave the suite's folder
    from lucille.mock.engine.real_sql import _expand_case_real_sql

    (tmp_path / "p" / "schema.sql").write_text("CREATE TABLE T (A CHAR(1));\n")
    cut_dir = (tmp_path / "t").resolve()
    surface = SimpleNamespace(boundary_sites=[])
    problems, _ = _expand_case_real_sql(
        suite.test_cases[0], None, surface, cut_dir, cut_dir
    )
    assert not [p for p in problems if "OUTSIDE_ROOT" in p], problems


def test_a_profile_real_file_may_leave_the_suite_folder(tmp_path: Path) -> None:
    from lucille.mock.engine.run_suite import _collect_real_file_fixtures
    from lucille.mock.model import RealFile

    (tmp_path / "p").mkdir()
    (tmp_path / "t").mkdir()
    (tmp_path / "p" / "in.dat").write_text("A\n")
    suite = parse_cut('TESTSUITE "s"\nTESTCASE "a"\n    PERFORM MAIN-PARA\n')
    case = suite.test_cases[0]
    case.real_files = [RealFile("IN-FILE", "../p/in.dat", anchor=str(tmp_path / "p"))]
    fixtures, problems = _collect_real_file_fixtures(suite, tmp_path / "t")
    assert problems == [] and fixtures
    case.real_files = [RealFile("IN-FILE", "../p/in.dat")]  # the suite's own
    assert _collect_real_file_fixtures(suite, tmp_path / "t")[1]


def test_optional_is_read_from_the_owner_and_matches_the_whole_name() -> None:
    main = [
        "           SELECT OPTIONAL IN-FILE-2 ASSIGN TO X",
        "           SELECT IN-FILE ASSIGN TO Y",
    ]
    assert _not_optional(main, {"IN-FILE": 1}) == frozenset({"IN-FILE"})
    callee = ["           SELECT OPTIONAL SUB-FILE ASSIGN TO Z"]
    selects = {"SUB-FILE": 1}
    assert _not_optional(main, selects) == frozenset({"SUB-FILE"})
    assert _not_optional(main, selects, {"SUB-FILE": callee}) == frozenset()


def test_real_file_without_from_starts_empty_unless_optional() -> None:
    lines = [
        "           SELECT LOG-FILE ASSIGN TO LOGFILE",
        "           SELECT OPTIONAL OPT-FILE ASSIGN TO OPTFILE",
    ]
    empty = _not_optional(lines, {"LOG-FILE": 1, "OPT-FILE": 2})
    assert empty == frozenset({"LOG-FILE"})
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "a"\n    USE REAL FILE LOG-FILE\n'
        "    PERFORM MAIN-PARA\n"
    )
    source = ["       UT-TESTCASE-001.", '           MOVE "001" TO UT-CURRENT-CASE']
    staged = insert_case_staging(source, suite, {}, start_empty=empty)
    assert any(EMPTY_FIXTURE in line for line in staged)


def test_dli_wrappers_are_ims_call_names(tmp_path: Path) -> None:
    (tmp_path / "lucille.toml").write_text(
        '[wrappers.DBIO]\nwraps = "dli"\n\n'
        '[wrappers.ODD]\nwraps = "dli"\npcb_arg = 1\nfunction_arg = 2\n\n'
        '[wrappers.NOSSA]\nwraps = "dli"\nfunction_arg = 1\npcb_arg = 2\n'
        "io_area_arg = 3\n"
    )
    assert load_config(tmp_path).ims_call_names == ("DBIO", "NOSSA")


def test_indexed_files_can_be_real() -> None:
    assert _file_real_reason("KS", "INDEXED", object()) is None
    assert "cannot be real" in (_file_real_reason("RR", "RELATIVE", object()) or "")


def test_case_real_file_overrides_a_before_each_mock() -> None:
    from lucille.mock.engine.checks import expand_real_files  # noqa: F401 - imported

    suite = parse_cut((FIXTURES / "08-10-real-indexed" / "BE.cut").read_text())
    shared = {id(d) for d in suite.before_each_mocks}
    case = suite.test_cases[1]
    assert case.real_files and any(id(d) in shared for d in case.mocks)


def test_indexed_from_data_problems_are_noted() -> None:
    folder = FIXTURES / "08-10-real-indexed"
    layout = IndexedFile("KS", 11, (IndexedKey(0, 3),))
    notes = indexed_fixture_notes(
        {
            (1, "KS"): (folder / "ksdup.dat", "f1"),
            (2, "KS"): (folder / "ksshort.dat", "f2"),
        },
        {"KS": layout},
    )
    assert any("repeats the primary key of record 1" in n for n in notes)
    assert any("10 of 11 bytes" in n for n in notes)


def test_provider_rows_count_their_assertions() -> None:
    text = (FIXTURES / "11-provider-count" / "PV.cut").read_text()
    cases = [
        SimpleNamespace(
            name=f"row {n}", template_name="copies {TEXT}", assertion_count=2
        )
        for n in range(3)
    ]
    summary = summarize_assertion_quality(text, SimpleNamespace(test_cases=cases))
    assert summary["total"] == 6


def test_two_ordinary_cases_sharing_a_name_are_not_multiplied() -> None:
    text = (
        'TESTSUITE "s"\n'
        'TESTCASE "same"\n    PERFORM MAIN-PARA\n    EXPECT WS-A = 1\n'
        'TESTCASE "same"\n    PERFORM MAIN-PARA\n    EXPECT WS-A = 2\n'
    )
    cases = [SimpleNamespace(name="same", assertion_count=1) for _ in range(2)]
    summary = summarize_assertion_quality(text, SimpleNamespace(test_cases=cases))
    assert summary["total"] == 2


def test_dialect_goes_to_a_compile_that_takes_one() -> None:
    def native(source, coverage=False, dialect=None):  # noqa: ANN001, ANN202
        return None

    def stand_in(source, coverage=False):  # noqa: ANN001, ANN202
        return None

    assert _takes(native, "dialect")
    assert not _takes(stand_in, "dialect")


def test_docker_compile_passes_the_mock_dialect(tmp_path, monkeypatch):
    """Batch #2 under Docker: [mock.dialect] reached only the native cobc,
    so CI's container compile kept ASCII order (the DL/SQ2 repros failed)."""
    import subprocess as _subprocess

    from lucille.mock.runtime import docker_toolchain
    from lucille.mock.runtime.dialect import DialectConfig

    work = tmp_path / "work"
    work.mkdir()
    source = work / "DL.cbl"
    source.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. DL.\n")
    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(list(cmd))
        return _subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setenv("LUCILLE_MOCK_BINARY_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: "docker")
    monkeypatch.setattr(docker_toolchain.subprocess, "run", fake_run)
    dialect = DialectConfig.from_mapping({"collating": "EBCDIC", "arith": "COMPAT"})
    docker_toolchain.compile_source(source, dialect=dialect)
    (cmd,) = seen
    assert "-fdefault-colseq=EBCDIC" in cmd
    assert "-febcdic-table=default" in cmd
    assert "-farithmetic-osvs" not in cmd
    assert "-fno-arithmetic-osvs" in cmd


INVALID_KEY_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IKR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST ASSIGN TO CUSTDD ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM RECORD KEY IS CUST-ID
               FILE STATUS IS WS-FS.
           SELECT RETRY ASSIGN TO RETRYDD ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM RECORD KEY IS RETRY-ID
               FILE STATUS IS WS-FS2.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST.
       01  CUST-REC.
           05 CUST-ID   PIC X(4).
           05 CUST-NAME PIC X(10).
       FD  RETRY.
       01  RETRY-REC.
           05 RETRY-ID  PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-FS   PIC XX.
       01  WS-FS2  PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST RETRY.
           READ CUST INVALID KEY PERFORM ADD-PARA END-READ.
       RETRY-PARA.
           READ RETRY INVALID KEY PERFORM ADD-PARA GO TO RETRY-PARA
           END-READ.
           STOP RUN.
       ADD-PARA.
           DISPLAY 'ADD'.
"""


def _invalid_key_source():
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.generator._context import ProgramContext
    from tests.cobol._builders import FAIL_FAST, parse

    program = parse(INVALID_KEY_PROGRAM, recovery=FAIL_FAST, filename="ikr.cbl").ast
    return ProgramContext(
        lines=[], statement_starts=[], program=program, surface=analyze(program)
    )


def test_a_retrying_invalid_key_read_is_not_forced_to_not_found() -> None:
    from lucille.mock.dsl.generator.files import invalid_key_routes

    routes = invalid_key_routes({"ADD-PARA"}, _invalid_key_source())
    assert [key.split(" ", 1)[0] for key in routes] == ["CUST"]


def test_an_invalid_key_route_keeps_a_2x_status_already_given() -> None:
    from lucille.mock.dsl.fixture_bundle import BoundaryFixture
    from lucille.mock.dsl.generator.files import route_through_invalid_key

    given = BoundaryFixture("READ", "CUST", None, None, "IN", status={"WS-FS": "24"})
    plain = BoundaryFixture("READ", "CUST", None, None, "IN", status={"WS-FS": "00"})
    out = route_through_invalid_key([given, plain], {"CUST": "WS-FS"})
    assert [f.status for f in out] == [{"WS-FS": "24"}, {"WS-FS": "23"}]


OVERRIDE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OVR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               ORGANIZATION IS LINE SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END MOVE "Y" TO WS-EOF END-READ
           CLOSE IN-FILE
           GOBACK.
"""

OVERRIDE_CUT = """\
TESTSUITE "ovr"
BEFORE-EACH
    MOCK READ IN-FILE
        FILE-STATUS IS "10"
    END-MOCK
END-BEFORE
TESTCASE "real"
    USE REAL FILE IN-FILE
    PERFORM MAIN-PARA
    EXPECT WS-EOF TO BE "Y"
"""


def test_a_default_mock_overridden_by_use_real_file_is_not_unmatched(
    tmp_path: Path,
) -> None:
    from lucille.mock.engine.checks import run_static_checks

    program = tmp_path / "OVR.cbl"
    program.write_text(OVERRIDE_PROGRAM)
    cut = tmp_path / "OVR.cut"
    cut.write_text(OVERRIDE_CUT)
    checked = run_static_checks(program, cut, None)
    assert not [p for p in checked.problems if "UNMATCHED_MOCK" in p], checked.problems


def test_every_default_for_a_real_file_is_dropped() -> None:
    from lucille.mock.engine.checks import _drop_shared_mocks
    from lucille.mock.model import MockCategory

    read, call = MockCategory.READ, MockCategory.CALL
    seen = SimpleNamespace(file_key="IN-FILE", category=read)
    hidden = SimpleNamespace(file_key="IN-REC", category=read)
    other = SimpleNamespace(file_key="OUT-FILE", category=read)
    # CodeRabbit (third review): a CALL "IN-FILE" is no default of the file
    called = SimpleNamespace(file_key="IN-FILE", category=call)
    suite = SimpleNamespace(
        before_each_mocks=[seen, hidden, other, called],
        before_all_mocks=[],
        overridden_defaults=set(),
    )
    case = SimpleNamespace(mocks=[seen, hidden, other, called])
    assert _drop_shared_mocks(suite, case, [seen], {"IN-FILE", "IN-REC"}) == []
    assert case.mocks == [other, called]
    assert suite.overridden_defaults == {id(seen), id(hidden)}


def test_a_short_read_into_layout_keeps_the_files_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.mock.jobstream import linked_inputs

    layout = SimpleNamespace(dataset="APP.DATEPARM", length=21, lrecl=80)
    plan = SimpleNamespace(links=[], layouts=[layout])
    monkeypatch.setattr(linked_inputs, "_scan_plan", lambda root: plan)
    seen: dict[str, int] = {}

    def subset(inputs, links, lrecls, limit, **kw):  # noqa: ANN001, ANN003, ANN202
        seen.update(lrecls)
        return {}

    monkeypatch.setattr(linked_inputs, "subset_linked_inputs", subset)
    app = SimpleNamespace(root=tmp_path, inputs=[], notes=[])
    linked_inputs.apply_real_subset(app, tmp_path, 5)
    assert seen == {"APP.DATEPARM": 80}
