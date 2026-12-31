"""Wave-4 regression unit tests for deep lu mock fixes (17 bugs).

Covers toolchain-free unit assertions for:
1. splicer/driver.py: section-qualified PERFORM ... THRU redirection to UT-PROGRAM-END.
2. splicer/orchestrator.py: OPEN rewind matching qualified READ NEXT/PREVIOUS ROWS.
3. splicer/naming.py: case-insensitive SQL FETCH rewind detection.
4-5. runtime/db2_sqlite.py: 3-level qualified and digit-prefixed DB2 host vars.
6. mutation/equivalence.py: OCCURS DEPENDING ON guard in dead-store analysis.
7. report/branch_coverage.py: order-independent trailing IF without ELSE attribution.
8-9. dsl/pictures.py: BLANK WHEN ZERO and custom CURRENCY SIGN numeric-edited detection.
10-11. engine/csv_rows.py: decimal_comma in _edited_shape and digit-prefixed CSV headers.
12-14. dsl/parser.py: digit-prefixed ROWS fields, leading-comma decimal literals,
       and PROVIDER error recovery in parse_cut_all_errors.
15. dsl/generator/scaffold.py: qualifying duplicate entry paragraphs across SECTIONs.
16. mutation/operators.py: arithmetic verb swap stopping at sentence-ending periods.
17. engine/mainframe_export.py: breaking long prefix/suffix tokens around a continued
    single literal in fit_within_columns.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.core.lines import split_source_lines
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.dsl.fixture_bundle import FixtureBundle, Scenario
from lucille.mock.dsl.generator import ProgramContext, scaffold_cut
from lucille.mock.dsl.parser import CutParseError, parse_cut, parse_cut_all_errors
from lucille.mock.dsl.pictures import is_numeric_edited_picture, numeric_edited_fields
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.csv_rows import CsvRowsError, _edited_shape, cobol_value
from lucille.mock.engine.mainframe_export import COLUMN_LIMIT, fit_within_columns
from lucille.mock.model import MockCategory, MockDirective, MockTestCase, MockTestSuite
from lucille.mock.mutation.equivalence import equivalence_reason
from lucille.mock.mutation.operators import generate_mutants
from lucille.mock.report.branch_coverage import measure, program_points
from lucille.mock.report.trace import TraceEntry
from lucille.mock.runtime.db2_sqlite import _HOST_VAR_RE, Db2SqliteEngine
from lucille.mock.splicer.driver import _with_program_end
from lucille.mock.splicer.naming import TallyRegistry, rewinds_on_open
from lucille.mock.splicer.orchestrator import _open_rewind_lines
from tests.cobol._builders import FAIL_FAST, parse


# 1. splicer/driver.py: _with_program_end with section-qualified PERFORM targets
def test_with_program_end_rewrites_section_qualified_perform_thru() -> None:
    assert (
        _with_program_end(
            "           PERFORM INIT OF SEC-A THRU LAST-PARA", "LAST-PARA"
        )
        == "           PERFORM INIT OF SEC-A THRU UT-PROGRAM-END"
    )
    assert (
        _with_program_end(
            "           PERFORM INIT IN SEC-A THRU LAST-PARA", "LAST-PARA"
        )
        == "           PERFORM INIT IN SEC-A THRU UT-PROGRAM-END"
    )
    assert (
        _with_program_end(
            "           PERFORM INIT OF SEC-A THRU LAST-PARA OF SEC-B", "LAST-PARA"
        )
        == "           PERFORM INIT OF SEC-A THRU UT-PROGRAM-END"
    )
    # Non-matching THRU stays unchanged
    unchanged = "           PERFORM INIT OF SEC-A THRU MID-PARA"
    assert _with_program_end(unchanged, "LAST-PARA") == unchanged


# 2. splicer/orchestrator.py: OPEN rewinds qualified READ NEXT / PREVIOUS ROWS
def test_open_rewind_lines_matches_qualified_read_next_and_previous_rows() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REWNEXT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO "CUST.KSDS"
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-KEY
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD CUST-FILE.
       01 CUST-REC.
          05 CUST-KEY PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           READ CUST-FILE NEXT
           READ CUST-FILE PREVIOUS
           CLOSE CUST-FILE.
"""
    ast = parse(cbl, recovery=FAIL_FAST).ast
    surface = analyze(ast)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="c",
                mocks=[
                    MockDirective(MockCategory.OPEN, "CUST-FILE"),
                    MockDirective(
                        MockCategory.READ,
                        "CUST-FILE NEXT",
                        rows=[[("CUST-KEY", '"K001"')]],
                    ),
                    MockDirective(
                        MockCategory.READ,
                        "CUST-FILE PREVIOUS",
                        rows=[[("CUST-KEY", '"K002"')]],
                    ),
                ],
                perform_target="MAIN-PARA",
            )
        ],
    )
    registry = TallyRegistry(suite)
    rewinds = _open_rewind_lines(surface, registry)
    open_sites = [s for s in surface.boundary_sites if s.category is MockCategory.OPEN]
    assert len(open_sites) == 1
    lines = rewinds[id(open_sites[0].statement)]
    assert len(lines) == 2
    assert any(
        registry.rewind_name(MockCategory.READ, "CUST-FILE NEXT") in line
        for line in lines
    )
    assert any(
        registry.rewind_name(MockCategory.READ, "CUST-FILE PREVIOUS") in line
        for line in lines
    )


# 3. splicer/naming.py: rewinds_on_open case-insensitive SQL FETCH
@pytest.mark.parametrize(
    ("category", "key", "expected"),
    [
        (MockCategory.SQL, "FETCH C1", True),
        (MockCategory.SQL, "fetch C1", True),
        (MockCategory.SQL, "Fetch C1", True),
        (MockCategory.SQL, "OPEN C1", False),
        (MockCategory.READ, "CUST-FILE NEXT", True),
    ],
)
def test_rewinds_on_open_is_case_insensitive_for_sql_fetch(
    category: MockCategory, key: str, expected: bool
) -> None:
    assert rewinds_on_open(category, key) is expected


# 4 & 5. runtime/db2_sqlite.py: 3-level qualified & digit-prefixed host vars
def test_db2_host_var_regex_and_execution_supports_deep_and_digit_prefixed_names() -> (
    None
):
    m_deep = _HOST_VAR_RE.search("WHERE ID = :WS-TOP.WS-MID.WS-ID")
    assert m_deep is not None
    assert m_deep.group("var") == "WS-TOP.WS-MID.WS-ID"

    m_dig = _HOST_VAR_RE.search("WHERE ID = :100-ID :200-IND")
    assert m_dig is not None
    assert m_dig.group("var") == "100-ID"
    assert m_dig.group("ind") == "200-IND"

    # Pure numbers are NOT COBOL host variables
    assert _HOST_VAR_RE.search("WHERE X = :123") is None
    assert _HOST_VAR_RE.search("WHERE X = :123-456") is None

    with Db2SqliteEngine() as engine:
        engine.load_ddl("CREATE TABLE T1 (ID INTEGER PRIMARY KEY, NOTE CHAR(10));")
        engine.seed_rows("T1", [{"ID": 1, "NOTE": "OK"}])

        res_deep = engine.execute_sql(
            "SELECT NOTE INTO :WS-NOTE FROM T1 WHERE ID = :WS-TOP.WS-MID.WS-ID",
            {"WS-TOP.WS-MID.WS-ID": 1},
        )
        assert res_deep.sqlcode == 0
        assert res_deep.outputs["WS-NOTE"].strip() == "OK"

        res_dig = engine.execute_sql(
            "SELECT NOTE INTO :WS-NOTE FROM T1 WHERE ID = :100-ID",
            {"100-ID": 1},
        )
        assert res_dig.sqlcode == 0
        assert res_dig.outputs["WS-NOTE"].strip() == "OK"


# 6. mutation/equivalence.py: ODO object before group MOVE is not a dead store
def test_dead_store_rejects_equivalence_for_odo_group_overwrite() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ODOEQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-CNT  PIC 9(2) VALUE 1.
          05 WS-ITEM PIC X(4) OCCURS 1 TO 5 DEPENDING ON WS-CNT.
       01 WS-PLAIN PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 5 TO WS-CNT
           MOVE "01AA" TO WS-REC
           MOVE 1 TO WS-PLAIN
           MOVE 2 TO WS-PLAIN.
"""
    lines = split_source_lines(cbl)
    ast = parse(cbl, recovery=FAIL_FAST).ast
    mutants = generate_mutants(lines)

    odo_del = next(m for m in mutants if m.line == 11 and m.operator == "stmt-delete")
    assert equivalence_reason(odo_del, lines, ast) == ""

    # Plain non-ODO dead store is still recognized as equivalent
    plain_del = next(m for m in mutants if m.line == 13 and m.operator == "stmt-delete")
    assert equivalence_reason(plain_del, lines, ast).startswith("equivalent:")


# 7. report/branch_coverage.py: order-independent trailing IF without ELSE
def test_branch_coverage_trailing_if_without_else_is_order_independent() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRCV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9 VALUE 0.
       01 WS-Y PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-X = 1
               MOVE 9 TO WS-Y
           END-IF.
"""
    lines = split_source_lines(cbl)
    ast = parse(cbl, recovery=FAIL_FAST).ast
    to_norm = {n: n for n in range(1, 20)}

    def stmt(line: int, verb: str) -> TraceEntry:
        return TraceEntry(line=line, statement=verb, paragraph=None, program="BRCV")

    def para(line: int, name: str) -> TraceEntry:
        return TraceEntry(line=line, statement=None, paragraph=name, program="BRCV")

    # Line 9 is IF, line 10 is MOVE; lines 100+ are unmapped driver lines
    true_case = [
        para(100, "UT-TESTCASE-001"),
        stmt(101, "PERFORM"),
        para(8, "MAIN-PARA"),
        stmt(9, "IF"),
        stmt(10, "MOVE"),
        stmt(102, "IF"),
        stmt(103, "DISPLAY"),
    ]
    false_case = [
        para(200, "UT-TESTCASE-002"),
        stmt(201, "PERFORM"),
        para(8, "MAIN-PARA"),
        stmt(9, "IF"),
        stmt(202, "IF"),
        stmt(203, "DISPLAY"),
        stmt(204, "STOP RUN"),
    ]

    p_true_first = program_points(ast, lines)
    measure(p_true_first, true_case + false_case, to_norm)
    assert [o.hits for o in p_true_first.branches[0].outcomes] == [1, 1]
    assert p_true_first.branches[0].unattributed == 0

    p_false_first = program_points(ast, lines)
    measure(p_false_first, false_case + true_case, to_norm)
    assert [o.hits for o in p_false_first.branches[0].outcomes] == [1, 1]
    assert p_false_first.branches[0].unattributed == 0

    # Trace cut right after IF (no following entries) stays unattributed
    p_cut = program_points(ast, lines)
    measure(p_cut, [para(8, "MAIN-PARA"), stmt(9, "IF")], to_norm)
    assert [o.hits for o in p_cut.branches[0].outcomes] == [0, 0]
    assert p_cut.branches[0].unattributed == 1


# 8 & 9. dsl/pictures.py: BLANK WHEN ZERO and custom CURRENCY SIGN
def test_numeric_edited_detects_blank_when_zero_and_custom_currency_sign() -> None:
    assert is_numeric_edited_picture("###9") is True
    assert is_numeric_edited_picture("WWWWW") is True
    assert is_numeric_edited_picture("9(4)") is False
    assert is_numeric_edited_picture("S9(5)V99") is False
    assert is_numeric_edited_picture("X(10)") is False

    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PICED.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           CURRENCY SIGN IS "#".
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-BWZ   PIC 9(4) BLANK WHEN ZERO VALUE 0.
       01 WS-GBP   PIC ###9 VALUE ZERO.
       01 WS-PLAIN PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE.
"""
    ast = parse(cbl, recovery=FAIL_FAST).ast
    edited = numeric_edited_fields(ast)
    assert "WS-BWZ" in edited
    assert "WS-GBP" in edited
    assert "WS-PLAIN" not in edited


# 10 & 11. engine/csv_rows.py: decimal_comma _edited_shape & digit-prefixed header
def test_csv_rows_decimal_comma_edited_shape_and_digit_prefixed_header(
    tmp_path: Path,
) -> None:
    shape_dc = _edited_shape("Z.ZZ9,99", decimal_comma=True)
    assert shape_dc.integer == 4
    assert shape_dc.scale == 2
    assert (
        cobol_value("WS-AMT", "123.45", "Z.ZZ9,99", False, decimal_comma=True)
        == "123,45"
    )
    with pytest.raises(CsvRowsError):
        cobol_value("WS-AMT", "12345.67", "Z.ZZ9,99", False, decimal_comma=True)

    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CSVDIG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 100-AMOUNT PIC 9(4).
       WORKING-STORAGE SECTION.
       01 WS-FS  PIC XX VALUE "00".
       01 WS-OUT PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ IN-FILE
           MOVE 100-AMOUNT TO WS-OUT.
"""
    cut = """\
TESTSUITE "CSV-DIGIT"
TESTCASE "digit header"
    MOCK READ IN-FILE ROWS
        FROM CSV "rows.csv"
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-OUT TO BE 42
"""
    cbl_p = tmp_path / "CSVDIG.cbl"
    cut_p = tmp_path / "CSVDIG.cut"
    cbl_p.write_text(cbl, encoding="utf-8")
    cut_p.write_text(cut, encoding="utf-8")
    (tmp_path / "rows.csv").write_text("100-AMOUNT\n42\n", encoding="utf-8")
    checked = run_static_checks(cbl_p, cut_p, [])
    assert not checked.problems, checked.problems

    # Pure numeric header must still be rejected
    (tmp_path / "rows.csv").write_text("12345\n42\n", encoding="utf-8")
    bad_checked = run_static_checks(cbl_p, cut_p, [])
    assert bad_checked.problems


# 12, 13, 14. dsl/parser.py fixes
def test_parser_digit_prefixed_rows_leading_comma_decimals_and_provider_recovery() -> (
    None
):
    # Bug 12: digit-prefixed data-names in ROWS and TERMINAL (rejecting pure numbers)
    suite = parse_cut(
        'TESTSUITE "DIG"\n'
        'TESTCASE "c"\n'
        "    MOCK READ IN-FILE ROWS\n"
        "        ( 100-AMOUNT = 42 )\n"
        '        TERMINAL ( 200-EOF = "Y" )\n'
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
    )
    assert suite.test_cases[0].mocks[0].rows == [[("100-AMOUNT", "42")]]
    assert suite.test_cases[0].mocks[0].terminal_row == [("200-EOF", '"Y"')]

    with pytest.raises(CutParseError):
        parse_cut(
            'TESTSUITE "BAD-DIG"\n'
            'TESTCASE "c"\n'
            "    MOCK READ IN-FILE ROWS\n"
            "        ( 123 = 42 )\n"
            "    END-MOCK\n"
            "    PERFORM MAIN-PARA\n"
        )

    # Bug 13: leading-comma decimal literals in PROVIDER ROW and MOCK ROWS
    dc_suite = parse_cut(
        'TESTSUITE "DC"\n'
        "PROVIDER VALS\n"
        "    HEADER A, B\n"
        "    ROW ,50, 1,00\n"
        "    ROW -,25, +,75\n"
        'TESTCASE "c" USING PROVIDER VALS\n'
        "    MOCK READ F ROWS\n"
        "        ( WS-A = ,50, WS-B = -,25 )\n"
        "    END-MOCK\n"
        "    MOVE {A} TO WS-IN\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE {B}\n"
    )
    assert dc_suite.test_cases[0].setup_moves == [(",50", "WS-IN")]
    assert dc_suite.test_cases[1].setup_moves == [("-,25", "WS-IN")]
    assert dc_suite.test_cases[1].expectations[0].expected_value == "+,75"
    assert dc_suite.test_cases[0].mocks[0].rows == [[("WS-A", ",50"), ("WS-B", "-,25")]]

    # Bug 14: parse_cut_all_errors keeps provider open after a single malformed ROW
    broken_provider = (
        'TESTSUITE "PROV-ERR"\n'
        "PROVIDER P1\n"
        "    HEADER A, B\n"
        "    ROW 1\n"
        "    ROW 2, 3\n"
        "    ROW 4, 5\n"
        'TESTCASE "t1" USING PROVIDER P1\n'
        "    MOVE {A} TO WS-A\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-B TO BE {B}\n"
    )
    res_suite, errors = parse_cut_all_errors(broken_provider)
    assert res_suite is None
    assert len(errors) == 1
    assert "line 4" in str(errors[0])


# 15. dsl/generator/scaffold.py: qualify duplicate entry paragraph names
def test_scaffold_qualifies_duplicate_entry_paragraph_across_sections() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GENDUP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TOTAL PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       SEC-A SECTION.
       INIT.
           ADD 1 TO WS-TOTAL.
       SEC-B SECTION.
       INIT.
           MOVE 0 TO WS-TOTAL.
"""
    ast = parse(cbl, recovery=FAIL_FAST).ast
    from lucille.mock.analysis.flow_targets import qualify_shared_paragraphs

    qualify_shared_paragraphs(ast)
    surface = analyze(ast)
    bundle = FixtureBundle(
        bundle_version=1,
        program_name="GENDUP",
        seed=0,
        scenarios=[Scenario(name="default", entry="INIT")],
    )
    context = ProgramContext(
        lines=split_source_lines(cbl),
        statement_starts=[],
        program=ast,
    )
    cut_text = scaffold_cut("GENDUP", surface, bundle=bundle, source=context)
    assert "PERFORM INIT OF SEC-A" in cut_text


# 16. mutation/operators.py: arithmetic verb swap does not cross sentence period
def test_arith_verb_swap_does_not_cross_sentence_period_but_allows_decimals() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. MUTPER.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-A PIC 9(3)V9 VALUE 2.",
        "       01 WS-B PIC 9(3)V9 VALUE 3.",
        "       01 WS-C PIC 9(3)V9 VALUE 0.",
        "       01 WS-D PIC 9(3)V9 VALUE 0.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           ADD WS-A WS-B GIVING WS-C. MOVE 1 TO WS-D.",
        "           ADD 1.5 TO WS-A.",
    ]
    arith_muts = [m for m in generate_mutants(lines) if m.operator == "arith-verb-swap"]
    assert [m.line for m in arith_muts] == [12]
    assert "SUBTRACT 1.5 FROM WS-A." in arith_muts[0].mutated


# 17. engine/mainframe_export.py: single literal with long qualified target or prefix
def test_fit_within_columns_breaks_tokens_around_long_single_literal() -> None:
    lit70 = "1234567890" * 7
    move_line = (
        f'           MOVE "{lit70}" '
        "TO WS-LONG-TARGET-FIELD-GAMMA OF WS-LONG-SUBGROUP-ELEMENT-BETA"
    )
    if_line = (
        "           IF WS-LONG-TARGET-FIELD-GAMMA OF WS-LONG-SUBGROUP-ELEMENT-BETA "
        f'NOT = "{lit70}"'
    )
    fitted, problems = fit_within_columns([move_line, if_line], COLUMN_LIMIT)
    assert problems == []
    assert all(len(line.encode("utf-8")) <= COLUMN_LIMIT for line in fitted)
    assert any(line[6:7] == "-" for line in fitted)
    assert any("TO WS-LONG-TARGET-FIELD-GAMMA" in line for line in fitted)
    assert any("WS-LONG-SUBGROUP-ELEMENT-BETA" in line for line in fitted)
