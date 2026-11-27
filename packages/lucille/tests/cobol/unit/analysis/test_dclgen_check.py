"""DCLGEN ``DECLARE TABLE`` vs. COBOL host variable type checking.

Each program below is a mismatch a DB2 precompiler accepts and a runtime
quietly acts on -- which is the whole reason the check exists. The tests
assert on ``kind`` and ``severity`` rather than on message wording, so the
messages can be improved without rewriting the suite.
"""

from __future__ import annotations

import pytest

from lucille.cobol import LintAnalyzer
from lucille.cobol.analysis import HostVariableResolver
from lucille.cobol.analysis.dclgen_check import DclgenChecker
from lucille.cobol.models.sql_statements import (
    DeclareTableStatement,
    db2_type_to_cobol_pic,
)
from tests.cobol._builders import FAIL_FAST, parse, program

HEAD = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""

TAIL = """       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT {columns}
                 INTO {hostvars}
                 FROM CUSTOMER
           END-EXEC.
           GOBACK.
"""


def _program(declare: str, structure: str, columns: str, hostvars: str) -> str:
    return HEAD + declare + structure + TAIL.format(columns=columns, hostvars=hostvars)


def _check(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="DCLTEST.cbl")
    assert result.ast is not None
    return DclgenChecker().check(result.ast)


def _kinds(report) -> set[str]:
    return {violation.kind for violation in report.violations}


def _by_kind(report, kind):
    return [v for v in report.violations if v.kind == kind]


ONE_COLUMN = """           EXEC SQL DECLARE CUSTOMER TABLE
               ({column})
           END-EXEC.
"""


def _one(column: str, item: str):
    return _program(
        ONE_COLUMN.format(column=column),
        f"       01  DCLCUSTOMER.\n           05  {item}\n",
        "CUST_VAL",
        ":CUST-VAL",
    )


# ---------------------------------------------------------------------------
# The pairing itself
# ---------------------------------------------------------------------------


def test_an_underscored_column_is_matched_to_its_hyphenated_host_variable():
    """DCLGEN substitutes ``-`` for ``_`` itself; a checker that compared the
    names verbatim would check nothing while looking like it had."""
    report = _check(_one("CUST_VAL CHAR(10) NOT NULL", "CUST-VAL PIC X(10)."))
    assert report.checked == ["CUST-VAL"]
    assert report.unchecked == {}
    assert report.violations == []


def test_a_host_variable_with_no_column_is_reported_as_unchecked():
    report = _check(
        _program(
            ONE_COLUMN.format(column="CUST_VAL CHAR(10) NOT NULL"),
            "       01  WS-OTHER    PIC X(4).\n",
            "CUST_VAL",
            ":WS-OTHER",
        )
    )
    assert report.checked == []
    assert "WS-OTHER" in report.unchecked
    assert "column of this name" in report.unchecked["WS-OTHER"]


def test_a_program_with_no_declare_table_is_unchecked_not_clean():
    source = (
        HEAD
        + "       01  WS-ID   PIC S9(9) COMP.\n"
        + TAIL.format(columns="CUST_ID", hostvars=":WS-ID")
    )
    report = _check(source)
    assert report.violations == []
    assert report.checked == []
    assert report.unchecked["WS-ID"] == "no DECLARE TABLE in this program"


def test_the_declared_tables_are_reported_with_their_column_counts():
    report = _check(_one("CUST_VAL CHAR(10) NOT NULL", "CUST-VAL PIC X(10)."))
    assert report.tables == {"CUSTOMER": 1}


# ---------------------------------------------------------------------------
# The individual checks
# ---------------------------------------------------------------------------


def test_a_short_host_variable_truncates_every_fetch():
    report = _check(_one("CUST_VAL CHAR(30) NOT NULL", "CUST-VAL PIC X(20)."))
    violation = _by_kind(report, "length")[0]
    assert violation.severity == "error"
    assert violation.expected_picture == "X(30)"
    assert violation.actual_picture == "X(20)"
    assert violation.column == "CUST_VAL"
    assert violation.table == "CUSTOMER"


def test_an_over_long_host_variable_only_wastes_space():
    report = _check(_one("CUST_VAL CHAR(10) NOT NULL", "CUST-VAL PIC X(20)."))
    violation = _by_kind(report, "length")[0]
    assert violation.severity == "info"


def test_a_dropped_decimal_place_is_an_error():
    report = _check(
        _one("CUST_VAL DECIMAL(9,2) NOT NULL", "CUST-VAL PIC S9(7)V9 COMP-3.")
    )
    violation = _by_kind(report, "scale")[0]
    assert violation.severity == "error"
    assert violation.expected_picture == "S9(7)V9(2)"


def test_too_few_integer_digits_is_an_error():
    report = _check(
        _one("CUST_VAL DECIMAL(9,2) NOT NULL", "CUST-VAL PIC S9(4)V99 COMP-3.")
    )
    violation = _by_kind(report, "precision")[0]
    assert violation.severity == "error"
    assert "overflow" in violation.message


def test_a_character_column_bound_to_a_numeric_item_is_an_error():
    report = _check(_one("CUST_VAL CHAR(6) NOT NULL", "CUST-VAL PIC 9(6)."))
    violation = _by_kind(report, "category")[0]
    assert violation.severity == "error"
    # Every later check would be comparing digits with characters, so the
    # category finding stands alone rather than dragging four more with it.
    assert _kinds(report) == {"category"}


def test_a_numeric_column_bound_to_an_alphanumeric_item_is_an_error():
    report = _check(_one("CUST_VAL DECIMAL(7,2) NOT NULL", "CUST-VAL PIC X(10)."))
    assert _kinds(report) == {"category"}
    assert report.violations[0].severity == "error"


def test_a_display_item_for_a_packed_column_is_a_usage_warning():
    report = _check(_one("CUST_VAL DECIMAL(7,2) NOT NULL", "CUST-VAL PIC S9(5)V99."))
    violation = _by_kind(report, "usage")[0]
    assert violation.severity == "warning"
    assert violation.expected_usage == "COMP-3"
    assert violation.actual_usage == "DISPLAY"


def test_an_unsigned_host_variable_loses_the_sign():
    report = _check(
        _one("CUST_VAL DECIMAL(7,2) NOT NULL", "CUST-VAL PIC 9(5)V99 COMP-3.")
    )
    violation = _by_kind(report, "sign")[0]
    assert violation.severity == "warning"


def test_a_nullable_column_with_no_indicator_is_a_warning():
    report = _check(_one("CUST_VAL CHAR(10)", "CUST-VAL PIC X(10)."))
    violation = _by_kind(report, "null-indicator")[0]
    assert violation.severity == "warning"
    assert "-305" in violation.message


def test_an_indicator_variable_silences_the_nullable_warning():
    source = _program(
        ONE_COLUMN.format(column="CUST_VAL CHAR(10)"),
        "       01  CUST-VAL    PIC X(10).\n       01  IND-VAL  PIC S9(4) COMP.\n",
        "CUST_VAL",
        ":CUST-VAL:IND-VAL",
    )
    report = _check(source)
    assert _by_kind(report, "null-indicator") == []


def test_the_indicator_keyword_form_is_recognised_too():
    source = _program(
        ONE_COLUMN.format(column="CUST_VAL CHAR(10)"),
        "       01  CUST-VAL    PIC X(10).\n       01  IND-VAL  PIC S9(4) COMP.\n",
        "CUST_VAL",
        ":CUST-VAL INDICATOR :IND-VAL",
    )
    report = _check(source)
    assert _by_kind(report, "null-indicator") == []


@pytest.mark.parametrize(
    "hostvars", [":CUST-VAL:IND-VAL", ":CUST-VAL INDICATOR :IND-VAL"]
)
def test_an_indicator_variable_is_not_an_unchecked_host_variable(hostvars):
    """An indicator binds to no column; it used to be reported as unchecked
    ("no DECLARE TABLE declares a column of this name")."""
    source = _program(
        ONE_COLUMN.format(column="CUST_VAL CHAR(10)"),
        "       01  CUST-VAL    PIC X(10).\n       01  IND-VAL  PIC S9(4) COMP.\n",
        "CUST_VAL",
        hostvars,
    )
    report = _check(source)
    assert report.checked == ["CUST-VAL"]
    assert report.unchecked == {}


@pytest.mark.parametrize(
    "hostvars",
    [":DCLCUSTOMER.CUST-VAL:IND-VAL", ":DCLCUSTOMER.CUST-VAL INDICATOR :IND-VAL"],
)
def test_a_structure_qualified_host_variable_is_checked(hostvars):
    """``:DCLCUSTOMER.CUST-VAL`` is CUST-VAL OF DCLCUSTOMER. The SQL model
    used to report the structure (DCLCUSTOMER) as the host variable and the
    indicator as a second one, so neither was checked and both were filed as
    unchecked."""
    source = _program(
        ONE_COLUMN.format(column="CUST_VAL CHAR(10)"),
        "       01  DCLCUSTOMER.\n           05  CUST-VAL    PIC X(10).\n"
        "       01  IND-VAL  PIC S9(4) COMP.\n",
        "CUST_VAL",
        hostvars,
    )
    report = _check(source)
    assert report.checked == ["CUST-VAL"]
    assert report.unchecked == {}
    assert _by_kind(report, "null-indicator") == []


def test_a_not_null_column_never_asks_for_an_indicator():
    report = _check(_one("CUST_VAL CHAR(10) NOT NULL", "CUST-VAL PIC X(10)."))
    assert report.violations == []


# ---------------------------------------------------------------------------
# What it declines to check
# ---------------------------------------------------------------------------


def test_a_varchar_column_is_declined_rather_than_compared_wrongly():
    """VARCHAR binds to a group (a length halfword plus the text), so a
    comparison against one elementary PICTURE compares the wrong things."""
    report = _check(_one("CUST_VAL VARCHAR(40) NOT NULL", "CUST-VAL PIC X(40)."))
    assert report.violations == []
    assert "group item" in report.unchecked["CUST-VAL"]


def test_a_type_with_no_cobol_picture_is_declined():
    report = _check(_one("CUST_VAL BLOB NOT NULL", "CUST-VAL PIC X(40)."))
    assert report.violations == []
    assert "CUST-VAL" in report.unchecked


# ---------------------------------------------------------------------------
# Report shape
# ---------------------------------------------------------------------------


def test_violations_come_back_in_source_order():
    declare = """           EXEC SQL DECLARE CUSTOMER TABLE
               (CUST_A CHAR(30) NOT NULL,
                CUST_B CHAR(30) NOT NULL)
           END-EXEC.
"""
    structure = (
        "       01  DCLCUSTOMER.\n"
        "           05  CUST-A     PIC X(10).\n"
        "           05  CUST-B     PIC X(10).\n"
    )
    report = _check(_program(declare, structure, "CUST_A, CUST_B", ":CUST-A, :CUST-B"))
    assert [v.host_variable for v in report.violations] == ["CUST-A", "CUST-B"]
    lines = [v.location.line for v in report.violations]
    assert lines == sorted(lines)


def test_worst_severity_and_to_dict():
    report = _check(_one("CUST_VAL CHAR(30) NOT NULL", "CUST-VAL PIC X(20)."))
    assert report.has_violations
    assert report.worst_severity() == "error"
    data = report.to_dict()
    assert data["violation_count"] == 1
    assert data["checked_count"] == 1
    assert data["worst_severity"] == "error"
    assert data["violations"][0]["kind"] == "length"
    assert data["violations"][0]["location"]["line"] > 0


def test_a_clean_report_has_no_worst_severity():
    report = _check(_one("CUST_VAL CHAR(10) NOT NULL", "CUST-VAL PIC X(10)."))
    assert report.worst_severity() is None
    assert not report.has_violations


def test_a_column_declared_by_two_tables_is_reported_as_ambiguous():
    declare = """           EXEC SQL DECLARE CUSTOMER TABLE
               (CUST_VAL CHAR(10) NOT NULL)
           END-EXEC.
           EXEC SQL DECLARE ARCHIVE TABLE
               (CUST_VAL CHAR(30) NOT NULL)
           END-EXEC.
"""
    report = _check(
        _program(
            declare,
            "       01  CUST-VAL    PIC X(10).\n",
            "CUST_VAL",
            ":CUST-VAL",
        )
    )
    assert report.ambiguous_columns["CUST-VAL"] == ["ARCHIVE", "CUSTOMER"]
    # The first declaration wins, so the 10-character column is the one used.
    assert report.violations == []


@pytest.mark.parametrize(
    ("db2_type", "picture", "usage"),
    [
        ("SMALLINT", "S9(4)", "COMP"),
        ("INTEGER", "S9(9)", "COMP"),
        ("BIGINT", "S9(18)", "COMP"),
        ("DECIMAL(7,2)", "S9(5)V99", "COMP-3"),
        ("CHAR(12)", "X(12)", "DISPLAY"),
        ("DATE", "X(10)", "DISPLAY"),
        ("TIMESTAMP", "X(26)", "DISPLAY"),
    ],
)
def test_what_dclgen_itself_would_generate_is_always_clean(db2_type, picture, usage):
    """The mapping and the check come from the same functions, so what DCLGEN
    would have written must never be reported as wrong."""
    clause = "" if usage == "DISPLAY" else f" {usage}"
    report = _check(
        _one(f"CUST_VAL {db2_type} NOT NULL", f"CUST-VAL PIC {picture}{clause}.")
    )
    assert report.violations == [], [v.message for v in report.violations]


@pytest.mark.parametrize(
    ("db2_type", "picture"),
    [("SMALLINT", "S9(4)"), ("INTEGER", "S9(9)"), ("BIGINT", "S9(18)")],
)
@pytest.mark.parametrize("usage", ["COMP-5", "COMPUTATIONAL-5"])
def test_a_comp5_integer_host_variable_is_not_a_usage_warning(db2_type, picture, usage):
    """Regression for #259: on z/OS ``COMP-5`` is a big-endian binary integer,
    byte for byte the storage of ``COMP``, and is IBM's recommended spelling
    for an integer host variable -- DB2 converts nothing."""
    report = _check(
        _one(f"CUST_VAL {db2_type} NOT NULL", f"CUST-VAL PIC {picture} {usage}.")
    )
    assert _by_kind(report, "usage") == []
    assert report.violations == [], [v.message for v in report.violations]


def test_the_issue_259_program_reports_no_violation():
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCL1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE CUST TABLE
           ( CUST_ID     INTEGER NOT NULL,
             CNT         SMALLINT NOT NULL
           ) END-EXEC.
       01 DCLCUST.
          10 CUST-ID      PIC S9(9) USAGE COMP-5.
          10 CNT          PIC S9(4) USAGE BINARY.
       PROCEDURE DIVISION.
           EXEC SQL SELECT CUST_ID, CNT INTO :CUST-ID, :CNT
                FROM CUST END-EXEC
           STOP RUN.
"""
    report = _check(source)
    assert sorted(report.checked) == ["CNT", "CUST-ID"]
    assert report.violations == [], [v.message for v in report.violations]


# #863: two DCLGEN structures that both declare CUST-NAME.
TWO_STRUCTURES = (
    HEAD
    + """           EXEC SQL DECLARE CUST TABLE
             ( CUST_NAME   CHAR(30) NOT NULL )
           END-EXEC.
           EXEC SQL DECLARE EMP TABLE
             ( CUST_NAME   INTEGER NOT NULL )
           END-EXEC.
       01  DCLCUST.
           05  CUST-NAME   PIC X(30).
       01  DCLEMP.
           05  CUST-NAME   PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
{statements}
           GOBACK.
"""
)

QUALIFIED_SELECTS = """           EXEC SQL
             SELECT CUST_NAME INTO :DCLEMP.CUST-NAME FROM EMP
           END-EXEC
           EXEC SQL
             SELECT CUST_NAME INTO :DCLCUST.CUST-NAME FROM CUST
           END-EXEC"""


class TestQualifiedHostVariables:
    def test_each_qualified_item_is_resolved_on_its_own(self):
        from lucille.cobol.analysis.host_var_resolver import HostVariableResolver

        source = TWO_STRUCTURES.format(statements=QUALIFIED_SELECTS)
        ast = parse(source, recovery=FAIL_FAST, filename="DCLTEST.cbl").ast
        resolved = HostVariableResolver().resolve(ast).resolved
        pictures = sorted(
            (info.picture, info.usage.upper()) for info in resolved.values()
        )
        assert pictures == [("S9(9)", "COMP"), ("X(30)", "DISPLAY")]
        assert all(len(info.sql_statements) == 1 for info in resolved.values())

    def test_two_correct_qualified_bindings_raise_no_violation(self):
        report = _check(TWO_STRUCTURES.format(statements=QUALIFIED_SELECTS))
        assert report.violations == []
        assert len(report.checked) == 2

    def test_unqualified_use_of_a_twice_declared_name_is_unchecked(self):
        source = TWO_STRUCTURES.format(
            statements="""           EXEC SQL
             SELECT CUST_NAME INTO :CUST-NAME FROM CUST
           END-EXEC"""
        )
        report = _check(source)
        assert report.violations == []
        assert "ambiguous" in report.unchecked["CUST-NAME"]


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program_2(procedure: str, working_storage: str = "", head: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        f"{head}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# DclgenChecker / DECLARE TABLE columns
# ---------------------------------------------------------------------------


def _dclgen(columns: str, items: str, host_vars: str, selected: str):
    ast = _parse(
        _program_2(
            "       P1.\n"
            f"           EXEC SQL SELECT {selected} INTO {host_vars}\n"
            "             FROM T END-EXEC\n"
            "           STOP RUN.\n",
            "           EXEC SQL DECLARE T TABLE\n"
            f"           ( {columns}\n"
            "           ) END-EXEC.\n"
            f"{items}",
        )
    )
    return DclgenChecker().check(ast)


def test_dclgen_usage_synonyms_are_not_mismatches():
    report = _dclgen(
        "A DECIMAL(7, 2) NOT NULL,\n"
        "             B SMALLINT NOT NULL,\n"
        "             C INTEGER NOT NULL,\n"
        "             D DOUBLE NOT NULL",
        "       01 A PIC S9(5)V9(2) PACKED-DECIMAL.\n"
        "       01 B PIC S9(4) BINARY.\n"
        "       01 C PIC S9(9) COMPUTATIONAL-4.\n"
        "       01 D COMPUTATIONAL-2.\n",
        ":A, :B, :C, :D",
        "A, B, C, D",
    )
    assert report.checked == ["A", "B", "C", "D"]
    assert report.violations == []


def test_dclgen_not_null_after_type_words_is_not_nullable():
    report = _dclgen(
        "E CHAR(8) FOR BIT DATA NOT NULL,\n"
        "             F CHAR(4) CCSID EBCDIC NOT NULL",
        "       01 E PIC X(8).\n       01 F PIC X(4).\n",
        ":E, :F",
        "E, F",
    )
    assert report.checked == ["E", "F"]
    assert report.violations == []


def _program_3(ws: str, proc: str) -> str:
    return program(
        program_id="R12SQL",
        working_storage=f"{ws}\n",
        procedure=f"{proc}\n           GOBACK.\n",
    )


def _parse_2(ws: str, proc: str):  # type: ignore[no-untyped-def]
    result = parse(_program_3(ws, proc), recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _columns(ast):  # type: ignore[no-untyped-def]
    return {
        column.name: column
        for stmt in ast.get_all_statements()
        if isinstance(stmt, DeclareTableStatement)
        for column in stmt.columns
    }


def test_declare_table_float_precision_decides_usage() -> None:
    ast = _parse_2(
        "       01 FA COMP-2.\n       01 FB COMP-1.\n       01 FC COMP-2.",
        "           EXEC SQL DECLARE T1 TABLE\n"
        "             ( FA FLOAT NOT NULL,\n"
        "               FB FLOAT(21) NOT NULL,\n"
        "               FC FLOAT(53) NOT NULL ) END-EXEC.\n"
        "           EXEC SQL SELECT FA, FB, FC INTO :FA, :FB, :FC\n"
        "             FROM T1 END-EXEC.",
    )
    columns = _columns(ast)
    assert columns["FA"].cobol_usage == "COMP-2"
    assert columns["FB"].cobol_usage == "COMP-1"
    assert columns["FC"].cobol_usage == "COMP-2"
    report = DclgenChecker().check(ast)
    assert sorted(report.checked) == ["FA", "FB", "FC"]
    assert report.violations == []


# ---------------------------------------------------------------------------
# DB2 TIMESTAMP(p) / bare DECIMAL
# ---------------------------------------------------------------------------


def test_timestamp_precision_is_not_a_length() -> None:
    ast = _parse_2(
        "       01 TS-A PIC X(26).\n       01 TS-B PIC X(26).",
        "           EXEC SQL DECLARE T1 TABLE\n"
        "             ( TS_A TIMESTAMP(6) NOT NULL,\n"
        "               TS_B TIMESTAMP(12) NOT NULL ) END-EXEC.\n"
        "           EXEC SQL SELECT TS_A, TS_B INTO :TS-A, :TS-B\n"
        "             FROM T1 END-EXEC.",
    )
    columns = _columns(ast)
    assert columns["TS_A"].length == 26
    assert columns["TS_B"].cobol_picture == "X(32)"
    report = DclgenChecker().check(ast)
    # TS-A matches exactly; TS-B is 6 characters short and truncates.
    assert [(v.host_variable, v.kind, v.severity) for v in report.violations] == [
        ("TS-B", "length", "error")
    ]


def test_bare_decimal_is_decimal_5_0() -> None:
    assert db2_type_to_cobol_pic("DECIMAL") == "S9(5)"
    ast = _parse_2(
        "       01 AMT PIC S9(5) COMP-3.",
        "           EXEC SQL DECLARE T1 TABLE\n"
        "             ( AMT DECIMAL NOT NULL ) END-EXEC.\n"
        "           EXEC SQL SELECT AMT INTO :AMT FROM T1 END-EXEC.",
    )
    report = DclgenChecker().check(ast)
    assert report.checked == ["AMT"]
    assert report.violations == []


# ---------------------------------------------------------------------------
# host_var_resolver: :STRUCT.NAME binds to the NAME under STRUCT
# ---------------------------------------------------------------------------


def test_qualified_host_variable_binds_to_its_structure() -> None:
    ast = _parse_2(
        "       01 WS-OLD.\n"
        "          05 SALARY PIC X(10).\n"
        "       01 DCLEMP.\n"
        "          05 SALARY PIC S9(7)V99 COMP-3.",
        "           EXEC SQL SELECT SALARY INTO :DCLEMP.SALARY\n"
        "             FROM EMP END-EXEC.",
    )
    info = HostVariableResolver().resolve(ast).resolved["SALARY"]
    assert info.picture == "S9(7)V99"
    assert info.usage == "COMP-3"


# Regression tests for issue #530: null-indicator only for output host variables.
#
# SQLCODE -305 happens only when DB2 returns a NULL into an *output* host
# variable. ``dclgen-check`` (and ``lint``) warned on every host variable
# bound to a nullable column with no indicator, including pure inputs
# (INSERT VALUES, UPDATE SET, WHERE), where the missing indicator only means
# the program cannot write NULL.

_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE CUST TABLE
             ( CUST_ID     CHAR(6) NOT NULL,
               BAL         DECIMAL(9,2),
               UPD_TS      TIMESTAMP,
               MEMO        CHAR(10),
               CODE        CHAR(2),
               FLAG        CHAR(1),
               AMT         DECIMAL(9,2)
             ) END-EXEC.
       01 CUST-ID PIC X(6).
       01 BAL PIC S9(7)V99 COMP-3.
       01 UPD-TS PIC X(26).
       01 MEMO PIC X(10).
       01 CODE PIC X(2).
       01 FLAG PIC X(1).
       01 AMT PIC S9(7)V99 COMP-3.
       01 AMT-IND PIC S9(4) COMP.
       PROCEDURE DIVISION.
           EXEC SQL
             INSERT INTO CUST (CUST_ID, BAL, UPD_TS)
               VALUES (:CUST-ID, :BAL, :UPD-TS)
           END-EXEC
           EXEC SQL
             UPDATE CUST SET BAL = :BAL WHERE CUST_ID = :CUST-ID
           END-EXEC
           EXEC SQL
             SELECT MEMO, AMT INTO :MEMO, :AMT:AMT-IND
               FROM CUST WHERE CUST_ID = :CUST-ID
           END-EXEC
           EXEC SQL SET :CODE = CURRENT SQLID END-EXEC
           EXEC SQL CALL MYPROC (:FLAG) END-EXEC
           GOBACK.
"""


def _report():
    result = parse(_SOURCE, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast, DclgenChecker().check(result.ast)


def _null_indicator_findings(report) -> set[str]:
    return {v.host_variable for v in report.violations if v.kind == "null-indicator"}


def test_inputs_need_no_indicator_issue_530():
    _, report = _report()
    flagged = _null_indicator_findings(report)
    assert "BAL" not in flagged
    assert "UPD-TS" not in flagged


def test_outputs_without_indicator_still_warn_issue_530():
    _, report = _report()
    # SELECT INTO and SET :hv = are outputs; AMT has its indicator.
    assert _null_indicator_findings(report) == {"MEMO", "CODE"}


def test_unknown_direction_is_reported_unchecked_issue_530():
    _, report = _report()
    assert "FLAG" not in _null_indicator_findings(report)
    assert "FLAG" in report.unchecked
    assert "direction" in report.unchecked["FLAG"]


def test_lint_follows_issue_530():
    ast, _ = _report()
    lint = LintAnalyzer(["dclgen-check"]).analyze(ast)
    flagged = {f.symbol for f in lint.findings if "SQLCODE -305" in f.message}
    assert flagged == {"MEMO", "CODE"}


# Regression tests for issue #572: HostVariableResolver and DCLGEN names.
#
# DECLARE TABLE columns were indexed by their raw names (``CUST_ID``) and host
# variables looked up by theirs (``CUST-ID``), so only a column with no
# underscore ever matched: ``db2_column`` was ``None`` for almost every real
# DCLGEN host variable, and a host variable with no DATA DIVISION item was
# unresolved even when a column described it.

_DECLARE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HV572.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE CUST TABLE
             ( CUST_ID    INTEGER NOT NULL,
               CUST_NAME  VARCHAR(30) NOT NULL,
               BAL        DECIMAL(9,2)
             ) END-EXEC.
"""

_DCLCUST = """\
       01 DCLCUST.
          10 CUST-ID     PIC S9(9) COMP.
          10 CUST-NAME.
             49 CUST-NAME-LEN  PIC S9(4) COMP.
             49 CUST-NAME-TEXT PIC X(30).
          10 BAL         PIC S9(7)V99 COMP-3.
"""

_PROC = """\
       PROCEDURE DIVISION.
           EXEC SQL SELECT CUST_NAME, BAL INTO :CUST-NAME, :BAL
                FROM CUST WHERE CUST_ID = :CUST-ID END-EXEC.
           GOBACK.
"""


def _resolve(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast, HostVariableResolver().resolve(result.ast)


def test_underscored_columns_link_to_hyphenated_host_variables_issue_572():
    _, report = _resolve(_DECLARE + _DCLCUST + _PROC)
    assert report.resolved["CUST-ID"].db2_column.name == "CUST_ID"
    assert report.resolved["CUST-NAME"].db2_column.name == "CUST_NAME"
    assert report.resolved["BAL"].db2_column.name == "BAL"
    assert report.resolved["CUST-ID"].data_item is not None


def test_host_variable_without_data_item_falls_back_to_its_column_issue_572():
    _, report = _resolve(_DECLARE + _PROC)
    assert report.unresolved == set()
    info = report.resolved["CUST-ID"]
    assert info.data_item is None
    assert info.db2_column.name == "CUST_ID"
    assert info.picture == info.db2_column.cobol_picture


def test_dclgen_checker_agrees_with_the_resolver_issue_572():
    ast, report = _resolve(_DECLARE + _DCLCUST + _PROC)
    dclgen = DclgenChecker().check(ast)
    assert "CUST-ID" in dclgen.checked
    for name in dclgen.checked:
        assert report.resolved[name].db2_column is not None
