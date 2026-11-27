"""CobolParser: ENVIRONMENT DIVISION entries, CANCEL, DELAY and shared rules."""

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.jcl.api import launched_programs
from tests.cobol._builders import FAIL_FAST, parse

# -- ENVIRONMENT DIVISION ---------------------------------------------------

_ENV_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOC.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SOURCE-COMPUTER. IBM-370 WITH DEBUGGING MODE.
       OBJECT-COMPUTER. IBM-370
           MEMORY SIZE 8000 WORDS
           PROGRAM COLLATING SEQUENCE IS ASC-SEQ
           SEGMENT-LIMIT IS 40.
       SPECIAL-NAMES.
           ALPHABET ASC-SEQ IS STANDARD-1.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
       I-O-CONTROL.
           SAME RECORD AREA FOR IN-FILE, OUT-FILE
           APPLY WRITE-ONLY ON OUT-FILE
           RERUN ON CHKPT EVERY 1000 RECORDS OF IN-FILE
           MULTIPLE FILE TAPE CONTAINS IN-FILE POSITION 1 OUT-FILE.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC PIC X(80).
       FD OUT-FILE.
       01 OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _env_sections() -> dict:
    result = parse(_ENV_PROGRAM, recovery=FAIL_FAST)
    assert result.errors == []
    env = result.ast.environment_division
    return {s.section_name: s for s in env.sections}


def test_io_control_entries_are_recorded() -> None:
    # I-O-CONTROL matched the FILE-CONTROL check (any word ending in CONTROL)
    # and every entry in it was consumed without a trace.
    io_section = _env_sections()["INPUT-OUTPUT"]
    entries = io_section.get_metadata("io_control")
    assert [e["clause"] for e in entries] == ["SAME", "APPLY", "RERUN", "MULTIPLE"]
    assert entries[0]["text"] == "SAME RECORD AREA FOR IN-FILE OUT-FILE"
    assert entries[2]["text"] == "RERUN ON CHKPT EVERY 1000 RECORDS OF IN-FILE"
    assert entries[3]["line"] == 20
    # FILE-CONTROL itself is unchanged.
    (file_control,) = io_section.paragraphs
    assert [s.file_name for s in file_control.statements] == ["IN-FILE", "OUT-FILE"]
    assert "io_control" in io_section.to_dict()["metadata"]


def test_source_and_object_computer_are_recorded() -> None:
    config = _env_sections()["CONFIGURATION"]
    source = config.get_metadata("source_computer")
    assert source["computer_name"] == "IBM-370"
    assert source["debugging_mode"] is True
    obj = config.get_metadata("object_computer")
    assert obj["computer_name"] == "IBM-370"
    assert obj["collating_sequence"] == "ASC-SEQ"
    assert "SEGMENT-LIMIT IS 40" in obj["text"]
    # SPECIAL-NAMES after them is still parsed.
    assert config.get_metadata("special_names")["alphabet_definitions"][0]["name"] == (
        "ASC-SEQ"
    )


def _program(statement: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. T.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 X PIC X(8) VALUE 'Y'.",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        f"    {statement}",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


def _cancel(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    (stmt,) = [
        s for s in result.ast.get_all_statements() if s.statement_type == "CANCEL"
    ]
    return stmt


def test_literal_flag_per_name_issue_479() -> None:
    stmt = _cancel(_program("CANCEL 'X' X 'Z'"))
    assert stmt.program_names == ["X", "X", "Z"]
    assert stmt.program_names_literal == [True, False, True]
    assert stmt.to_dict()["program_names_literal"] == [True, False, True]
    # An all-data-name CANCEL serializes as before.
    assert "program_names_literal" not in _cancel(_program("CANCEL X")).to_dict()


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONTDLY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-DELAY PIC 9(3) VALUE 5.
       01 WS-FACTOR PIC 9 VALUE 2.
       01 WS-UNUSED PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE AFTER WS-DELAY SECONDS
           CONTINUE AFTER (WS-DELAY * WS-FACTOR) + 1 SECONDS
           CONTINUE
           DISPLAY 'DONE'
           STOP RUN.
"""


def _continues(ast):
    return [s for s in ast.get_all_statements() if s.statement_type == "CONTINUE"]


def test_delay_is_parsed_without_warning_issue_578() -> None:
    result = parse(SOURCE, recovery=FAIL_FAST, filename="contdly.cbl")
    assert result.success, result.errors
    assert result.warnings == []
    stmts = _continues(result.ast)
    assert [s.delay_expression for s in stmts] == [
        "WS-DELAY",
        "( WS-DELAY * WS-FACTOR ) + 1",
        None,
    ]
    assert stmts[0].delay_expression_tree is not None
    assert stmts[0].to_dict()["delay_expression"] == "WS-DELAY"
    # A plain CONTINUE serializes exactly as before.
    assert "delay_expression" not in stmts[2].to_dict()
    # The DISPLAY after the delay is still its own statement.
    types = [s.statement_type for s in result.ast.get_all_statements()]
    assert types.count("DISPLAY") == 1


def test_missing_seconds_is_reported_issue_578() -> None:
    source = SOURCE.replace(
        "CONTINUE AFTER WS-DELAY SECONDS", "CONTINUE AFTER WS-DELAY"
    )
    result = parse(source)
    assert any("SECONDS" in str(e) for e in result.errors)
    # The next statement is not swallowed into the delay expression.
    assert _continues(result.ast)[0].delay_expression == "WS-DELAY"


_prefix = BoundaryInventoryAnalyzer._unique_prefix


class TestUniquePrefixWordBoundaryIssue48:
    def test_issue_example_whole_text_is_a_character_prefix(self) -> None:
        assert _prefix("SELECT A", ["SELECT AB FROM T"]) == "SELECT A"
        assert _prefix("SELECT AB FROM T", ["SELECT A"]) == "SELECT AB"

    def test_name_continuing_in_another_site_is_no_collision(self) -> None:
        assert (
            _prefix("SELECT A INTO :WS-A FROM T", ["SELECT AB INTO :WS-B FROM T"])
            == "SELECT A"
        )

    @pytest.mark.parametrize(
        ("text", "other", "key"),
        [
            ("FETCH C1 INTO :X", "FETCH C10 INTO :Y", "FETCH C1"),
            ("READ FILE('F')", "READQ TS QUEUE('Q')", "READ"),
            ("OPEN C-1", "OPEN C-12", "OPEN C-1"),
            ("GU PCB#1", "GU PCB#12", "GU PCB#1"),
        ],
    )
    def test_name_differing_by_suffix_is_enough(
        self, text: str, other: str, key: str
    ) -> None:
        assert _prefix(text, [other]) == key

    def test_whole_word_prefix_still_collides(self) -> None:
        assert _prefix("SYNCPOINT ROLLBACK", ["SYNCPOINT"]) == "SYNCPOINT ROLLBACK"
        assert _prefix("SYNCPOINT", ["SYNCPOINT ROLLBACK"]) == "SYNCPOINT"

    def test_punctuation_after_the_prefix_still_collides(self) -> None:
        # lucille mock's matcher lets `READ A` mock `READ A(X)` (the name ends
        # at the parenthesis), so the key must grow past it.
        assert _prefix("READ A FROM X", ["READ A(X)"]) == "READ A FROM"

    def test_collision_with_a_line_broken_other(self) -> None:
        assert _prefix("SEND MAP ERASE", ["SEND MAP\n   DATAONLY"]) == (
            "SEND MAP ERASE"
        )


def test_shared_rules_issue_493() -> None:
    def names(program: str, **kwargs: object) -> list[str]:
        return [p.name for p in launched_programs(program, **kwargs)]

    assert names(
        "IKJEFT01",
        control_text=" run program(a1) plan(p)\n RUN PROGRAM( B2 )\n RUN PROGRAM(A1)",
    ) == ["A1", "B2"]
    assert names("DFSRRC00", parm="'BMP,LOANPMT,LOANPSB'") == ["LOANPMT"]
    assert names("DFSRRC00", parm=["MPP", "X"]) == []
