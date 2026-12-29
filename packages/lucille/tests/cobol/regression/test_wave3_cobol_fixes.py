"""Wave-3 regression tests for lucille.cobol formatter, lint --fix, rename, dialects, and CLI.

Covers all 21 verified Wave-3 fixes:
- Formatter (10): typed literal col-72 split (X/Z/N/NX), parenthesized long
  literal col-72 split, deep-nesting 30-char identifier preservation, 88-level
  DECIMAL-POINT IS COMMA formatting, 88-level WHEN SET TO FALSE numeric-string
  quoting, SPECIAL-NAMES ALPHABET/CLASS ordinal formatting, STOP literal
  quoting, digit-prefixed identifier casing in expressions, inline/out-of-line
  PERFORM FOREVER, and EXEC CICS/IMS quoted literal preservation.
- lint --fix (2): STRING_LITERAL 'END-EVALUATE' ignored in evaluate-other, and
  free-to-fixed >>SOURCE FORMAT FIXED switch preserving cols 73-80.
- rename (5): data-item rename preserving section qualifiers (PERFORM P OF SEC),
  comma-separated and section-qualified GO TO DEPENDING ON targets, OPEN
  options (WITH NO REWIND, REVERSED) and comma-separated OPEN/CLOSE lists,
  free-to-fixed >>SOURCE FORMAT FIXED col-72 overflow guard, and USE FOR
  DEBUGGING ON paragraph references (without breaking data-item rename).
- Dialects (1): ANSI dialect extract_function_calls ignoring unquoted literal
  payloads in CALL/STOP/CANCEL/ENTRY/EVALUATE.
- CLI (3): cobol format --encoding auto -o FILE, cobol format -o <dir> clean
  exit 2, and multi-file cobol lint / cobol parse --caveat-envelope.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.analysis.lint import LintAnalyzer
from lucille.cobol.analysis.lint_fixer import fix_lint_report
from lucille.cobol.analysis.rename import apply_rename, plan_rename
from lucille.cobol.api import main as cobol_main
from lucille.cobol.generators.formatter import FormatOptions, format_program
from lucille.cobol.parser import parse_cobol
from lucille.cobol.plugins.options import DialectType, ErrorRecoveryMode


def _format_roundtrip(
    source: str, *, input_free: bool = False, **opt_kwargs: Any
) -> tuple[str, str]:
    opts = FormatOptions(**opt_kwargs)
    res1 = parse_cobol(
        source, "prog.cbl", preprocess_fixed=not input_free, free_form=input_free
    )
    assert res1.ast is not None and not res1.errors, f"parse1 failed: {res1.errors}"
    out1 = format_program(res1.ast, opts)
    out_free = opts.style == "free"
    res2 = parse_cobol(
        out1, "prog.cbl", preprocess_fixed=not out_free, free_form=out_free
    )
    assert res2.ast is not None and not res2.errors, (
        f"re-parse failed: {res2.errors}\n{out1}"
    )
    out2 = format_program(res2.ast, opts)
    return out1, out2


def _assert_col72(text: str) -> None:
    over = [
        (i, len(line), line)
        for i, line in enumerate(text.split("\n"), start=1)
        if len(line) > 72
    ]
    assert not over, f"lines exceeded col 72: {over}"


# ---------------------------------------------------------------------------
# Formatter regressions (1-10)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pic", "lit"),
    [
        (
            "X(32)",
            "X'0102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F20'",
        ),
        ("X(65)", "Z'" + "A" * 62 + "'"),
        ("N(32)", "N'" + "B" * 60 + "'"),
        (
            "N(16)",
            "NX'004100420043004400450046004700480049004A004B004C004D004E004F0050'",
        ),
    ],
)
def test_formatter_splits_typed_literals_within_col72(pic: str, lit: str) -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F1TYPED.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"       01 WS-X PIC {pic} VALUE {lit}.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, input_free=True, style="fixed")
    _assert_col72(out1)
    assert out1 == out2


def test_formatter_splits_parenthesized_long_literal_within_col72() -> None:
    long_lit = "'" + "A" * 60 + "'"
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F2PAREN.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        f"           MOVE FUNCTION TRIM({long_lit}) TO WS-A.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, input_free=True, style="fixed")
    _assert_col72(out1)
    assert out1 == out2


def test_formatter_deep_nesting_preserves_30char_identifier() -> None:
    opens = "\n".join(" " * (11 + i) + "IF A = 1" for i in range(11))
    closes = "\n".join(" " * (11 + i) + "END-IF" for i in reversed(range(11)))
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F3DEEP.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9 VALUE 1.\n"
        "       01 VERY-LONG-THIRTY-CHAR-IDENT-01 PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        f"{opens}\n"
        "                      MOVE 1 TO VERY-LONG-THIRTY-CHAR-IDENT-01\n"
        f"{closes}.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    _assert_col72(out1)
    assert "VERY-LONG-THIRTY-CHAR-IDENT-01" in out2
    assert out1 == out2


def test_formatter_decimal_point_is_comma_in_level_88() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F4DPC.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           DECIMAL-POINT IS COMMA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-C PIC 9(3)V99 VALUE 0.\n"
        "          88 IS-HALF VALUE 0,50.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "88 IS-HALF VALUE 0,50." in out1
    assert out1 == out2


def test_formatter_level_88_when_set_to_false_keeps_numeric_string_quoted() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F5FALSE.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-FLAG PIC X(4) VALUE 'YES '.\n"
        "          88 FLAG-ON VALUE 'YES ' WHEN SET TO FALSE '1.5'.\n"
        "       01 WS-NEG PIC X(4) VALUE 'POS '.\n"
        "          88 NEG-ON VALUE 'POS ' WHEN SET TO FALSE '-5'.\n"
        "       01 WS-NUM PIC 9(2) VALUE 1.\n"
        "          88 NUM-ON VALUE 1 WHEN SET TO FALSE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "WHEN SET TO FALSE '1.5'." in out1
    assert "WHEN SET TO FALSE '-5'." in out1
    assert "WHEN SET TO FALSE 0." in out1
    assert out1 == out2


def test_formatter_special_names_ordinals_unquoted_and_digits_quoted() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F6ORD.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           ALPHABET MY-ALPHA IS 65 THRU 90\n"
        "           CLASS MY-CLASS IS 49 THRU 58\n"
        "           CLASS DIGITS IS '0' THRU '9'.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "ALPHABET MY-ALPHA IS 65 THRU 90" in out1
    assert "CLASS MY-CLASS IS 49 THRU 58" in out1
    assert "CLASS DIGITS IS '0' THRU '9'." in out1
    assert out1 == out2


def test_formatter_stop_literal_quoting() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F7STOP.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP 'WAIT'.\n"
        "           STOP '12'.\n"
        "           STOP 12.\n"
        "           STOP ZERO.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "STOP 'WAIT'." in out1
    assert "STOP '12'." in out1
    assert "STOP 12." in out1
    assert "STOP ZERO." in out1
    assert "STOP RUN." in out1
    assert out1 == out2


def test_formatter_digit_prefixed_identifier_case_in_expr() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F8IDENT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 01-AMOUNT PIC 9(4) VALUE 10.\n"
        "       01 02-TOTAL  PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       100-MAIN.\n"
        "           COMPUTE 02-TOTAL = 01-AMOUNT + 5.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(
        src, style="fixed", keyword_case="lower", identifier_case="lower"
    )
    assert "compute 02-total = 01-amount + 5." in out1
    assert out1 == out2


def test_formatter_perform_forever_inline_and_out_of_line() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F9FOREVER.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           PERFORM FOREVER\n"
        "               EXIT PERFORM\n"
        "           END-PERFORM.\n"
        "           PERFORM SUB-P FOREVER.\n"
        "           STOP RUN.\n"
        "       SUB-P.\n"
        "           CONTINUE.\n"
    )
    res = parse_cobol(src, "f9.cbl")
    assert res.ast is not None and not res.errors
    performs = res.ast.find_all_by_type("PerformStatement")
    assert len(performs) == 2
    assert performs[0].perform_type == "FOREVER"
    assert performs[0].target_paragraph is None
    assert len(performs[0].inline_statements) == 1
    assert performs[1].perform_type == "FOREVER"
    assert performs[1].target_paragraph == "SUB-P"

    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "PERFORM FOREVER\n" in out1
    assert "END-PERFORM." in out1
    assert "PERFORM SUB-P FOREVER." in out1
    assert out1 == out2


def test_formatter_exec_cics_and_ims_preserve_literal_quotes() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F10EXEC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS\n"
        "               RETURN TRANSID('ABCD') COMMAREA(WS-A)\n"
        "           END-EXEC.\n"
        "           EXEC DLI\n"
        "               GU USING PCB(1) SEGMENT('CUST') INTO(WS-A)\n"
        "           END-EXEC.\n"
        "           STOP RUN.\n"
    )
    out1, out2 = _format_roundtrip(src, style="fixed")
    assert "'ABCD'" in out1 or '"ABCD"' in out1
    assert "'CUST'" in out1 or '"CUST"' in out1
    assert out1 == out2


# ---------------------------------------------------------------------------
# lint --fix regressions (11-12)
# ---------------------------------------------------------------------------


def test_lint_fix_evaluate_other_ignores_string_literal_end_evaluate() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. L1BUG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC 9 VALUE 1.\n"
        "       PROCEDURE DIVISION.\n"
        "           EVALUATE WS-X\n"
        "               WHEN 1\n"
        "                   DISPLAY\n"
        "                       'END-EVALUATE'\n"
        "                   DISPLAY 'OK'\n"
        "           END-EVALUATE.\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(src, "l1.cbl")
    assert res.ast is not None and not res.errors
    report = LintAnalyzer(rules=["evaluate-other"]).analyze(res.ast)
    fixed, summary = fix_lint_report(src, res.ast, report, rules=["evaluate-other"])
    assert summary.applied_count == 1
    lines = fixed.split("\n")
    other_idx = next(i for i, ln in enumerate(lines) if "WHEN OTHER CONTINUE" in ln)
    end_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "END-EVALUATE.")
    assert other_idx == end_idx - 1


def test_lint_fix_free_to_fixed_switch_preserves_id_tag() -> None:
    src = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. L2BUG.\n"
        "DATA DIVISION.\n"
        "LINKAGE SECTION.\n"
        "01 LS-X PIC 9.\n"
        ">>SOURCE FORMAT FIXED\n"
        "       PROCEDURE DIVISION USING LS-X.\n"
        "           STOP RUN.                                                    TAG00001\n"
    )
    res = parse_cobol(src, "l2.cbl")
    assert res.ast is not None and not res.errors
    report = LintAnalyzer(rules=["stop-run-in-subprogram"]).analyze(res.ast)
    fixed, summary = fix_lint_report(
        src, res.ast, report, rules=["stop-run-in-subprogram"]
    )
    assert summary.applied_count == 1
    goback_line = next(ln for ln in fixed.split("\n") if "GOBACK." in ln)
    assert goback_line[72:80] == "TAG00001"


# ---------------------------------------------------------------------------
# rename regressions (13-17)
# ---------------------------------------------------------------------------


def test_rename_data_item_preserves_section_qualifier() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R1BUG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 SHARED-NAME PIC 9 VALUE 1.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-SEC SECTION.\n"
        "           MOVE 2 TO SHARED-NAME.\n"
        "           PERFORM P1 OF SHARED-NAME.\n"
        "           STOP RUN.\n"
        "       SHARED-NAME SECTION.\n"
        "       P1.\n"
        "           DISPLAY SHARED-NAME.\n"
    )
    res = parse_cobol(src, "r1.cbl")
    assert res.ast is not None
    plan = plan_rename(src, res.ast, "SHARED-NAME", "WS-NEW-DATA", kind="data-item")
    assert plan.ok, plan.errors
    renamed = apply_rename(src, plan)
    assert "PERFORM P1 OF SHARED-NAME." in renamed
    assert "SHARED-NAME SECTION." in renamed
    assert "MOVE 2 TO WS-NEW-DATA." in renamed
    assert "DISPLAY WS-NEW-DATA." in renamed


def test_rename_paragraph_comma_and_qualified_goto_targets() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R2BUG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-IDX PIC 9 VALUE 2.\n"
        "       PROCEDURE DIVISION.\n"
        "       SEC-1 SECTION.\n"
        "       MAIN-P.\n"
        "           GO TO P1, P2, P3 DEPENDING ON WS-IDX.\n"
        "           GO TO P1 OF SEC-1 P2 OF SEC-1 DEPENDING ON WS-IDX.\n"
        "       P1.\n"
        "           DISPLAY '1'.\n"
        "       P2.\n"
        "           DISPLAY '2'.\n"
        "       P3.\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(src, "r2.cbl")
    assert res.ast is not None
    plan = plan_rename(src, res.ast, "P2", "P2-RENAMED", kind="paragraph")
    assert plan.ok, plan.errors
    assert len(plan.edits) == 3
    renamed = apply_rename(src, plan)
    assert "GO TO P1, P2-RENAMED, P3 DEPENDING ON WS-IDX." in renamed
    assert "GO TO P1 OF SEC-1 P2-RENAMED OF SEC-1 DEPENDING ON WS-IDX." in renamed


def test_rename_file_open_options_and_comma_close() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R3BUG.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F1 ASSIGN TO 'f1.dat'.\n"
        "           SELECT F2 ASSIGN TO 'f2.dat'.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD F1.\n"
        "       01 R1 PIC X(10).\n"
        "       FD F2.\n"
        "       01 R2 PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT F1 WITH NO REWIND OUTPUT F2.\n"
        "           CLOSE F1, F2.\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(src, "r3.cbl")
    assert res.ast is not None
    plan = plan_rename(src, res.ast, "F2", "F2-RENAMED", kind="file")
    assert plan.ok, plan.errors
    assert len(plan.edits) == 4
    renamed = apply_rename(src, plan)
    assert "OPEN INPUT F1 WITH NO REWIND OUTPUT F2-RENAMED." in renamed
    assert "CLOSE F1, F2-RENAMED." in renamed


def test_rename_free_to_fixed_switch_enforces_col72_overflow() -> None:
    src = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. R4BUG.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 WS-A PIC 9 VALUE 1.\n"
        ">>SOURCE FORMAT FIXED\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE 1                                            TO WS-A.   TAG00001\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(src, "r4.cbl")
    assert res.ast is not None
    plan = plan_rename(src, res.ast, "WS-A", "WS-VERY-LONG-DATA-ITEM-NAME")
    assert not plan.ok
    assert any("column 72" in err for err in plan.errors)


def test_rename_use_for_debugging_on_paragraph_and_data_item() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R5BUG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-DBG PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       DECLARATIVES.\n"
        "       DBG-SEC SECTION.\n"
        "           USE FOR DEBUGGING ON MY-PARA, WS-DBG.\n"
        "       DBG-P.\n"
        "           DISPLAY 'DBG'.\n"
        "       END DECLARATIVES.\n"
        "       MAIN-SEC SECTION.\n"
        "       MY-PARA.\n"
        "           DISPLAY WS-DBG.\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(src, "r5.cbl")
    assert res.ast is not None
    para_plan = plan_rename(src, res.ast, "MY-PARA", "NEW-PARA", kind="paragraph")
    assert para_plan.ok, para_plan.errors
    assert len(para_plan.edits) == 2

    data_plan = plan_rename(src, res.ast, "WS-DBG", "WS-DEBUG", kind="data-item")
    assert data_plan.ok, data_plan.errors
    assert len(data_plan.edits) == 3


# ---------------------------------------------------------------------------
# Dialects regression (18)
# ---------------------------------------------------------------------------


def test_ansi_dialect_ignores_quoted_literals_in_call_stop_cancel_entry_evaluate() -> (
    None
):
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. D1LIT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(30).\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'FUNCTION BIT-OF(X)'.\n"
        "           STOP 'FUNCTION HEX-OF(X)'.\n"
        "           CANCEL 'FUNCTION UUID4'.\n"
        "           ENTRY 'FUNCTION BIT-OF(X)'.\n"
        "           EVALUATE WS-A\n"
        "               WHEN 'FUNCTION BIT-OF(X)'\n"
        "                   CONTINUE\n"
        "           END-EVALUATE.\n"
        "           STOP RUN.\n"
    )
    res = parse_cobol(
        src,
        "d1.cbl",
        dialect=DialectType.ANSI_COBOL,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not res.errors, f"Unexpected ANSI errors: {res.errors}"


# ---------------------------------------------------------------------------
# CLI regressions (19-21)
# ---------------------------------------------------------------------------


def test_cli_format_encoding_auto_with_output_and_dir_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prog = tmp_path / "clean.cbl"
    prog.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CLIFMT.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "out.cbl"
    rc = cobol_main(
        ["format", str(prog), "--encoding", "auto", "-o", str(out_file)],
        prog="lu cobol",
    )
    assert rc == 0
    assert out_file.is_file()
    assert "PROGRAM-ID. CLIFMT." in out_file.read_text(encoding="utf-8")

    out_dir = tmp_path / "adir"
    out_dir.mkdir()
    rc_dir = cobol_main(["format", str(prog), "-o", str(out_dir)], prog="lu cobol")
    captured = capsys.readouterr()
    assert rc_dir == 2
    assert "Traceback" not in captured.err


def test_cli_multi_file_lint_and_parse_preserve_caveat_envelope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CPYPRG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY MISSING-CPY.\n"
        "       01 WS-X PIC 9.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    a = tmp_path / "A.cbl"
    b = tmp_path / "B.cbl"
    a.write_text(src, encoding="utf-8")
    b.write_text(src, encoding="utf-8")

    rc_lint = cobol_main(
        ["lint", str(a), str(b), "--format", "json", "--caveat-envelope"],
        prog="lu cobol",
    )
    assert rc_lint == 0
    lint_doc = json.loads(capsys.readouterr().out)
    assert len(lint_doc["files"]) == 2
    assert all("caveat_envelope" in item for item in lint_doc["files"])
    assert all(
        item["caveat_envelope"]["complete"] is False for item in lint_doc["files"]
    )

    rc_parse = cobol_main(
        ["parse", str(a), str(b), "--caveat-envelope"],
        prog="lu cobol",
    )
    assert rc_parse == 0
    parse_docs = json.loads(capsys.readouterr().out)
    assert isinstance(parse_docs, list) and len(parse_docs) == 2
    assert all("caveat_envelope" in item for item in parse_docs)
    assert all(item["caveat_envelope"]["complete"] is False for item in parse_docs)
