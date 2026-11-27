"""The per-statement I/O facts (``lucille.cobol.api``) that the CRUD matrix,
``lucille scan`` and the MCP CICS file lookup all format."""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol import api, ast, parse_cobol
from lucille.cobol.analysis._files import same_record_area_groups
from lucille.cobol.api import cics_file_fact, file_io_facts, sql_fact, sql_table_name
from lucille.core.location import SourceLocation
from tests.cobol._builders import FAIL_FAST, parse, program


def _program(procedure: str, files: str = "", data: str = "") -> Any:
    source = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. FACTS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
           SELECT OUT-FILE ASSIGN TO OUTDD.
           SELECT WORK-FILE ASSIGN TO WORKDD.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC PIC X(80).
       FD OUT-FILE.
       01 OUT-REC PIC X(80).
       SD WORK-FILE.
       01 WORK-REC PIC X(80).
{files}       WORKING-STORAGE SECTION.
       01 WS-FNAME PIC X(8) VALUE 'ACCTDAT'.
{data}       PROCEDURE DIVISION.
{procedure}           GOBACK.
"""
    result = parse_cobol(source)
    assert result.ast is not None, result.errors
    return result.ast


def _statements(program: Any) -> list[Any]:
    return list(program.get_all_statements())


def _sql(text: str) -> Any:
    return sql_fact(ast.parse_exec_sql(text, SourceLocation(line=1, column=1)))


class TestFileFacts:
    def test_open_gives_one_fact_per_file_under_its_own_mode(self) -> None:
        program = _program("           OPEN INPUT IN-FILE OUTPUT OUT-FILE.\n")
        facts = file_io_facts(_statements(program))
        assert [(f.verb, f.file, f.mode, f.access) for f in facts] == [
            ("OPEN", "IN-FILE", "INPUT", None),
            ("OPEN", "OUT-FILE", "OUTPUT", None),
        ]

    def test_write_names_its_file_through_the_record_map(self) -> None:
        program = _program(
            "           READ IN-FILE.\n"
            "           WRITE OUT-REC.\n"
            "           REWRITE OUT-REC.\n"
            "           CLOSE IN-FILE OUT-FILE.\n"
        )
        facts = file_io_facts(_statements(program), {"OUT-REC": "OUT-FILE"})
        assert [(f.verb, f.file, f.access, f.record) for f in facts] == [
            ("READ", "IN-FILE", "read", None),
            ("WRITE", "OUT-FILE", "create", "OUT-REC"),
            ("REWRITE", "OUT-FILE", "update", "OUT-REC"),
            ("CLOSE", "IN-FILE", None, None),
            ("CLOSE", "OUT-FILE", None, None),
        ]

    def test_a_record_no_fd_owns_leaves_the_file_empty(self) -> None:
        program = _program("           WRITE OUT-REC.\n")
        (fact,) = file_io_facts(_statements(program))
        assert (fact.verb, fact.file, fact.record) == ("WRITE", "", "OUT-REC")

    def test_sort_reads_using_and_writes_giving(self) -> None:
        program = _program(
            "           SORT WORK-FILE ON ASCENDING KEY WORK-REC\n"
            "               USING IN-FILE GIVING OUT-FILE.\n"
        )
        facts = file_io_facts(_statements(program))
        assert [(f.verb, f.file, f.access, f.role) for f in facts] == [
            ("SORT", "IN-FILE", "read", "using"),
            ("SORT", "OUT-FILE", "create", "giving"),
        ]
        assert facts[0].line is not None


class TestSqlFacts:
    def test_a_write_target_is_written_and_a_subquery_table_read(self) -> None:
        fact = _sql("DELETE FROM ORDERS WHERE ID IN (SELECT ID FROM GONE)")
        assert fact.verb == "DELETE"
        assert fact.target == "ORDERS"
        assert fact.tables == ("ORDERS", "GONE")
        assert fact.written == {"ORDERS"}

    def test_an_insert_select_reads_its_source(self) -> None:
        fact = _sql("INSERT INTO HIST SELECT * FROM LIVE")
        assert fact.written == {"HIST"}
        assert "LIVE" in fact.tables

    def test_names_are_compared_unquoted_and_upper_case(self) -> None:
        assert sql_table_name('"my" . t1') == "MY.T1"
        fact = _sql('UPDATE "SCH"."ACCT" SET BAL = 0')
        assert fact.written == {"SCH.ACCT"}

    def test_a_final_table_insert_is_a_data_change(self) -> None:
        fact = _sql("SELECT ID FROM FINAL TABLE (INSERT INTO T8 (ID) VALUES (1))")
        assert fact.verb == "SELECT"
        assert fact.target is None
        assert fact.data_changes == (("INSERT", "T8"),)
        assert fact.written == {"T8"}

    def test_merge_actions(self) -> None:
        fact = _sql(
            "MERGE INTO T USING S ON T.K = S.K "
            "WHEN MATCHED THEN UPDATE SET T.V = S.V "
            "WHEN NOT MATCHED THEN INSERT (K, V) VALUES (S.K, S.V)"
        )
        assert fact.written == {"T"}
        assert fact.merge_actions == {"UPDATE", "INSERT"}

    def test_cursor_host_variables_and_into(self) -> None:
        fact = _sql("SELECT NAME INTO :WS-NAME FROM CUST WHERE ID = :WS-ID")
        assert fact.into
        assert "WS-NAME" in fact.host_variables
        assert _sql("FETCH C1 INTO :WS-NAME").cursor == "C1"

    def test_verbs_the_parser_does_not_class(self) -> None:
        assert _sql("EXECUTE IMMEDIATE :STMT").verb == "EXECUTE IMMEDIATE"
        assert _sql("COMMIT").verb == "COMMIT"

    def test_sql_facts_takes_only_exec_sql_nodes(self) -> None:
        from lucille.cobol.analysis.io_facts import sql_facts

        node = ast.parse_exec_sql("SELECT A FROM T", SourceLocation(line=3, column=1))
        (fact,) = sql_facts([object(), node])
        assert fact.line == 3


class TestCicsFileFacts:
    def _cics(self, command: str) -> Any:
        program = _program(
            f"           EXEC CICS {command} END-EXEC.\n",
            data="       01 WS-REC PIC X(80).\n",
        )
        facts = [cics_file_fact(s) for s in _statements(program)]
        return next(f for f in facts if f is not None) if any(facts) else None

    def test_a_literal_file(self) -> None:
        fact = self._cics("READ FILE('ACCTDAT') INTO(WS-REC) RIDFLD(WS-FNAME)")
        assert (fact.command, fact.option, fact.literal) == ("READ", "FILE", True)
        assert (fact.file, fact.access) == ("ACCTDAT", "read")

    def test_a_file_named_through_a_data_item(self) -> None:
        fact = self._cics("WRITE DATASET(WS-FNAME) FROM(WS-REC) RIDFLD(WS-FNAME)")
        assert (fact.option, fact.literal, fact.file) == ("DATASET", False, "")
        assert fact.value.upper() == "WS-FNAME"
        assert fact.access == "create"

    def test_resetbr_touches_no_record(self) -> None:
        fact = self._cics("RESETBR FILE('ACCTDAT') RIDFLD(WS-FNAME)")
        assert fact.access is None

    def test_a_command_without_a_file_gives_no_fact(self) -> None:
        assert self._cics("RETURN") is None
        assert cics_file_fact(object()) is None

    def test_the_facts_are_public(self) -> None:
        for name in ("FileIOFact", "SqlFact", "CicsFileFact", "cics_file_facts"):
            assert name in api.__all__


class TestCrudMatrixOnTheFacts:
    """Review cases where the shared facts must keep the CRUD matrix's marks."""

    def _matrix(self, *sql: str) -> dict[str, str]:
        from lucille.cobol.api import CRUDMatrixGenerator

        lines = "".join(f"               {line}\n" for line in sql)
        program = _program(f"           EXEC SQL\n{lines}           END-EXEC.\n")
        matrix = CRUDMatrixGenerator().analyze(program)
        return {e.table_name: e.crud.as_string() for e in matrix.table_entries}

    def test_a_nested_data_change_table_keeps_its_own_verb(self) -> None:
        crud = self._matrix(
            "INSERT INTO LOG SELECT ID FROM FINAL TABLE",
            "(DELETE FROM ORDERS WHERE ID = 1)",
        )
        assert crud == {"LOG": "C---", "ORDERS": "-R-D"}

    def test_a_subquery_table_sharing_the_target_name_is_read(self) -> None:
        crud = self._matrix(
            "UPDATE ACCT SET BAL = 0",
            "WHERE ID IN (SELECT ID FROM ARCH.ACCT)",
        )
        assert crud == {"ACCT": "--U-", "ARCH.ACCT": "-R--"}

    def test_a_hyphenated_target_is_the_parsers_first_table(self) -> None:
        fact = _sql("DELETE FROM OLD-TAB")
        assert fact.target == "OLD-TAB"
        assert self._matrix("DELETE FROM OLD-TAB")["OLD-TAB"] == "---D"

    def test_the_target_is_the_parsers_first_table(self) -> None:
        fact = _sql("UPDATE ACCT SET BAL = 0 WHERE ID IN (SELECT ID FROM ARCH.ACCT)")
        assert fact.target == "ACCT"
        assert fact.written == {"ACCT"}


def _source(io_control: str, procedure: str) -> str:
    return program(
        program_id="SAME2",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
            "           SELECT LOG-FILE ASSIGN TO LOGDD.\n"
            "       I-O-CONTROL.\n"
            f"           {io_control}.\n"
        ),
        file_section=(
            "       FD IN-FILE.\n"
            "       01 IN-REC.\n"
            "          05 IN-ID PIC X(5).\n"
            "          05 IN-AMT PIC 9(5).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC.\n"
            "          05 OUT-ID PIC X(5).\n"
            "          05 OUT-AMT PIC 9(5).\n"
            "       FD LOG-FILE.\n"
            "       01 LOG-REC.\n"
            "          05 LOG-ID PIC X(5).\n"
        ),
        procedure="".join(
            f"           {line}\n" for line in procedure.strip().splitlines()
        )
        + "           STOP RUN.\n",
    )


_COPY_BODY = """
OPEN INPUT IN-FILE OUTPUT OUT-FILE
READ IN-FILE
WRITE OUT-REC
CLOSE IN-FILE OUT-FILE
"""


def _ast(io_control: str, procedure: str):
    result = parse(
        _source(io_control, procedure), recovery=FAIL_FAST, filename="same2.cbl"
    )
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast


class TestIoControlMetadataIssue497:
    def test_same_record_area_entry_is_structured(self) -> None:
        ast = _ast("SAME RECORD AREA FOR IN-FILE, OUT-FILE", _COPY_BODY)
        sections = {s.section_name: s for s in ast.environment_division.sections}
        (entry,) = sections["INPUT-OUTPUT"].get_metadata("io_control")
        assert entry["text"] == "SAME RECORD AREA FOR IN-FILE OUT-FILE"
        assert entry["area"] == "RECORD"
        assert entry["files"] == ["IN-FILE", "OUT-FILE"]
        assert same_record_area_groups(ast) == [["IN-FILE", "OUT-FILE"]]

    @pytest.mark.parametrize(
        ("clause", "area"),
        [
            ("SAME AREA FOR IN-FILE OUT-FILE", ""),
            ("SAME SORT AREA FOR IN-FILE OUT-FILE", "SORT"),
            ("SAME SORT-MERGE AREA FOR IN-FILE OUT-FILE", "SORT-MERGE"),
        ],
    )
    def test_other_same_areas_share_no_records(self, clause: str, area: str) -> None:
        ast = _ast(clause, _COPY_BODY)
        sections = {s.section_name: s for s in ast.environment_division.sections}
        (entry,) = sections["INPUT-OUTPUT"].get_metadata("io_control")
        assert entry["area"] == area
        assert entry["files"] == ["IN-FILE", "OUT-FILE"]
        assert same_record_area_groups(ast) == []

    def test_groups_naming_a_common_file_merge(self) -> None:
        ast = _ast(
            "SAME RECORD AREA FOR IN-FILE OUT-FILE\n"
            "           SAME RECORD AREA FOR OUT-FILE LOG-FILE",
            _COPY_BODY,
        )
        assert same_record_area_groups(ast) == [["IN-FILE", "OUT-FILE", "LOG-FILE"]]


# -- #296: a delimited name the parser leaves out stays absent for writes ------

_DELIMITED = ">>SOURCE FORMAT FREE\nIDENTIFICATION DIVISION.\nPROGRAM-ID. Q.\nPROCEDURE DIVISION.\nP1.\n{sql}\nSTOP RUN.\n"


@pytest.mark.parametrize(
    "sql",
    [
        'DELETE FROM "CUST-HIST" WHERE 1 = 1',
        'INSERT INTO "ORDER LINES" VALUES (1)',
        'UPDATE "ORDER LINES" SET A = 1',
        'TRUNCATE TABLE "CUST-HIST"',
    ],
)
def test_truncated_delimited_write_target_is_absent(sql: str) -> None:
    source = _DELIMITED.format(sql=f"EXEC SQL {sql} END-EXEC")
    result = parse_cobol(source, filename="Q.cbl")
    (node,) = result.ast.find_all_by_type("ExecSQLStatement")
    fact = sql_fact(node)
    assert fact.target is None
    assert fact.tables == ()
    assert not fact.written


@pytest.mark.parametrize(
    ("sql", "target"),
    [
        ("INSERT INTO HIST VALUES (1)", "HIST"),
        ('DELETE FROM "HIST" WHERE 1 = 1', "HIST"),
        ('UPDATE "SCH"."T1" SET A = 1', "SCH.T1"),
    ],
)
def test_whole_write_target_is_still_recorded(sql: str, target: str) -> None:
    source = _DELIMITED.format(sql=f"EXEC SQL {sql} END-EXEC")
    result = parse_cobol(source, filename="Q.cbl")
    (node,) = result.ast.find_all_by_type("ExecSQLStatement")
    assert sql_fact(node).target == target
