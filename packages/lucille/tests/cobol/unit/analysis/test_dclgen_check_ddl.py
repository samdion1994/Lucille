"""``DclgenChecker(ddl=...)``: host variables checked against real DB2 DDL.

The DDL replaces each DECLARE TABLE it also defines and adds the tables the
program names in SQL without declaring. A program table name matches a DDL
table by full name, through an alias, or by its unqualified name when that
is unique -- never by guessing between two.
"""

from __future__ import annotations

from lucille.cobol.analysis.dclgen_check import DclgenChecker
from lucille.defs import parse_ddl
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. DDLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
{declare}       01  CUST-ID          PIC X(8).
       01  CUST-NAME        PIC X(30).
       PROCEDURE DIVISION.
           EXEC SQL SELECT CUST_NAME INTO :CUST-NAME
                FROM {table} WHERE CUST_ID = :CUST-ID END-EXEC.
           GOBACK.
"""

DECLARE = """           EXEC SQL DECLARE {table} TABLE
           ( CUST_ID    CHAR(8)  NOT NULL,
             CUST_NAME  CHAR(30) NOT NULL
           ) END-EXEC.
"""


def _check(ddl_text: str, *, table: str = "CUSTOMER", declare: bool = False):
    source = PROGRAM.format(
        declare=DECLARE.format(table=table) if declare else "", table=table
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    return DclgenChecker(ddl=parse_ddl(ddl_text)).check(ast)


def test_an_undeclared_table_is_checked_from_the_ddl():
    report = _check(
        "CREATE TABLE CUSTOMER (CUST_ID CHAR(8) NOT NULL, CUST_NAME CHAR(40));"
    )

    assert report.ddl["tables"] == {"CUSTOMER": "CUSTOMER"}
    assert sorted(report.checked) == ["CUST-ID", "CUST-NAME"]
    kinds = {(v.host_variable, v.kind) for v in report.violations}
    assert ("CUST-NAME", "length") in kinds
    assert ("CUST-NAME", "null-indicator") in kinds


def test_an_unqualified_name_matches_a_unique_qualified_table():
    report = _check("CREATE TABLE PROD.CUSTOMER (CUST_ID CHAR(8), CUST_NAME CHAR(30));")

    assert report.ddl["tables"] == {"CUSTOMER": "PROD.CUSTOMER"}


def test_two_qualified_candidates_are_not_guessed_between():
    report = _check(
        "CREATE TABLE PROD.CUSTOMER (CUST_ID CHAR(8));\n"
        "CREATE TABLE TEST.CUSTOMER (CUST_ID CHAR(9));"
    )

    assert report.ddl["tables"] == {}
    assert "2 DDL tables" in report.ddl["not_in_ddl"]["CUSTOMER"]
    assert report.checked == []


def test_an_alias_is_followed():
    report = _check(
        "CREATE TABLE PROD.CUST_MASTER (CUST_ID CHAR(8), CUST_NAME CHAR(30));\n"
        "CREATE ALIAS CUSTOMER FOR PROD.CUST_MASTER;"
    )

    assert report.ddl["tables"] == {"CUSTOMER": "PROD.CUST_MASTER"}


def test_like_takes_the_other_tables_columns():
    report = _check(
        "CREATE TABLE BASE (CUST_ID CHAR(8), CUST_NAME CHAR(30));\n"
        "CREATE TABLE CUSTOMER LIKE BASE;"
    )
    assert report.ddl["tables"] == {"CUSTOMER": "CUSTOMER"}
    assert "CUST-NAME" in report.checked

    missing = _check("CREATE TABLE CUSTOMER LIKE NOWHERE;")
    assert "LIKE NOWHERE" in missing.ddl["not_in_ddl"]["CUSTOMER"]


def test_a_view_is_said_to_be_one():
    report = _check(
        "CREATE TABLE BASE (CUST_ID CHAR(8));\n"
        "CREATE VIEW CUSTOMER AS SELECT CUST_ID FROM BASE;"
    )

    assert "a view" in report.ddl["not_in_ddl"]["CUSTOMER"]


def test_a_table_the_ddl_lacks_keeps_its_declare_table():
    report = _check("CREATE TABLE OTHER (X CHAR(1));", declare=True)

    assert report.ddl["not_in_ddl"] == {"CUSTOMER": "no CREATE TABLE in the DDL"}
    assert sorted(report.checked) == ["CUST-ID", "CUST-NAME"]
    assert report.violations == []


def test_no_table_anywhere_says_both_were_tried():
    report = _check("CREATE TABLE OTHER (X CHAR(1));")

    assert report.unchecked["CUST-NAME"] == (
        "no DECLARE TABLE in this program, and no DDL table it names"
    )


def test_drift_between_declare_table_and_ddl():
    report = _check(
        "CREATE TABLE CUSTOMER (CUST_ID CHARACTER(8) NOT NULL, "
        "CUST_NAME CHAR(30), CUST_TS TIMESTAMP);",
        declare=True,
    )

    drift = {(d["column"], d["kind"]) for d in report.ddl["drift"]}
    # CHARACTER(8) is CHAR(8): a synonym is no drift.
    assert drift == {
        ("CUST_NAME", "nullable"),
        ("CUST_TS", "missing-in-declare"),
    }


def test_a_column_the_ddl_dropped_is_drift_and_no_longer_resolves():
    report = _check("CREATE TABLE CUSTOMER (CUST_ID CHAR(8) NOT NULL);", declare=True)

    assert {(d["column"], d["kind"]) for d in report.ddl["drift"]} == {
        ("CUST_NAME", "missing-in-ddl")
    }
    assert "CUST-NAME" in report.unchecked


def test_decimal_defaults_are_no_drift():
    source = PROGRAM.format(
        declare="""           EXEC SQL DECLARE CUSTOMER TABLE
           ( CUST_ID    DECIMAL(5, 0) NOT NULL
           ) END-EXEC.
""",
        table="CUSTOMER",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    report = DclgenChecker(
        ddl=parse_ddl("CREATE TABLE CUSTOMER (CUST_ID DEC NOT NULL);")
    ).check(ast)

    assert report.ddl["drift"] == []


def test_several_ddl_members():
    source = PROGRAM.format(declare="", table="CUSTOMER")
    ast = parse(source, recovery=FAIL_FAST).ast
    report = DclgenChecker(
        ddl=[
            parse_ddl("CREATE TABLE OTHER (X CHAR(1));"),
            parse_ddl("CREATE TABLE CUSTOMER (CUST_ID CHAR(8), CUST_NAME CHAR(30));"),
        ]
    ).check(ast)

    assert report.ddl["tables"] == {"CUSTOMER": "CUSTOMER"}


def test_without_ddl_the_key_is_none():
    source = PROGRAM.format(declare=DECLARE.format(table="CUSTOMER"), table="CUSTOMER")
    report = DclgenChecker().check(parse(source, recovery=FAIL_FAST).ast)

    assert report.ddl is None
    assert report.to_dict()["ddl"] is None


def test_a_declared_table_used_unqualified_is_not_added_twice():
    report = _check(
        "CREATE TABLE BANK.CUSTOMER (CUST_ID CHAR(8) NOT NULL, "
        "CUST_NAME CHAR(30) NOT NULL);",
        table="CUSTOMER",
        declare=False,
    )
    assert report.ddl["tables"] == {"CUSTOMER": "BANK.CUSTOMER"}

    source = PROGRAM.format(
        declare=DECLARE.format(table="BANK.CUSTOMER"), table="CUSTOMER"
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    report = DclgenChecker(
        ddl=parse_ddl(
            "CREATE TABLE BANK.CUSTOMER (CUST_ID CHAR(8) NOT NULL, "
            "CUST_NAME CHAR(30) NOT NULL);"
        )
    ).check(ast)

    assert report.ddl["tables"] == {"BANK.CUSTOMER": "BANK.CUSTOMER"}
    assert report.ambiguous_columns == {}
    assert report.violations == []


def test_identity_and_rowid_columns_are_not_null_like_the_declare_table():
    """#144: DB2 makes these columns NOT NULL without saying so, as DCLGEN's
    DECLARE TABLE does: no drift, and no -305 warning for a missing
    indicator."""
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. IDTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE ORDERS TABLE
             ( ORDER_ID INTEGER NOT NULL,
               ROW_ID   ROWID NOT NULL,
               QTY      DECIMAL(5, 2) NOT NULL
             ) END-EXEC.
       01 ORDER-ID PIC S9(9) COMP.
       01 QTY      PIC S9(3)V99 COMP-3.
       PROCEDURE DIVISION.
           EXEC SQL SELECT ORDER_ID, QTY INTO :ORDER-ID, :QTY
                FROM ORDERS END-EXEC.
           GOBACK.
"""
    ddl = parse_ddl(
        "CREATE TABLE ORDERS\n"
        "  (ORDER_ID INTEGER GENERATED ALWAYS AS IDENTITY,\n"
        "   ROW_ID   ROWID GENERATED ALWAYS,\n"
        "   QTY      DECIMAL(5,2) NOT NULL WITH DEFAULT);"
    )
    report = DclgenChecker(ddl=ddl).check(parse(source, recovery=FAIL_FAST).ast)

    assert report.ddl["tables"] == {"ORDERS": "ORDERS"}
    assert sorted(report.checked) == ["ORDER-ID", "QTY"]
    assert report.violations == []
    assert report.ddl.get("drift", []) == []
