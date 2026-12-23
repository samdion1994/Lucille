"""Edge-case unit tests for complexity-refactored COBOL core modules.

Covers the 10 edge-case gaps identified in the PR #232 adversarial review across:
- ``preprocess/copy_statement_parser.py``
- ``_source_text/normalize.py``
- ``generators/flowchart.py``
- ``generators/data/editing.py``
- ``cli/commands/check.py``
- ``cli/commands/data.py``
- ``cli/commands/source.py``
"""

from __future__ import annotations

import argparse
import io
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol._source_text.normalize import (
    preprocess_conditional_compilation,
    strip_compiler_directives,
)
from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    FlowNode,
    ProgramFlowReport,
)
from lucille.cobol.analysis.reference_check import (
    ReferenceCheckReport,
    ReferenceFinding,
)
from lucille.cobol.cli.commands.check import (
    _emit_hook_result,
    _resolve_check_baseline,
)
from lucille.cobol.cli.commands.data import _cmd_gen_data
from lucille.cobol.cli.commands.source import _resolve_path
from lucille.cobol.generators.data.editing import deedit_numeric
from lucille.cobol.generators.flowchart import (
    DotFlowchartGenerator,
    FlowchartOptions,
    MermaidFlowchartGenerator,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parser import parse_cobol
from lucille.cobol.preprocess.copy_statement_parser import (
    CopyStatementLexer,
    ReplacingClause,
    apply_replacing_clauses,
)

# ---------------------------------------------------------------------------
# Gaps 1–3: preprocess/copy_statement_parser.py
# ---------------------------------------------------------------------------


def test_sql_include_missing_end_exec_warns_and_continues() -> None:
    """Gap 1: EXEC SQL INCLUDE without END-EXEC warns, skips, and keeps parsing COPY."""
    source = "       EXEC SQL INCLUDE MYMEM\n       COPY GOODMEM.\n"
    lexer = CopyStatementLexer(source, source_file="TEST.cbl", sql_include=True)
    stmts = lexer.tokenize_copy_statements()

    assert [s.member_name for s in stmts] == ["GOODMEM"]
    assert any(
        "MYMEM" in w and "has no END-EXEC and was ignored" in w for w in lexer.warnings
    )


def test_apply_replacing_all_empty_clauses_preserves_content_and_origins() -> None:
    """Gap 2: When every clause compiles to None, content and line_origins stay intact."""
    content = (
        "       01 WS-REC.\n          05 WS-A PIC X(4).\n          05 WS-B PIC 9(4)."
    )
    origins: list[int] = []
    result = apply_replacing_clauses(
        content,
        [ReplacingClause("", "X")],
        line_origins=origins,
    )

    assert result == content
    assert origins == [1, 2, 3]


def test_select_replacing_match_rejects_quoted_fallback_crossing_comment() -> None:
    """Gap 3: Inside a literal, quoted fallback match crossing a * comment is rejected."""
    # Line 1 holds literal 'A B ' (space after B satisfies c0's (?!['"]) lookahead)
    # followed by an open quote; line 2 is a fixed-format comment line (* at col 7).
    # Non-quoted c0 has longer find_text via extra spaces, so code_pattern matches c0
    # first inside the literal, then falls back to literal_pattern where quote-bearing
    # c1 ("A B ' ' *") matches across the '*' comment line — rejected on L1646.
    content = "       MOVE 'A B ' '\n      *\n       TO WS-OUT.\n"
    clauses = [
        ReplacingClause("A         B", "NONQUOTED"),
        ReplacingClause("A B ' ' *", "QUOTED"),
    ]
    result = apply_replacing_clauses(content, clauses, indicator_position=6)

    assert result == content


# ---------------------------------------------------------------------------
# Gaps 4–5: _source_text/normalize.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "condition_line",
    [
        ">>IF (A = 1",
        ">>IF DEFINED(1)",
        ">>IF DEFINED(FOO",
        ">>IF DEFINED(FOO BAR)",
    ],
)
def test_malformed_conditional_directives_take_false_branch_with_warning(
    condition_line: str,
) -> None:
    """Gap 4: Malformed parenthesized/DEFINED() conditions warn and take ELSE branch."""
    source = (
        f"       {condition_line}\n"
        "       MOVE 1 TO WS-A.\n"
        "       >>ELSE\n"
        "       MOVE 2 TO WS-A.\n"
        "       >>END-IF\n"
    )
    warnings: list[str] = []
    out = preprocess_conditional_compilation(
        source, defined_symbols={"A": "1", "FOO": "1"}, warnings=warnings
    )

    assert warnings
    assert "MOVE 1 TO WS-A." not in out
    assert "MOVE 2 TO WS-A." in out


def test_strip_directives_keeps_orphan_continuation_before_id_div() -> None:
    """Gap 5a: A '-' continuation line before ID DIV with no CBL/PROCESS stays verbatim."""
    orphan = "000100-    CONTINUED-TEXT\n"
    source = (
        orphan + "000200 IDENTIFICATION DIVISION.\n" + "000300 PROGRAM-ID. TESTPGM.\n"
    )
    result = strip_compiler_directives(source, preserve_line_numbers=True)

    assert result.startswith(orphan)


def test_strip_directives_drops_cbl_continuation_when_not_preserving_lines() -> None:
    """Gap 5b: CBL continuation line is dropped (not blanked) when preserve_line_numbers=False."""
    source = (
        "000100 CBL LIST,\n"
        "000200-    MAP\n"
        "000300 IDENTIFICATION DIVISION.\n"
        "000400 PROGRAM-ID. TESTPGM.\n"
    )
    result = strip_compiler_directives(source, preserve_line_numbers=False)

    assert result.splitlines() == [
        "000300 IDENTIFICATION DIVISION.",
        "000400 PROGRAM-ID. TESTPGM.",
    ]


# ---------------------------------------------------------------------------
# Gap 6: generators/flowchart.py
# ---------------------------------------------------------------------------


def test_flowchart_suppresses_edge_to_unreachable_target() -> None:
    """Gap 6: Edge from reachable to unreachable node is omitted when show_unreachable=False."""
    report = ProgramFlowReport(
        program_name="DEMO",
        nodes=[
            FlowNode(
                name="MAIN",
                procedure_type="PARAGRAPH",
                location=SourceLocation(10, 8),
                statement_count=1,
                is_entry_point=True,
                is_exit_point=True,
            ),
            FlowNode(
                name="DEAD-PARA",
                procedure_type="PARAGRAPH",
                location=SourceLocation(20, 8),
                statement_count=1,
            ),
        ],
        edges=[
            FlowEdge(
                source="MAIN",
                target="DEAD-PARA",
                edge_type=FlowEdgeType.PERFORM,
                location=SourceLocation(11, 12),
            ),
        ],
        unreachable_nodes=["DEAD-PARA"],
    )
    opts = FlowchartOptions(show_unreachable=False)

    mermaid = MermaidFlowchartGenerator().generate(report, opts)
    dot = DotFlowchartGenerator().generate(report, opts)

    assert "MAIN" in mermaid
    assert "DEAD_PARA" not in mermaid
    assert "DEAD-PARA" not in mermaid

    assert "MAIN" in dot
    assert "DEAD_PARA" not in dot
    assert "DEAD-PARA" not in dot


# ---------------------------------------------------------------------------
# Gap 7: generators/data/editing.py
# ---------------------------------------------------------------------------


def test_deedit_numeric_rejects_wrong_length_strings() -> None:
    """Gap 7: deedit_numeric returns None for text shorter or longer than picture width."""
    assert deedit_numeric("ZZ9.99", "1.00") is None
    assert deedit_numeric("ZZ9.99", "  123.45") is None
    # Sanity check: exact width (6 chars) succeeds
    assert deedit_numeric("ZZ9.99", "  1.00") == (100, False)


# ---------------------------------------------------------------------------
# Gap 8: cli/commands/check.py
# ---------------------------------------------------------------------------


def test_resolve_check_baseline_unborn_repo_and_explicit_ref(tmp_path: Path) -> None:
    """Gap 8a: _resolve_check_baseline returns None on unborn repo and preserves explicit ref."""
    subprocess.run(
        ["git", "init", "-q"],
        cwd=tmp_path,
        check=True,
    )
    args_default = argparse.Namespace(baseline=None, since=None)
    assert _resolve_check_baseline(args_default, str(tmp_path)) is None

    args_explicit = argparse.Namespace(baseline="v1.0", since=None)
    assert _resolve_check_baseline(args_explicit, str(tmp_path)) == "v1.0"


def test_emit_hook_result_checked_through_program_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Gap 8b: Hook finding in a copybook whose program has reason 'changed' prints checked-through."""
    finding = ReferenceFinding(
        rule="undefined-name",
        severity="error",
        file="cpy/COPY1.cpy",
        line=10,
        message="WS-MISSING is not defined",
        program="src/PROG1.cbl",
    )
    report = ReferenceCheckReport(
        findings=[finding],
        reasons={"src/PROG1.cbl": "changed"},
    )
    changed_file = str(tmp_path / "src" / "PROG1.cbl")

    with pytest.raises(SystemExit) as exc_info:
        _emit_hook_result(report, [finding], [changed_file], str(tmp_path))

    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "(checked through src/PROG1.cbl)" in err
    assert "src/PROG1.cbl" in err


# ---------------------------------------------------------------------------
# Gap 9: cli/commands/data.py
# ---------------------------------------------------------------------------


def _make_gen_data_args(file: Path, **overrides: Any) -> argparse.Namespace:
    defaults: dict[str, Any] = {
        "file": str(file),
        "encoding": None,
        "copybook_path": None,
        "list_records": False,
        "output_format": "csv",
        "rows": 3,
        "seed": 42,
        "include_filler": False,
        "include_redefines": False,
        "no_expand_occurs": False,
        "max_occurs": None,
        "ignore_values": False,
        "no_semantic": False,
        "header_style": "short",
        "unique": [],
        "blank_rate": 0.0,
        "record_varying": None,
        "record": None,
        "view": None,
        "describe": False,
        "compact": False,
        "output": None,
        "charset": "ascii",
        "endian": "auto",
        "record_format": "fixed",
        "record_separator": "none",
        "mask": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_gen_data_record_writes_exact_bytes_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gap 9a: gen-data --format record without -o writes exact raw bytes to stdout."""
    copybook = tmp_path / "CUST.cpy"
    copybook.write_text(
        "       01 CUST-REC.\n"
        "          05 CUST-ID   PIC 9(4).\n"
        "          05 CUST-NAME PIC X(6).\n",
        encoding="utf-8",
    )
    raw_buf = io.BytesIO()
    fake_stdout = io.TextIOWrapper(raw_buf, encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", fake_stdout)

    args = _make_gen_data_args(copybook, output_format="record", rows=3)
    _cmd_gen_data(args)

    # 3 rows * (4 + 6) bytes = 30 bytes
    assert len(raw_buf.getvalue()) == 30


def test_gen_data_record_unwritable_output_exits_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Gap 9a (error path): gen-data --format record -o to unwritable path fails cleanly."""
    copybook = tmp_path / "CUST.cpy"
    copybook.write_text(
        "       01 CUST-REC.\n          05 CUST-ID   PIC 9(4).\n",
        encoding="utf-8",
    )
    bad_output = tmp_path / "missing_dir" / "out.dat"
    args = _make_gen_data_args(
        copybook, output_format="record", rows=1, output=str(bad_output)
    )
    with pytest.raises(SystemExit) as exc_info:
        _cmd_gen_data(args)

    assert exc_info.value.code != 0
    assert "Cannot write output file" in capsys.readouterr().err


def test_gen_data_list_records_no_01_items_exits_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Gap 9b: --list-records on a copybook without 01-level items fails cleanly."""
    copybook = tmp_path / "EMPTY.cpy"
    copybook.write_text("      * Comment only copybook\n", encoding="utf-8")

    args = _make_gen_data_args(copybook, list_records=True)
    with pytest.raises(SystemExit) as exc_info:
        _cmd_gen_data(args)

    assert exc_info.value.code != 0
    assert "error:" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Gap 10: cli/commands/source.py
# ---------------------------------------------------------------------------


def test_resolve_path_level3_paragraph_statement_filter_and_error_hints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Gap 10: _resolve_path resolves section.paragraph, section.STMT, and lists hints on miss."""
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PATHDEMO.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC X(4).\n"
        "       01 WS-Y PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-SEC SECTION.\n"
        "       P1.\n"
        "           DISPLAY 'A'.\n"
        "       P2.\n"
        "           DISPLAY 'B'.\n"
        "           MOVE WS-X TO WS-Y.\n"
        "           STOP RUN.\n"
    )
    result = parse_cobol(source)
    assert result.ast is not None

    # 1. Paragraph lookup inside section
    para = _resolve_path(result.ast, "procedure.MAIN-SEC.P1")
    assert isinstance(para, dict)
    assert para["paragraph_name"] == "P1"

    # 2. Statement-type filter across all paragraphs in the section
    displays = _resolve_path(result.ast, "procedure.MAIN-SEC.DISPLAY")
    assert isinstance(displays, list)
    assert len(displays) == 2
    assert all(stmt["statement_type"] == "DISPLAY" for stmt in displays)

    # 3. Unmatched 3rd component reports both statement types and paragraphs
    with pytest.raises(SystemExit) as exc_info:
        _resolve_path(result.ast, "procedure.MAIN-SEC.NOPE")

    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert "statement types:" in err
    assert "paragraphs:" in err
    assert "P1" in err
    assert "P2" in err
