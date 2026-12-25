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

    def test_exec_cics_and_dli_only_rename_parenthesized_operands(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CICSREN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  RESP PIC S9(8) COMP VALUE 0.\n"
            "       01  NORMAL PIC X VALUE 'Y'.\n"
            "       01  SEG PIC X(8) VALUE 'CUST'.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC CICS RETURN RESP(RESP) END-EXEC\n"
            "           IF RESP = DFHRESP(NORMAL)\n"
            "               DISPLAY NORMAL\n"
            "           END-IF\n"
            "           EXEC DLI GU SEGMENT(SEG) END-EXEC\n"
            "           STOP RUN.\n"
        )
        ast = parse_cobol(source).ast
        assert ast is not None

        resp_plan = plan_rename(source, ast, "RESP", "WS-RESP")
        assert resp_plan.ok
        updated_resp = apply_rename(source, resp_plan)
        assert "01  WS-RESP PIC S9(8) COMP VALUE 0." in updated_resp
        assert "EXEC CICS RETURN RESP(WS-RESP) END-EXEC" in updated_resp
        assert "IF WS-RESP = DFHRESP(NORMAL)" in updated_resp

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

        seg_plan = plan_rename(source, ast, "SEG", "WS-SEG")
        assert seg_plan.ok
        assert "EXEC DLI GU SEGMENT(WS-SEG) END-EXEC" in apply_rename(source, seg_plan)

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
