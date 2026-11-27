"""Issue #365: a delimited table name the parser leaves out takes nothing with it.

``"ORDER LINES"`` and ``"CUST-HIST"`` are not identifier-shaped, so the parser
leaves them out of ``tables``. What follows them must not take their place: a
correlation name (``T``, ``X``, ``L``, ``H``) is not a table, and a schema in
front of one is not glued to the next keyword (``SCH.WHERE``). A write to such
a name has no target in the I/O facts, whatever the statement reads.
"""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import sql_fact
from lucille.cobol.models.sql_statements import parse_exec_sql
from lucille.core.location import SourceLocation

TABLES = [
    ('MERGE INTO "ORDER LINES" T USING S ON T.A = S.A WHEN MATCHED THEN DELETE', ["S"]),
    ('DELETE FROM SCH."CUST-HIST" WHERE 1 = 1', []),
    ('DELETE FROM "CUST-HIST" X WHERE 1 = 1', []),
    ('UPDATE "ORDER LINES" L SET A = 1', []),
    ('INSERT INTO SCH."ORDER LINES" VALUES (1)', []),
    ('SELECT A INTO :A FROM "ORDER LINES" L, T2', ["T2"]),
    ('SELECT A INTO :A FROM SCH."ORDER LINES" WHERE 1 = 1', []),
    ('SELECT A INTO :A FROM T1 JOIN "CUST-HIST" H ON 1 = 1', ["T1"]),
    ('DECLARE C1 CURSOR FOR SELECT A FROM "ORDER LINES" L, T2', ["T2"]),
    # Unchanged: identifier-shaped delimited names, and a delimited column.
    ('SELECT A INTO :A FROM "PROD"."CUST" C', ["PROD.CUST"]),
    ('SELECT A INTO :A FROM T1 WHERE B = "MY COL"', ["T1"]),
]


def _parse(sql: str):
    return parse_exec_sql(sql, SourceLocation(line=1, column=1))


@pytest.mark.parametrize(("sql", "tables"), TABLES)
def test_tables(sql: str, tables: list[str]) -> None:
    assert list(_parse(sql).tables) == tables


def test_a_delimited_column_stays_out_of_the_select_columns() -> None:
    node = _parse('SELECT "MY COL", B INTO :A, :B FROM T1')
    assert not any("LUCILLE" in str(c).upper() for c in node.select_columns)


_PROGRAM = (
    ">>SOURCE FORMAT FREE\nIDENTIFICATION DIVISION.\nPROGRAM-ID. Q.\n"
    "PROCEDURE DIVISION.\nP1.\nEXEC SQL {sql} END-EXEC\nSTOP RUN.\n"
)


@pytest.mark.parametrize(
    ("sql", "read"),
    [
        (
            'MERGE INTO "ORDER LINES" T USING S ON T.A = S.A WHEN MATCHED THEN DELETE',
            ("S",),
        ),
        ('DELETE FROM SCH."CUST-HIST" WHERE 1 = 1', ()),
        ('UPDATE "ORDER LINES" L SET A = (SELECT MAX(B) FROM T2)', ("T2",)),
    ],
)
def test_write_to_a_left_out_name_has_no_target(
    sql: str, read: tuple[str, ...]
) -> None:
    result = parse_cobol(_PROGRAM.format(sql=sql), filename="Q.cbl")
    (node,) = result.ast.find_all_by_type("ExecSQLStatement")
    fact = sql_fact(node)
    assert fact.target is None
    assert not fact.written
    assert fact.tables == read
