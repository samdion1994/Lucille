"""A subprogram that hands its return code back only through level-88
`SET ... TO TRUE` writes that field all the same: the scaffold stubs it
for an EXPECT, where it used to stub only the fields MOVEd or COMPUTEd
into (xref files the SET under the 88's name, not its variable's)."""

from lucille.mock.cli.main import main
from lucille.mock.dsl.entry_parameters import (
    _entry_parameter_layout,
    add_entry_parameters,
)
from lucille.mock.dsl.generator.counts import _expect_name
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.pictures import table_fields
from lucille.mock.dsl.stub_expectations import (
    scan_stub_expectations,
    skip_unsubscripted_table_stubs,
)
from tests.cobol._builders import FAIL_FAST, parse

SUBP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RATE                PIC 9V999 VALUE 0.050.
       LINKAGE SECTION.
       01  LK-AMOUNT              PIC S9(7)V99 COMP-3.
       01  LK-RESULT.
           05  LK-INTEREST        PIC S9(7)V99.
           05  LK-CODE            PIC X(2).
               88  LK-OK          VALUE "00".
               88  LK-NEG         VALUE "99".
       PROCEDURE DIVISION USING LK-AMOUNT LK-RESULT.
       0000-MAIN.
           IF LK-AMOUNT < 0
               SET LK-NEG TO TRUE
               MOVE 0 TO LK-INTEREST
           ELSE
               SET LK-OK TO TRUE
               COMPUTE LK-INTEREST ROUNDED = LK-AMOUNT * WS-RATE
           END-IF
           GOBACK.
"""


def test_a_field_set_through_its_88s_is_stubbed(tmp_path):
    program = tmp_path / "SUBP.cbl"
    program.write_text(SUBP, encoding="utf-8")
    bundle = {
        "seed": 1,
        "scenarios": [{"name": "happy path", "entry": "0000-MAIN"}],
    }
    out = add_entry_parameters(bundle, str(program), None)
    refs = [e["ref"] for e in out["scenarios"][0]["expectations"]]
    assert refs == ["LK-RESULT.LK-INTEREST", "LK-RESULT.LK-CODE"]


def test_generate_writes_the_stub(tmp_path, monkeypatch):
    (tmp_path / "SUBP.cbl").write_text(SUBP, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["generate", "SUBP.cbl", "-o", "SUBP.cut"]) == 0
    text = (tmp_path / "SUBP.cut").read_text(encoding="utf-8")
    assert "*> STUB EXPECT LK-CODE" in text
    assert "STUB EXPECT LK-AMOUNT" not in text


# Issue #474: an entry-parameter stub for a field under an OCCURS names
# its occurrence, and a bare table element is skipped before the driver is
# built, so `run --record-expectations` never splices an unsubscripted
# DISPLAY.

SUBQ = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMT            PIC 9(5).
       LINKAGE SECTION.
       01  LK-TAB.
           05  LK-ENT OCCURS 3 TIMES.
               10  LK-AMT    PIC 9(5).
               10  LK-AMT-X  PIC X(2).
       01  LK-TOTAL          PIC 9(7).
       PROCEDURE DIVISION USING LK-TAB LK-TOTAL.
           MOVE 1 TO LK-AMT(2)
           GOBACK.
"""

TABLE = "LK-TAB.LK-ENT.LK-AMT"


def _program(tmp_path):
    path = tmp_path / "SUBQ.cbl"
    path.write_text(SUBQ, encoding="utf-8")
    return str(path)


CUT = """\
TESTSUITE "S"

TESTCASE "t"
    PERFORM MAIN-PARA
    *> STUB EXPECT LK-AMT -- returned to the caller of SUBQ
    *> STUB EXPECT LK-AMT(2) -- returned to the caller of SUBQ
    *> STUB EXPECT LK-AMT OF LK-ENT
    *> STUB EXPECT LK-TOTAL
"""


def test_outputs_name_each_occurrence_issue_474(tmp_path) -> None:
    layout = _entry_parameter_layout(_program(tmp_path), None)
    assert layout is not None
    assert layout[3] == [f"{TABLE}(1)", f"{TABLE}(2)", f"{TABLE}(3)"]


def test_generated_stub_is_subscripted_issue_474() -> None:
    assert _expect_name(f"{TABLE}(2)", None) == "LK-AMT(2)"


def test_bare_table_stub_from_cobol_parser_is_replaced_issue_474(tmp_path) -> None:
    bare = {"kind": "stub", "ref": TABLE, "value": None, "note": "x"}
    other = {"kind": "stub", "ref": "LK-TOTAL", "value": None, "note": "y"}
    bundle = {
        "seed": 1,
        "scenarios": [
            {"name": "s", "entry_parameters": {}, "expectations": [bare, other]}
        ],
    }
    add_entry_parameters(bundle, _program(tmp_path), None)
    refs = [e["ref"] for e in bundle["scenarios"][0]["expectations"]]
    assert TABLE not in refs
    assert "LK-TOTAL" in refs
    assert [r for r in refs if r.startswith(TABLE)] == [
        f"{TABLE}(1)",
        f"{TABLE}(2)",
        f"{TABLE}(3)",
    ]


def test_new_scenario_gets_subscripted_stubs_issue_474(tmp_path) -> None:
    bundle = {"seed": 1, "scenarios": [{"name": "s", "expectations": []}]}
    add_entry_parameters(bundle, _program(tmp_path), None)
    refs = [e["ref"] for e in bundle["scenarios"][0]["expectations"]]
    assert refs == [f"{TABLE}(1)", f"{TABLE}(2)", f"{TABLE}(3)"]


def test_table_fields_issue_474() -> None:
    ast = parse(SUBQ, recovery=FAIL_FAST).ast
    assert table_fields(ast) == {"LK-ENT", "LK-AMT", "LK-AMT-X"}


def test_name_also_declared_outside_a_table_is_kept_issue_474() -> None:
    source = SUBQ.replace("WS-AMT            PIC 9(5)", "LK-AMT-X          PIC X(2)")
    ast = parse(source, recovery=FAIL_FAST).ast
    assert "LK-AMT-X" not in table_fields(ast)


def test_bare_table_stub_is_skipped_before_the_driver_issue_474() -> None:
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    result = skip_unsubscripted_table_stubs(scan, {"LK-AMT", "LK-ENT"})
    assert [s.data_name for s in result.stubs] == ["LK-AMT(2)", "LK-TOTAL"]
    assert [s.data_name for s in result.skipped] == ["LK-AMT", "LK-AMT OF LK-ENT"]
    assert "OCCURS" in result.skipped[0].reason
