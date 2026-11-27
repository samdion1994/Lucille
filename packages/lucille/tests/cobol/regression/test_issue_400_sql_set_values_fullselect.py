"""Issue #400: Db2's assignment forms with a scalar fullselect,
``SET :hv = (SELECT ... FROM T)`` and ``VALUES (SELECT ... FROM T) INTO :hv``,
read ``T``. The parser left their tables empty, so the CRUD matrix and
``lucille scan`` missed the read (the scan side:
``tests/scan/test_scan_sql_set_values_issue_400.py``)."""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.crud_matrix import CRUDMatrixGenerator
from lucille.cobol.api import sql_fact
from lucille.cobol.models.sql_statements import parse_exec_sql
from lucille.core.location import SourceLocation

TABLES = [
    ("SET :WS-MAX = (SELECT MAX(BAL) FROM ACCOUNTS)", ["ACCOUNTS"]),
    ("VALUES (SELECT COUNT(*) FROM CUSTOMERS) INTO :WS-CNT", ["CUSTOMERS"]),
    (
        "SET :A = (SELECT MAX(X.B) FROM SCH.T1 X JOIN T2 Y ON X.K = Y.K)",
        ["SCH.T1", "T2"],
    ),
    ("SET (:A, :B) = (SELECT MIN(C), MAX(C) FROM T3)", ["T3"]),
    # Unchanged: no fullselect, so no table.
    ("SET :WS-TS = CURRENT TIMESTAMP", []),
    ("SET :WS-Y = EXTRACT(YEAR FROM :WS-DATE)", []),
    ("SET CURRENT SQLID = 'PROD'", []),
    ("VALUES NEXT VALUE FOR ORDER_SEQ INTO :WS-ID", []),
]


@pytest.mark.parametrize(("sql", "tables"), TABLES)
def test_tables(sql: str, tables: list[str]) -> None:
    node = parse_exec_sql(sql, SourceLocation(line=1, column=1))
    assert list(node.tables) == tables


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CRUDT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-MAX PIC S9(9) COMP.
       01 WS-CNT PIC S9(9) COMP.
       PROCEDURE DIVISION.
           EXEC SQL
             SET :WS-MAX = (SELECT MAX(BAL) FROM ACCOUNTS)
           END-EXEC.
           EXEC SQL
             VALUES (SELECT COUNT(*) FROM CUSTOMERS) INTO :WS-CNT
           END-EXEC.
           EXEC SQL
             SELECT COUNT(*) INTO :WS-CNT FROM ORDERS
           END-EXEC.
           GOBACK.
"""


def _ast():
    result = parse_cobol(SOURCE, filename="c.cbl")
    assert result.ast is not None
    return result.ast


def test_io_facts_carry_the_subquery_tables() -> None:
    facts = [sql_fact(n) for n in _ast().find_all_by_type("ExecSQLStatement")]
    assert [(f.verb, f.tables, f.target) for f in facts] == [
        ("SET", ("ACCOUNTS",), None),
        ("VALUES", ("CUSTOMERS",), None),
        ("SELECT", ("ORDERS",), None),
    ]


def test_crud_matrix_reads_every_table() -> None:
    matrix = CRUDMatrixGenerator().analyze(_ast())
    crud = {e.table_name: e.crud.as_string() for e in matrix.table_entries}
    assert crud == {"ACCOUNTS": "-R--", "CUSTOMERS": "-R--", "ORDERS": "-R--"}
