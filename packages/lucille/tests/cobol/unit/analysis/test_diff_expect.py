"""Tests for diff --expect scope guardrail (diff_expect.py and CLI)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.cobol import parse_cobol
from lucille.cobol.analysis.ast_diff import DiffChange, DiffReport, ProgramDiffer
from lucille.cobol.analysis.diff_expect import (
    DiffExpectation,
    check_diff_expectations,
    expectation_from_cli,
    parse_expect_spec,
)

BASE_PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TAXCALC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD CUST-FILE.
       01 CUST-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-GROUP.
          05 WS-RATE PIC 9(3) VALUE 10.
          05 WS-TOTAL PIC 9(7) VALUE 0.
          05 WS-FLAG PIC X VALUE 'N'.
             88 FLAG-ON VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CALC-TAX
           PERFORM LOG-DONE
           STOP RUN.
       CALC-TAX.
           COMPUTE WS-TOTAL = WS-RATE * 2.
       LOG-DONE.
           DISPLAY WS-TOTAL.
"""


def _diff(old_src: str, new_src: str, *, rename_threshold: float = 0.8) -> DiffReport:
    old_res = parse_cobol(old_src, filename="old.cbl")
    new_res = parse_cobol(new_src, filename="new.cbl")
    assert old_res.ast is not None
    assert new_res.ast is not None
    return ProgramDiffer(rename_threshold=rename_threshold).diff(
        old_res.ast, new_res.ast
    )


class TestParseExpectSpec:
    def test_parses_prefixes_and_bare_names(self) -> None:
        assert parse_expect_spec("paragraph:calc-tax") == ("paragraph", "CALC-TAX")
        assert parse_expect_spec("para:MAIN-PARA") == ("paragraph", "MAIN-PARA")
        assert parse_expect_spec("section:INIT-SEC") == ("paragraph", "INIT-SEC")
        assert parse_expect_spec("data:ws-rate") == ("data", "WS-RATE")
        assert parse_expect_spec("field:ws-group.ws-rate") == (
            "data",
            "WS-GROUP.WS-RATE",
        )
        assert parse_expect_spec("file:cust-file") == ("file", "CUST-FILE")
        assert parse_expect_spec("WORKING-STORAGE:WS-RATE") == (
            "data",
            "WORKING-STORAGE:WS-RATE",
        )
        assert parse_expect_spec("calc-tax") == ("any", "CALC-TAX")
        assert parse_expect_spec("paragraph:OLD-P -> NEW-P") == (
            "paragraph",
            "OLD-P -> NEW-P",
        )

    @pytest.mark.parametrize("bad", ["", "   ", "paragraph:", "unknown:FOO"])
    def test_rejects_invalid_specs(self, bad: str) -> None:
        with pytest.raises(ValueError):
            parse_expect_spec(bad)


class TestCheckDiffExpectations:
    def test_identical_programs_pass_empty_expectation(self) -> None:
        report = _diff(BASE_PROG, BASE_PROG)
        res = check_diff_expectations(report, DiffExpectation())
        assert res.passed is True
        assert res.violations == []
        assert res.in_scope_changes == []
        assert "PASSED" in res.to_text()

    def test_in_scope_paragraph_edit_passes_and_out_of_scope_fails(self) -> None:
        edited = BASE_PROG.replace(
            "COMPUTE WS-TOTAL = WS-RATE * 2.",
            "COMPUTE WS-TOTAL = WS-RATE * 3\n           ADD 1 TO WS-TOTAL.",
        )
        report = _diff(BASE_PROG, edited)
        assert report.has_changes

        ok = check_diff_expectations(
            report, DiffExpectation(allowed_paragraphs=["calc-tax"])
        )
        assert ok.passed is True
        assert ok.violations == []
        assert len(ok.in_scope_changes) == len(report.changes)

        bad = check_diff_expectations(
            report, DiffExpectation(allowed_paragraphs=["LOG-DONE"])
        )
        assert bad.passed is False
        assert bad.violations
        assert all(v.reason == "out-of-scope" for v in bad.violations)
        assert "FAILED" in bad.to_text()

    def test_data_item_matching_bare_qualified_group_and_condition(self) -> None:
        edited = BASE_PROG.replace(
            "05 WS-RATE PIC 9(3) VALUE 10.",
            "05 WS-RATE PIC 9(5) VALUE 20.",
        )
        report = _diff(BASE_PROG, edited)

        # Bare leaf name
        assert check_diff_expectations(
            report, DiffExpectation(allowed_data_items=["WS-RATE"])
        ).passed
        # Fully qualified name
        assert check_diff_expectations(
            report, DiffExpectation(allowed_data_items=["WS-GROUP.WS-RATE"])
        ).passed
        # Section-qualified name
        assert check_diff_expectations(
            report,
            DiffExpectation(allowed_data_items=["WORKING-STORAGE:WS-GROUP.WS-RATE"]),
        ).passed
        # Enclosing group name
        assert check_diff_expectations(
            report, DiffExpectation(allowed_data_items=["WS-GROUP"])
        ).passed
        # Wrong qualifier must not match
        assert not check_diff_expectations(
            report, DiffExpectation(allowed_data_items=["OTHER-GROUP.WS-RATE"])
        ).passed
        # Unrelated field must not match
        assert not check_diff_expectations(
            report, DiffExpectation(allowed_data_items=["WS-TOTAL"])
        ).passed

    def test_file_change_matching(self) -> None:
        edited = BASE_PROG.replace(
            "ASSIGN TO CUSTDD",
            "ASSIGN TO CUSTDD2",
        )
        report = _diff(BASE_PROG, edited)
        assert check_diff_expectations(
            report, DiffExpectation(allowed_files=["CUST-FILE"])
        ).passed
        assert not check_diff_expectations(
            report, DiffExpectation(allowed_files=["OTHER-FILE"])
        ).passed

    def test_paragraph_rename_matching(self) -> None:
        renamed = BASE_PROG.replace("LOG-DONE.", "WRITE-DONE.").replace(
            "PERFORM LOG-DONE", "PERFORM WRITE-DONE"
        )
        report = _diff(BASE_PROG, renamed)
        # Expecting both MAIN-PARA (perform target changed) and rename spec
        assert check_diff_expectations(
            report,
            DiffExpectation(allowed_paragraphs=["MAIN-PARA", "LOG-DONE -> WRITE-DONE"]),
        ).passed
        # Matching by either old or new name also succeeds
        assert check_diff_expectations(
            report,
            DiffExpectation(allowed_paragraphs=["MAIN-PARA", "LOG-DONE"]),
        ).passed
        assert check_diff_expectations(
            report,
            DiffExpectation(allowed_paragraphs=["MAIN-PARA", "WRITE-DONE"]),
        ).passed
        # Wrong rename target fails
        assert not check_diff_expectations(
            report,
            DiffExpectation(allowed_paragraphs=["MAIN-PARA", "LOG-DONE -> OTHER-NAME"]),
        ).passed

        # Synthetic "OLD -> NEW" symbol format is also supported
        synthetic = DiffReport(
            changes=[
                DiffChange(
                    kind="paragraph-renamed",
                    category="procedure",
                    symbol="OLD-P -> NEW-P",
                    detail="renamed",
                )
            ]
        )
        assert check_diff_expectations(
            synthetic, DiffExpectation(allowed_paragraphs=["OLD-P -> NEW-P"])
        ).passed
        assert check_diff_expectations(
            synthetic, DiffExpectation(allowed_paragraphs=["OLD-P"])
        ).passed

    def test_allow_add_allow_remove_allow_reorder_guardrails(self) -> None:
        # Addition: new paragraph
        added = BASE_PROG + "       EXTRA-PARA.\n           CONTINUE.\n"
        add_report = _diff(BASE_PROG, added)
        denied = check_diff_expectations(
            add_report, DiffExpectation(allowed_paragraphs=["EXTRA-PARA"])
        )
        assert not denied.passed
        assert denied.violations[0].reason == "disallowed-add"
        assert check_diff_expectations(
            add_report, DiffExpectation(allow_add=True)
        ).passed

        # Removal: remove LOG-DONE paragraph
        removed = BASE_PROG.replace(
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n", ""
        )
        rem_report = _diff(BASE_PROG, removed)
        denied_rem = check_diff_expectations(
            rem_report, DiffExpectation(allowed_paragraphs=["LOG-DONE"])
        )
        assert not denied_rem.passed
        assert denied_rem.violations[0].reason == "disallowed-remove"
        assert check_diff_expectations(
            rem_report, DiffExpectation(allow_remove=True)
        ).passed

        # Reorder: swap CALC-TAX and LOG-DONE
        reordered = BASE_PROG.replace(
            "       CALC-TAX.\n           COMPUTE WS-TOTAL = WS-RATE * 2.\n"
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n",
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n"
            "       CALC-TAX.\n           COMPUTE WS-TOTAL = WS-RATE * 2.\n",
        )
        move_report = _diff(BASE_PROG, reordered)
        denied_move = check_diff_expectations(move_report, DiffExpectation())
        assert not denied_move.passed
        assert check_diff_expectations(
            move_report, DiffExpectation(allow_reorder=True)
        ).passed

    def test_fail_on_caveats(self) -> None:
        report = DiffReport(
            changes=[],
            old_program="P",
            new_program="P",
            caveats=["old: something was not compared"],
        )
        assert check_diff_expectations(report, DiffExpectation()).passed is True
        strict = check_diff_expectations(report, DiffExpectation(fail_on_caveats=True))
        assert strict.passed is False
        assert len(strict.violations) == 1
        assert strict.violations[0].reason == "caveat"
        assert strict.violations[0].caveat == "old: something was not compared"
        payload = strict.to_dict()
        assert payload["passed"] is False
        assert payload["violation_count"] == 1

    def test_expectation_from_cli_combines_flags(self) -> None:
        exp = expectation_from_cli(
            expect=["paragraph:CALC-TAX", "data:WS-RATE", "file:CUST-FILE", "BARE"],
            expect_paragraphs=["MAIN-PARA"],
            expect_data=["WS-TOTAL"],
            expect_files=["OUT-FILE"],
            allow_add=True,
            fail_on_caveats=True,
        )
        assert exp.allowed_paragraphs == ("MAIN-PARA", "CALC-TAX")
        assert exp.allowed_data_items == ("WS-TOTAL", "WS-RATE")
        assert exp.allowed_files == ("OUT-FILE", "CUST-FILE")
        assert exp.allowed_any == ("BARE",)
        assert exp.allow_add is True
        assert exp.fail_on_caveats is True


class TestDiffExpectCli:
    def _write_pair(self, tmp_path: Path, new_src: str) -> tuple[Path, Path]:
        old_p = tmp_path / "old.cbl"
        new_p = tmp_path / "new.cbl"
        old_p.write_text(BASE_PROG, encoding="utf-8")
        new_p.write_text(new_src, encoding="utf-8")
        return old_p, new_p

    def test_cli_without_expect_is_unchanged(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        edited = BASE_PROG.replace("WS-RATE * 2", "WS-RATE * 3")
        old_p, new_p = self._write_pair(tmp_path, edited)
        rc = lu_main(["cobol", "analyze", "diff", str(old_p), str(new_p), "--compact"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert "expectation" not in payload
        assert payload["summary"]["total_changes"] > 0

    def test_cli_expect_passes_and_exits_zero(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        edited = BASE_PROG.replace("WS-RATE * 2", "WS-RATE * 3")
        old_p, new_p = self._write_pair(tmp_path, edited)
        rc = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--expect-paragraph",
                "CALC-TAX",
                "--compact",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["expectation"]["passed"] is True
        assert payload["expectation"]["violation_count"] == 0

    def test_cli_expect_violation_exits_one_json_and_text(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        edited = BASE_PROG.replace("WS-RATE * 2", "WS-RATE * 3")
        old_p, new_p = self._write_pair(tmp_path, edited)

        rc = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--expect",
                "paragraph:LOG-DONE",
                "--compact",
            ]
        )
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["expectation"]["passed"] is False
        assert payload["expectation"]["violation_count"] > 0

        rc_text = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--expect",
                "paragraph:LOG-DONE",
                "--format",
                "text",
            ]
        )
        assert rc_text == 1
        text_out = capsys.readouterr().out
        assert "Expectation check: FAILED" in text_out
        assert "[out-of-scope]" in text_out

    def test_cli_invalid_expect_prefix_exits_two(self, tmp_path: Path) -> None:
        old_p, new_p = self._write_pair(tmp_path, BASE_PROG)
        rc = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--expect",
                "bogus:FOO",
            ]
        )
        assert rc == 2

    def test_cli_fail_on_caveats_exits_one(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with_renames = BASE_PROG.replace(
            "01 WS-GROUP.",
            "01 WS-GROUP.\n       66 WS-ALIAS RENAMES WS-RATE.",
        )
        old_p, new_p = self._write_pair(tmp_path, with_renames)
        rc = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--fail-on-caveats",
                "--compact",
            ]
        )
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["expectation"]["passed"] is False
        assert any(
            v["reason"] == "caveat" for v in payload["expectation"]["violations"]
        )

    def test_cli_fail_on_caveats_alone_passes_on_clean_identical_and_edited_files(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Identical clean COBOL files: structural ID/ENV scope disclaimers must not fail.
        old_p, new_p = self._write_pair(tmp_path, BASE_PROG)
        rc_same = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p),
                str(new_p),
                "--expect",
                "CALC-TAX",
                "--fail-on-caveats",
                "--compact",
            ]
        )
        assert rc_same == 0
        payload_same = json.loads(capsys.readouterr().out)
        assert payload_same["expectation"]["passed"] is True
        assert payload_same["expectation"]["violations"] == []

        # --fail-on-caveats alone (no --expect) must not reject diff changes as out-of-scope.
        edited = BASE_PROG.replace("WS-RATE * 2", "WS-RATE * 3")
        old_p2, new_p2 = self._write_pair(tmp_path, edited)
        rc_edit = lu_main(
            [
                "cobol",
                "analyze",
                "diff",
                str(old_p2),
                str(new_p2),
                "--fail-on-caveats",
                "--compact",
            ]
        )
        assert rc_edit == 0
        payload_edit = json.loads(capsys.readouterr().out)
        assert payload_edit["expectation"]["passed"] is True
        assert payload_edit["expectation"]["violations"] == []
        assert payload_edit["expectation"]["in_scope_count"] > 0

    def test_structural_allow_flags_never_bypass_expect_scope(self) -> None:
        added = BASE_PROG + "       EXTRA-ADDED-PARA.\n           CONTINUE.\n"
        add_report = _diff(BASE_PROG, added)
        bad_add = check_diff_expectations(
            add_report,
            expectation_from_cli(expect=["paragraph:CALC-TAX"], allow_add=True),
        )
        assert bad_add.passed is False
        assert bad_add.in_scope_changes == []
        assert [v.reason for v in bad_add.violations] == ["out-of-scope"]

        ok_add = check_diff_expectations(
            add_report,
            expectation_from_cli(expect=["paragraph:EXTRA-ADDED-PARA"], allow_add=True),
        )
        assert ok_add.passed is True

        removed = BASE_PROG.replace(
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n", ""
        )
        rem_report = _diff(BASE_PROG, removed)
        bad_rem = check_diff_expectations(
            rem_report,
            expectation_from_cli(expect=["paragraph:CALC-TAX"], allow_remove=True),
        )
        assert bad_rem.passed is False
        assert [v.reason for v in bad_rem.violations] == ["out-of-scope"]

        reordered = BASE_PROG.replace(
            "       CALC-TAX.\n           COMPUTE WS-TOTAL = WS-RATE * 2.\n"
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n",
            "       LOG-DONE.\n           DISPLAY WS-TOTAL.\n"
            "       CALC-TAX.\n           COMPUTE WS-TOTAL = WS-RATE * 2.\n",
        )
        move_report = _diff(BASE_PROG, reordered)
        bad_move = check_diff_expectations(
            move_report,
            expectation_from_cli(expect=["paragraph:MAIN-PARA"], allow_reorder=True),
        )
        assert bad_move.passed is False
        assert all(v.reason == "out-of-scope" for v in bad_move.violations)

    def test_data_section_prefix_mismatch_and_file_section_data_matching(self) -> None:
        # WORKING-STORAGE:REC-B must NOT match LINKAGE:REC-B
        linkage_report = DiffReport(
            changes=[
                DiffChange(
                    kind="picture-changed",
                    category="data",
                    symbol="LINKAGE:REC-B",
                    detail="PIC changed",
                )
            ]
        )
        assert not check_diff_expectations(
            linkage_report,
            expectation_from_cli(expect=["WORKING-STORAGE:REC-B"]),
        ).passed
        assert check_diff_expectations(
            linkage_report,
            expectation_from_cli(expect=["LINKAGE:REC-B"]),
        ).passed

        # FILE:CUST-REC matches FILE SECTION data item, not WORKING-STORAGE:CUST-REC
        edited_file_rec = BASE_PROG.replace(
            "01 CUST-REC PIC X(80).", "01 CUST-REC PIC X(100)."
        )
        file_rec_report = _diff(BASE_PROG, edited_file_rec)
        assert check_diff_expectations(
            file_rec_report,
            expectation_from_cli(expect=["FILE:CUST-REC"]),
        ).passed

        assert parse_expect_spec("FILE:CUST-REC.CUST-ID") == (
            "data",
            "FILE:CUST-REC.CUST-ID",
        )
        ws_same_name = DiffReport(
            changes=[
                DiffChange(
                    kind="picture-changed",
                    category="data",
                    symbol="WORKING-STORAGE:CUST-REC",
                    detail="PIC changed",
                )
            ]
        )
        assert not check_diff_expectations(
            ws_same_name,
            expectation_from_cli(expect=["FILE:CUST-REC"]),
        ).passed
