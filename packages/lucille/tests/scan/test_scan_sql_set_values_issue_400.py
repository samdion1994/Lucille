"""Issue #400: ``lucille scan`` records the table a ``SET :hv = (SELECT ...)``
or ``VALUES (SELECT ...) INTO :hv`` reads."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.scan.cobol_sql import statement_rows
from lucille.scan.model import READS_TABLE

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


def test_scan_reads_every_table() -> None:
    result = parse_cobol(SOURCE, filename="c.cbl")
    assert result.ast is not None
    reads = sorted(
        row.target_name
        for node in result.ast.find_all_by_type("ExecSQLStatement")
        for row in statement_rows(node, "c.cbl", 1)
        if row.type == READS_TABLE
    )
    assert reads == ["ACCOUNTS", "CUSTOMERS", "ORDERS"]
