"""Integration tests levels 2 and 3, the parts that need no compiler:
the `USE REAL FILE` / `EXPECT FILE` / `SAVE FILE` DSL, the ASSIGN rewrite,
the per-case staging, the file compare, `generate --real-files`'s suite
rewrite, and the job runner's conditions, utilities and step suite."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.analysis.dependencies import ddname_of_assign
from lucille.mock.dsl.entry_parameters import _entry_parameter_layout
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.dsl.real_branches import KeyMatch, found_record_mock
from lucille.mock.dsl.real_file_suite import (
    RealFilePlan,
    _round_trip_files,
    make_real_file_suite,
    read_rows,
    real_calls_case,
    round_trip_case,
)
from lucille.mock.jobstream.conditions import ConditionError, step_runs
from lucille.mock.jobstream.runner import (
    StepFile,
    _disposition,
    _verdict,
    format_job_console,
    step_suite,
)
from lucille.mock.jobstream.utilities import (
    UtilityGap,
    control_statements,
    sort_data,
)
from lucille.mock.model import REAL_ORGANIZATIONS
from lucille.mock.runner.jobs import (
    JobPackError,
    _generate_args,
    load_manifest,
    suite_files,
)
from lucille.mock.splicer.real_files import (
    FileLayout,
    check_files,
    compare_file,
    insert_case_staging,
    rewrite_assigns,
)
from tests.cobol._builders import FAIL_FAST, parse

# -- the DSL ---------------------------------------------------------------

SUITE = """\
TESTSUITE "INV"

BEFORE-EACH
    USE REAL FILE LOG-FILE
END-BEFORE

TESTCASE "reads the real file"
    USE REAL FILE IN-FILE FROM "data/in.dat"
    PERFORM MAIN-PARA
    EXPECT FILE OUT-FILE MATCHES "expected/out.dat"
    SAVE FILE LOG-FILE TO "out/log.dat"
"""


def test_use_real_file_and_file_checks_parse():
    suite = parse_cut(SUITE)
    (case,) = suite.test_cases
    real = {r.file: r.source for r in case.real_files}
    assert real == {"IN-FILE": "data/in.dat", "LOG-FILE": None}
    kinds = [(c.kind, c.file, c.path) for c in case.file_checks]
    assert kinds == [
        ("EXPECT", "OUT-FILE", "expected/out.dat"),
        ("SAVE", "LOG-FILE", "out/log.dat"),
    ]


def test_use_real_file_after_perform_is_refused():
    text = SUITE.replace(
        "    EXPECT FILE OUT-FILE", "    USE REAL FILE X-FILE\n    EXPECT FILE OUT-FILE"
    )
    with pytest.raises(CutParseError):
        parse_cut(text)


# -- the splicer side --------------------------------------------------------


def test_rewrite_assigns_points_into_the_sandbox():
    lines = [
        "           SELECT IN-FILE",
        "               ASSIGN TO UT-S-INFILE",
        "               ORGANIZATION IS SEQUENTIAL.",
        "           SELECT OTHER ASSIGN TO OTHERDD.",
    ]
    out, problems = rewrite_assigns(lines, {"IN-FILE": 1}, {"IN-FILE", "MISSING"})
    assert out[1] == '               ASSIGN TO "ut-files/IN-FILE"'
    assert out[3] == lines[3]
    assert problems == ["USE REAL FILE MISSING: the program has no SELECT MISSING"]


def test_rewrite_assigns_skips_the_identification_area_and_a_split_name():
    # NIST style: ASSIGN TO ends the line, the name is on the next one, and
    # columns 73-80 hold a sequence tag the compiler ignores.
    tag = "SQ1024.2"
    lines = [
        "       SELECT SQ-FS1".ljust(72) + tag,
        "              ACCESS MODE IS SEQUENTIAL".ljust(72) + tag,
        "              ASSIGN TO".ljust(72) + tag,
        '       "XXXXX001"'.ljust(72) + tag,
        "              .".ljust(72) + tag,
    ]
    out, problems = rewrite_assigns(lines, {"SQ-FS1": 1}, {"SQ-FS1"})
    assert problems == []
    assert out[2] == lines[2]
    assert out[3].startswith('       "ut-files/SQ-FS1"')
    # Normalized text (no columns) works the same way.
    flat = ["SELECT SQ-FS1", "ASSIGN TO", '"XXXXX001"', "."]
    out, _ = rewrite_assigns(flat, {"SQ-FS1": 1}, {"SQ-FS1"})
    assert out[1:3] == ["ASSIGN TO", '"ut-files/SQ-FS1"']


def test_case_staging_goes_after_the_case_marker():
    suite = parse_cut(SUITE)
    instrumented = [
        "       UT-TESTCASE-001.",
        '           MOVE "001" TO UT-CURRENT-CASE',
        "           MOVE 0 TO RETURN-CODE",
        "           PERFORM MAIN-PARA",
        '           DISPLAY "__LUCILLE__ CASE 001 END".',
    ]
    out = insert_case_staging(
        instrumented, suite, {(1, "IN-FILE"): "ut-fixtures/001-IN-FILE"}
    )
    joined = "\n".join(out)
    assert out[2] == '           CALL "CBL_DELETE_FILE" USING "ut-files/IN-FILE"'
    assert (
        'CALL "CBL_COPY_FILE" USING "ut-fixtures/001-IN-FILE" "ut-files/IN-FILE"'
        in joined
    )
    assert joined.index("ut-out/001-0") < joined.index("CASE 001 END")
    assert joined.index("CBL_DELETE_FILE") < joined.index("MOVE 0 TO RETURN-CODE")


def test_compare_fixed_and_line_sequential():
    fixed = FileLayout("SEQUENTIAL", 4)
    assert compare_file(b"AAAABBBB", b"AAAABBBB", fixed) is None
    assert "record 2 differs" in (compare_file(b"AAAABBBX", b"AAAABBBB", fixed) or "")
    assert "expected 1 record(s), got 2" in (
        compare_file(b"AAAABBBB", b"AAAA", fixed) or ""
    )
    line = FileLayout("LINE SEQUENTIAL", None)
    assert compare_file(b"A  \nB\n", b"A\r\nB", line) is None


def test_check_files_records_then_compares(tmp_path: Path):
    suite = parse_cut(SUITE)
    snapshots = {"ut-out/001-0": b"ROW1ROW2", "ut-out/001-1": b"LOG"}
    layouts = {"OUT-FILE": FileLayout("SEQUENTIAL", 4)}
    missing = check_files(suite, snapshots, tmp_path, layouts, record=False, ran={1})
    assert "no such golden file" in (missing[0].failure or "")
    recorded = check_files(suite, snapshots, tmp_path, layouts, record=True, ran={1})
    assert (
        recorded[0].recorded
        and (tmp_path / "expected/out.dat").read_bytes() == b"ROW1ROW2"
    )
    assert (tmp_path / "out/log.dat").read_bytes() == b"LOG"
    snapshots["ut-out/001-0"] = b"ROW1ROWX"
    differs = check_files(suite, snapshots, tmp_path, layouts, record=False, ran={1})
    assert "record 2 differs" in (differs[0].failure or "")
    gone = check_files(suite, {}, tmp_path, layouts, record=False, ran={1})
    assert "left no file" in (gone[0].failure or "")


# -- generate --real-files -----------------------------------------------------

GENERATED = """\
TESTSUITE "CUSTEXT"

TESTCASE "happy path"
    MOCK OPEN CUST-IN
    END-MOCK
    MOCK READ CUST-IN
        EVALUATE TRUE
            WHEN UT-READ-CUST-IN-TALLY = 1
                MOVE 7 TO CI-ID
                MOVE "ANNA" TO CI-NAME
            WHEN OTHER
                MOVE "10" TO UT-FILE-STATUS
        END-EVALUATE
    END-MOCK
    MOCK WRITE CUST-OUT-REC
    END-MOCK
    MOCK SQL "INSERT"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM MAIN-PARA
    VERIFY WRITE CUST-OUT-REC WAS CALLED 1 TIME
    *> STUB EXPECT CUST-OUT-REC TO BE "x"
    EXPECT RETURN-CODE TO BE 0
"""


def test_read_rows_reads_the_tally_arms():
    body = GENERATED.split("MOCK READ CUST-IN\n")[1].split("END-MOCK")[0].splitlines()
    assert read_rows(body) == [{"CI-ID": "7", "CI-NAME": "ANNA"}]
    assert read_rows(["    MOVE 3 TO A-FIELD"]) == [{"A-FIELD": "3"}]


def test_make_real_file_suite_rewrites_the_file_mocks(tmp_path: Path):
    plans = [
        RealFilePlan("CUST-IN", {"CUST-IN", "CUST-IN-REC"}, reads=True, writes=False),
        RealFilePlan(
            "CUST-OUT", {"CUST-OUT", "CUST-OUT-REC"}, reads=False, writes=True
        ),
    ]
    text, files, notes = make_real_file_suite(
        GENERATED, plans, "CUSTEXT", tmp_path / "CUSTEXT.cut"
    )
    assert "MOCK OPEN CUST-IN" not in text and "MOCK WRITE" not in text
    assert 'MOCK SQL "INSERT"' in text
    assert "VERIFY WRITE" not in text and "STUB EXPECT" not in text
    assert 'USE REAL FILE CUST-IN FROM "data/CUSTEXT/1-CUST-IN.dat"' in text
    assert text.index("USE REAL FILE CUST-OUT") < text.index("PERFORM MAIN-PARA")
    assert text.rstrip().endswith(
        'EXPECT FILE CUST-OUT MATCHES "expected/CUSTEXT/1-CUST-OUT.dat"'
    )
    assert list(files) == [tmp_path / "data/CUSTEXT/1-CUST-IN.dat"]
    parse_cut(text)  # still a valid suite
    assert notes[-1].startswith("real files: CUST-IN, CUST-OUT")


ROUND_TRIP = """\
TESTSUITE "SQ1"

TESTCASE "happy path"
    MOCK OPEN PRINT-FILE
    END-MOCK
    MOCK OPEN SQ-FS1 OUTPUT
    END-MOCK
    MOCK READ SQ-FS1
        MOVE "A" TO SQ-REC
    END-MOCK
    PERFORM OPEN-FILES THRU CCVS-999999
    *> CHARACTERIZATION: recorded by lu mock run --record-expectations
    EXPECT SQ-REC TO BE "A"
    VERIFY OPEN PRINT-FILE WAS CALLED 1 TIMES
    VERIFY OPEN SQ-FS1 OUTPUT WAS CALLED 1 TIMES
    *> VERIFY READ SQ-FS1 WAS CALLED <count not exact by construction>

TESTCASE "empty input"
    PERFORM OPEN-FILES THRU CCVS-999999
"""


def _plan(first_create, first_open_read, reads=True, writes=True):
    return RealFilePlan(
        "SQ-FS1",
        {"SQ-FS1", "SQ-REC"},
        reads=reads,
        writes=writes,
        first_create=first_create,
        first_open_read=first_open_read,
    )


def test_round_trip_case_copies_the_first_case_with_the_file_real():
    text = round_trip_case(ROUND_TRIP, [_plan(10, 20)])
    case = text.split('TESTCASE "round trip: SQ-FS1 real"\n')[1]
    assert case.startswith("    USE REAL FILE SQ-FS1\n    MOCK OPEN PRINT-FILE")
    assert "SQ-FS1" not in case.replace("USE REAL FILE SQ-FS1", "")
    assert "EXPECT" not in case and "CHARACTERIZATION" not in case
    assert "VERIFY OPEN PRINT-FILE WAS CALLED 1 TIMES" in case
    assert text.startswith(ROUND_TRIP.rstrip("\n"))
    assert len(parse_cut(text).test_cases) == 3


@pytest.mark.parametrize(
    "plan",
    [
        _plan(20, 10),  # read before the program creates the file
        _plan(None, 10),
        _plan(10, 20, writes=False),
        _plan(10, 20, reads=False),
    ],
)
def test_round_trip_case_needs_a_file_written_before_it_is_read(plan):
    assert round_trip_case(ROUND_TRIP, [plan]) == ROUND_TRIP


def test_round_trip_case_keeps_statement_partners_together():
    out_only = RealFilePlan("PRT", {"PRT", "PRT-REC"}, reads=False, writes=True)
    shared = _plan(10, 20)
    shared.partners = {"PRT"}
    out_only.partners = {"SQ-FS1"}
    text = round_trip_case(ROUND_TRIP, [shared, out_only])
    assert 'TESTCASE "round trip: PRT, SQ-FS1 real"' in text
    assert "    USE REAL FILE PRT\n" in text
    # OPEN OUTPUT IX-FS1 SQ-FS1: an indexed file cannot be real.
    with_indexed = _plan(10, 20)
    with_indexed.partners = {"IX-FS1"}
    assert round_trip_case(ROUND_TRIP, [with_indexed]) == ROUND_TRIP


def test_round_trip_case_without_a_case():
    assert round_trip_case('TESTSUITE "X"\n', [_plan(1, 2)]) == 'TESTSUITE "X"\n'


# -- conditions ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "rcs", "abended", "runs"),
    [
        (None, {}, False, True),
        (None, {"S1": None}, True, False),
        ("(4,LE)", {"S1": 0}, False, True),
        ("(4,LE)", {"S1": 4}, False, False),
        ("(4,LE,S1)", {"S1": 0, "S2": 8}, False, True),
        ("((4,LT),(8,GT,S2))", {"S1": 0, "S2": 4}, False, False),
        ("EVEN", {"S1": None}, True, True),
        ("ONLY", {"S1": 0}, False, False),
        ("ONLY", {"S1": None}, True, True),
        ("(S1.RC = 0)", {"S1": 0}, False, True),
        ("(S1.RC = 0) AND (S2.RC < 8)", {"S1": 0, "S2": 8}, False, False),
        ("NOT (S1.RC > 4)", {"S1": 4}, False, True),
        ("(RC <= 4)", {"S1": 0, "S2": 4}, False, True),
        ("(S1.ABEND)", {"S1": None}, True, True),
        ("(S9.RUN)", {"S1": 0}, False, False),
    ],
)
def test_step_runs(condition, rcs, abended, runs):
    assert step_runs(condition, rcs, abended) is runs


@pytest.mark.parametrize(
    "condition", ["(4,XX)", "(S1.RC = )", "(NOSUCH.RC = 0)", "(FOO)"]
)
def test_unreadable_conditions_are_gaps(condition):
    with pytest.raises(ConditionError):
        step_runs(condition, {"S1": 0}, False)


# -- utilities -------------------------------------------------------------------


def test_sort_by_character_and_zoned_keys():
    data = b"03CC" + b"01AA" + b"02BB"
    assert (
        sort_data(data, control_statements(["  SORT FIELDS=(3,2,CH,A)"]), 4)
        == b"01AA02BB03CC"
    )
    assert (
        sort_data(data, control_statements(["  SORT FIELDS=(1,2,ZD,D)"]), 4)
        == b"03CC02BB01AA"
    )
    assert sort_data(data, control_statements([" SORT FIELDS=COPY"]), 4) == data


def test_unsupported_sort_statements_are_gaps():
    with pytest.raises(UtilityGap):
        sort_data(
            b"AAAA",
            control_statements(["  SORT FIELDS=(1,2,CH,A)", "  SUM FIELDS=(3,2,ZD)"]),
            4,
        )


# -- the job runner ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("assign", "dd"),
    [
        ("UT-S-INFILE", "INFILE"),
        ('"CUSTIN"', "CUSTIN"),
        ("CUSTIN", "CUSTIN"),
        ("/tmp/x.dat", None),
        (None, None),
    ],
)
def test_ddname_of_assign(assign, dd):
    assert ddname_of_assign(assign) == dd


def test_disposition_defaults():
    dd = SimpleNamespace(disposition="(NEW,CATLG,DELETE)", dataset="PROD.X")
    assert _disposition(dd) == ("NEW", "CATLG", "DELETE")
    assert _disposition(SimpleNamespace(disposition="SHR", dataset="PROD.X")) == (
        "SHR",
        "KEEP",
        "KEEP",
    )
    assert _disposition(SimpleNamespace(disposition=None, dataset="&&T"))[1] == "DELETE"


def test_step_suite_keeps_one_case_and_declares_the_files():
    files = [
        StepFile(
            "CUST-IN",
            "CUSTIN",
            [],
            True,
            False,
            source=Path("/w/in"),
            names={"CUST-IN", "CUST-IN-REC"},
        ),
        StepFile(
            "CUST-OUT", "CUSTOUT", [], False, True, names={"CUST-OUT", "CUST-OUT-REC"}
        ),
    ]
    text = step_suite(
        GENERATED + '\nTESTCASE "second"\n    PERFORM MAIN-PARA\n', files, "EXTRACT"
    )
    assert 'TESTCASE "step EXTRACT"' in text and '"second"' not in text
    assert "MOCK READ CUST-IN" not in text and "MOCK WRITE CUST-OUT-REC" not in text
    assert 'MOCK SQL "INSERT"' in text
    assert 'USE REAL FILE CUST-IN FROM "/w/in"' in text
    assert 'SAVE FILE CUST-OUT TO "out/CUST-OUT"' in text
    # The return code is the step's (its RC marker), never a check.
    assert "EXPECT RETURN-CODE" not in text
    parse_cut(text)


def test_verdicts_and_console():
    from lucille.mock.jobstream.runner import StepResult

    ran = [StepResult("S1", "P", "cobol", "ran", rc=0)]
    assert _verdict(ran, [{"status": "same"}], [], False) == "passed"
    assert _verdict(ran, [{"status": "differs"}], [], False) == "failed"
    assert _verdict(ran, [], [], True) == "recorded"
    assert _verdict(ran, [], ["gap"], False) == "incomplete"
    shown = format_job_console(
        {
            "job": "J",
            "jcl": "j.jcl",
            "verdict": "passed",
            "steps": [s.to_dict() for s in ran],
            "datasets": [{"name": "D", "status": "same"}],
            "gaps": [],
            "notes": ["n"],
        }
    )
    assert "step S1" in shown and "dataset D: same" in shown and "note: n" in shown


# -- the runner's pack ----------------------------------------------------------------


def test_manifest_with_jobs_only(tmp_path: Path):
    (tmp_path / "oracle.json").write_text(
        json.dumps(
            {"version": 1, "kind": "tests", "jobs": [{"name": "J", "jcl": "jcl/J.jcl"}]}
        )
    )
    assert load_manifest(tmp_path)["suites"] == []
    (tmp_path / "oracle.json").write_text(
        json.dumps(
            {"version": 1, "kind": "baseline", "jobs": [{"name": "J"}], "suites": [{}]}
        )
    )
    with pytest.raises(JobPackError):
        load_manifest(tmp_path)


def test_generate_takes_real_files(tmp_path: Path):
    (tmp_path / "src").mkdir()
    args = _generate_args(
        tmp_path, "lu mock generate src/P.cbl --real-files --scenarios all"
    )
    assert args == ["generate", "src/P.cbl", "--real-files", "--scenarios", "all"]


def test_suite_files_reports_the_named_files(tmp_path: Path):
    (tmp_path / "tests/data").mkdir(parents=True)
    (tmp_path / "tests/data/in.dat").write_bytes(b"ROW")
    cut = tmp_path / "tests/P.cut"
    text = (
        'TESTCASE "x"\n    USE REAL FILE A FROM "data/in.dat"\n    PERFORM P\n'
        '    EXPECT FILE B MATCHES "expected/none.dat"\n'
        '    EXPECT FILE C MATCHES "../../outside.dat"\n'
    )
    assert suite_files(tmp_path, cut, text) == {
        "tests/data/in.dat": base64.b64encode(b"ROW").decode()
    }


def test_real_calls_case_runs_the_subprograms_for_real():
    suite = """\
TESTSUITE "MAIN"

TESTCASE "happy path"
    MOCK CALL "SUB1"
        CAPTURE ARG 1 INTO UT-CAP-SUB1-1
        MOVE 0 TO DN1
    END-MOCK
    MOCK CALL "OTHER"
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT UT-CAP-SUB1-1 TO BE 0
    *> VERIFY CALL "SUB1" WAS CALLED <count not exact by construction>
    VERIFY CALL "OTHER" WAS CALLED 1 TIMES
    *> STUB EXPECT UT-CAP-SUB1-1 -- the value the program actually passed
"""
    text = real_calls_case(
        suite,
        {"SUB1": "../src/SUB1.cbl"},
        ["    MOCK OPEN SUB-FILE\n    END-MOCK", '    MOCK CALL "OTHER"\n    END-MOCK'],
    )
    case = text.split('TESTCASE "real calls: SUB1"\n')[1]
    assert case.startswith('    USE REAL CALL "SUB1" FROM "../src/SUB1.cbl"\n')
    assert "SUB1" not in case.split("\n", 1)[1]
    assert case.count('MOCK CALL "OTHER"') == 1 and 'VERIFY CALL "OTHER"' in case
    assert "    MOCK OPEN SUB-FILE\n    END-MOCK\n" in case
    assert "EXPECT" not in case
    assert len(parse_cut(text).test_cases) == 2
    assert real_calls_case(suite, {}) == suite


def test_self_built_organizations_cover_indexed_and_relative():
    from lucille.mock.splicer.real_files import SELF_BUILT_ORGANIZATIONS

    assert {"INDEXED", "RELATIVE"} <= SELF_BUILT_ORGANIZATIONS
    assert not SELF_BUILT_ORGANIZATIONS & REAL_ORGANIZATIONS


INDEXED_PROGRAM = """\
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
       WORKING-STORAGE SECTION.
       01  WS-SUM PIC 9(4) VALUE ZERO.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT IX-FILE
           MOVE 1 TO IX-KEY
           WRITE IX-REC
           CLOSE IX-FILE
           OPEN INPUT IX-FILE
           READ IX-FILE
           ADD IX-KEY TO WS-SUM
           CLOSE IX-FILE
           STOP RUN.
"""


@pytest.mark.parametrize(
    ("use", "refused"),
    [
        ("    USE REAL FILE IX-FILE", False),
        # Loaded and unloaded record by record through its keys.
        ('    USE REAL FILE IX-FILE FROM "d.dat"', False),
    ],
)
def test_indexed_real_file_takes_from_records(tmp_path: Path, capsys, use, refused):
    from lucille.mock.cli.main import main

    program = tmp_path / "IXPROG.cbl"
    program.write_text(INDEXED_PROGRAM)
    cut = tmp_path / "IXPROG.cut"
    cut.write_text(
        f'TESTSUITE "X"\n\nTESTCASE "a"\n{use}\n    PERFORM MAIN-PARA\n'
        "    EXPECT WS-SUM TO BE 1\n"
    )
    main(["lint", str(program), "--cut", str(cut)])
    out = capsys.readouterr().out
    assert ("REAL_FILE_ORGANIZATION" in out) is refused, out


DATA = b"C\nA\nD\nB\n"

RATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RATELK.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RATE-FILE ASSIGN TO RATEF.
       DATA DIVISION.
       FILE SECTION.
       FD  RATE-FILE.
       01  RATE-REC.
           05  RATE-PART     PIC X(6).
           05  RATE-TIER OCCURS 3 TIMES.
               10  RATE-AMT  PIC 9(3)V99.
           05  RATE-DESC     PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-SAVE.
           05  RATE-DESC     PIC X(10).
       LINKAGE SECTION.
       01  LK-PART           PIC X(6).
       01  LK-AMT            PIC 9(3)V99.
       PROCEDURE DIVISION USING LK-PART LK-AMT.
       MAIN-PARA.
           OPEN INPUT RATE-FILE
           READ RATE-FILE
              AT END MOVE 0 TO LK-AMT
              NOT AT END
              IF RATE-PART = LK-PART
                 MOVE RATE-AMT(1) TO LK-AMT
              END-IF
           END-READ
           CLOSE RATE-FILE
           GOBACK.
"""

REDEFINED_RC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-AREA.
           05  LK-IN         PIC X(4).
           05  LK-RC         PIC 9(4).
           05  LK-RC-X REDEFINES LK-RC PIC X(4).
       PROCEDURE DIVISION USING LK-AREA.
       MAIN-PARA.
           IF LK-IN = 'ABCD'
              MOVE '0000' TO LK-RC-X
           END-IF
           GOBACK.
"""


def test_found_record_mock_subscripts_and_qualifies() -> None:
    # #467
    ast = parse(RATE, recovery=FAIL_FAST, filename="rate.cbl").ast
    match = KeyMatch("RATELK", "RATE-FILE", "RATE-PART", "LK-PART", 27)
    lines = found_record_mock(SimpleNamespace(ast=ast), match, ["CONTINUE"])
    text = "\n".join(lines)
    assert "IF RATE-PART OF RATE-REC = LK-PART" in text
    for n in (1, 2, 3):
        assert f"TO RATE-AMT OF RATE-REC ({n})" in text
    assert "TO RATE-DESC OF RATE-REC" in text
    assert "MOVE LK-PART TO RATE-PART OF RATE-REC" in text
    assert not any(line.rstrip().endswith("TO RATE-AMT") for line in lines)


def test_entry_output_written_through_redefines(tmp_path) -> None:
    # lu cobol#907, mocky-mock's top-up half.
    program = tmp_path / "SUBR.cbl"
    program.write_text(REDEFINED_RC, encoding="utf-8")
    layout = _entry_parameter_layout(str(program), None)
    assert layout is not None
    assert layout[3] == ["LK-AREA.LK-RC"]


# #444: round-trip partners are decided as groups and never loop.


def _plan_2(name, reads, writes, partners, round_trip=False):
    plan = RealFilePlan(
        name,
        {name},
        reads=reads,
        writes=writes,
        first_create=10 if round_trip else None,
        first_open_read=20 if round_trip else None,
    )
    plan.partners = set(partners)
    return plan


def test_group_with_an_input_file_stays_mocked_and_terminates_issue_444():
    work = _plan_2("WORK", True, True, {"PRT"}, round_trip=True)
    prt = _plan_2("PRT", False, True, {"WORK", "INF"})
    inf = _plan_2("INF", True, False, {"PRT"})
    assert _round_trip_files([work, prt, inf]) == []


def test_output_only_partner_joins_the_round_trip_issue_444():
    work = _plan_2("WORK", True, True, {"PRT"}, round_trip=True)
    prt = _plan_2("PRT", False, True, {"WORK"})
    inf = _plan_2("INF", True, False, set())
    assert [p.file for p in _round_trip_files([work, prt, inf])] == ["PRT", "WORK"]


def test_unrelated_round_trip_groups_are_independent_issue_444():
    a = _plan_2("A", True, True, set(), round_trip=True)
    b = _plan_2("B", True, True, {"IN"}, round_trip=True)
    inp = _plan_2("IN", True, False, {"B"})
    assert [p.file for p in _round_trip_files([a, b, inp])] == ["A"]


def test_plan_real_files_variable_length_indexed_and_relative_stay_non_variable():
    """PR #233 review fix: variable-length INDEXED / RELATIVE FDs are staged
    and unloaded without RDWs, so _is_variable_fd / plan_real_files must keep
    variable=False."""
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.real_file_suite import _is_variable_fd, plan_real_files

    indexed_var_cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IXVAR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IX-FILE ASSIGN TO IXDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS IX-KEY
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IX-FILE
           RECORD IS VARYING FROM 10 TO 80 DEPENDING ON WS-LEN.
       01  IX-REC.
           05  IX-KEY  PIC X(10).
           05  IX-BODY PIC X(70).
       WORKING-STORAGE SECTION.
       01  WS-FS  PIC XX VALUE "00".
       01  WS-LEN PIC 9(4) COMP VALUE 10.
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN OUTPUT IX-FILE
           WRITE IX-REC
           CLOSE IX-FILE
           GOBACK.
"""
    ast = parse(indexed_var_cobol, recovery=FAIL_FAST).ast
    plans, _ = plan_real_files(ast, analyze(ast), keyed=True)
    assert len(plans) == 1
    assert plans[0].keyed is True
    assert plans[0].variable is False

    var_facts = SimpleNamespace(record_contains_min=10, record_contains_max=80)
    assert _is_variable_fd("INDEXED", var_facts) is False
    assert _is_variable_fd("RELATIVE", var_facts) is False
    assert _is_variable_fd("LINE SEQUENTIAL", var_facts) is False
    assert _is_variable_fd("SEQUENTIAL", var_facts) is True
    assert _is_variable_fd("RECORD SEQUENTIAL", var_facts) is True
