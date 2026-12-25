"""Unit tests for deterministic lint autofixes (lint_fixer.py) and lint --fix CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from lucille.cobol.analysis.lint import (
    LintAnalyzer,
    LintFinding,
    LintReport,
    add_line_length_findings,
)
from lucille.cobol.analysis.lint_fixer import (
    FIXABLE_RULES,
    SourceEdit,
    apply_edits,
    fix_lint_report,
)
from lucille.cobol.cli.commands.lint import _build_lint_parser, _cmd_lint
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parser import parse_cobol, parse_cobol_with_expansion
from lucille.core.lines import split_source_lines


def _run_lint_cli(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    _build_lint_parser(sub)
    args = parser.parse_args(["lint", *argv])
    _cmd_lint(args)
    return args


class TestApplyEdits:
    def test_empty_edits_returns_source_unchanged(self) -> None:
        source = "LINE1\nLINE2\n"
        assert apply_edits(source, []) == source

    def test_preserves_crlf_and_applies_multiple_edits(self) -> None:
        source = "000100     STOP RUN.\r\n000200     DISPLAY 'OK'.\r\n"
        edits = [
            SourceEdit(1, 12, 1, 20, "GOBACK", "stop-run-in-subprogram", "replace"),
            SourceEdit(2, 1, 2, 1, "      * NOTE\r\n", "evaluate-other", "insert"),
        ]
        result = apply_edits(source, edits)
        assert (
            result
            == "000100     GOBACK.\r\n      * NOTE\r\n000200     DISPLAY 'OK'.\r\n"
        )

    def test_rejects_overlapping_edits(self) -> None:
        source = "000100     STOP RUN.\n"
        edits = [
            SourceEdit(1, 12, 1, 18, "A", "r1", "e1"),
            SourceEdit(1, 15, 1, 20, "B", "r2", "e2"),
        ]
        with pytest.raises(ValueError, match="overlapping edits"):
            apply_edits(source, edits)

    def test_rejects_out_of_range_coordinates(self) -> None:
        source = "000100     STOP RUN.\n"
        with pytest.raises(ValueError, match="out of range"):
            apply_edits(source, [SourceEdit(5, 1, 5, 2, "X", "r", "bad")])
        with pytest.raises(ValueError, match="column out of range"):
            apply_edits(source, [SourceEdit(1, 1, 1, 99, "X", "r", "bad")])


class TestLineLengthFix:
    def test_trims_trailing_blanks_beyond_col_72(self) -> None:
        padded = "000500     STOP RUN." + (" " * 65)
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. LONGLN.\n"
            "000300 PROCEDURE DIVISION.\n"
            "000400 MAIN-PARA.\n"
            f"{padded}\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["dead-code"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report, rules=["line-length"])
        assert summary.applied_count == 1
        assert summary.fixed_by_rule == {"line-length": 1}
        fixed_lines = split_source_lines(fixed)
        assert fixed_lines[4] == "000500     STOP RUN."
        assert len(fixed_lines[4]) <= 72

    def test_preserves_cols_1_to_72_before_continuation_line(self) -> None:
        cont_head = "000500     DISPLAY 'HELLO" + (" " * 60)
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. CONTPROG.\n"
            "000300 PROCEDURE DIVISION.\n"
            "000400 MAIN-PARA.\n"
            f"{cont_head}\n"
            "000600-    'WORLD'.\n"
            "000700     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintReport()
        fixed, summary = fix_lint_report(source, ast, report, rules=["line-length"])
        assert summary.applied_count == 1
        fixed_lines = split_source_lines(fixed)
        assert len(fixed_lines[4]) == 72

    def test_trims_trailing_blanks_past_col_80_preserving_id_stamp(self) -> None:
        line_with_stamp = "000500     STOP RUN.".ljust(72) + "TAG00001" + "     "
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. STAMPPG.\n"
            "000300 PROCEDURE DIVISION.\n"
            "000400 MAIN-PARA.\n"
            f"{line_with_stamp}\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintReport()
        fixed, summary = fix_lint_report(source, ast, report, rules=["line-length"])
        assert summary.applied_count == 1
        fixed_lines = split_source_lines(fixed)
        assert len(fixed_lines[4]) == 80
        assert fixed_lines[4][72:80] == "TAG00001"

    def test_skips_non_blank_text_past_col_72(self) -> None:
        overflow = "000500     DISPLAY 'A VERY LONG MESSAGE THAT RUNS PAST COLUMN SEVENTY TWO'."
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. OVER72.\n"
            "000300 PROCEDURE DIVISION.\n"
            "000400 MAIN-PARA.\n"
            f"{overflow}\n"
            "000600     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintReport(
            findings=[
                LintFinding(
                    rule="line-length",
                    severity="warning",
                    message="text runs past column 72",
                    location=SourceLocation(5, 73),
                    kind="TEXT_PAST_COLUMN_72",
                )
            ]
        )
        fixed, summary = fix_lint_report(source, ast, report, rules=["line-length"])
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "non-blank text" in summary.skipped[0].reason


class TestStopRunFix:
    def test_replaces_stop_run_with_goback_and_preserves_id_area(self) -> None:
        stop_line = "000900     STOP RUN.".ljust(72) + "ID000900"
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. SUBPGM.\n"
            "000300 DATA DIVISION.\n"
            "000400 LINKAGE SECTION.\n"
            "000500 01  LK-ARG PIC X(10).\n"
            "000600 PROCEDURE DIVISION USING LK-ARG.\n"
            "000700 MAIN-PARA.\n"
            "000800     DISPLAY LK-ARG\n"
            f"{stop_line}\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["stop-run-in-subprogram"]).analyze(ast)
        assert len(report.findings) == 1

        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        assert summary.fixed_by_rule == {"stop-run-in-subprogram": 1}
        fixed_lines = split_source_lines(fixed)
        assert fixed_lines[8].startswith("000900     GOBACK.")
        assert fixed_lines[8][72:80] == "ID000900"
        assert len(fixed_lines[8]) == 80

        reparsed = parse_cobol(fixed)
        assert reparsed.success and reparsed.ast is not None
        after = LintAnalyzer(["stop-run-in-subprogram"]).analyze(reparsed.ast)
        assert after.findings == []

    def test_skips_stop_run_with_returning_clause(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SUBRET.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-RC PIC 9(4) VALUE 0.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-A PIC X(4).\n"
            "       PROCEDURE DIVISION USING LK-A.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY LK-A\n"
            "           STOP RUN RETURNING WS-RC.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["stop-run-in-subprogram"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report)
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "RETURNING" in summary.skipped[0].reason


class TestEvaluateOtherFix:
    def test_inserts_when_other_continue_before_end_evaluate(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EVALFIX.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-CODE PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EVALUATE WS-CODE\n"
            "               WHEN 'A'\n"
            "                   DISPLAY 'ALPHA'\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        assert len(report.findings) == 1

        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        assert "               WHEN OTHER CONTINUE\n           END-EVALUATE" in fixed

        reparsed = parse_cobol(fixed)
        assert reparsed.success and reparsed.ast is not None
        after = LintAnalyzer(["evaluate-other"]).analyze(reparsed.ast)
        assert after.findings == []

    def test_skips_when_col_72_width_does_not_permit(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EVALWIDE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-CODE PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            + (" " * 55)
            + "EVALUATE WS-CODE\n"
            + (" " * 57)
            + "WHEN 'A'\n"
            + (" " * 59)
            + "CONTINUE\n"
            + (" " * 55)
            + "END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        assert len(report.findings) == 1
        fixed, summary = fix_lint_report(source, ast, report)
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "column 72" in summary.skipped[0].reason

    def test_skips_when_end_evaluate_shares_line_with_code(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EVALINLINE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-CODE PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EVALUATE WS-CODE\n"
            "               WHEN 'A' DISPLAY 'A' END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report)
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "shares a line" in summary.skipped[0].reason


class TestNextSentenceFix:
    def test_replaces_next_sentence_inside_explicit_end_if(self) -> None:
        ns_line = "001000         NEXT SENTENCE".ljust(72) + "TAG00010"
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. NSFIX.\n"
            "000300 DATA DIVISION.\n"
            "000400 WORKING-STORAGE SECTION.\n"
            "000500 01  WS-FLG PIC X VALUE 'Y'.\n"
            "000600 PROCEDURE DIVISION.\n"
            "000700 MAIN-PARA.\n"
            "000800     IF WS-FLG = 'Y'\n"
            "000900         CONTINUE\n"
            "000950     ELSE\n"
            f"{ns_line}\n"
            "001100     END-IF\n"
            "001200     DISPLAY 'AFTER'\n"
            "001300     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["next-sentence"]).analyze(ast)
        assert len(report.findings) == 1

        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        fixed_lines = split_source_lines(fixed)
        assert "CONTINUE" in fixed_lines[10]
        assert "NEXT SENTENCE" not in fixed_lines[10]
        assert fixed_lines[10].startswith("001000")
        assert fixed_lines[10][72:80] == "TAG00010"

        reparsed = parse_cobol(fixed)
        assert reparsed.success and reparsed.ast is not None
        after = LintAnalyzer(["next-sentence"]).analyze(reparsed.ast)
        assert after.findings == []

    def test_skips_next_sentence_outside_explicit_end_if(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NOPERIOD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-FLG PIC X VALUE 'Y'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           IF WS-FLG = 'Y'\n"
            "               NEXT SENTENCE.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        synthetic = LintReport(
            findings=[
                LintFinding(
                    rule="next-sentence",
                    severity="warning",
                    message="synthetic",
                    location=SourceLocation(9, 9),
                    kind="NEXT_SENTENCE_IN_END_IF",
                )
            ]
        )
        fixed, summary = fix_lint_report(source, ast, synthetic)
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "explicit END-IF" in summary.skipped[0].reason


class TestSelfAssignmentFix:
    def test_comments_out_standalone_fixed_format_self_move(self) -> None:
        move_line = "000800     MOVE WS-A TO WS-A".ljust(72) + "ID000800"
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. SELFMV.\n"
            "000300 DATA DIVISION.\n"
            "000400 WORKING-STORAGE SECTION.\n"
            "000500 01  WS-A PIC 9(4) VALUE 1.\n"
            "000600 PROCEDURE DIVISION.\n"
            "000700 MAIN-PARA.\n"
            f"{move_line}\n"
            "000900     DISPLAY WS-A\n"
            "001000     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(ast)
        assert len(report.findings) == 1

        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        fixed_lines = split_source_lines(fixed)
        assert fixed_lines[7][0:6] == "000800"
        assert fixed_lines[7][6] == "*"
        assert fixed_lines[7][72:80] == "ID000800"

        reparsed = parse_cobol(fixed)
        assert reparsed.success and reparsed.ast is not None
        after = LintAnalyzer(["self-assignment"]).analyze(reparsed.ast)
        assert after.findings == []

    def test_comments_out_standalone_free_format_self_move(self) -> None:
        source = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. SELFFREE.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-A PIC 9(4) VALUE 1.\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    MOVE WS-A TO WS-A\n"
            "    DISPLAY WS-A\n"
            "    STOP RUN.\n"
        )
        ast = parse_cobol(source, free_form=True, preprocess_fixed=False).ast
        assert ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report, fixed_format=False)
        assert summary.applied_count == 1
        assert "    *> MOVE WS-A TO WS-A\n" in fixed

    def test_skips_multi_target_self_move(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MULTIMV.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       01  WS-B PIC 9(4) VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-A TO WS-A WS-B\n"
            "           DISPLAY WS-B\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report)
        assert fixed == source
        assert summary.applied_count == 0
        assert "multiple targets" in summary.skipped[0].reason

    def test_skips_sole_statement_in_if_branch_and_sentence_closing_period(
        self,
    ) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. UNSAFEMV.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           IF WS-A = 1\n"
            "               MOVE WS-A TO WS-A\n"
            "           END-IF\n"
            "           DISPLAY WS-A\n"
            "           MOVE WS-A TO WS-A.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(ast)
        assert len(report.findings) == 2
        fixed, summary = fix_lint_report(source, ast, report)
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 2


class TestCopybookAndFilterGuards:
    def test_skips_copybook_origin_findings(self, tmp_path: Path) -> None:
        cpy = tmp_path / "SUBCOPY.cpy"
        cpy.write_text("           MOVE WS-A TO WS-A\n", encoding="utf-8")
        main = tmp_path / "MAIN.cbl"
        main_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MAINCPY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           COPY SUBCOPY.\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        )
        main.write_text(main_src, encoding="utf-8")
        res = parse_cobol_with_expansion(
            main_src, filename=str(main), copybook_paths=[str(tmp_path)]
        )
        assert res.ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(res.ast)
        assert len(report.findings) == 1

        fixed, summary = fix_lint_report(
            main_src,
            res.ast,
            report,
            source_file=str(main),
            source_map=res.expansion_source_map,
        )
        assert fixed == main_src
        assert summary.applied_count == 0
        assert summary.skipped_count == 1
        assert "copybook" in summary.skipped[0].reason

    def test_records_unfixable_and_filtered_rules_in_skipped(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MIXED.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-UNUSED PIC X(5).\n"
            "       01  WS-A PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-A TO WS-A\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["unused-variables", "self-assignment"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report, rules=["evaluate-other"])
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 2
        reasons = {s.rule: s.reason for s in summary.skipped}
        assert "no deterministic autofix" in reasons["unused-variables"]
        assert "excluded" in reasons["self-assignment"]
        data = summary.to_dict()
        assert data["applied_count"] == 0
        assert data["skipped_count"] == 2
        assert isinstance(data["caveats"], list)
        assert set(FIXABLE_RULES) == {
            "line-length",
            "stop-run-in-subprogram",
            "evaluate-other",
            "next-sentence",
            "self-assignment",
        }


class TestLintCliFix:
    def test_dry_run_without_fix_exits_2(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        prog = tmp_path / "P.cbl"
        prog.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n",
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as exc:
            _run_lint_cli([str(prog), "--dry-run"])
        assert exc.value.code == 2
        assert "--dry-run requires --fix" in capsys.readouterr().err

    def test_fix_dry_run_does_not_modify_file_and_emits_diff(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        original = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SUBFIX.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-X PIC X(4).\n"
            "       PROCEDURE DIVISION USING LK-X.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY LK-X\n"
            "           STOP RUN.\n"
        )
        prog = tmp_path / "SUBFIX.cbl"
        prog.write_text(original, encoding="utf-8")

        _run_lint_cli(
            [str(prog), "--rule", "stop-run-in-subprogram", "--fix", "--dry-run"]
        )
        payload = json.loads(capsys.readouterr().out)
        assert prog.read_text(encoding="utf-8") == original
        assert payload["fix"]["dry_run"] is True
        assert payload["fix"]["written"] is False
        assert payload["fix"]["applied_count"] == 1
        assert "-           STOP RUN." in payload["fix"]["diff"]
        assert "+           GOBACK." in payload["fix"]["diff"]

    def test_fix_writes_atomically_and_clears_findings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        original = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SUBFIX2.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-X PIC X(4).\n"
            "       PROCEDURE DIVISION USING LK-X.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY LK-X\n"
            "           STOP RUN.\n"
        )
        prog = tmp_path / "SUBFIX2.cbl"
        prog.write_text(original, encoding="utf-8")

        _run_lint_cli(
            [
                str(prog),
                "--rule",
                "stop-run-in-subprogram",
                "--fix",
                "--fail-on",
                "warning",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        updated = prog.read_text(encoding="utf-8")
        assert "GOBACK." in updated
        assert "STOP RUN" not in updated
        assert payload["fix"]["written"] is True
        assert payload["fix"]["applied_count"] == 1
        assert payload["findings"] == []

    def test_multi_file_fix_dry_run_and_apply(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src1 = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. S1.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-A PIC X.\n"
            "       PROCEDURE DIVISION USING LK-A.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY LK-A\n"
            "           STOP RUN.\n"
        )
        src2 = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. S2.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-X PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-X TO WS-X\n"
            "           DISPLAY WS-X\n"
            "           STOP RUN.\n"
        )
        f1 = tmp_path / "S1.cbl"
        f2 = tmp_path / "S2.cbl"
        f1.write_text(src1, encoding="utf-8")
        f2.write_text(src2, encoding="utf-8")

        _run_lint_cli(
            [
                str(f1),
                str(f2),
                "--rule",
                "stop-run-in-subprogram",
                "--rule",
                "self-assignment",
                "--fix",
                "--dry-run",
                "--format",
                "text",
            ]
        )
        out = capsys.readouterr().out
        assert "dry-run: would apply 1 edit(s)" in out
        assert f1.read_text(encoding="utf-8") == src1
        assert f2.read_text(encoding="utf-8") == src2

        _run_lint_cli(
            [
                str(f1),
                str(f2),
                "--rule",
                "stop-run-in-subprogram",
                "--rule",
                "self-assignment",
                "--fix",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert "GOBACK." in f1.read_text(encoding="utf-8")
        assert "      *    MOVE WS-X TO WS-X" in f2.read_text(encoding="utf-8")
        assert all(entry["fix"]["written"] is True for entry in payload["files"])
        assert payload["summary"]["total"] == 0

    def test_add_line_length_findings_with_fixer_round_trip(
        self, tmp_path: Path
    ) -> None:
        prog = tmp_path / "PAD.cbl"
        padded = "       STOP RUN." + (" " * 70)
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PAD.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            f"{padded}\n"
        )
        prog.write_text(src, encoding="utf-8")
        ast = parse_cobol(src).ast
        assert ast is not None
        report = LintAnalyzer(["dead-code"]).analyze(ast)
        add_line_length_findings(report, str(prog))
        fixed, summary = fix_lint_report(
            src, ast, report, rules=["line-length"], source_file=str(prog)
        )
        assert summary.applied_count == 1
        assert all(len(ln) <= 72 for ln in split_source_lines(fixed))


class TestLintFixerEdgeCases:
    def test_mixed_source_format_and_lowercase_stop_run_and_next_sentence(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MIXEDFMT.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-FLG PIC X.\n"
            "       PROCEDURE DIVISION USING LK-FLG.\n"
            "       >>SOURCE FORMAT FREE\n"
            "       MAIN-PARA.\n"
            "           if lk-flg = 'Y'\n"
            "               next sentence\n"
            "           end-if\n"
            "           display lk-flg\n"
            "           stop run.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["stop-run-in-subprogram", "next-sentence"]).analyze(ast)
        assert len(report.findings) == 2
        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 2
        assert "continue" in fixed
        assert "goback." in fixed

    def test_nested_evaluate_and_period_terminated_evaluate(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NESTE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC X VALUE 'A'.\n"
            "       01  WS-B PIC X VALUE 'B'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EVALUATE WS-A\n"
            "               WHEN 'A'\n"
            "                   EVALUATE WS-B\n"
            "                       WHEN 'B'\n"
            "                           CONTINUE\n"
            "                   END-EVALUATE\n"
            "           END-EVALUATE\n"
            "           EVALUATE WS-A\n"
            "               WHEN 'A'\n"
            "                   CONTINUE.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 2
        assert fixed.count("WHEN OTHER CONTINUE") == 2
        if summary.skipped_count:
            assert any("END-EVALUATE" in s.reason for s in summary.skipped)

    def test_standalone_period_self_move_and_non_standalone_skips(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PERIODMV.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-A TO WS-A.\n"
            "           MOVE WS-A TO WS-A DISPLAY WS-A\n"
            "           MOVE WS-A\n"
            "               TO WS-A\n"
            "           EVALUATE WS-A\n"
            "               WHEN 1\n"
            "                   MOVE WS-A TO WS-A\n"
            "               WHEN OTHER\n"
            "                   CONTINUE\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["self-assignment"]).analyze(ast)
        assert len(report.findings) == 4
        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        assert summary.skipped_count == 3
        assert "      *    MOVE WS-A TO WS-A." in fixed

    def test_synthetic_skips_origin_file_no_location_multiline_and_overlap(
        self,
    ) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SYNTH.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-X PIC X.\n"
            "       PROCEDURE DIVISION USING LK-X.\n"
            "       MAIN-PARA.\n"
            "           STOP\n"
            "               RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintReport(
            findings=[
                LintFinding(
                    rule="stop-run-in-subprogram",
                    severity="warning",
                    message="copybook origin",
                    location=SourceLocation(8, 5),
                    origin_file="/other/COPY.cpy",
                    origin_line=1,
                ),
                LintFinding(
                    rule="stop-run-in-subprogram",
                    severity="warning",
                    message="no loc",
                    location=None,
                ),
                LintFinding(
                    rule="stop-run-in-subprogram",
                    severity="warning",
                    message="multiline",
                    location=SourceLocation(8, 5),
                ),
                LintFinding(
                    rule="line-length",
                    severity="warning",
                    message="short line",
                    location=SourceLocation(1, 1),
                ),
                LintFinding(
                    rule="next-sentence",
                    severity="warning",
                    message="missing stmt",
                    location=SourceLocation(8, 5),
                ),
            ]
        )
        fixed, summary = fix_lint_report(
            source, ast, report, source_file="/proj/SYNTH.cbl"
        )
        assert fixed == source
        assert summary.applied_count == 0
        assert summary.skipped_count == 5

    def test_overlapping_findings_and_apply_edits_validation(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OVLP.\n"
            "       DATA DIVISION.\n"
            "       LINKAGE SECTION.\n"
            "       01  LK-X PIC X.\n"
            "       PROCEDURE DIVISION USING LK-X.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintReport(
            findings=[
                LintFinding(
                    rule="stop-run-in-subprogram",
                    severity="warning",
                    message="dup1",
                    location=SourceLocation(8, 5),
                ),
                LintFinding(
                    rule="stop-run-in-subprogram",
                    severity="warning",
                    message="dup2",
                    location=SourceLocation(8, 5),
                ),
            ]
        )
        fixed, summary = fix_lint_report(source, ast, report)
        assert "GOBACK." in fixed
        assert summary.applied_count == 1
        assert summary.skipped_count == 1
        assert "overlaps" in summary.skipped[0].reason
        with pytest.raises(ValueError, match="column must be >= 1"):
            apply_edits(source, [SourceEdit(1, 0, 1, 1, "X", "r", "bad")])
        with pytest.raises(ValueError, match="exceeds end offset"):
            apply_edits(source, [SourceEdit(1, 5, 1, 2, "X", "r", "bad")])

    def test_free_format_evaluate_and_line_length_skip_and_existing_other(self) -> None:
        source = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. FREEEVAL.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-A PIC X VALUE 'A'.\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    EVALUATE WS-A\n"
            "        WHEN 'A'\n"
            "            CONTINUE\n"
            "    END-EVALUATE\n"
            "    EVALUATE WS-A\n"
            "        WHEN 'A'\n"
            "            CONTINUE\n"
            "        WHEN OTHER\n"
            "            CONTINUE\n"
            "    END-EVALUATE\n"
            "    STOP RUN.\n"
        )
        ast = parse_cobol(source, free_form=True, preprocess_fixed=False).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        # Also test synthetic line-length on free-format + evaluate already having WHEN OTHER
        # + duplicate evaluate-other triggering zero-width insert overlap.
        report.findings.extend(
            [
                LintFinding(
                    rule="line-length",
                    severity="warning",
                    message="free",
                    location=SourceLocation(1, 1),
                ),
                LintFinding(
                    rule="evaluate-other",
                    severity="info",
                    message="already has other",
                    location=SourceLocation(12, 5),
                ),
                LintFinding(
                    rule="evaluate-other",
                    severity="info",
                    message="duplicate eval",
                    location=SourceLocation(8, 5),
                ),
            ]
        )
        fixed, summary = fix_lint_report(source, ast, report, fixed_format=False)
        assert summary.applied_count == 1
        assert summary.skipped_count == 3
        assert "        WHEN OTHER CONTINUE\n    END-EVALUATE" in fixed

    def test_inline_replacement_overflow_and_multiline_next_sentence(self) -> None:
        from lucille.cobol.analysis.lint_fixer import (
            _build_inline_replacement,
            _build_layout,
        )

        # Fixed-format line at col 72 without and with id area
        line_no_id = "000100     DISPLAY 'X'." + (" " * 45) + "ABCD"
        line_id = ("000200     DISPLAY 'X'." + (" " * 45) + "ABCD") + "TAG00002"
        layout = _build_layout(f"{line_no_id}\n{line_id}\n", fixed_format=True)

        # Outside cols 8-72
        e0, r0 = _build_inline_replacement(layout, 1, 1, 5, "Z", "r", "d")
        assert e0 is None and r0 is not None and "outside" in r0
        # Overflow without id area
        e1, r1 = _build_inline_replacement(layout, 1, 69, 73, "ABCDEFG", "r", "d")
        assert e1 is None and r1 is not None and "overflow" in r1
        # Overflow with id area
        e2, r2 = _build_inline_replacement(layout, 2, 69, 73, "ABCDEFG", "r", "d")
        assert e2 is None and r2 is not None and "overflow" in r2

        # Multi-line NEXT\nSENTENCE inside END-IF + NEXT SENTENCE outside IF
        ns_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MLNS.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           IF WS-A = 'A'\n"
            "               NEXT\n"
            "               SENTENCE\n"
            "           END-IF\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(ns_src).ast
        assert ast is not None
        report = LintAnalyzer(["next-sentence"]).analyze(ast)
        fixed, summary = fix_lint_report(ns_src, ast, report)
        assert fixed == ns_src
        assert summary.applied_count == 0
        assert any("single line" in s.reason for s in summary.skipped)

    def test_cr_line_ending_and_debug_line_filtered_and_short_self_move(self) -> None:
        source = (
            "000100 IDENTIFICATION DIVISION.\r"
            "000200 PROGRAM-ID. CRONLY.\r"
            "000300*    COMMENT\r"
            "000400D    DISPLAY 'DEBUG'.\r"
            "000500 DATA DIVISION.\r"
            "000600 WORKING-STORAGE SECTION.\r"
            "000700 01  WS-A PIC X VALUE 'A'.\r"
            "000800 PROCEDURE DIVISION.\r"
            "000900 MAIN-PARA.\r"
            "001000     EVALUATE WS-A\r"
            "001100         WHEN 'A'\r"
            "001200             CONTINUE\r"
            "001300     END-EVALUATE\r"
            "001400     STOP RUN.\r"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        report = LintAnalyzer(["evaluate-other"]).analyze(ast)
        fixed, summary = fix_lint_report(source, ast, report)
        assert summary.applied_count == 1
        assert "WHEN OTHER CONTINUE\r" in fixed
