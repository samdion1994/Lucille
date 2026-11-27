"""CobolParser: program metadata, nesting, JCL bindings and parser state."""

import json
import sys
import time
from pathlib import Path

import pytest

import lucille.cobol
from lucille.cobol.cli.parse import main
from lucille.cobol.config.project import ProjectConfig
from lucille.cobol.frontend.exceptions import TokenMismatch
from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import (
    CobolProgram,
)
from lucille.cobol.parser import _ID_DIV_RE, CobolParser
from lucille.cobol.preprocess import (
    TotalExpansionSizeExceededError,
    copy_statement_parser,
)
from lucille.cobol.preprocess.copybook_expander import expand_copybooks
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse

# Issue #508: ``CobolProgram.to_dict()`` metadata.
#
# ``parser_version`` was hard-coded ``"1.0.0"``, ``created_at`` was a
# placeholder timestamp that looked real, and ``procedure_count`` counted the
# DATA DIVISION's WORKING-STORAGE / LOCAL-STORAGE / LINKAGE / FILE sections as
# procedures.

_DATA_SECTIONS_ONLY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SZ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X.
       LOCAL-STORAGE SECTION.
       01  LS-A PIC X.
       PROCEDURE DIVISION.
           GOBACK.
"""


_TWO_PARAGRAPHS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X.
       LINKAGE SECTION.
       01  LK-A PIC X.
       PROCEDURE DIVISION.
       P1.
           PERFORM P2.
           GOBACK.
       P2.
           DISPLAY WS-A.
"""


_PROCEDURE_SECTION = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       P1.
           GOBACK.
"""


def _ast(source: str) -> lucille.cobol.CobolProgram:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None and not result.errors, result.errors
    return result.ast


def test_data_division_sections_are_not_procedures_issue_508() -> None:
    assert _ast(_DATA_SECTIONS_ONLY).get_statistics()["procedure_count"] == 1


def test_procedure_count_matches_the_paragraphs_issue_508() -> None:
    assert _ast(_TWO_PARAGRAPHS).get_statistics()["procedure_count"] == 2


def test_procedure_division_sections_still_count_issue_508() -> None:
    # The section and its paragraph; WORKING-STORAGE does not.
    assert _ast(_PROCEDURE_SECTION).get_statistics()["procedure_count"] == 2


def test_parser_version_is_the_package_version_issue_508() -> None:
    metadata = _ast(_TWO_PARAGRAPHS).to_dict()["metadata"]
    assert metadata["parser_version"] == lucille.cobol.__version__


def test_no_placeholder_timestamp_and_json_is_stable_issue_508() -> None:
    ast = _ast(_TWO_PARAGRAPHS)
    assert "created_at" not in ast.to_dict()["metadata"]
    assert _ast(_TWO_PARAGRAPHS).to_json() == ast.to_json()


OUTER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
           CALL 'INNER'
           CALL 'SIBLING'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER IS COMMON.
       PROCEDURE DIVISION.
           CALL 'DEEP'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEEP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM DEEP.
       END PROGRAM INNER.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIBLING.
       PROCEDURE DIVISION.
           CALL 'INNER'
           GOBACK.
       END PROGRAM SIBLING.
       END PROGRAM OUTER.
"""


OTHER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OTHER.
       PROCEDURE DIVISION.
           CALL 'INNER'
           GOBACK.
"""


def _with_errhand(name: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'ERRHAND'\n"
        "           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ERRHAND.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END PROGRAM ERRHAND.\n"
        f"       END PROGRAM {name}.\n"
    )


STACKED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIRSTP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM FIRSTP.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECONDP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM SECONDP.
"""


def _units(source: str) -> dict[str, CobolProgram]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return {u.program_name: u for u in result.ast.program_units()}


def _tools(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


class TestParserRecordsNestingIssue532:
    def test_nested_programs_know_their_container(self) -> None:
        units = _units(OUTER)
        assert units["OUTER"].enclosing_program is None
        assert units["INNER"].enclosing_program is units["OUTER"]
        assert units["DEEP"].enclosing_program is units["INNER"]
        assert units["SIBLING"].enclosing_program is units["OUTER"]
        assert [units[n].nesting_depth for n in ("OUTER", "INNER", "DEEP")] == [
            0,
            1,
            2,
        ]
        assert units["INNER"].is_common
        assert not units["SIBLING"].is_common

    def test_stacked_program_is_not_nested(self) -> None:
        units = _units(STACKED)
        assert not units["SECONDP"].is_nested
        assert units["SECONDP"].nesting_depth == 0

    def test_call_scope(self) -> None:
        units = _units(OUTER)
        assert units["OUTER"].nested_program_called("INNER") is units["INNER"]
        # INNER is COMMON: its sibling may call it.
        assert units["SIBLING"].nested_program_called("INNER") is units["INNER"]
        # SIBLING is not COMMON: INNER cannot reach it.
        assert units["INNER"].nested_program_called("SIBLING") is None
        # DEEP is visible only from INNER, which directly contains it.
        assert units["OUTER"].nested_program_called("DEEP") is None
        assert units["INNER"].nested_program_called("DEEP") is units["DEEP"]


class TestMcpIssue532:
    def test_callers_of_a_nested_program(self, tmp_path: Path) -> None:
        (tmp_path / "outer.cbl").write_text(OUTER)
        (tmp_path / "other.cbl").write_text(OTHER)
        answer = _tools(tmp_path).callers_of(None, "INNER")["answer"]
        assert answer["calling_programs"] == ["OUTER", "SIBLING"]
        assert all(c.get("nested") for c in answer["callers"])
        assert answer["out_of_scope_callers"] == ["OTHER"]

    def test_nested_duplicates_are_not_a_load_order_question(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "PGMA.cbl").write_text(_with_errhand("PGMA"))
        (tmp_path / "PGMB.cbl").write_text(_with_errhand("PGMB"))
        result = _tools(tmp_path).callers_of(None, "ERRHAND")
        assert "duplicate-declaration" not in [c["kind"] for c in result["caveats"]]
        assert result["answer"]["calling_programs"] == ["PGMA", "PGMB"]

    def test_stacked_program_is_not_contained(self, tmp_path: Path) -> None:
        (tmp_path / "stk.cbl").write_text(STACKED)
        answer = _tools(tmp_path).callers_of(None, "SECONDP")["answer"]
        assert answer["declared_in"] == [{"file": "stk.cbl"}]
        overview = _tools(tmp_path).codebase_overview()["answer"]
        assert "SECONDP" in overview["call_graph"]["entry_programs"]


GDG_JOB = """\
//JOB1     JOB (ACCT),'X'
//STEP1    EXEC PGM=WRITER
//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR
//OUTFILE  DD DSN=PROD.AMT.GDG(+1),DISP=(NEW,CATLG)
//STEP2    EXEC PGM=READER
//FEEIN    DD DSN=PROD.AMT.GDG(0),DISP=SHR
//SYSPRINT DD SYSOUT=*
"""


PROC_JOB = """\
//JOB3     JOB (ACCT),'X'
//MYPROC   PROC
//S1       EXEC PGM=WRT
//OUTDD    DD DSN=PROD.AMT.FILE,DISP=(NEW,CATLG)
//         PEND
//STEPA    EXEC MYPROC
//S1.OUTDD DD DSN=OVR.AMT.FILE,DISP=(NEW,CATLG)
//STEPB    EXEC NOPROC
//S1.OUTDD DD DSN=OVR.B.FILE,DISP=(NEW,CATLG)
"""


def _main(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr(sys, "argv", ["lucille cobol", "--no-config", *argv])
    main()


def _jcl_bindings(monkeypatch, capsys, tmp_path: Path, text: str) -> dict:
    jcl = tmp_path / "job.jcl"
    jcl.write_text(text)
    _main(monkeypatch, "jcl", str(jcl), "--bindings")
    return json.loads(capsys.readouterr().out)


def test_jcl_bindings_rows_name_their_program_issue_547(
    monkeypatch, capsys, tmp_path
) -> None:
    rows = _jcl_bindings(monkeypatch, capsys, tmp_path, GDG_JOB)["bindings"]
    assert [(r["program"], r["ddname"]) for r in rows] == [
        ("WRITER", "INFILE"),
        ("WRITER", "OUTFILE"),
        ("READER", "FEEIN"),
        ("READER", "SYSPRINT"),
    ]


def test_override_is_listed_once_under_the_procedure_step_issue_547(
    monkeypatch, capsys, tmp_path
) -> None:
    rows = _jcl_bindings(monkeypatch, capsys, tmp_path, PROC_JOB)["bindings"]
    assert [(r["step"], r["program"], r["dataset"]) for r in rows] == [
        ("STEPA.S1", "WRT", "OVR.AMT.FILE"),
        # NOPROC was never expanded: its override has nowhere else to live.
        ("STEPB", None, "OVR.B.FILE"),
    ]


_RW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTF.
       DATA DIVISION.
       FILE SECTION.
       FD RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC 9(5)V99 VALUE 10.
       01 WS-REGION PIC X(4) VALUE 'EAST'.
       REPORT SECTION.
       RD SALES-RPT CONTROLS ARE WS-REGION PAGE LIMIT 60 LINES.
       01 DET-LINE TYPE IS DETAIL.
          05 LINE PLUS 1.
             10 COLUMN 1 PIC X(4) SOURCE WS-REGION.
             10 COLUMN 10 PIC ZZ,ZZ9.99 SOURCE WS-AMT.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           GENERATE DET-LINE
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           GOBACK.
"""


def _ast_2(source: str = _RW):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_fd_report_is_is_kept_in_the_ast_issue_499():
    file_section = _ast_2().get_division("DATA")._sections["FILE"]
    assert file_section.get_metadata("report_files") == {"SALES-RPT": "RPT-FILE"}


def _move_program(move_line: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MOVSRC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-GRP.\n"
        "          05 WS-A PIC X(5).\n"
        "       01 WS-B PIC X(5).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"           {move_line}\n"
        "           STOP RUN.\n"
    )


class TestPB2ExpectEmptyValuedToken:
    """P-B2: expect() must mismatch an empty-valued token (EOF)."""

    def _stream_at_eof(self) -> TokenStream:
        return TokenStream([Token(TokenType.EOF, "", SourceLocation(1, 1, 1))])

    def test_expect_period_at_eof_raises_token_mismatch(self):
        stream = self._stream_at_eof()
        with pytest.raises(TokenMismatch):
            stream.expect(".")
        # The EOF token must not have been consumed by the failed expect.
        assert stream.position == 0

    def test_expect_matching_value_still_consumes(self):
        stream = TokenStream([Token(TokenType.PERIOD, ".", SourceLocation(1, 1, 1))])
        token = stream.expect(".")
        assert token.value == "."
        assert stream.position == 1


class TestPB3StatisticsSnapshot:
    """P-B3: reusing one CobolParser must not clobber earlier statistics."""

    def test_reused_parser_keeps_first_results_statistics(self):
        small = _move_program("MOVE WS-A TO WS-B.")
        parser = CobolParser()
        first = parser.parse(small, filename="first.cbl")
        first_tokens = first.statistics.tokens_processed
        first_lines = first.statistics.lines_processed
        assert first_tokens > 0

        big = _move_program("MOVE WS-A TO WS-B.").replace(
            "           STOP RUN.\n",
            "           MOVE WS-A TO WS-B.\n" * 20 + "           STOP RUN.\n",
        )
        second = parser.parse(big, filename="second.cbl")

        # The first result's statistics are an independent snapshot.
        assert first.statistics.tokens_processed == first_tokens
        assert first.statistics.lines_processed == first_lines
        assert second.statistics.tokens_processed > first_tokens
        assert first.statistics is not parser.statistics
        assert second.statistics is not parser.statistics


class TestPB4SequenceNumberedIdDivision:
    """P-B4: the ID-division regex must accept a 6-column sequence area."""

    def test_regex_matches_sequence_numbered_header(self):
        assert _ID_DIV_RE.search("000100 IDENTIFICATION DIVISION.")
        assert _ID_DIV_RE.search("100200 ID DIV.")

    def test_regex_still_matches_plain_headers(self):
        assert _ID_DIV_RE.search("IDENTIFICATION DIVISION.")
        assert _ID_DIV_RE.search("       IDENTIFICATION DIVISION.")
        assert _ID_DIV_RE.search("   ID DIVISION.")

    def test_regex_rejects_random_digit_leading_text(self):
        # The sequence area is exactly 6 characters of digits/spaces --
        # arbitrary text that merely contains digits must not match.
        assert not _ID_DIV_RE.search("12345678 IDENTIFICATION DIVISION.")
        assert not _ID_DIV_RE.search("CALL 12 IDENTIFICATION DIVISION")

    def test_junk_before_sequence_numbered_program_is_skipped(self):
        junk = "MEMBER HEADER GENERATED TEXT\n"
        program = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. SEQPROG.\n"
            "000300 PROCEDURE DIVISION.\n"
            "000400 MAIN-PARA.\n"
            "000500     STOP RUN.\n"
        )
        cleaned = CobolParser._skip_to_identification_division(junk + program)
        assert cleaned.splitlines()[0] == ""
        assert "MEMBER HEADER" not in cleaned
        assert "IDENTIFICATION DIVISION" in cleaned


class TestS1CopyPatternRemoved:
    """S-1: the ReDoS-prone COPY_PATTERN export is gone; the live path is fast."""

    def test_copy_pattern_no_longer_exported(self):
        assert not hasattr(copy_statement_parser, "COPY_PATTERN")
        assert "COPY_PATTERN" not in copy_statement_parser.__all__

    def test_pathological_replacing_input_completes_fast(self):
        # The input that blew up the removed regex: an unterminated
        # REPLACING clause made of many BY keywords. The live scanner
        # (CopyStatementLexer) must stay linear.
        pathological = "COPY X REPLACING " + "BY " * 40 + "%"
        warnings: list[str] = []
        start = time.monotonic()
        copy_statement_parser.extract_copy_statements(
            pathological, "pathological.cbl", warnings=warnings
        )
        assert time.monotonic() - start < 1.0


# ---------------------------------------------------------------------------
# S2 -- REPLACING growth counts toward max_total_size
# ---------------------------------------------------------------------------


class TestReplacingGrowthIsCharged:
    def _setup(self, tmp_path: Path) -> str:
        lines = ["       01  G."] + ["           05  XX PIC X."] * 500
        (tmp_path / "BIG.cpy").write_text("\n".join(lines) + "\n")
        long_text = "A" * 40  # the line stays inside columns 8-72
        return (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY BIG REPLACING\n"
            f"           ==XX== BY =={long_text}==.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )

    def test_growth_past_the_limit_raises(self, tmp_path: Path):
        source = self._setup(tmp_path)
        # The raw member is ~13 KB and fits; after REPLACING it is ~32 KB.
        with pytest.raises(TotalExpansionSizeExceededError):
            expand_copybooks(source, [str(tmp_path)], max_total_size=20_000)

    def test_growth_within_the_limit_is_counted(self, tmp_path: Path):
        source = self._setup(tmp_path)
        result = expand_copybooks(source, [str(tmp_path)], max_total_size=1_000_000)
        raw = (tmp_path / "BIG.cpy").stat().st_size
        assert result.statistics.total_bytes_processed > raw + len(source)


class TestStatementTextFidelity:
    """Finding 4: typed-literal prefixes and ref-mod spacing."""

    def _move_sources(self, *statements):
        body = "".join(f"           {s}\n" for s in statements)
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-X PIC X(10).\n"
            "       01 WS-Y PIC X(10).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n" + body
        )
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        return [m.source for m in result.ast.find_all_by_type("MoveStatement")]

    def test_hex_literal_keeps_its_prefix_in_move(self):
        assert self._move_sources('MOVE X"41" TO WS-X.') == ['X"41"']

    def test_plain_string_literal_unchanged(self):
        assert self._move_sources("MOVE 'HI' TO WS-X.") == ['"HI"']

    def test_reference_modification_joins_tight(self):
        assert self._move_sources("MOVE WS-X(2:3) TO WS-Y.") == ["WS-X(2:3)"]

    def test_negative_subscript_still_joins_tight(self):
        # The P-B1 fix this extends: no reintroduction.
        assert self._move_sources("MOVE WS-X(-1) TO WS-Y.") == ["WS-X(-1)"]

    def test_hex_literal_keeps_its_prefix_in_display(self):
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY X\"41\" 'HI'.\n"
        )
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        display = result.ast.find_all_by_type("DisplayStatement")[0]
        assert display.display_items == ['X"41"', '"HI"']
