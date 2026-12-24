"""EXEC SQL WHENEVER and other precompiler declarations: emulated or spliced away, never boundaries."""

from pathlib import Path

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.source_map import (
    annotate_nested_sites,
    collect_boundaries,
    collect_scope_map,
)
from lucille.mock.analysis.sql_whenever import (
    is_sql_declaration,
    parse_whenever,
    whenever_actions,
    whenever_can_fire,
)
from lucille.mock.cli.main import main
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.model import MockCategory, MockDirective, MockTestCase, MockTestSuite
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse

# Issue #195: `EXEC SQL WHENEVER` is a precompiler declaration, not a
# runtime SQL boundary. lu mock emulates it -- the declaration is spliced
# to CONTINUE and the `IF SQLCODE ... GO TO` check DB2 generates follows
# every later SQL dispatch -- instead of asking for a mock that clobbers
# SQLCODE and loses the GO TO.

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WHENPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-NAME   PIC X(10).
       01  WS-STATUS PIC X(4).
       PROCEDURE DIVISION.
       GET-NAME.
           EXEC SQL WHENEVER SQLERROR GO TO SQL-ERR END-EXEC
           EXEC SQL WHENEVER NOT FOUND GO TO NOT-FOUND END-EXEC
           EXEC SQL SELECT NAME INTO :WS-NAME FROM CUST WHERE ID = 1
           END-EXEC
           EXEC SQL WHENEVER SQLERROR CONTINUE END-EXEC
           EXEC SQL UPDATE CUST SET NAME = 'X' END-EXEC
           MOVE "OK" TO WS-STATUS
           GO TO GET-NAME-EXIT.
       NOT-FOUND.
           MOVE "NF" TO WS-STATUS
           GO TO GET-NAME-EXIT.
       SQL-ERR.
           EXEC SQL ROLLBACK END-EXEC
           MOVE "ERR" TO WS-STATUS.
       GET-NAME-EXIT.
           EXIT.
"""

CUT = """\
TESTSUITE "w"
TESTCASE "select fails -> error handler"
    MOCK SQL "SELECT"
        MOVE -911 TO SQLCODE
    END-MOCK
    MOCK SQL "UPDATE"
        MOVE 0 TO SQLCODE
    END-MOCK
    MOCK SQL "ROLLBACK"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM GET-NAME THRU GET-NAME-EXIT
    EXPECT WS-STATUS TO BE "ERR"
"""


def _surface():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="whenpgm.cbl")
    assert result.success, result.errors
    return result.ast, analyze(result.ast)


def _write(tmp_path, source=SOURCE, cut=CUT):
    cbl = tmp_path / "WHENPGM.cbl"
    cbl.write_text(source)
    cut_path = tmp_path / "WHENPGM.cut"
    cut_path.write_text(cut)
    return cbl, cut_path


def test_parse_whenever_forms_issue_195():
    assert parse_whenever("WHENEVER SQLERROR GO TO SQL-ERR") == parse_whenever(
        "WHENEVER  SQLERROR  GOTO :sql-err"
    )
    assert parse_whenever("WHENEVER NOT FOUND CONTINUE").condition == "NOT FOUND"
    assert parse_whenever("WHENEVER NOT FOUND CONTINUE").target is None
    assert parse_whenever("WHENEVER SQLWARNING GO TO W").target == "W"
    assert parse_whenever("WHENEVER SQLERROR DO BREAK").problem


def test_whenever_is_no_boundary_and_later_sql_carries_its_checks_issue_195():
    _, surface = _surface()
    texts = [site.match_text for site in surface.boundary_sites]
    assert not any(text and text.startswith("WHENEVER") for text in texts)
    assert len(surface.whenever_sites) == 3
    by_text = {
        (site.match_text or "").split()[0]: site.whenever_checks
        for site in surface.boundary_sites
    }
    assert by_text["SELECT"] == (("SQLERROR", "SQL-ERR"), ("NOT FOUND", "NOT-FOUND"))
    # WHENEVER SQLERROR CONTINUE switched the SQLERROR check off.
    assert by_text["UPDATE"] == (("NOT FOUND", "NOT-FOUND"),)


def test_splice_replaces_whenever_and_follows_the_dispatch_with_its_go_to_issue_195():
    ast, surface = _surface()
    case = MockTestCase(
        name="c",
        mocks=[MockDirective(MockCategory.SQL, "SELECT", ["MOVE -911 TO SQLCODE"])],
        perform_target="GET-NAME",
    )
    suite = MockTestSuite(name="S", test_cases=[case])
    lines = normalize_fixed_format(SOURCE.splitlines()).splitlines()
    annotate_nested_sites(surface, collect_scope_map(ast, lines), lines)
    spliced = [
        line.strip()
        for line in splice_program(
            lines, collect_boundaries(ast), surface, suite, TallyRegistry(suite)
        )
    ]
    live = [line for line in spliced if not line.startswith("*")]
    assert not any("WHENEVER" in line for line in live)
    end = live.index("END-EVALUATE")
    assert live[end + 1 : end + 7] == [
        "IF SQLCODE < 0",
        "GO TO SQL-ERR",
        "END-IF",
        "IF SQLCODE = 100",
        "GO TO NOT-FOUND",
        "END-IF",
    ]


def test_lint_needs_no_whenever_mock_issue_195(tmp_path, capsys):
    cbl, cut = _write(tmp_path)
    assert main(["lint", str(cbl), "--cut", str(cut)]) == 0, capsys.readouterr().out


def test_handler_reached_only_through_whenever_must_be_mocked_issue_195(
    tmp_path, capsys
):
    """SQL-ERR's ROLLBACK is reachable only through the WHENEVER GO TO:
    the reachability walk follows it like a written GO TO."""
    cbl, cut = _write(
        tmp_path,
        cut=CUT.replace(
            '    MOCK SQL "ROLLBACK"\n        MOVE 0 TO SQLCODE\n    END-MOCK\n', ""
        ),
    )
    assert main(["lint", str(cbl), "--cut", str(cut)]) == 1
    out = capsys.readouterr().out
    assert "UNMOCKED_SQL" in out and "ROLLBACK" in out


def test_a_whenever_mock_is_refused_with_the_reason_issue_195(tmp_path, capsys):
    cbl, cut = _write(
        tmp_path,
        cut=CUT.replace(
            '    MOCK SQL "SELECT"\n',
            '    MOCK SQL "WHENEVER"\n        MOVE 0 TO SQLCODE\n    END-MOCK\n'
            '    MOCK SQL "SELECT"\n',
        ),
    )
    assert main(["lint", str(cbl), "--cut", str(cut)]) == 1
    out = capsys.readouterr().out
    assert "UNMATCHED_MOCK" in out and "precompiler declaration" in out


def test_an_unreadable_whenever_is_refused_issue_195(tmp_path, capsys):
    cbl, cut = _write(
        tmp_path,
        source=SOURCE.replace(
            "WHENEVER NOT FOUND GO TO NOT-FOUND", "WHENEVER NOT FOUND DO BREAK"
        ),
    )
    assert main(["lint", str(cbl), "--cut", str(cut)]) == 1
    assert "UNSUPPORTED_SQL_WHENEVER" in capsys.readouterr().out


def test_generate_scaffolds_no_whenever_mock_issue_195(tmp_path, capsys):
    cbl, _ = _write(tmp_path)
    out_cut = tmp_path / "gen.cut"
    assert main(["generate", str(cbl), "--per-paragraph", "-o", str(out_cut)]) == 0
    assert "WHENEVER" not in out_cut.read_text()


def test_colon_label_as_cobol_parser_renders_it() -> None:
    """#490: ``GO TO :ERR-PARA`` reaches the regex as ``GO TO:ERR-PARA``."""
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WCOLON.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL WHENEVER SQLERROR GO TO :ERR-PARA END-EXEC
           GOBACK.
       ERR-PARA.
           GOBACK.
"""
    ast = parse(src, recovery=FAIL_FAST).ast
    texts = [
        s.sql_text
        for s in ast.get_all_statements()
        if getattr(s, "sql_text", "").upper().startswith("WHENEVER")
    ]
    assert texts, "no WHENEVER statement parsed"
    parsed = parse_whenever(texts[0])
    assert parsed.problem is None
    assert parsed.target == "ERR-PARA"
    assert parse_whenever("WHENEVER SQLERROR GO TOERR").problem


# Issue #244: an emulated `EXEC SQL WHENEVER ... GO TO` handler is a GO TO
# target only for a test case whose SQL mocks can make the WHENEVER fire
# (option B). A success-path case is no longer refused for the handler's
# GOBACK, and is not asked to mock the handler's own boundaries; a case that
# can fire it GOBACKs to the test from the driver's call frame (2026-11-03).

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-BAL     PIC S9(7)V99 COMP-3 VALUE 0.
       01  WS-ID      PIC X(8) VALUE SPACES.
       01  WS-STATUS  PIC X(2) VALUE SPACES.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       0000-MAIN.
           EXEC SQL WHENEVER SQLERROR GO TO 9900-SQL-ERROR END-EXEC
           PERFORM 1000-UPDATE
           EXEC SQL COMMIT END-EXEC
           GOBACK.
       1000-UPDATE.
           EXEC SQL UPDATE ACCT SET BAL = :WS-BAL
                WHERE ID = :WS-ID
           END-EXEC
           MOVE "OK" TO WS-STATUS.
       9900-SQL-ERROR.
           EXEC SQL ROLLBACK END-EXEC
           MOVE 12 TO RETURN-CODE
           GOBACK.
"""

SUCCESS = """\
TESTSUITE "w"
TESTCASE "update ok"
    MOCK SQL "UPDATE ACCT"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM 1000-UPDATE
    EXPECT WS-STATUS TO BE "OK"
"""

FAILURE = """\
TESTSUITE "w"
TESTCASE "update fails"
    MOCK SQL "UPDATE ACCT"
        MOVE -803 TO SQLCODE
    END-MOCK
    MOCK SQL "ROLLBACK"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM 1000-UPDATE
    EXPECT RETURN-CODE TO BE 12
"""


def _check(tmp_path: Path, cut: str):
    program = tmp_path / "SQLW.cbl"
    program.write_text(PROGRAM)
    cut_path = tmp_path / "SQLW.cut"
    cut_path.write_text(cut)
    return run_static_checks(program, cut_path, None)


def _sql(body: list[str] | None = None, rows=None) -> MockDirective:
    return MockDirective(MockCategory.SQL, "X", body_lines=body or [], rows=rows)


def test_success_path_case_is_not_refused_issue_244(tmp_path) -> None:
    assert _check(tmp_path, SUCCESS).problems == []


def test_a_case_that_can_fire_the_whenever_goes_back_to_the_test_issue_244(
    tmp_path,
) -> None:
    """The handler's GOBACK, entered by the WHENEVER's GO TO, cannot end
    the case with EXIT PARAGRAPH; it GOBACKs to the test from the driver's
    call frame instead (2026-11-03), so the case is no longer refused."""
    assert _check(tmp_path, FAILURE).problems == []


def test_whenever_can_fire_is_fail_closed_issue_244() -> None:
    program = parse(PROGRAM, recovery=FAIL_FAST).ast
    quiet = [_sql(["MOVE 0 TO SQLCODE", "MOVE 5 TO WS-BAL"])]
    assert not whenever_can_fire(program, quiet)
    for body in (
        ["MOVE -803 TO SQLCODE"],
        [],  # SQLCODE left as it was
        ["MOVE WS-CODE TO SQLCODE"],
        ["IF WS-ID = SPACES", "MOVE 0 TO SQLCODE", "END-IF"],
        ["MOVE 0 TO SQLCODE", "ADD -1 TO SQLCODE"],
    ):
        assert whenever_can_fire(program, [_sql(body)]), body
    assert not whenever_can_fire(program, [_sql(rows=[[("WS-BAL", "1")]])])
    assert whenever_can_fire(program, [_sql(rows=[[("SQLCODE", "-911")]])])
    not_found = parse(
        PROGRAM.replace("SQLERROR", "NOT FOUND", 1), recovery=FAIL_FAST
    ).ast
    assert whenever_can_fire(not_found, [_sql(rows=[[("WS-BAL", "1")]])])
    assert whenever_can_fire(not_found, [_sql(["MOVE 100 TO SQLCODE"])])


def test_generate_leaves_the_handler_out_of_a_success_path_case_issue_244(
    tmp_path,
) -> None:
    for extra in ([], ["--per-paragraph"]):
        program = tmp_path / "SQLW.cbl"
        program.write_text(PROGRAM)
        out = tmp_path / "GEN.cut"
        args = ["generate", str(program), "-o", str(out), "--force", "--seed", "1"]
        assert main(args + extra) == 0
        text = out.read_text()
        assert 'MOCK SQL "UPDATE' in text
        if not extra:
            assert "ROLLBACK" not in text
        else:
            # Only the case that PERFORMs the handler itself mocks it.
            assert text.count('MOCK SQL "ROLLBACK"') == 1
        assert run_static_checks(program, out, None).problems == []


# Issue #267: a PROCEDURE DIVISION EXEC SQL DECLARE ... CURSOR (or
# INCLUDE / BEGIN-END DECLARE SECTION) is a precompiler declaration, not a
# boundary: it needs no mock and is spliced to CONTINUE.

PROGRAM_2 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. DC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-CNT   PIC S9(9) COMP VALUE 0.
       01  WS-MSG   PIC X(3) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST END-EXEC
           EXEC SQL DECLARE C1 CURSOR FOR SELECT NAME FROM CUST
           END-EXEC
           IF SQLCODE NOT = 0
               MOVE "ERR" TO WS-MSG
           ELSE
               MOVE "OK" TO WS-MSG
           END-IF
           GOBACK.
"""

CUT_2 = """TESTSUITE "dc"
TESTCASE "select fails"
    MOCK SQL "SELECT"
        MOVE -911 TO SQLCODE
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-MSG TO BE "ERR"
"""

STALE_CUT = """TESTSUITE "dc"
TESTCASE "select fails"
    MOCK SQL "SELECT"
        MOVE -911 TO SQLCODE
    END-MOCK
    MOCK SQL "DECLARE C1"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-MSG TO BE "ERR"
"""


def _problems(tmp_path, cut):
    program = tmp_path / "DC.cbl"
    program.write_text(PROGRAM_2)
    cut_path = tmp_path / "DC.cut"
    cut_path.write_text(cut)
    return run_static_checks(program, cut_path, None).problems


def test_declarations_are_recognized_issue_267():
    assert is_sql_declaration("DECLARE C1 CURSOR FOR SELECT NAME FROM CUST")
    assert is_sql_declaration("  begin declare section")
    assert is_sql_declaration("INCLUDE SQLCA")
    assert not is_sql_declaration("WHENEVER SQLERROR GO TO X")
    assert not is_sql_declaration("SELECT DECLARED FROM T")


def test_declare_cursor_is_not_a_boundary_issue_267():
    surface = analyze(parse(PROGRAM_2, recovery=FAIL_FAST).ast)
    texts = [site.match_text or "" for site in surface.boundary_sites]
    assert not any("DECLARE" in text for text in texts)
    assert [s.label for s in surface.whenever_sites] == ["SQL DECLARATION"]


def test_unmocked_declare_lints_clean_issue_267(tmp_path):
    assert _problems(tmp_path, CUT_2) == []


def test_a_stale_declare_mock_says_why_it_goes_issue_267(tmp_path):
    problems = _problems(tmp_path, STALE_CUT)
    assert len(problems) == 1
    assert "UNMATCHED_MOCK" in problems[0]
    assert "EXEC SQL declaration" in problems[0]


def test_declare_global_temporary_table_is_executable_sql(tmp_path):
    """Wave 2 bug fix: DECLARE GLOBAL TEMPORARY TABLE is executable SQL (not a
    precompiler declaration), so it stays a SQL boundary, gets WHENEVER checks,
    and is refused with UNTRANSLATABLE_SQL under USE REAL SQL."""
    assert not is_sql_declaration(
        "DECLARE GLOBAL TEMPORARY TABLE SESSION.T1 (ID INTEGER)"
    )
    assert not is_sql_declaration(
        "  declare\n  global\n  temporary\n  table session.t1 (id int)"
    )
    assert is_sql_declaration("DECLARE ACCT TABLE (ID INTEGER)")

    program_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DGTT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL WHENEVER SQLERROR GO TO ERR-PARA END-EXEC.
           EXEC SQL
               DECLARE GLOBAL TEMPORARY TABLE SESSION.T1 (ID INTEGER)
           END-EXEC.
           GOBACK.
       ERR-PARA.
           GOBACK.
"""
    ast = parse(program_src, recovery=FAIL_FAST).ast
    surface = analyze(ast)
    sql_sites = [s for s in surface.boundary_sites if s.category is MockCategory.SQL]
    assert len(sql_sites) == 1
    assert sql_sites[0].match_text.startswith("DECLARE GLOBAL TEMPORARY TABLE")
    assert [s.label for s in surface.whenever_sites] == ["SQL WHENEVER"]
    assert whenever_actions(ast)[id(sql_sites[0].statement)] == (
        ("SQLERROR", "ERR-PARA"),
    )

    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE ACCT (ID INTEGER PRIMARY KEY);\n", encoding="utf-8"
    )
    cbl = tmp_path / "DGTT.cbl"
    cut = tmp_path / "DGTT.cut"
    cbl.write_text(program_src, encoding="utf-8")
    cut.write_text(
        'TESTSUITE "DGTT"\n'
        'TESTCASE "dgtt refused"\n'
        '    USE REAL SQL FROM "schema.sql"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n",
        encoding="utf-8",
    )
    checked = run_static_checks(cbl, cut, None)
    assert any("UNTRANSLATABLE_SQL" in p for p in checked.problems), checked.problems
