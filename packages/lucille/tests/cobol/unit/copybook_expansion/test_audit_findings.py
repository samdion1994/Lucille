"""Copybook expansion: separators, continued literals, libraries and silent channels."""

import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol import ErrorRecoveryMode, parse_cobol_with_expansion
from lucille.cobol.cli.parse import main

# Import modules under test
from lucille.cobol.preprocess import (
    expand_copybooks,
    validate_copybook_content,
)
from lucille.cobol.preprocess.copy_statement_parser import (
    apply_replacing_clauses,
)
from lucille.cobol.preprocess.models import ReplacingClause
from tests.cobol._builders import FAIL_FAST, parse

# --------------------------------------------------------------------------
# 1. COPY REPLACING: separator comma / semicolon == blank.


class TestCopyReplacingSeparators:
    @pytest.mark.parametrize("separator", [", ", "; ", " , ", " ; "])
    def test_source_separator_matches_a_blank_in_pseudo_text(self, separator):
        content = f"       05 A PIC X(3){separator}VALUE 'A'.\n"
        clauses = [ReplacingClause("X(3) VALUE", "X(5) VALUE")]
        assert apply_replacing_clauses(content, clauses) == (
            "       05 A PIC X(5) VALUE 'A'.\n"
        )

    def test_pseudo_text_separator_matches_a_blank_in_source(self):
        content = "       MOVE A B TO C.\n"
        clauses = [ReplacingClause("A, B", "X")]
        assert apply_replacing_clauses(content, clauses) == "       MOVE X TO C.\n"

    def test_comma_inside_a_word_is_not_a_separator(self):
        # Not followed by a blank, so not a separator comma.
        content = "       MOVE A,B TO C.\n"
        clauses = [ReplacingClause("A B", "X")]
        assert apply_replacing_clauses(content, clauses) == content

    def test_comma_inside_a_literal_is_still_compared(self):
        content = "       05 A PIC X(4) VALUE 'A, B'.\n"
        clauses = [ReplacingClause("'A B'", "'Z'")]
        assert apply_replacing_clauses(content, clauses) == content

    def test_through_copybook_expansion(self, tmp_path: Path):
        (tmp_path / "SEP.cpy").write_text("       05 SEP-F PIC X(3), VALUE 'A'.\n")
        expansion = expand_copybooks(
            "       COPY SEP REPLACING ==X(3) VALUE== BY ==X(5) VALUE==.\n",
            copybook_paths=[tmp_path],
        )
        assert "PIC X(5) VALUE 'A'" in expansion.expanded_source


class TestCopybookValidatorContinuedLiterals:
    """K1WKA/K1WKY: fixed-format string continuation re-opens the literal
    with an extra quote — not an unbalanced-quote problem."""

    def test_continued_double_quoted_literal_is_valid(self):
        content = (
            '000100     02 WSTR-2A PICTURE X(3) VALUE                              "A\n'
            '000200-    "BC".\n'
        )
        assert validate_copybook_content(content, "k1wka.cpy") == []

    def test_genuinely_unbalanced_quotes_still_flagged(self):
        issues = validate_copybook_content('01 X PIC X VALUE "A.\n', "bad.cpy")
        assert any("unbalanced double quotes" in i for i in issues)

    def test_continuation_line_starting_a_new_literal_counts_normally(self):
        # The '-' line does NOT resume an open literal (line 1 has no
        # quotes), so its balanced literal must not be discounted.
        content = '000100     02 WSTR-2A PICTURE X(2) VALUE\n000200-    "BC".\n'
        assert validate_copybook_content(content, "newlit.cpy") == []

    def test_unbalanced_continuation_resume_still_flagged(self):
        # Literal opened on line 1 and re-opened on the '-' line but never
        # closed — still unbalanced overall.
        content = (
            '000100     02 WSTR-2A PICTURE X(3) VALUE                              "A\n'
            '000200-    "BC.\n'
        )
        issues = validate_copybook_content(content, "openlit.cpy")
        assert any("unbalanced double quotes" in i for i in issues)


class TestLibraryQualifiedCopy:
    """SM207A: COPY member OF library resolves via a library subdirectory
    when present, falling back to the plain search path otherwise."""

    def _program(self, copy_line: str) -> str:
        return (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. LIBCOPY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WSTR-1.\n"
            f"           {copy_line}\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           STOP RUN.\n"
        )

    def test_falls_back_to_plain_search_path(self, tmp_path: Path):
        (tmp_path / "MEM.CPY").write_text("           02 FROM-ROOT PIC X.\n")
        result = expand_copybooks(
            self._program("COPY MEM OF NOSUCHLIB."), copybook_paths=[str(tmp_path)]
        )
        assert str(tmp_path / "MEM.CPY") in result.included_copybooks
        assert "FROM-ROOT" in result.expanded_source

    def test_library_subdirectory_takes_precedence(self, tmp_path: Path):
        (tmp_path / "MEM.CPY").write_text("           02 FROM-ROOT PIC X.\n")
        libdir = tmp_path / "MYLIB"
        libdir.mkdir()
        (libdir / "MEM.CPY").write_text("           02 FROM-LIB PIC X.\n")
        result = expand_copybooks(
            self._program("COPY MEM OF MYLIB."), copybook_paths=[str(tmp_path)]
        )
        assert str(libdir / "MEM.CPY") in result.included_copybooks
        assert "FROM-LIB" in result.expanded_source


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "lucille.cobol", *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestFinding9MissingCopybookIsACleanError:
    """A copybook that cannot be found escaped as a raw traceback."""

    def test_lint_reports_one_line_and_exits_1(self, tmp_path: Path) -> None:
        src = tmp_path / "PROG.cbl"
        src.write_text(
            textwrap.dedent("""\
                       IDENTIFICATION DIVISION.
                       PROGRAM-ID. PROG.
                       DATA DIVISION.
                       WORKING-STORAGE SECTION.
                       COPY NOSUCH.
                       PROCEDURE DIVISION.
                           STOP RUN.
                """)
        )
        proc = _cli(
            "lint",
            str(src),
            "--compact",
            "--copybook-path",
            str(tmp_path),
            "--strict-copybooks",
        )
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr
        assert "NOSUCH" in proc.stderr
        assert "not found" in proc.stderr

    def test_lint_without_strict_copybooks_lints_and_says_so(
        self, tmp_path: Path
    ) -> None:
        """By default lint finishes the file and names the missing member in
        its caveats, rather than failing it (CardDemo: 17 of 29 programs
        failed on IBM's DFHAID / DFHBMSCA)."""
        import json

        src = tmp_path / "PROG.cbl"
        src.write_text(
            textwrap.dedent("""\
                       IDENTIFICATION DIVISION.
                       PROGRAM-ID. PROG.
                       DATA DIVISION.
                       WORKING-STORAGE SECTION.
                       COPY NOSUCH.
                       PROCEDURE DIVISION.
                           STOP RUN.
                """)
        )
        proc = _cli("lint", str(src), "--compact", "--copybook-path", str(tmp_path))
        assert proc.returncode == 0, proc.stderr
        report = json.loads(proc.stdout)
        assert any("NOSUCH" in c and "left as written" in c for c in report["caveats"])


def _rec(text: str) -> str:
    return ("       " + text).ljust(72)[:72]


def _program_3(body: list[str], data: list[str] | None = None) -> str:
    lines = [
        _rec("IDENTIFICATION DIVISION."),
        _rec("PROGRAM-ID. CKBADR02."),
        _rec("DATA DIVISION."),
        _rec("WORKING-STORAGE SECTION."),
        *[_rec(line) for line in (data or ["01  WS-A  PIC X."])],
        _rec("PROCEDURE DIVISION."),
        _rec("MAIN-PARA."),
        *[_rec(line) for line in body],
        _rec("    GOBACK."),
    ]
    return "\n".join(lines) + "\n"


@pytest.fixture
def binary_copybook(tmp_path: Path) -> Path:
    books = tmp_path / "copy"
    books.mkdir()
    # Mostly control bytes: refused as binary (CopybookSyntaxError).
    (books / "W1CKBADR.cpy").write_bytes(b"\x00\x01\x02\x03\x04\x05\x06\x07" * 20)
    return books


class TestA7GenFixturesCopybookError:
    def test_copybook_syntax_error_is_one_line(
        self,
        tmp_path: Path,
        binary_copybook: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "CKBADR02.cbl"
        path.write_text(
            _program_3(
                ["    MOVE 'X' TO WS-A."], ["01  WS-A  PIC X.", "    COPY W1CKBADR."]
            )
        )
        for extra in ([], ["--list-boundaries"]):
            argv = ["lucille cobol", "gen-fixtures", str(path)]
            argv += ["--copybook-path", str(binary_copybook), *extra]
            with patch("sys.argv", argv), pytest.raises(SystemExit) as exc:
                main()
            assert exc.value.code == 2
            err = capsys.readouterr().err
            assert err.startswith("error: Copybook expansion failed")
            assert "Traceback" not in err


def _rec_2(text: str, indicator: str = " ", seq: str = "      ") -> str:
    return (seq + indicator + text).ljust(72)[:72]


def _write_2(path: Path, records: list[str]) -> None:
    path.write_text("\n".join(records) + "\n", encoding="utf-8", newline="")


class TestA3CommentEntryCopy:
    @pytest.mark.parametrize(
        "between", [None, "    EJECT", "    SKIP1", "    TITLE 'X'"]
    )
    def test_area_b_copy_after_date_compiled_is_expanded(
        self, tmp_path: Path, between: str | None
    ) -> None:
        _write_2(
            tmp_path / "E1MDFRE1.cpy",
            [
                _rec_2("ENVIRONMENT DIVISION."),
                _rec_2("DATA DIVISION."),
                _rec_2("WORKING-STORAGE SECTION."),
                _rec_2("01  WS-A  PIC X(10)."),
            ],
        )
        lines = [
            _rec_2("IDENTIFICATION DIVISION."),
            _rec_2("PROGRAM-ID. MDFREA03."),
            _rec_2("DATE-COMPILED."),
        ]
        if between:
            lines.append(_rec_2(between))
        lines += [
            _rec_2("    COPY E1MDFRE1."),
            _rec_2("PROCEDURE DIVISION."),
            _rec_2("MAIN-PARA."),
            _rec_2("    MOVE 'X' TO WS-A."),
            _rec_2("    GOBACK."),
        ]
        result = parse_cobol_with_expansion(
            "\n".join(lines) + "\n",
            "MDFREA03.cbl",
            copybook_paths=[str(tmp_path)],
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        names = {item.name for item in result.ast.find_all_by_type("DataItem")}
        assert "WS-A" in names

    def test_data_division_in_a_comment_entry_warns(self) -> None:
        # A division header indented into a comment-entry stays prose (NIST
        # OBNC1M embeds a phony program that way), but when the program then
        # has no DATA DIVISION of its own the loss is reported.
        source = "\n".join(
            [
                _rec_2("IDENTIFICATION DIVISION."),
                _rec_2("PROGRAM-ID. NODATA."),
                _rec_2("DATE-COMPILED."),
                _rec_2("    DATA DIVISION."),
                _rec_2("    WORKING-STORAGE SECTION."),
                _rec_2("    01  WS-A  PIC X(10)."),
                _rec_2("PROCEDURE DIVISION."),
                _rec_2("MAIN-PARA."),
                _rec_2("    MOVE 'X' TO WS-A."),
                _rec_2("    GOBACK."),
            ]
        )
        result = parse(source, recovery=FAIL_FAST)
        (warning,) = [w for w in result.warnings if "no DATA DIVISION" in w]
        assert "DATE-COMPILED comment-entry" in warning

    def test_no_warning_without_data_text_in_the_entry(self) -> None:
        source = "\n".join(
            [
                _rec_2("IDENTIFICATION DIVISION."),
                _rec_2("PROGRAM-ID. NODATA."),
                _rec_2("DATE-COMPILED. TODAY."),
                _rec_2("PROCEDURE DIVISION."),
                _rec_2("MAIN-PARA."),
                _rec_2("    MOVE 'X' TO WS-A."),
                _rec_2("    GOBACK."),
            ]
        )
        assert not any(
            "no DATA DIVISION" in w for w in parse(source, recovery=FAIL_FAST).warnings
        )

    def test_copy_mid_line_in_remarks_is_still_prose(self) -> None:
        source = "\n".join(
            [
                _rec_2("IDENTIFICATION DIVISION."),
                _rec_2("PROGRAM-ID. T1."),
                _rec_2("REMARKS. SEE COPY PAYREC."),
                _rec_2("    THE COPY ABOVE IS PROSE."),
                _rec_2("PROCEDURE DIVISION."),
                _rec_2("MAIN-PARA."),
                _rec_2("    GOBACK."),
            ]
        )
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        assert not any("was not expanded" in w for w in result.warnings)

    @pytest.mark.parametrize(
        "prose", ["    TITLE PAGE IS PRINTED FIRST.", "    TITLE."]
    )
    def test_title_without_a_literal_is_prose(self, prose: str) -> None:
        # IBM's TITLE takes a literal; without one the line is remarks text,
        # and ending the entry there dropped the rest of it.
        source = "\n".join(
            [
                _rec_2("IDENTIFICATION DIVISION."),
                _rec_2("PROGRAM-ID. T1."),
                _rec_2("REMARKS. FIRST LINE OF REMARKS."),
                _rec_2(prose),
                _rec_2("    LAST LINE OF REMARKS."),
                _rec_2("PROCEDURE DIVISION."),
                _rec_2("MAIN-PARA."),
                _rec_2("    GOBACK."),
            ]
        )
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        remarks = result.ast.identification_division.metadata["remarks"]
        assert remarks.startswith("FIRST LINE OF REMARKS.")
        assert remarks.endswith("LAST LINE OF REMARKS")
        assert prose.strip().rstrip(".") in remarks


class TestH6CopybookSilentChannels:
    """H6a/H6c: dropped COPY statements are reported via warnings."""

    @pytest.fixture()
    def copybook_dir(self, tmp_path):
        (tmp_path / "GOODBK.CPY").write_text("       01  WS-FROM-COPY PIC X(10).\n")
        return str(tmp_path)

    def test_copy_without_period_warns(self, copybook_dir):
        from lucille.cobol import expand_copybooks

        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NOPERIOD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY GOODBK\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = expand_copybooks(src, copybook_paths=[copybook_dir])
        assert any(
            "COPY GOODBK" in w and "NOT expanded" in w
            for w in result.statistics.warnings
        )

    def test_copy_without_period_warns_through_parse(self, copybook_dir):
        from lucille.cobol import parse_cobol_with_expansion

        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NOPERIOD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY GOODBK\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = parse_cobol_with_expansion(
            src, "noperiod.cbl", copybook_paths=[copybook_dir]
        )
        assert any("NOT expanded" in w for w in result.warnings)

    def test_unterminated_pseudo_text_warns(self, copybook_dir):
        from lucille.cobol import expand_copybooks

        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. BADPSEUDO.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY GOODBK REPLACING ==WS-FROM== BY ==WS-TO.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = expand_copybooks(src, copybook_paths=[copybook_dir])
        assert any(
            "unterminated ==pseudo-text==" in w for w in result.statistics.warnings
        )

    def test_wellformed_copy_produces_no_new_warnings(self, copybook_dir):
        from lucille.cobol import expand_copybooks

        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. GOODCOPY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY GOODBK.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = expand_copybooks(src, copybook_paths=[copybook_dir])
        # No drop-diagnostics from the COPY lexer (content-validation
        # warnings from validate_copybook_content are a separate channel)
        assert not any(
            "NOT expanded" in w or "pseudo-text" in w or "ignored" in w
            for w in result.statistics.warnings
        )
        assert "WS-FROM-COPY" in result.expanded_source
