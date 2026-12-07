"""Scan's SQL rows read the write target from lucille.cobol's shared I/O facts."""

from __future__ import annotations

from lucille.cobol.ast import parse_exec_sql
from lucille.core.location import SourceLocation
from lucille.scan.cobol_sql import statement_rows
from lucille.scan.model import READS_TABLE, WRITES_TABLE


def _rows(text: str) -> list[tuple[str, str]]:
    node = parse_exec_sql(text, SourceLocation(line=1, column=1))
    return [(r.type, r.target_name) for r in statement_rows(node, "P", 1)]


def test_a_hyphenated_target_is_written_whole() -> None:
    # The text pattern stops at the hyphen; the parser's target does not.
    assert (WRITES_TABLE, "OLD-TAB") in _rows("DELETE FROM OLD-TAB")
    assert (WRITES_TABLE, "OLD") not in _rows("DELETE FROM OLD-TAB")


def test_a_subquery_table_sharing_the_target_name_is_read() -> None:
    rows = _rows("UPDATE ACCT SET BAL = 0 WHERE ID IN (SELECT ID FROM ARCH.ACCT)")
    assert rows == [(WRITES_TABLE, "ACCT"), (READS_TABLE, "ARCH.ACCT")]


def test_a_final_table_insert_is_written() -> None:
    rows = _rows("SELECT ID FROM FINAL TABLE (INSERT INTO T8 (ID) VALUES (1))")
    assert (WRITES_TABLE, "T8") in rows


def test_a_written_table_carries_the_verb_that_writes_it() -> None:
    def verbs(text: str) -> dict[str, str]:
        node = parse_exec_sql(text, SourceLocation(line=1, column=1))
        return {
            r.target_name: r.detail["write_verb"]
            for r in statement_rows(node, "P", 1)
            if r.type == WRITES_TABLE
        }

    nested = "SELECT 'UPDATE' INTO :X FROM FINAL TABLE (INSERT INTO T8 (ID) VALUES (1))"
    assert verbs(nested) == {"T8": "INSERT"}
    assert verbs("INSERT INTO HIST SELECT * FROM LIVE") == {"HIST": "INSERT"}
    assert verbs("DELETE FROM OLD-TAB") == {"OLD-TAB": "DELETE"}
