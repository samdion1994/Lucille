"""Statements must not swallow the statement that follows them."""

from lucille.cobol import ErrorRecoveryMode
from tests.cobol._builders import FAIL_FAST, parse

PROG_TEMPLATE_2 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(10).
       01 WORK-FILE ASSIGN TO 'WORK'.
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_proc_2(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    source = PROG_TEMPLATE_2.format(proc=proc)
    return parse(source, recovery=mode, filename="probe.cbl")


class TestSortDoesNotSwallowFollowingStatement:
    def test_sort_without_period_keeps_next_display(self):
        result = _parse_proc_2(
            "           SORT WORK-FILE ASCENDING KEY WS-X USING WORK-FILE "
            "GIVING WORK-FILE\n"
            "           DISPLAY 'DONE'."
        )
        types = [type(s).__name__ for s in result.ast.get_all_statements()]
        assert "SortStatement" in types
        assert "DisplayStatement" in types
        assert result.errors == []


class TestMergeDoesNotSwallowFollowingStatement:
    def test_merge_without_period_keeps_next_display(self):
        result = _parse_proc_2(
            "           MERGE WORK-FILE ASCENDING KEY WS-X USING WORK-FILE "
            "GIVING WORK-FILE\n"
            "           DISPLAY 'DONE'."
        )
        types = [type(s).__name__ for s in result.ast.get_all_statements()]
        assert "MergeStatement" in types
        assert "DisplayStatement" in types
        assert result.errors == []


class TestEntryUsingClauseDoesNotSwallowFollowingStatement:
    def test_entry_without_period_keeps_next_display(self):
        result = _parse_proc_2(
            "           ENTRY 'ALTENTRY' USING WS-X\n           DISPLAY 'DONE'."
        )
        entry = result.ast.get_all_statements()[0]
        types = [type(s).__name__ for s in result.ast.get_all_statements()]
        assert type(entry).__name__ == "EntryStatement"
        assert entry.using_parameters == ["WS-X"]
        assert "DisplayStatement" in types
        assert result.errors == []


DATA_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
{data}
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'HI'.
"""


PROC_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC PIC X(10).
       01 WS-DATA PIC X(10).
       01 WS-KEY PIC X(4).
       01 WS-RC PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_data(data: str):
    return parse(
        DATA_TEMPLATE.format(data=data), recovery=FAIL_FAST, filename="probe.cbl"
    )


def _parse_proc_3(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    source = PROC_TEMPLATE.format(proc=proc)
    return parse(source, recovery=mode, filename="probe.cbl")


class TestRewriteFromSource:
    def test_rewrite_from_identifier_captured(self):
        result = _parse_proc_3("           REWRITE WS-REC FROM WS-DATA.")
        nodes = result.ast.find_all_by_type("IORewriteStatement")
        assert nodes
        d = nodes[0].to_dict()
        assert d.get("from_clause") == "WS-DATA"
        # The FROM source is also tracked in ``operands`` for identifier
        # discovery, matching IOWriteStatement.set_from.
        assert "WS-DATA" in d.get("operands", [])


class TestStartKeyName:
    def test_start_key_data_name_captured(self):
        result = _parse_proc_3("           START WS-REC KEY IS EQUAL TO WS-KEY.")
        nodes = result.ast.find_all_by_type("IOStartStatement")
        assert nodes
        d = nodes[0].to_dict()
        assert d.get("key_condition") == "EQUAL TO"
        assert d.get("key_name") == "WS-KEY"
        # KEY data-name is also tracked in ``operands`` for analyzers.
        assert "WS-KEY" in d.get("operands", [])


class TestAcceptFromFormatPhrase:
    def test_format_phrase_captured_no_phantom_paragraph(self):
        result = _parse_proc_3("           ACCEPT WS-DATA FROM DATE YYYYMMDD.")
        para_names = {
            p.to_dict().get("name")
            for p in result.ast.find_all_by_type("CobolParagraph")
        }
        assert "YYYYMMDD" not in para_names
        accepts = result.ast.find_all_by_type("IOAcceptStatement")
        assert accepts
        assert "YYYYMMDD" in (accepts[0].to_dict().get("from_source") or "")

    def test_accept_missing_operand_does_not_swallow_next_statement(self):
        result = _parse_proc_3("           ACCEPT\n           MOVE 1 TO WS-RC.")
        assert len(result.ast.find_all_by_type("MoveStatement")) == 1


class TestUnlockMissingOperand:
    def test_unlock_missing_operand_does_not_swallow_next_statement(self):
        result = _parse_proc_3("           UNLOCK\n           MOVE 1 TO WS-RC.")
        assert len(result.ast.find_all_by_type("MoveStatement")) == 1


class TestStopReturning:
    def test_stop_run_returning_identifier(self):
        result = _parse_proc_3("           STOP RUN RETURNING WS-RC.")
        nodes = result.ast.find_all_by_type("StopStatement")
        assert nodes
        d = nodes[0].to_dict()
        assert d.get("stop_type") == "RUN"
        assert d.get("returning") == "WS-RC"


class TestDataDivisionDropWarning:
    def test_unrecognized_clause_token_warns(self):
        # GROUP-USAGE was the example here until it was parsed (2026-09-28);
        # a made-up clause word keeps the warn-on-drop contract covered.
        result = _parse_data("       01 G MADE-UP-CLAUSE.\n          05 X PIC X.")
        assert any("MADE-UP-CLAUSE" in w for w in result.warnings)

    def test_supported_item_stays_warning_free(self):
        result = _parse_data("       01 WS-N PIC 9(4) COMP-3 VALUE 5.")
        assert result.warnings == []
