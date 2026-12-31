"""Regression tests for Wave-4 Deep COBOL Core fixes (B1-B13)."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import expand_copybooks, parse_cobol
from lucille.cobol.analysis.bug_patterns import BugPatternAnalyzer
from lucille.cobol.analysis.host_var_resolver import HostVariableResolver
from lucille.cobol.analysis.ims_segment_analyzer import IMSSegmentAnalyzer
from lucille.cobol.analysis.input_dependence import InputDependenceAnalyzer
from lucille.cobol.analysis.value_reach import ValueReachAnalyzer
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.preprocess import (
    option_card_defines,
    preprocess_conditional_compilation,
)
from lucille.cobol.preprocess.copy_statement_parser import (
    CopyStatementLexer,
    apply_replacing_clauses,
)
from lucille.cobol.preprocess.models import ReplacingClause
from lucille.cobol.preprocess.replace_statement import apply_replace_statements


def _layout_by_qname(source: str) -> tuple[dict[str, dict[str, object]], list[str]]:
    res = parse_cobol(source)
    assert not res.errors, f"Unexpected parse errors: {res.errors}"
    layout = compute_program_data_items(res.ast)
    return {item["qualified_name"]: item for item in layout["items"]}, layout[
        "unresolved"
    ]


# ---------------------------------------------------------------------------
# B1: Short-circuit evaluation in >>IF OR / AND
# ---------------------------------------------------------------------------


def test_b1_conditional_if_short_circuits_or_and_and() -> None:
    """Short-circuit OR / AND skips evaluating undefined symbols on RHS."""
    src_or = (
        "       >>IF NOT DEFINED(FOO) OR FOO = 1\n"
        "       01 WS-KEEP PIC X.\n"
        "       >>END-IF\n"
    )
    warnings: list[str] = []
    out = preprocess_conditional_compilation(src_or, {}, warnings=warnings)
    assert "01 WS-KEEP PIC X." in out
    assert warnings == []

    src_and = (
        "       >>IF DEFINED(FOO) AND (FOO + 1) = 2\n"
        "       01 WS-DROP PIC X.\n"
        "       >>END-IF\n"
    )
    warnings_and: list[str] = []
    out_and = preprocess_conditional_compilation(src_and, {}, warnings=warnings_and)
    assert "WS-DROP" not in out_and
    assert warnings_and == []

    # Syntax errors in the short-circuited RHS are still reported.
    src_bad = (
        "       >>IF NOT DEFINED(FOO) OR FOO =\n"
        "       01 WS-BAD PIC X.\n"
        "       >>END-IF\n"
    )
    warnings_bad: list[str] = []
    out_bad = preprocess_conditional_compilation(src_bad, {}, warnings=warnings_bad)
    assert "WS-BAD" not in out_bad
    assert len(warnings_bad) == 1

    # Short-circuiting inside parens restores evaluation for outer OR.
    src_nested = (
        "       >>IF (DEFINED(A) AND A = 1) OR B = 2\n"
        "       01 WS-OK PIC X.\n"
        "       >>END-IF\n"
    )
    warnings_nested: list[str] = []
    out_nested = preprocess_conditional_compilation(
        src_nested, {"B": 2}, warnings=warnings_nested
    )
    assert "01 WS-OK PIC X." in out_nested
    assert warnings_nested == []


# ---------------------------------------------------------------------------
# B2: Sequence-numbered CBL/PROCESS cards & quoted DEFINE(...) arguments
# ---------------------------------------------------------------------------


def test_b2_option_card_defines_sequence_numbers_and_quoted_commas() -> None:
    """Sequence-numbered CBL/PROCESS cards and quoted commas/parens in DEFINE."""
    src_seq = (
        "000100 CBL DEFINE(FOO=1)\n"
        "000200 PROCESS DEFINE(BAR='X,Y', BAZ='(A,B)', FLAG)\n"
        "000300 IDENTIFICATION DIVISION.\n"
        "000400 PROGRAM-ID. SEQDEF.\n"
    )
    defines = option_card_defines(src_seq)
    assert defines == {
        "FOO": "1",
        "BAR": "'X,Y'",
        "BAZ": "'(A,B)'",
        "FLAG": "TRUE",
    }

    src_escaped = (
        "       CBL DEFINE(MSG='O''BRIEN,JR',VER=3)\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ESCDEF.\n"
    )
    assert option_card_defines(src_escaped) == {"MSG": "'O''BRIEN,JR'", "VER": "3"}


# ---------------------------------------------------------------------------
# B3: COPY ... REPLACING protects *> floating/inline comments
# ---------------------------------------------------------------------------


def test_b3_copy_replacing_preserves_floating_and_inline_comments() -> None:
    """apply_replacing_clauses leaves *> comments intact while rewriting code."""
    copybook = (
        "       *> OLD floating comment\n"
        "       05 OLD PIC X(5) VALUE '*> OLD'. *> don't touch OLD here\n"
    )
    clause = ReplacingClause(
        find_text="OLD",
        replace_text="NEW\n       05 EXTRA PIC X(5)",
    )
    expanded = apply_replacing_clauses(copybook, [clause])
    lines = expanded.split("\n")
    assert lines[0] == "       *> OLD floating comment"
    assert "05 NEW\n       05 EXTRA PIC X(5) PIC X(5)" in expanded
    assert "VALUE '*> OLD'. *> don't touch OLD here" in expanded


# ---------------------------------------------------------------------------
# B4: '==' inside *> inline comment must not close multi-line pseudo-text
# ---------------------------------------------------------------------------


def test_b4_pseudo_text_ignores_double_equals_in_inline_comment() -> None:
    """Multi-line ==...== ignores == inside a *> inline comment in REPLACE and COPY."""
    src_replace = (
        "       REPLACE ==OLD *> note == here\n"
        "       WORD== BY ==NEW-WORD==.\n"
        "       01 OLD WORD PIC X.\n"
        "       REPLACE OFF.\n"
    )
    rep_warnings: list[str] = []
    replaced = apply_replace_statements(src_replace, warnings=rep_warnings)
    assert rep_warnings == []
    assert "01 NEW-WORD PIC X." in replaced

    src_copy = (
        "       COPY REC REPLACING ==OLD *> note == here\n"
        "       WORD== BY ==NEW-WORD==.\n"
    )
    lexer = CopyStatementLexer(src_copy)
    stmts = lexer.tokenize_copy_statements()
    assert lexer.warnings == []
    assert len(stmts) == 1
    assert stmts[0].replacing_clauses is not None
    assert len(stmts[0].replacing_clauses) == 1


# ---------------------------------------------------------------------------
# B5: Multi-line COPY on column-7 D debug lines expands when debug_lines=True
# ---------------------------------------------------------------------------


def test_b5_multiline_copy_on_debug_lines_expands(tmp_path: Path) -> None:
    """Column-7 D/d debug indicator is stripped during COPY scanning when enabled."""
    (tmp_path / "DBG.cpy").write_text("       01 :TAG:-FLD PIC X(5).\n")
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DBGCPY.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SOURCE-COMPUTER. IBM WITH DEBUGGING MODE.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "      D    COPY DBG\n"
        "      d    REPLACING ==:TAG:== BY ==WS-DBG==.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    exp = expand_copybooks(src, [str(tmp_path)], debug_lines=True)
    assert exp.statistics.warnings == []
    assert "01 WS-DBG-FLD PIC X(5)." in exp.expanded_source


# ---------------------------------------------------------------------------
# B6: Level-78 constants do not nest under 05/77 or break byte offsets
# ---------------------------------------------------------------------------


def test_b6_level_78_constant_does_not_nest_or_corrupt_offsets() -> None:
    """Level-78 constants stay outside record groups and are omitted from byte layout."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. L78TEST.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC X(20).\n"
        "       78 C-MAX VALUE 100.\n"
        "          05 WS-B PIC X(10).\n"
        "       77 W-FLAG PIC X VALUE 'Y'.\n"
        "       78 C-MIN VALUE 1.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    items, unresolved = _layout_by_qname(src)
    assert unresolved == []
    assert items["WS-REC.WS-A"]["is_group"] is False
    assert items["WS-REC.WS-A"]["byte_length"] == 20
    assert items["WS-REC.WS-B"]["byte_offset"] == 20
    assert items["WS-REC"]["byte_length"] == 30
    assert items["W-FLAG"]["is_group"] is False
    assert items["W-FLAG"]["byte_length"] == 1
    assert "C-MAX" not in items
    assert "C-MIN" not in items


# ---------------------------------------------------------------------------
# B7 & B8: Larger REDEFINES cursor & 2-hop REDEFINES chains in _values._Layout
# ---------------------------------------------------------------------------


def test_b7_larger_redefines_advances_cursor_in_value_pass_and_reach() -> None:
    """Next sibling after a larger REDEFINES starts past the redefining item's end."""
    src_id = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. IDREDEF.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-SHORT PIC X(4).\n"
        "          05 WS-LONG REDEFINES WS-SHORT PIC X(10).\n"
        "          05 WS-AFTER PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           MOVE '0123456789' TO WS-LONG\n"
        "           MOVE 'XXXX' TO WS-AFTER\n"
        "           IF WS-LONG = '0123456789'\n"
        "               DISPLAY 'ALWAYS TAKEN'\n"
        "           ELSE\n"
        "               DISPLAY 'NEVER TAKEN'\n"
        "           END-IF\n"
        "           STOP RUN.\n"
    )
    rep = InputDependenceAnalyzer().analyze(parse_cobol(src_id).ast)
    infeasible = {
        rep._graph.statement_lines.get(node): outcomes
        for node, outcomes in rep._infeasible.items()
    }
    assert 0 not in infeasible.get(13, set())

    src_vr = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. VRREDEF.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT OUTF ASSIGN TO 'OUTDD'.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD OUTF.\n"
        "       01 OUT-REC PIC X(4).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-IN PIC X(10) VALUE '0123456789'.\n"
        "       01 WS-REC.\n"
        "          05 WS-SHORT PIC X(4).\n"
        "          05 WS-LONG REDEFINES WS-SHORT PIC X(10).\n"
        "          05 WS-AFTER PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           OPEN OUTPUT OUTF\n"
        "           MOVE WS-IN TO WS-LONG\n"
        "           MOVE 'ZZZZ' TO WS-AFTER\n"
        "           MOVE WS-LONG(5:4) TO OUT-REC\n"
        "           WRITE OUT-REC\n"
        "           CLOSE OUTF\n"
        "           STOP RUN.\n"
    )
    vr = ValueReachAnalyzer().analyze(parse_cobol(src_vr).ast, "WS-IN").to_dict()
    assert [w["record"] for w in vr["writes"]] == ["OUT-REC"]


def test_b8_two_hop_redefines_chain_preserves_exact_byte_layout() -> None:
    """C REDEFINES B (B REDEFINES A) keeps exact byte layout in _values._Layout."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. VRCHAIN.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT OUTF ASSIGN TO 'OUTDD'.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD OUTF.\n"
        "       01 OUT-REC.\n"
        "          05 OUT-A PIC X(4).\n"
        "          05 OUT-B PIC X(4).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-IN PIC X(4) VALUE 'ABCD'.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC X(4).\n"
        "          05 WS-B REDEFINES WS-A PIC X(4).\n"
        "          05 WS-C REDEFINES WS-B PIC X(4).\n"
        "          05 WS-UNRELATED PIC X(4) VALUE 'KEEP'.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           OPEN OUTPUT OUTF\n"
        "           MOVE WS-IN TO WS-C\n"
        "           MOVE WS-UNRELATED TO OUT-A\n"
        "           MOVE WS-A TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           CLOSE OUTF\n"
        "           STOP RUN.\n"
    )
    vr = ValueReachAnalyzer().analyze(parse_cobol(src).ast, "WS-IN").to_dict()
    assert [f["name"] for w in vr["writes"] for f in w["fields"]] == ["OUT-B"]


# ---------------------------------------------------------------------------
# B9 & B10: IMSSegmentAnalyzer unit scope + qualified/BINARY-LONG parmcounts
# ---------------------------------------------------------------------------


def test_b9_ims_segment_analyzer_respects_unit_scope() -> None:
    """Outer program report ignores nested contained program's DL/I calls and data."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTER-PGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-FUNC PIC X(4) VALUE 'GU  '.\n"
        "       01 WS-SSA  PIC X(9) VALUE 'OUTERSEG '.\n"
        "       01 WS-IO   PIC X(50).\n"
        "       LINKAGE SECTION.\n"
        "       01 DB-PCB  PIC X(40).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           CALL 'INNER-PGM'\n"
        "           STOP RUN.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INNER-PGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-FUNC PIC X(4) VALUE 'ISRT'.\n"
        "       01 WS-SSA  PIC X(9) VALUE 'INNERSEG '.\n"
        "       01 WS-IO   PIC X(50).\n"
        "       LINKAGE SECTION.\n"
        "       01 DB-PCB  PIC X(40).\n"
        "       PROCEDURE DIVISION.\n"
        "       INNER-P.\n"
        "           CALL 'CBLTDLI' USING WS-FUNC DB-PCB WS-IO WS-SSA\n"
        "           GOBACK.\n"
        "       END PROGRAM INNER-PGM.\n"
        "       END PROGRAM OUTER-PGM.\n"
    )
    res = parse_cobol(src)
    outer = IMSSegmentAnalyzer().report(res.ast).to_dict()
    assert outer["is_ims_program"] is False
    assert outer["dli_call_count"] == 0
    assert outer["all_segments"] == []

    inner = IMSSegmentAnalyzer().report(res.ast.contained_programs[0]).to_dict()
    assert inner["is_ims_program"] is True
    assert inner["dli_call_count"] == 1
    assert inner["all_segments"] == ["INNERSEG"]
    assert inner["dli_calls"][0]["function_code"] == "ISRT"


def test_b10_ims_cbltdli_qualified_and_binary_long_parmcount() -> None:
    """Qualified parmcounts, pictureless BINARY-LONG parmcounts, and qualified SSAs."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. IMSQUAL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-DLI.\n"
        "          05 WS-PCNT PIC S9(9) COMP VALUE 4.\n"
        "          05 WS-FUNC PIC X(4) VALUE 'GU  '.\n"
        "          05 WS-SSA  PIC X(20) VALUE 'CUSTOMER '.\n"
        "       01 WS-BL-CNT USAGE BINARY-LONG VALUE 4.\n"
        "       01 WS-IO PIC X(50).\n"
        "       LINKAGE SECTION.\n"
        "       01 DB-PCB PIC X(40).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           CALL 'CBLTDLI' USING WS-PCNT OF WS-DLI\n"
        "                                WS-FUNC OF WS-DLI\n"
        "                                DB-PCB\n"
        "                                WS-IO\n"
        "                                WS-SSA OF WS-DLI\n"
        "           CALL 'CBLTDLI' USING WS-BL-CNT\n"
        "                                WS-FUNC IN WS-DLI\n"
        "                                DB-PCB\n"
        "                                WS-IO\n"
        "                                WS-SSA IN WS-DLI\n"
        "           STOP RUN.\n"
    )
    rep = IMSSegmentAnalyzer().report(parse_cobol(src).ast).to_dict()
    assert rep["dli_call_count"] == 2
    for call in rep["dli_calls"]:
        assert call["function_code"] == "GU"
        assert call["pcb_name"] == "DB-PCB"
        assert call["io_area_name"] == "WS-IO"
        assert call["segment_names"] == ["CUSTOMER"]


# ---------------------------------------------------------------------------
# B11: HostVariableResolver respects unit scope
# ---------------------------------------------------------------------------


def test_b11_host_var_resolver_respects_unit_scope() -> None:
    """Nested programs do not leak host variables or trigger false ambiguity."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTER-SQL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-ID PIC S9(9) COMP.\n"
        "       01 WS-OUTER-ONLY PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           EXEC SQL\n"
        "               SELECT COL1 INTO :WS-OUTER-ONLY\n"
        "               FROM MYTAB WHERE ID = :WS-ID\n"
        "           END-EXEC\n"
        "           CALL 'INNER-SQL'\n"
        "           STOP RUN.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INNER-SQL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-ID PIC S9(9) COMP.\n"
        "       01 WS-INNER-ONLY PIC X(20).\n"
        "       PROCEDURE DIVISION.\n"
        "       INNER-P.\n"
        "           EXEC SQL\n"
        "               SELECT COL2 INTO :WS-INNER-ONLY\n"
        "               FROM OTHERTAB WHERE ID = :WS-ID\n"
        "           END-EXEC\n"
        "           GOBACK.\n"
        "       END PROGRAM INNER-SQL.\n"
        "       END PROGRAM OUTER-SQL.\n"
    )
    res = parse_cobol(src)
    outer = HostVariableResolver().resolve(res.ast).to_dict()
    assert outer["ambiguous"] == {}
    assert set(outer["resolved"].keys()) == {"WS-ID", "WS-OUTER-ONLY"}

    inner = HostVariableResolver().resolve(res.ast.contained_programs[0]).to_dict()
    assert inner["ambiguous"] == {}
    assert set(inner["resolved"].keys()) == {"WS-ID", "WS-INNER-ONLY"}


# ---------------------------------------------------------------------------
# B12: BugPatternAnalyzer NUMERIC_NEVER_SET respects level-66 RENAMES writes
# ---------------------------------------------------------------------------


def test_b12_bug_patterns_renames_initializes_numeric_fields() -> None:
    """Writing through a level-66 RENAMES (single or THRU range) sets covered fields."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RENINIT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC 9(4).\n"
        "          05 WS-MID PIC 9(4).\n"
        "          05 WS-B PIC 9(4).\n"
        "       66 WS-ALL RENAMES WS-A THRU WS-B.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           MOVE '000100020003' TO WS-ALL\n"
        "           DISPLAY WS-A WS-MID WS-B\n"
        "           STOP RUN.\n"
    )
    findings = BugPatternAnalyzer().analyze(parse_cobol(src).ast).to_dict()["findings"]
    assert not any(f["kind"] == "NUMERIC_NEVER_SET" for f in findings)


# ---------------------------------------------------------------------------
# B13: BugPatternAnalyzer COMPUTE handles OF/IN-qualified operands
# ---------------------------------------------------------------------------


def test_b13_bug_patterns_compute_handles_qualified_operands() -> None:
    """COMPUTE detects ARITHMETIC_LOSES_DIGITS on OF/IN-qualified duplicate names."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CMPQUAL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 REC-A.\n"
        "          05 AMT PIC 9(6) VALUE 123456.\n"
        "       01 REC-B.\n"
        "          05 AMT PIC 9(6) VALUE 100000.\n"
        "       01 WS-SMALL PIC 9(3) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           COMPUTE WS-SMALL = AMT OF REC-A + AMT IN REC-B\n"
        "           DISPLAY WS-SMALL\n"
        "           STOP RUN.\n"
    )
    findings = BugPatternAnalyzer().analyze(parse_cobol(src).ast).to_dict()["findings"]
    assert any(
        f["kind"] == "ARITHMETIC_LOSES_DIGITS" and f["symbol"] == "WS-SMALL"
        for f in findings
    )
