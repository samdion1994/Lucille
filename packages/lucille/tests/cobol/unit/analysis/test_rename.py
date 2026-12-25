"""Unit tests for AST+XREF+lexer symbol renaming (rename.py) and rename CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from lucille.cobol.analysis.rename import (
    RENAME_KINDS,
    RenamePlan,
    apply_rename,
    plan_rename,
)
from lucille.cobol.analysis.xref import XrefAnalyzer
from lucille.cobol.cli.commands.rename import _build_rename_parser, _cmd_rename
from lucille.cobol.parser import parse_cobol, parse_cobol_with_expansion
from lucille.core.lines import split_source_lines


def _run_rename_cli(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    _build_rename_parser(sub)
    args = parser.parse_args(["rename", *argv])
    _cmd_rename(args)
    return args


class TestRenameDataItem:
    def test_renames_declaration_and_all_references_not_comments_or_literals(
        self,
    ) -> None:
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. RENDATA.\n"
            "000300 DATA DIVISION.\n"
            "000400 WORKING-STORAGE SECTION.\n"
            "000500 01  WS-OLD       PIC 9(4) VALUE 1.\n"
            "000600 01  WS-ALIAS REDEFINES WS-OLD PIC X(4).\n"
            "000700*    WS-OLD IN COMMENT MUST STAY\n"
            "000800 PROCEDURE DIVISION.\n"
            "000900 MAIN-PARA.\n"
            "001000     COMPUTE WS-OLD = WS-OLD + 1\n"
            "001100     DISPLAY 'WS-OLD' WS-OLD *> WS-OLD\n"
            "001200     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        plan = plan_rename(source, ast, "WS-OLD", "WS-NEW")
        assert plan.ok
        assert plan.kind == "data-item"
        assert len(plan.edits) == 5
        assert plan.edits[0].role == "definition"

        updated = apply_rename(source, plan)
        assert "000500 01  WS-NEW       PIC 9(4) VALUE 1." in updated
        assert "000600 01  WS-ALIAS REDEFINES WS-NEW PIC X(4)." in updated
        assert "000700*    WS-OLD IN COMMENT MUST STAY" in updated
        assert "001000     COMPUTE WS-NEW = WS-NEW + 1" in updated
        assert "001100     DISPLAY 'WS-OLD' WS-NEW *> WS-OLD" in updated

        reparsed = parse_cobol(updated)
        assert reparsed.success and reparsed.ast is not None
        xref = XrefAnalyzer().analyze(reparsed.ast)
        assert xref.entry_for("WS-OLD") is None
        new_entry = xref.entry_for("WS-NEW")
        assert new_entry is not None
        assert new_entry.reference_count >= 3

    def test_preserves_cols_1_to_6_and_73_to_80_when_length_changes(self) -> None:
        decl = "000500 01  WS-A PIC 9(4) VALUE 0.".ljust(72) + "TAG00005"
        stmt = "000900     ADD WS-A TO WS-A.".ljust(72) + "TAG00009"
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. STAMPFIX.\n"
            "000300 DATA DIVISION.\n"
            "000400 WORKING-STORAGE SECTION.\n"
            f"{decl}\n"
            "000600 PROCEDURE DIVISION.\n"
            "000700 MAIN-PARA.\n"
            f"{stmt}\n"
            "001000     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        # Longer replacement
        plan_long = plan_rename(source, ast, "WS-A", "WS-AMOUNT")
        assert plan_long.ok
        updated_long = apply_rename(source, plan_long)
        lines_long = split_source_lines(updated_long)
        assert lines_long[4].startswith("000500 01  WS-AMOUNT ")
        assert lines_long[4][72:80] == "TAG00005"
        assert lines_long[7].startswith("000900     ADD WS-AMOUNT TO WS-AMOUNT.")
        assert lines_long[7][72:80] == "TAG00009"

        # Shorter replacement
        ast_long = parse_cobol(updated_long).ast
        assert ast_long is not None
        plan_short = plan_rename(updated_long, ast_long, "WS-AMOUNT", "WS-N")
        assert plan_short.ok
        updated_short = apply_rename(updated_long, plan_short)
        lines_short = split_source_lines(updated_short)
        assert lines_short[4][72:80] == "TAG00005"
        assert lines_short[7][72:80] == "TAG00009"

    def test_renames_level_88_condition_name(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. COND88.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-EOF-SW PIC X VALUE 'N'.\n"
            "           88  END-OF-FILE VALUE 'Y'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           SET END-OF-FILE TO TRUE\n"
            "           IF END-OF-FILE\n"
            "               STOP RUN\n"
            "           END-IF.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "END-OF-FILE", "IS-EOF", kind="data-item")
        assert plan.ok
        assert plan.kind == "condition-name"
        updated = apply_rename(source, plan)
        assert "88  IS-EOF VALUE 'Y'." in updated
        assert "SET IS-EOF TO TRUE" in updated
        assert "IF IS-EOF" in updated


class TestRenameProceduresAndFiles:
    def test_renames_paragraph_header_and_transfers(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PARAREN.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM CALC-TAX THRU CALC-TAX\n"
            "           GO TO CALC-TAX.\n"
            "       CALC-TAX.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "CALC-TAX", "COMPUTE-TAX", kind="paragraph")
        assert plan.ok
        assert plan.kind == "paragraph"
        assert len(plan.edits) == 4
        updated = apply_rename(source, plan)
        assert "PERFORM COMPUTE-TAX THRU COMPUTE-TAX" in updated
        assert "GO TO COMPUTE-TAX." in updated
        assert "       COMPUTE-TAX." in updated

    def test_renames_section_header_and_references(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SECREN.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-SEC SECTION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM WORK-SEC\n"
            "           PERFORM DO-IT OF WORK-SEC\n"
            "           STOP RUN.\n"
            "       WORK-SEC SECTION.\n"
            "       DO-IT.\n"
            "           CONTINUE.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "WORK-SEC", "CALC-SEC", kind="section")
        assert plan.ok
        assert plan.kind == "section"
        updated = apply_rename(source, plan)
        assert "PERFORM CALC-SEC" in updated
        assert "PERFORM DO-IT OF CALC-SEC" in updated
        assert "       CALC-SEC SECTION." in updated

    def test_renames_file_across_select_fd_and_io_statements(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. FILEREN.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO 'INFILE'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-FILE.\n"
            "       01  IN-REC PIC X(80).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           OPEN INPUT IN-FILE\n"
            "           READ IN-FILE\n"
            "           CLOSE IN-FILE\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "IN-FILE", "CUST-FILE", kind="file")
        assert plan.ok
        assert plan.kind == "file"
        assert len(plan.edits) == 5
        updated = apply_rename(source, plan)
        assert "SELECT CUST-FILE ASSIGN TO 'INFILE'." in updated
        assert "FD  CUST-FILE." in updated
        assert "OPEN INPUT CUST-FILE" in updated
        assert "READ CUST-FILE" in updated
        assert "CLOSE CUST-FILE" in updated

    def test_disambiguates_same_name_in_data_and_paragraph_namespaces(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DISAMB.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WORK-ITEM PIC 9(2) VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM WORK-ITEM\n"
            "           DISPLAY WORK-ITEM\n"
            "           STOP RUN.\n"
            "       WORK-ITEM.\n"
            "           ADD 1 TO WORK-ITEM.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        auto_plan = plan_rename(source, ast, "WORK-ITEM", "NEW-ITEM", kind="auto")
        assert not auto_plan.ok
        assert any("ambiguous" in e.lower() for e in auto_plan.errors)

        para_plan = plan_rename(source, ast, "WORK-ITEM", "DO-WORK", kind="paragraph")
        assert para_plan.ok
        updated_para = apply_rename(source, para_plan)
        assert "01  WORK-ITEM PIC 9(2) VALUE 1." in updated_para
        assert "PERFORM DO-WORK" in updated_para
        assert "       DO-WORK." in updated_para
        assert "ADD 1 TO WORK-ITEM." in updated_para

        data_plan = plan_rename(source, ast, "WORK-ITEM", "WS-COUNT", kind="data-item")
        assert data_plan.ok
        updated_data = apply_rename(source, data_plan)
        assert "01  WS-COUNT PIC 9(2) VALUE 1." in updated_data
        assert "PERFORM WORK-ITEM" in updated_data
        assert "       WORK-ITEM." in updated_data
        assert "ADD 1 TO WS-COUNT." in updated_data


class TestRenameSafetyRefusals:
    @pytest.fixture
    def simple_source(self) -> str:
        return (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SAFE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 0.\n"
            "       01  WS-B PIC 9(4) VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-A TO WS-B\n"
            "           STOP RUN.\n"
        )

    @pytest.mark.parametrize(
        "bad_name",
        [
            "",
            "12345",
            "-BAD",
            "BAD-",
            "BAD--NAME",
            "HAS SPACE",
            "A" * 31,
        ],
    )
    def test_refuses_invalid_cobol_identifier(
        self, simple_source: str, bad_name: str
    ) -> None:
        ast = parse_cobol(simple_source).ast
        assert ast is not None
        plan = plan_rename(simple_source, ast, "WS-A", bad_name)
        assert not plan.ok
        assert plan.errors
        with pytest.raises(ValueError):
            apply_rename(simple_source, plan)

    @pytest.mark.parametrize(
        "reserved", ["MOVE", "COMPUTE", "SPACES", "FILLER", "SQLCODE", "RETURN-CODE"]
    )
    def test_refuses_reserved_words_and_special_registers(
        self, simple_source: str, reserved: str
    ) -> None:
        ast = parse_cobol(simple_source).ast
        assert ast is not None
        plan = plan_rename(simple_source, ast, "WS-A", reserved)
        assert not plan.ok
        assert any("reserved" in e.lower() for e in plan.errors)

    def test_refuses_collision_with_existing_symbol(self, simple_source: str) -> None:
        ast = parse_cobol(simple_source).ast
        assert ast is not None
        plan = plan_rename(simple_source, ast, "WS-A", "WS-B")
        assert not plan.ok
        assert any("collision" in e.lower() for e in plan.errors)

    def test_refuses_same_name_and_unknown_symbol(self, simple_source: str) -> None:
        ast = parse_cobol(simple_source).ast
        assert ast is not None
        same = plan_rename(simple_source, ast, "WS-A", "ws-a")
        assert not same.ok
        assert any("identical" in e.lower() for e in same.errors)

        missing = plan_rename(simple_source, ast, "WS-NOPE", "WS-NEW")
        assert not missing.ok
        assert any("not declared" in e.lower() for e in missing.errors)

    def test_refuses_ambiguous_duplicate_declaration(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DUPREC.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  REC-A.\n"
            "           05  AMT PIC 9(4).\n"
            "       01  REC-B.\n"
            "           05  AMT PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE AMT OF REC-A TO AMT OF REC-B\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "AMT", "AMOUNT")
        assert not plan.ok
        assert any("ambiguous" in e.lower() for e in plan.errors)

    def test_refuses_copybook_origin_symbol(self, tmp_path: Path) -> None:
        cpy = tmp_path / "FIELDS.cpy"
        cpy.write_text("       01  CPY-FLD PIC X(10).\n", encoding="utf-8")
        main = tmp_path / "USECPY.cbl"
        main_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. USECPY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "           COPY FIELDS.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY CPY-FLD\n"
            "           STOP RUN.\n"
        )
        main.write_text(main_src, encoding="utf-8")
        res = parse_cobol_with_expansion(
            main_src, filename=str(main), copybook_paths=[str(tmp_path)]
        )
        assert res.ast is not None
        plan = plan_rename(
            main_src,
            res.ast,
            "CPY-FLD",
            "LOCAL-FLD",
            source_map=res.expansion_source_map,
            source_file=str(main),
        )
        assert not plan.ok
        assert any("copybook" in e.lower() for e in plan.errors)

    def test_refuses_fixed_format_col_72_overflow(self) -> None:
        tight = "           COMPUTE WS-A = WS-A + WS-A + WS-A + WS-A + WS-A"
        assert len(tight) <= 72
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OVERFLOW.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            f"{tight}\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "WS-A", "WS-VERY-LONG-COUNTER-NAME")
        assert not plan.ok
        assert any("column 72" in e.lower() for e in plan.errors)

    def test_free_format_allows_long_lines(self) -> None:
        source = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. FREEFMT.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-A PIC 9(4) VALUE 1.\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    COMPUTE WS-A = WS-A + WS-A + WS-A + WS-A + WS-A\n"
            "    STOP RUN.\n"
        )
        ast = parse_cobol(source, free_form=True, preprocess_fixed=False).ast
        assert ast is not None
        plan = plan_rename(
            source, ast, "WS-A", "WS-VERY-LONG-COUNTER-NAME", fixed_format=False
        )
        assert plan.ok
        updated = apply_rename(source, plan)
        assert "WS-VERY-LONG-COUNTER-NAME" in updated
        data = plan.to_dict()
        assert data["ok"] is True
        assert isinstance(data["caveats"], list)
        assert set(RENAME_KINDS) == {
            "auto",
            "data-item",
            "paragraph",
            "section",
            "file",
        }


class TestRenameCli:
    def test_diff_source_json_and_in_place_cli(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        original = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CLIREN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-OLD PIC 9(4) VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           ADD 1 TO WS-OLD\n"
            "           STOP RUN.\n"
        )
        prog = tmp_path / "CLIREN.cbl"
        prog.write_text(original, encoding="utf-8")

        # Default diff format (does not modify file)
        _run_rename_cli([str(prog), "WS-OLD", "WS-NEW"])
        diff_out = capsys.readouterr().out
        assert "-       01  WS-OLD PIC 9(4) VALUE 0." in diff_out
        assert "+       01  WS-NEW PIC 9(4) VALUE 0." in diff_out
        assert prog.read_text(encoding="utf-8") == original

        # --format source
        _run_rename_cli([str(prog), "WS-OLD", "WS-NEW", "--format", "source"])
        src_out = capsys.readouterr().out
        assert "WS-NEW" in src_out
        assert "WS-OLD" not in src_out

        # --format json with --in-place --dry-run (must not modify file)
        _run_rename_cli(
            [
                str(prog),
                "WS-OLD",
                "WS-NEW",
                "--in-place",
                "--dry-run",
                "--format",
                "json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["written"] is False
        assert payload["edit_count"] == 2
        assert prog.read_text(encoding="utf-8") == original

        # Real --in-place write
        _run_rename_cli([str(prog), "WS-OLD", "WS-NEW", "-i", "--format", "json"])
        payload2 = json.loads(capsys.readouterr().out)
        assert payload2["written"] is True
        assert "WS-NEW" in prog.read_text(encoding="utf-8")
        assert "WS-OLD" not in prog.read_text(encoding="utf-8")

    def test_refusal_exits_2_for_diff_and_json(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        prog = tmp_path / "REFUSE.cbl"
        prog.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. REFUSE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n",
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as exc1:
            _run_rename_cli([str(prog), "WS-A", "MOVE"])
        assert exc1.value.code == 2
        assert "reserved" in capsys.readouterr().err.lower()

        with pytest.raises(SystemExit) as exc2:
            _run_rename_cli([str(prog), "WS-A", "MOVE", "--format", "json"])
        assert exc2.value.code == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["written"] is False
        assert payload["errors"]

        with pytest.raises(SystemExit) as exc3:
            _run_rename_cli(
                [str(prog), "WS-A", "WS-B", "-i", "-o", str(tmp_path / "out.cbl")]
            )
        assert exc3.value.code == 2
        assert "--in-place and --output" in capsys.readouterr().err

    def test_rename_plan_dataclass_defaults(self) -> None:
        plan = RenamePlan(old_name="A", new_name="B")
        assert not plan.ok
        assert plan.to_dict()["edit_count"] == 0


class TestRenameEdgeCases:
    def test_sort_merge_files_procedures_and_goto_depending(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SORTPG.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-F ASSIGN TO IN-F.\n"
            "           SELECT OUT-F ASSIGN TO 'OUTF'.\n"
            "           SELECT WK-F ASSIGN TO 'WKF'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-F.\n"
            "       01  IN-REC PIC X(10).\n"
            "       FD  OUT-F.\n"
            "       01  OUT-REC PIC X(10).\n"
            "       SD  WK-F.\n"
            "       01  WK-REC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-IDX PIC 9 VALUE 1.\n"
            "       01  WS-TBL.\n"
            "           05  WS-EL PIC X OCCURS 5 INDEXED BY IX-1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM WS-IDX TIMES\n"
            "               SET IX-1 TO 1\n"
            "           END-PERFORM\n"
            "           SORT WK-F ON ASCENDING KEY WK-REC\n"
            "               INPUT PROCEDURE IS IN-PROC\n"
            "               GIVING OUT-F\n"
            "           OPEN INPUT IN-F OUTPUT OUT-F\n"
            "           CLOSE IN-F WITH LOCK\n"
            "           GO TO IN-PROC END-PROC DEPENDING ON WS-IDX.\n"
            "       IN-PROC.\n"
            "           CONTINUE.\n"
            "       END-PROC.\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        # Rename file IN-F: SELECT + FD + OPEN + CLOSE, but NOT ASSIGN TO IN-F
        file_plan = plan_rename(source, ast, "IN-F", "SRC-F", kind="file")
        assert file_plan.ok
        updated_file = apply_rename(source, file_plan)
        assert "SELECT SRC-F ASSIGN TO IN-F." in updated_file
        assert "FD  SRC-F." in updated_file
        assert "OPEN INPUT SRC-F OUTPUT OUT-F" in updated_file
        assert "CLOSE SRC-F WITH LOCK" in updated_file

        # Rename file OUT-F (GIVING + OPEN OUTPUT second file)
        out_plan = plan_rename(source, ast, "OUT-F", "DST-F", kind="file")
        assert out_plan.ok
        updated_out = apply_rename(source, out_plan)
        assert "GIVING DST-F" in updated_out
        assert "OUTPUT DST-F" in updated_out

        # Rename paragraph END-PROC (second target in GO TO list)
        para_plan = plan_rename(
            source, ast, "END-PROC", "FINISH-PROC", kind="paragraph"
        )
        assert para_plan.ok
        updated_para = apply_rename(source, para_plan)
        assert "GO TO IN-PROC FINISH-PROC DEPENDING ON WS-IDX." in updated_para
        assert "       FINISH-PROC." in updated_para

        # Rename paragraph IN-PROC (INPUT PROCEDURE IS + GO TO)
        in_plan = plan_rename(source, ast, "IN-PROC", "FEED-PROC", kind="paragraph")
        assert in_plan.ok
        updated_in = apply_rename(source, in_plan)
        assert "INPUT PROCEDURE IS FEED-PROC" in updated_in

        # Rename INDEXED BY data item IX-1
        ix_plan = plan_rename(source, ast, "IX-1", "IX-MAIN", kind="data-item")
        assert ix_plan.ok
        assert "INDEXED BY IX-MAIN." in apply_rename(source, ix_plan)

        # Rename PERFORM WS-IDX TIMES + DEPENDING ON WS-IDX
        idx_plan = plan_rename(source, ast, "WS-IDX", "WS-STEP", kind="data-item")
        assert idx_plan.ok
        updated_idx = apply_rename(source, idx_plan)
        assert "PERFORM WS-STEP TIMES" in updated_idx
        assert "DEPENDING ON WS-STEP." in updated_idx

    def test_mixed_source_format_exec_sql_and_copy_skip(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SQLMIX.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-KEY PIC X(8).\n"
            "       PROCEDURE DIVISION.\n"
            "       >>SOURCE FORMAT FREE\n"
            "       MAIN-PARA.\n"
            "           EXEC SQL\n"
            "               SELECT COL INTO :WS-KEY FROM T\n"
            "           END-EXEC\n"
            "           DISPLAY WS-KEY\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "WS-KEY", "WS-CUST-KEY")
        assert plan.ok
        updated = apply_rename(source, plan)
        assert ":WS-CUST-KEY" in updated
        assert "DISPLAY WS-CUST-KEY" in updated

    def test_refusals_unknown_kind_empty_old_undefined_collision_id_overflow_and_copybook_ref(
        self, tmp_path: Path
    ) -> None:
        line_with_stamp = (
            "000800     COMPUTE WS-A = WS-A + WS-A + WS-A + WS-A.".ljust(72)
            + "TAG00008"
        )
        source = (
            "000100 IDENTIFICATION DIVISION.\n"
            "000200 PROGRAM-ID. EDGEREF.\n"
            "000300 DATA DIVISION.\n"
            "000400 WORKING-STORAGE SECTION.\n"
            "000500 01  WS-A PIC 9(4) VALUE 1.\n"
            "000600 PROCEDURE DIVISION.\n"
            "000700 MAIN-PARA.\n"
            f"{line_with_stamp}\n"
            "000900     DISPLAY WS-UNDEF\n"
            "001000     STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        assert not plan_rename(source, ast, "", "WS-X").ok
        assert not plan_rename(source, ast, "WS-A", "WS-X", kind="bogus").ok
        undef_col = plan_rename(source, ast, "WS-A", "WS-UNDEF")
        assert not undef_col.ok
        assert any("undefined" in e.lower() for e in undef_col.errors)

        id_overflow = plan_rename(source, ast, "WS-A", "WS-LONG-FIELD-NAME-HERE")
        assert not id_overflow.ok
        assert any("column 72" in e.lower() for e in id_overflow.errors)

        # Copybook-origin reference refusal
        cpy = tmp_path / "USEA.cpy"
        cpy.write_text("           DISPLAY WS-A\n", encoding="utf-8")
        main = tmp_path / "MAIN.cbl"
        main_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CPYREF.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           COPY USEA.\n"
            "           STOP RUN.\n"
        )
        main.write_text(main_src, encoding="utf-8")
        res = parse_cobol_with_expansion(
            main_src, filename=str(main), copybook_paths=[str(tmp_path)]
        )
        assert res.ast is not None
        cpy_plan = plan_rename(
            main_src,
            res.ast,
            "WS-A",
            "WS-B",
            source_map=res.expansion_source_map,
            source_file=str(main),
        )
        assert not cpy_plan.ok
        assert any("referenced in copybook" in e.lower() for e in cpy_plan.errors)

        # apply_rename empty edits returns source unchanged
        assert apply_rename(source, RenamePlan("WS-A", "WS-B")) == source

    def test_exec_sql_only_renames_host_variables_not_columns_or_tables(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SQLREN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  AMOUNT PIC 9(5) VALUE 0.\n"
            "       01  WS-REC.\n"
            "           05  AMOUNT-SUB PIC 9(5) VALUE 0.\n"
            "           EXEC SQL INCLUDE AMOUNT END-EXEC.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC SQL\n"
            "               SELECT AMOUNT, T.AMOUNT\n"
            "                 INTO :AMOUNT\n"
            "                 FROM ACCOUNTS T\n"
            "                WHERE AMOUNT = :AMOUNT\n"
            "           END-EXEC\n"
            "           EXEC SQL\n"
            "               SELECT AMOUNT INTO :WS-REC.AMOUNT-SUB FROM T\n"
            "           END-EXEC\n"
            "           DISPLAY AMOUNT\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None
        plan = plan_rename(source, ast, "AMOUNT", "WS-AMOUNT")
        assert plan.ok
        updated = apply_rename(source, plan)
        assert "01  WS-AMOUNT PIC 9(5) VALUE 0." in updated
        assert "EXEC SQL INCLUDE AMOUNT END-EXEC." in updated
        assert "SELECT AMOUNT, T.AMOUNT" in updated
        assert "INTO :WS-AMOUNT" in updated
        assert "WHERE AMOUNT = :WS-AMOUNT" in updated
        assert "DISPLAY WS-AMOUNT" in updated

        # Struct-qualified :WS-REC.AMOUNT-SUB also renames cleanly
        ast2 = parse_cobol(updated).ast
        assert ast2 is not None
        sub_plan = plan_rename(updated, ast2, "AMOUNT-SUB", "WS-AMT-SUB")
        assert sub_plan.ok
        updated2 = apply_rename(updated, sub_plan)
        assert ":WS-REC.WS-AMT-SUB" in updated2

    def test_exec_cics_and_dli_only_rename_value_bearing_operands(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CICSREN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  RESP PIC S9(8) COMP VALUE 0.\n"
            "       01  NORMAL PIC X VALUE 'Y'.\n"
            "       01  CUSTSEG PIC X(8) VALUE 'CUST'.\n"
            "       01  WS-AREA PIC X(80).\n"
            "       01  WS-KEY PIC X(8).\n"
            "       01  MYMAP PIC X(8).\n"
            "       01  MYMSET PIC X(8).\n"
            "       01  SUBPGM PIC X(8).\n"
            "       01  TRN1 PIC X(4).\n"
            "       01  CUSTF PIC X(8).\n"
            "       01  CUSTDS PIC X(8).\n"
            "       01  TSQ1 PIC X(8).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC CICS RETURN TRANSID(TRN1) RESP(RESP) END-EXEC\n"
            "           EXEC CICS SEND MAP(MYMAP) MAPSET(MYMSET) FROM(WS-AREA)\n"
            "               END-EXEC\n"
            "           EXEC CICS LINK PROGRAM(SUBPGM) COMMAREA(WS-AREA) END-EXEC\n"
            "           EXEC CICS READ FILE(CUSTF) INTO(WS-AREA) RIDFLD(WS-KEY)\n"
            "               END-EXEC\n"
            "           EXEC CICS READ DATASET(CUSTDS) INTO(WS-AREA) END-EXEC\n"
            "           EXEC CICS WRITEQ TS QUEUE(TSQ1) FROM(WS-AREA) END-EXEC\n"
            "           IF RESP = DFHRESP(NORMAL)\n"
            "               DISPLAY NORMAL\n"
            "           END-IF\n"
            "           EXEC DLI GU SEGMENT(CUSTSEG) INTO(WS-AREA)\n"
            "               WHERE(CUSTSEG = WS-KEY) END-EXEC\n"
            "           DISPLAY CUSTSEG MYMAP MYMSET SUBPGM\n"
            "           DISPLAY TRN1 CUSTF CUSTDS TSQ1\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        resp_plan = plan_rename(source, ast, "RESP", "WS-RESP")
        assert resp_plan.ok
        updated_resp = apply_rename(source, resp_plan)
        assert "01  WS-RESP PIC S9(8) COMP VALUE 0." in updated_resp
        assert "EXEC CICS RETURN TRANSID(TRN1) RESP(WS-RESP) END-EXEC" in updated_resp
        assert "IF WS-RESP = DFHRESP(NORMAL)" in updated_resp

        # Value-bearing INTO/FROM/COMMAREA/RIDFLD and WHERE RHS rename cleanly
        area_plan = plan_rename(source, ast, "WS-AREA", "WS-BUF")
        assert area_plan.ok
        updated_area = apply_rename(source, area_plan)
        assert "FROM(WS-BUF)" in updated_area
        assert "COMMAREA(WS-BUF)" in updated_area
        assert "INTO(WS-BUF)" in updated_area
        assert "EXEC DLI GU SEGMENT(CUSTSEG) INTO(WS-BUF)" in updated_area

        key_plan = plan_rename(source, ast, "WS-KEY", "WS-ID")
        assert key_plan.ok
        updated_key = apply_rename(source, key_plan)
        assert "RIDFLD(WS-ID)" in updated_key
        assert "WHERE(CUSTSEG = WS-ID)" in updated_key

        # DBD SEGMENT(CUSTSEG) & WHERE LHS field must NOT be renamed
        seg_plan = plan_rename(source, ast, "CUSTSEG", "WS-CUST-REC")
        assert seg_plan.ok
        updated_seg = apply_rename(source, seg_plan)
        assert "EXEC DLI GU SEGMENT(CUSTSEG) INTO(WS-AREA)" in updated_seg
        assert "WHERE(CUSTSEG = WS-KEY)" in updated_seg
        assert "DISPLAY WS-CUST-REC" in updated_seg

        # Non-value CICS resource-name options must NOT be renamed
        for old_sym, opt_text in (
            ("MYMAP", "MAP(MYMAP)"),
            ("MYMSET", "MAPSET(MYMSET)"),
            ("SUBPGM", "PROGRAM(SUBPGM)"),
            ("TRN1", "TRANSID(TRN1)"),
            ("CUSTF", "FILE(CUSTF)"),
            ("CUSTDS", "DATASET(CUSTDS)"),
            ("TSQ1", "QUEUE(TSQ1)"),
        ):
            p = plan_rename(source, ast, old_sym, f"WS-{old_sym}")
            assert p.ok
            u = apply_rename(source, p)
            assert opt_text in u

        # DFHRESP(NORMAL) must not be renamed inside EXEC CICS
        cics_dfh = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DFHTST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  NORMAL PIC X VALUE 'Y'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC CICS HANDLE CONDITION RESP(DFHRESP(NORMAL)) END-EXEC\n"
            "           DISPLAY NORMAL\n"
            "           STOP RUN.\n"
        )
        ast_dfh = parse_cobol(cics_dfh).ast
        assert ast_dfh is not None
        dfh_plan = plan_rename(cics_dfh, ast_dfh, "NORMAL", "WS-NORMAL")
        assert dfh_plan.ok
        updated_dfh = apply_rename(cics_dfh, dfh_plan)
        assert "DFHRESP(NORMAL)" in updated_dfh
        assert "DISPLAY WS-NORMAL" in updated_dfh

    def test_duplicate_declarations_source_map_select_optional_copy_skip_and_nested(
        self,
    ) -> None:
        # Duplicate declaration in same section + SELECT OPTIONAL + PROGRAM-ID/COPY skip
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. WS-NAME.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT OPTIONAL OPT-F ASSIGN WS-NAME.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  OPT-F.\n"
            "       01  OPT-REC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-NAME PIC X(8) VALUE 'OK'.\n"
            "       01  WS-DUP PIC X.\n"
            "       01  WS-DUP PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           COPY WS-NAME.\n"
            "           OPEN INPUT OPT-F\n"
            "           CLOSE OPT-F\n"
            "           DISPLAY WS-NAME WS-DUP\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        # WS-DUP rejected due to duplicate_declarations
        dup_plan = plan_rename(source, ast, "WS-DUP", "WS-UNIQUE")
        assert not dup_plan.ok
        assert any("declared more than once" in e.lower() for e in dup_plan.errors)

        # WS-NAME skips PROGRAM-ID, ASSIGN WS-NAME, COPY WS-NAME
        name_plan = plan_rename(source, ast, "WS-NAME", "WS-LABEL")
        assert name_plan.ok
        updated = apply_rename(source, name_plan)
        assert "PROGRAM-ID. WS-NAME." in updated
        assert "ASSIGN WS-NAME." in updated
        assert "COPY WS-NAME." in updated
        assert "01  WS-LABEL PIC X(8) VALUE 'OK'." in updated
        assert "DISPLAY WS-LABEL WS-DUP" in updated

        # SELECT OPTIONAL file rename + source_map without explicit source_file
        smap = {i: ("OPT.cbl", i) for i in range(1, 22)}
        opt_plan = plan_rename(
            source, ast, "OPT-F", "MAYBE-F", kind="file", source_map=smap
        )
        assert opt_plan.ok
        assert "SELECT OPTIONAL MAYBE-F" in apply_rename(source, opt_plan)

        # Nested/contained program caveat + apply_rename out-of-range/overflow errors
        nested_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OUTER.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-OUT PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY WS-OUT\n"
            "           STOP RUN.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INNER.\n"
            "       PROCEDURE DIVISION.\n"
            "       INNER-PARA.\n"
            "           GOBACK.\n"
            "       END PROGRAM INNER.\n"
            "       END PROGRAM OUTER.\n"
        )
        nested_ast = parse_cobol(nested_src).ast
        assert nested_ast is not None
        nested_plan = plan_rename(nested_src, nested_ast, "WS-OUT", "WS-TOP")
        assert nested_plan.ok
        assert any("multiple program units" in c for c in nested_plan.caveats)

        from lucille.cobol.analysis.rename import RenameEdit

        bad_line_plan = RenamePlan(
            old_name="A",
            new_name="B",
            edits=[RenameEdit(999, 1, 2, "A", "B", "reference")],
        )
        with pytest.raises(ValueError, match="out of range"):
            apply_rename(nested_src, bad_line_plan)

        overflow_plan = RenamePlan(
            old_name="WS-OUT",
            new_name="X" * 70,
            edits=[RenameEdit(5, 12, 18, "WS-OUT", "X" * 70, "definition")],
            fixed_format=True,
        )
        with pytest.raises(ValueError, match="overflow"):
            apply_rename(nested_src, overflow_plan)

    def test_sort_using_use_after_alter_and_missing_declaration_token(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. USEALT.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-F ASSIGN TO 'INF'.\n"
            "           SELECT WK-F ASSIGN TO 'WKF'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-F.\n"
            "       01  IN-REC PIC X(10).\n"
            "       SD  WK-F.\n"
            "       01  WK-REC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-X PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       DECLARATIVES.\n"
            "       ERR-SEC SECTION.\n"
            "           USE AFTER STANDARD ERROR PROCEDURE ON IN-F.\n"
            "       ERR-PARA.\n"
            "           CONTINUE.\n"
            "       END DECLARATIVES.\n"
            "       MAIN-SEC SECTION.\n"
            "       MAIN-PARA.\n"
            "           SORT WK-F ON ASCENDING KEY WK-REC\n"
            "               USING IN-F OUTPUT PROCEDURE ERR-PARA\n"
            "           ALTER P-ONE TO PROCEED TO P-TWO\n"
            "           EXEC CUSTOM WS-X END-EXEC\n"
            "           DISPLAY WS-X\n"
            "           STOP RUN.\n"
            "       P-ONE.\n"
            "           GO TO P-TWO.\n"
            "       P-TWO.\n"
            "           CONTINUE.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        in_plan = plan_rename(source, ast, "IN-F", "RAW-F", kind="file")
        assert in_plan.ok
        updated_in = apply_rename(source, in_plan)
        assert "USE AFTER STANDARD ERROR PROCEDURE ON RAW-F." in updated_in
        assert "USING RAW-F" in updated_in

        p2_plan = plan_rename(source, ast, "P-TWO", "P-TARGET", kind="paragraph")
        assert p2_plan.ok
        updated_p2 = apply_rename(source, p2_plan)
        assert "ALTER P-ONE TO PROCEED TO P-TARGET" in updated_p2
        assert "GO TO P-TARGET." in updated_p2

        # Unknown EXEC kind ignores data token inside EXEC block
        x_plan = plan_rename(source, ast, "WS-X", "WS-Y", kind="data-item")
        assert x_plan.ok
        updated_x = apply_rename(source, x_plan)
        assert "EXEC CUSTOM WS-X END-EXEC" in updated_x
        assert "DISPLAY WS-Y" in updated_x

        # Mismatched source without declaration token refuses cleanly
        no_decl = plan_rename(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. EMPTY.\n",
            ast,
            "WS-X",
            "WS-Y",
            kind="data-item",
        )
        assert not no_decl.ok
        assert any("could not locate declaration" in e.lower() for e in no_decl.errors)


class TestRenameAdversarialRegressions:
    def test_multi_unit_nested_and_stacked_isolation(self) -> None:
        nested_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OUTER-PGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-FLAG PIC X VALUE 'A'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY WS-FLAG\n"
            "           CALL 'INNER-PGM'\n"
            "           STOP RUN.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INNER-PGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-FLAG PIC X VALUE 'B'.\n"
            "       01  WS-NEW  PIC X VALUE 'C'.\n"
            "       PROCEDURE DIVISION.\n"
            "       INNER-PARA.\n"
            "           DISPLAY WS-FLAG WS-NEW\n"
            "           GOBACK.\n"
            "       END PROGRAM INNER-PGM.\n"
            "       END PROGRAM OUTER-PGM.\n"
        )
        outer_ast = parse_cobol(nested_src).ast
        assert outer_ast is not None
        inner_ast = outer_ast.find_program_unit("INNER-PGM")
        assert inner_ast is not None

        # Renaming WS-FLAG -> WS-NEW in OUTER-PGM must NOT touch INNER-PGM
        outer_plan = plan_rename(nested_src, outer_ast, "WS-FLAG", "WS-NEW")
        assert outer_plan.ok
        updated_outer = apply_rename(nested_src, outer_plan)
        assert "01  WS-NEW PIC X VALUE 'A'." in updated_outer
        assert "DISPLAY WS-NEW\n           CALL 'INNER-PGM'" in updated_outer
        assert "01  WS-FLAG PIC X VALUE 'B'." in updated_outer
        assert "01  WS-NEW  PIC X VALUE 'C'." in updated_outer
        assert "DISPLAY WS-FLAG WS-NEW" in updated_outer

        # Renaming WS-FLAG -> WS-INNER in INNER-PGM must NOT touch OUTER-PGM
        inner_plan = plan_rename(nested_src, inner_ast, "WS-FLAG", "WS-INNER")
        assert inner_plan.ok
        assert any("multiple program units" in c for c in inner_plan.caveats)
        updated_inner = apply_rename(nested_src, inner_plan)
        assert "01  WS-FLAG PIC X VALUE 'A'." in updated_inner
        assert "DISPLAY WS-FLAG\n           CALL 'INNER-PGM'" in updated_inner
        assert "01  WS-INNER PIC X VALUE 'B'." in updated_inner
        assert "DISPLAY WS-INNER WS-NEW" in updated_inner

        # Stacked sibling units also stay isolated
        stacked_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PGM1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-VAL PIC 9 VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           DISPLAY WS-VAL\n"
            "           STOP RUN.\n"
            "       END PROGRAM PGM1.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PGM2.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-VAL PIC 9 VALUE 2.\n"
            "       PROCEDURE DIVISION.\n"
            "       P2.\n"
            "           DISPLAY WS-VAL\n"
            "           STOP RUN.\n"
            "       END PROGRAM PGM2.\n"
        )
        pgm1_ast = parse_cobol(stacked_src).ast
        assert pgm1_ast is not None
        pgm1_plan = plan_rename(stacked_src, pgm1_ast, "WS-VAL", "WS-FIRST")
        assert pgm1_plan.ok
        updated_stacked = apply_rename(stacked_src, pgm1_plan)
        assert "01  WS-FIRST PIC 9 VALUE 1." in updated_stacked
        assert "01  WS-VAL PIC 9 VALUE 2." in updated_stacked
        assert "P2.\n           DISPLAY WS-VAL" in updated_stacked

    def test_refuses_is_global_and_cross_unit_symbols(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OUTER-G.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT GFILE ASSIGN TO 'GF'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  GFILE IS GLOBAL.\n"
            "       01  GREC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-G IS GLOBAL.\n"
            "           05  WS-G-SUB PIC X VALUE 'Y'.\n"
            "               88  WS-G-YES VALUE 'Y'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY WS-G-SUB\n"
            "           CALL 'INNER-G'\n"
            "           STOP RUN.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INNER-G.\n"
            "       PROCEDURE DIVISION.\n"
            "       INNER-PARA.\n"
            "           IF WS-G-YES\n"
            "               DISPLAY WS-G-SUB\n"
            "           END-IF\n"
            "           GOBACK.\n"
            "       END PROGRAM INNER-G.\n"
            "       END PROGRAM OUTER-G.\n"
        )
        outer = parse_cobol(source).ast
        assert outer is not None
        inner = outer.find_program_unit("INNER-G")
        assert inner is not None

        for sym, kind in (
            ("WS-G", "data-item"),
            ("WS-G-SUB", "data-item"),
            ("WS-G-YES", "data-item"),
            ("GREC", "data-item"),
            ("GFILE", "file"),
        ):
            plan = plan_rename(source, outer, sym, f"NEW-{sym}", kind=kind)
            assert not plan.ok
            assert any("global" in e.lower() for e in plan.errors)

        # Contained unit trying to rename inherited outer symbol must also be refused
        inner_plan = plan_rename(source, inner, "WS-G-SUB", "NEW-SUB")
        assert not inner_plan.ok
        assert any("outside program unit" in e.lower() for e in inner_plan.errors)

    def test_evaluate_thru_does_not_confuse_data_and_paragraphs(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EVALTHRU.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-VAL PIC 9(2) VALUE 5.\n"
            "       01  WS-MIN PIC 9(2) VALUE 1.\n"
            "       01  WS-MAX PIC 9(2) VALUE 9.\n"
            "       01  FOO    PIC 9(2) VALUE 8.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM FOO THRU END-FOO\n"
            "           EVALUATE WS-VAL\n"
            "               WHEN WS-MIN THRU WS-MAX\n"
            "                   DISPLAY WS-MAX\n"
            "               WHEN 1 THRU FOO\n"
            "                   DISPLAY FOO\n"
            "               WHEN OTHER\n"
            "                   CONTINUE\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
            "       FOO.\n"
            "           CONTINUE.\n"
            "       END-FOO.\n"
            "           CONTINUE.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        # Data item WS-MAX must be renamed in WHEN WS-MIN THRU WS-MAX
        max_plan = plan_rename(source, ast, "WS-MAX", "WS-UPPER", kind="data-item")
        assert max_plan.ok
        updated_max = apply_rename(source, max_plan)
        assert "WHEN WS-MIN THRU WS-UPPER" in updated_max
        assert "DISPLAY WS-UPPER" in updated_max

        # Paragraph FOO must NOT rename data item FOO in WHEN 1 THRU FOO
        para_plan = plan_rename(source, ast, "FOO", "DO-FOO", kind="paragraph")
        assert para_plan.ok
        updated_para = apply_rename(source, para_plan)
        assert "PERFORM DO-FOO THRU END-FOO" in updated_para
        assert "       DO-FOO." in updated_para
        assert "WHEN 1 THRU FOO" in updated_para
        assert "DISPLAY FOO" in updated_para

    def test_giving_after_periodless_sort_and_full_copy_replace_skip(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SORTGIV.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-F ASSIGN TO 'INF'.\n"
            "           SELECT OUT-F ASSIGN TO 'OUTF'.\n"
            "           SELECT WK-F ASSIGN TO 'WKF'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-F.\n"
            "       01  IN-REC PIC X(10).\n"
            "       FD  OUT-F.\n"
            "       01  OUT-REC PIC X(10).\n"
            "       SD  WK-F.\n"
            "       01  WK-REC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A PIC 9(4) VALUE 1.\n"
            "       01  WS-B PIC 9(4) VALUE 2.\n"
            "       01  WS-RESULT PIC 9(4) VALUE 0.\n"
            "       01  WS-OLD PIC X(4) VALUE 'TEST'.\n"
            "           COPY MYCPY OF WS-OLD REPLACING ==WS-OLD== BY ==WS-X==.\n"
            "           REPLACE ==WS-OLD== BY ==WS-X==.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           SORT WK-F ON ASCENDING KEY WK-REC\n"
            "               USING IN-F GIVING OUT-F\n"
            "           ADD WS-A TO WS-B GIVING WS-RESULT\n"
            "           DISPLAY WS-RESULT WS-OLD\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        res_plan = plan_rename(source, ast, "WS-RESULT", "WS-TOTAL", kind="data-item")
        assert res_plan.ok
        updated_res = apply_rename(source, res_plan)
        assert "ADD WS-A TO WS-B GIVING WS-TOTAL" in updated_res
        assert "DISPLAY WS-TOTAL WS-OLD" in updated_res

        old_plan = plan_rename(source, ast, "WS-OLD", "WS-FRESH", kind="data-item")
        assert old_plan.ok
        updated_old = apply_rename(source, old_plan)
        assert "01  WS-FRESH PIC X(4) VALUE 'TEST'." in updated_old
        assert "DISPLAY WS-RESULT WS-FRESH" in updated_old
        assert "COPY MYCPY OF WS-OLD REPLACING ==WS-OLD== BY ==WS-X==." in updated_old
        assert "REPLACE ==WS-OLD== BY ==WS-X==." in updated_old

    def test_cics_handle_paragraph_targets_and_end_program_skip(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MYPGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  MYPGM PIC X(8) VALUE 'HELLO'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC CICS HANDLE CONDITION NOTFND(ERR-PARA) END-EXEC\n"
            "           EXEC CICS HANDLE ABEND LABEL(ERR-PARA) END-EXEC\n"
            "           EXEC CICS HANDLE ABEND PROGRAM(MYPGM) END-EXEC\n"
            "           EXEC CICS HANDLE AID PF3(ERR-PARA) END-EXEC\n"
            "           DISPLAY MYPGM\n"
            "           STOP RUN.\n"
            "       ERR-PARA.\n"
            "           GOBACK.\n"
            "       END PROGRAM MYPGM.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        # Paragraph rename updates HANDLE CONDITION, HANDLE ABEND LABEL, and HANDLE AID
        err_plan = plan_rename(source, ast, "ERR-PARA", "ON-ERR", kind="paragraph")
        assert err_plan.ok
        updated_err = apply_rename(source, err_plan)
        assert "HANDLE CONDITION NOTFND(ON-ERR)" in updated_err
        assert "HANDLE ABEND LABEL(ON-ERR)" in updated_err
        assert "HANDLE AID PF3(ON-ERR)" in updated_err
        assert "       ON-ERR." in updated_err

        # Data item MYPGM skips PROGRAM-ID, HANDLE ABEND PROGRAM, and END PROGRAM
        pgm_plan = plan_rename(source, ast, "MYPGM", "WS-MYPGM", kind="data-item")
        assert pgm_plan.ok
        updated_pgm = apply_rename(source, pgm_plan)
        assert "PROGRAM-ID. MYPGM." in updated_pgm
        assert "01  WS-MYPGM PIC X(8) VALUE 'HELLO'." in updated_pgm
        assert "HANDLE ABEND PROGRAM(MYPGM)" in updated_pgm
        assert "DISPLAY WS-MYPGM" in updated_pgm
        assert "END PROGRAM MYPGM." in updated_pgm

    def test_file_rename_multi_sort_unlock_and_io_control(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MULTIF.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1'.\n"
            "           SELECT F2 ASSIGN TO 'F2'.\n"
            "           SELECT F3 ASSIGN TO 'F3'.\n"
            "           SELECT F4 ASSIGN TO 'F4'.\n"
            "           SELECT WK ASSIGN TO 'WK'.\n"
            "       I-O-CONTROL.\n"
            "           SAME RECORD AREA FOR F1 F2.\n"
            "           APPLY WRITE-ONLY ON F3 F4.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  R1 PIC X(10).\n"
            "       FD  F2.\n"
            "       01  R2 PIC X(10).\n"
            "       FD  F3.\n"
            "       01  R3 PIC X(10).\n"
            "       FD  F4.\n"
            "       01  R4 PIC X(10).\n"
            "       SD  WK.\n"
            "       01  RW PIC X(10).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           SORT WK ON ASCENDING KEY RW\n"
            "               USING F1 F2 GIVING F3 F4\n"
            "           UNLOCK F2\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        f2_plan = plan_rename(source, ast, "F2", "IN-TWO", kind="file")
        assert f2_plan.ok
        updated_f2 = apply_rename(source, f2_plan)
        assert "SELECT IN-TWO ASSIGN TO 'F2'." in updated_f2
        assert "SAME RECORD AREA FOR F1 IN-TWO." in updated_f2
        assert "FD  IN-TWO." in updated_f2
        assert "USING F1 IN-TWO GIVING F3 F4" in updated_f2
        assert "UNLOCK IN-TWO" in updated_f2

        f4_plan = plan_rename(source, ast, "F4", "OUT-TWO", kind="file")
        assert f4_plan.ok
        updated_f4 = apply_rename(source, f4_plan)
        assert "APPLY WRITE-ONLY ON F3 OUT-TWO." in updated_f4
        assert "USING F1 F2 GIVING F3 OUT-TWO" in updated_f4

    def test_cli_in_place_preserves_crlf_cp1252_bom_ebcdic_and_refuses_preprocessor(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.core import preprocessors

        # CRLF + cp1252
        raw_cp1252 = (
            b"       IDENTIFICATION DIVISION.\r\n"
            b"       PROGRAM-ID. CPREN.\r\n"
            b"      * Caf\xe9 comment\r\n"
            b"       DATA DIVISION.\r\n"
            b"       WORKING-STORAGE SECTION.\r\n"
            b"       01  WS-OLD PIC 9(4) VALUE 0.\r\n"
            b"       PROCEDURE DIVISION.\r\n"
            b"       MAIN-PARA.\r\n"
            b"           DISPLAY WS-OLD\r\n"
            b"           STOP RUN.\r\n"
        )
        prog = tmp_path / "CPREN.cbl"
        prog.write_bytes(raw_cp1252)
        _run_rename_cli([str(prog), "WS-OLD", "WS-NEW", "--in-place"])
        capsys.readouterr()
        after = prog.read_bytes()
        assert b"Caf\xe9 comment\r\n" in after
        assert b"WS-NEW" in after
        assert b"WS-OLD" not in after
        assert b"\n" not in after.replace(b"\r\n", b"")

        # UTF-8 BOM + CRLF
        bom_prog = tmp_path / "BOMREN.cbl"
        bom_prog.write_bytes(
            b"\xef\xbb\xbf"
            b"       IDENTIFICATION DIVISION.\r\n"
            b"       PROGRAM-ID. BOMREN.\r\n"
            b"       DATA DIVISION.\r\n"
            b"       WORKING-STORAGE SECTION.\r\n"
            b"       01  WS-OLD PIC X.\r\n"
            b"       PROCEDURE DIVISION.\r\n"
            b"       MAIN-PARA.\r\n"
            b"           DISPLAY WS-OLD\r\n"
            b"           STOP RUN.\r\n"
        )
        _run_rename_cli([str(bom_prog), "WS-OLD", "WS-NEW", "-i"])
        capsys.readouterr()
        bom_after = bom_prog.read_bytes()
        assert bom_after.startswith(b"\xef\xbb\xbf")
        assert b"WS-NEW\r\n" in bom_after
        assert b"\n" not in bom_after.replace(b"\r\n", b"")

        # EBCDIC NL (0x15 -> \x85)
        ebc_prog = tmp_path / "EBCREN.cbl"
        ebc_text = (
            "       IDENTIFICATION DIVISION.\x85"
            "       PROGRAM-ID. EBCREN.\x85"
            "       DATA DIVISION.\x85"
            "       WORKING-STORAGE SECTION.\x85"
            "       01  WS-OLD PIC X.\x85"
            "       PROCEDURE DIVISION.\x85"
            "       MAIN-PARA.\x85"
            "           DISPLAY WS-OLD\x85"
            "           STOP RUN.\x85"
        )
        ebc_prog.write_bytes(ebc_text.encode("cp037"))
        _run_rename_cli([str(ebc_prog), "WS-OLD", "WS-NEW", "-i"])
        capsys.readouterr()
        ebc_after = ebc_prog.read_bytes().decode("cp037")
        assert "WS-NEW\x85" in ebc_after
        assert "\n" not in ebc_after

        # Preprocessor-transformed source refused for --in-place
        pp_dir = tmp_path / "pp_rename"
        pp_dir.mkdir()
        (pp_dir / "pp.py").write_text(
            "def preprocess(text, path):\n    return text.replace('@FLD@', 'WS-OLD')\n",
            encoding="utf-8",
        )
        (pp_dir / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["pp.py"]\n', encoding="utf-8"
        )
        pp_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PPREN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  @FLD@ PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY @FLD@\n"
            "           STOP RUN.\n"
        )
        pp_prog = pp_dir / "PPREN.cbl"
        pp_prog.write_text(pp_src, encoding="utf-8")
        preprocessors.clear_caches()
        try:
            with pytest.raises(SystemExit) as exc:
                _run_rename_cli([str(pp_prog), "WS-OLD", "WS-NEW", "-i"])
            assert exc.value.code == 2
            assert "preprocessor" in capsys.readouterr().err.lower()
            assert pp_prog.read_text(encoding="utf-8") == pp_src
        finally:
            preprocessors.clear_caches()

    def test_cli_utf16_explicit_encoding_ebcdic_errors_and_readonly_preprocessed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.core import preprocessors

        base_src = (
            "       IDENTIFICATION DIVISION.\r\n"
            "       PROGRAM-ID. U16REN.\r\n"
            "       DATA DIVISION.\r\n"
            "       WORKING-STORAGE SECTION.\r\n"
            "       01  WS-OLD PIC X.\r\n"
            "       PROCEDURE DIVISION.\r\n"
            "       MAIN-PARA.\r\n"
            "           DISPLAY WS-OLD\r\n"
            "           STOP RUN.\r\n"
        )
        for name, bom, codec, extra in (
            ("LE.cbl", b"\xff\xfe", "utf-16-le", []),
            ("BE.cbl", b"\xfe\xff", "utf-16-be", []),
            ("EXPLE.cbl", b"\xff\xfe", "utf-16-le", ["--encoding", "utf-16"]),
            ("EXPBE.cbl", b"\xfe\xff", "utf-16-be", ["--encoding", "utf-16"]),
        ):
            p = tmp_path / name
            p.write_bytes(bom + base_src.encode(codec))
            _run_rename_cli([str(p), "WS-OLD", "WS-NEW", "-i", *extra])
            capsys.readouterr()
            out_bytes = p.read_bytes()
            assert out_bytes.startswith(bom)
            assert "WS-NEW\r\n" in out_bytes[2:].decode(codec)

        # Explicit --encoding utf-8 with BOM + explicit cp1252
        bom_p = tmp_path / "EXPBOM.cbl"
        bom_p.write_bytes(b"\xef\xbb\xbf" + base_src.encode("utf-8"))
        _run_rename_cli([str(bom_p), "WS-OLD", "WS-NEW", "-i", "--encoding", "utf-8"])
        capsys.readouterr()
        assert bom_p.read_bytes().startswith(b"\xef\xbb\xbf")

        cp_p = tmp_path / "EXPCP.cbl"
        cp_p.write_bytes(b"      * Caf\xe9\r\n" + base_src.encode("ascii"))
        _run_rename_cli([str(cp_p), "WS-OLD", "WS-NEW", "-i", "--encoding", "cp1252"])
        capsys.readouterr()
        assert b"Caf\xe9\r\n" in cp_p.read_bytes()

        # EBCDIC \r\x85 separator preserved
        ebc_cr = tmp_path / "EBCCR.cbl"
        ebc_cr.write_bytes(base_src.replace("\r\n", "\r\x85").encode("cp037"))
        _run_rename_cli([str(ebc_cr), "WS-OLD", "WS-NEW", "-i"])
        capsys.readouterr()
        assert "WS-NEW\r\x85" in ebc_cr.read_bytes().decode("cp037")

        # Unseparated 80-byte EBCDIC records refused
        unsep_lines = [ln.ljust(80) for ln in split_source_lines(base_src)]
        unsep = tmp_path / "UNSEP.cbl"
        unsep.write_bytes("".join(unsep_lines).encode("cp037"))
        with pytest.raises(SystemExit) as exc:
            _run_rename_cli([str(unsep), "WS-OLD", "WS-NEW", "-i"])
        assert exc.value.code == 2
        assert "ebcdic" in capsys.readouterr().err.lower()

        # Strict decode failure refused when explicit wrong encoding is given
        bad_utf8 = tmp_path / "BADU8.cbl"
        bad_utf8.write_bytes(
            b"      * Caf\xe9\n" + base_src.replace("\r\n", "\n").encode("ascii")
        )
        with pytest.raises(SystemExit) as exc2:
            _run_rename_cli(
                [str(bad_utf8), "WS-OLD", "WS-NEW", "-i", "--encoding", "utf-8"]
            )
        assert exc2.value.code == 2
        assert "cannot decode" in capsys.readouterr().err.lower()

        # Read-only diff (without --in-place) still works on preprocessed source
        pp_dir = tmp_path / "pp_ro"
        pp_dir.mkdir()
        (pp_dir / "pp.py").write_text(
            "def preprocess(text, path):\n    return text.replace('@FLD@', 'WS-OLD')\n",
            encoding="utf-8",
        )
        (pp_dir / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["pp.py"]\n', encoding="utf-8"
        )
        pp_prog = pp_dir / "PPRO.cbl"
        pp_prog.write_text(
            base_src.replace("\r\n", "\n").replace("WS-OLD", "@FLD@"), encoding="utf-8"
        )
        preprocessors.clear_caches()
        try:
            _run_rename_cli([str(pp_prog), "WS-OLD", "WS-NEW"])
            diff_out = capsys.readouterr().out
            assert "+           DISPLAY WS-NEW" in diff_out
        finally:
            preprocessors.clear_caches()

    def test_io_control_rerun_multiple_file_and_cics_nested_parens(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. IOCPGM.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1'.\n"
            "           SELECT F2 ASSIGN TO 'F2'.\n"
            "       I-O-CONTROL.\n"
            "           RERUN ON SYS001 EVERY 100 RECORDS OF F1.\n"
            "           MULTIPLE FILE TAPE CONTAINS F1 POSITION 1 F2.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  R1 PIC X(10).\n"
            "       FD  F2.\n"
            "       01  R2 PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-TBL.\n"
            "           05  WS-EL PIC X(4) OCCURS 5.\n"
            "       01  WS-IX PIC 9 VALUE 1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC CICS SEND FROM(WS-EL(WS-IX)) END-EXEC\n"
            "           EXEC CICS HANDLE CONDITION RESP(WS-IX) END-EXEC\n"
            "           OPEN INPUT F1 F2\n"
            "           CLOSE F1 F2\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        f1_plan = plan_rename(source, ast, "F1", "FILE-ONE", kind="file")
        assert f1_plan.ok
        u1 = apply_rename(source, f1_plan)
        assert "RECORDS OF FILE-ONE." in u1
        assert "CONTAINS FILE-ONE POSITION 1 F2." in u1

        f2_plan = plan_rename(source, ast, "F2", "FILE-TWO", kind="file")
        assert f2_plan.ok
        u2 = apply_rename(source, f2_plan)
        assert "CONTAINS F1 POSITION 1 FILE-TWO." in u2

        ix_plan = plan_rename(source, ast, "WS-IX", "WS-SUB", kind="data-item")
        assert ix_plan.ok
        u_ix = apply_rename(source, ix_plan)
        assert "FROM(WS-EL(WS-SUB))" in u_ix
        assert "RESP(WS-SUB)" in u_ix

    def test_oo_factory_refusal_merge_files_and_cics_non_handle_paragraph(self) -> None:
        # MERGE multi-file + SAME AREA without FOR + EXEC CICS non-HANDLE paragraph guard
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MRGPGM.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1'.\n"
            "           SELECT F2 ASSIGN TO 'F2'.\n"
            "           SELECT F3 ASSIGN TO 'F3'.\n"
            "           SELECT WK ASSIGN TO 'WK'.\n"
            "       I-O-CONTROL.\n"
            "           SAME AREA F1 F2.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  R1 PIC X(10).\n"
            "       FD  F2.\n"
            "       01  R2 PIC X(10).\n"
            "       FD  F3.\n"
            "       01  R3 PIC X(10).\n"
            "       SD  WK.\n"
            "       01  RW PIC X(10).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MERGE WK ON ASCENDING KEY RW\n"
            "               USING F1 F2 GIVING F3\n"
            "           EXEC CICS RETURN TRANSID(ERR-PARA) END-EXEC\n"
            "           EXEC CICS HANDLE OTHER NOTFND(ERR-PARA) END-EXEC\n"
            "           PERFORM ERR-PARA\n"
            "           STOP RUN.\n"
            "       ERR-PARA.\n"
            "           CONTINUE.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        f2_plan = plan_rename(source, ast, "F2", "M-IN2", kind="file")
        assert f2_plan.ok
        u_f2 = apply_rename(source, f2_plan)
        assert "SAME AREA F1 M-IN2." in u_f2
        assert "USING F1 M-IN2 GIVING F3" in u_f2

        p_plan = plan_rename(source, ast, "ERR-PARA", "DONE-PARA", kind="paragraph")
        assert p_plan.ok
        u_p = apply_rename(source, p_plan)
        assert "PERFORM DONE-PARA" in u_p
        assert "TRANSID(ERR-PARA)" in u_p
        assert "HANDLE OTHER NOTFND(ERR-PARA)" in u_p

        # OO COBOL FACTORY data shared with contained METHOD is refused
        oo_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       CLASS-ID. MYCLS INHERITS BASE.\n"
            "       FACTORY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-FACT PIC X VALUE 'F'.\n"
            "       PROCEDURE DIVISION.\n"
            '       METHOD-ID. "m1".\n'
            "       PROCEDURE DIVISION.\n"
            "       M1-PARA.\n"
            "           DISPLAY WS-FACT\n"
            "           GOBACK.\n"
            '       END METHOD "m1".\n'
            "       END FACTORY.\n"
            "       END CLASS MYCLS.\n"
        )
        oo_ast = parse_cobol(oo_src).ast
        assert oo_ast is not None
        factory = next(u for u in oo_ast.program_units() if u.unit_kind == "FACTORY")
        oo_plan = plan_rename(oo_src, factory, "WS-FACT", "WS-F2")
        assert not oo_plan.ok
        assert any(
            "multiple program units" in e.lower()
            or "shared with contained" in e.lower()
            for e in oo_plan.errors
        )
