"""#551: a fixed-format program with a tab after its sequence numbers
(``000100<TAB>IDENTIFICATION DIVISION.``) must be detected as fixed format.

The detector read columns 1-7 raw, so the tab was taken for the indicator,
which is no valid one; with no comment banner to carry the vote the program
was judged free-form, and the parse failed ("No recognizable COBOL division").
It now reads each line with its tabs expanded as the fixed-format reader
expands them (stops every 8 columns), so the two agree. A line whose first
tab sits inside columns 1-6 (``<TAB>01 WS-A``, ``01<TAB>WS-A``) is how
free-form source is indented and votes for neither format, so free-form
programs indented with tabs stay free-form.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol._source_text.normalize import expand_source_tabs
from lucille.cobol._source_text.source_format import detect_fixed_format
from lucille.cobol.batch import parse_files
from lucille.cobol.preprocess.copybook_expander import _looks_program_fixed
from lucille.scan.api import scan_repository
from tests.cobol._builders import FAIL_FAST, parse

TABS = (
    "000100\tIDENTIFICATION DIVISION.\n"
    "000200\tPROGRAM-ID. TABS.\n"
    "000300\tPROCEDURE DIVISION.\n"
    '000400\t    DISPLAY "X".\n'
    "000500\t    CALL 'SUBPGM'.\n"
    "000600\t    STOP RUN.\n"
)


def _kinds(source: str) -> list[str]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return [type(s).__name__ for s in result.ast.get_all_statements()]


def _expanded(source: str) -> str:
    return "".join(expand_source_tabs(line) + "\n" for line in source.splitlines())


def test_the_issue_program_is_fixed_format() -> None:
    assert detect_fixed_format(TABS)
    result = parse(TABS, recovery=FAIL_FAST)
    assert result.errors == []
    assert result.ast is not None
    assert result.ast.program_name == "TABS"
    assert _kinds(TABS) == ["DisplayStatement", "CallStatement", "StopStatement"]


@pytest.mark.parametrize(
    "line",
    [
        "000100\tIDENTIFICATION DIVISION.",  # tab right after the sequence area
        "000100 \tIDENTIFICATION DIVISION.",  # a blank column 7, then a tab
        "      \tIDENTIFICATION DIVISION.",  # blank sequence area, then a tab
        "TAG001\tIDENTIFICATION DIVISION.",  # a change tag, then a tab
    ],
)
def test_detection_reads_tabs_as_the_fixed_reader_does(line: str) -> None:
    head = line.split("IDENTIFICATION")[0]
    source = (
        f"{line}\n"
        f"{head}PROGRAM-ID. TABS.\n"
        f"{head}PROCEDURE DIVISION.\n"
        f"{head}    STOP RUN.\n"
    )
    assert detect_fixed_format(source) is detect_fixed_format(_expanded(source))
    assert detect_fixed_format(source)


def test_a_comment_with_a_tab_after_its_indicator_stays_a_comment() -> None:
    source = TABS.replace(
        "000500\t    CALL 'SUBPGM'.\n",
        "000450*\tMOVE A TO B\n000460*\n000500\t    CALL 'SUBPGM'.\n",
    )
    assert detect_fixed_format(source)
    assert _kinds(source) == ["DisplayStatement", "CallStatement", "StopStatement"]


def test_a_tab_never_puts_code_in_the_indicator_column() -> None:
    # Expanded at stops of 8, a tab in columns 1-7 always reaches column 9:
    # the '*' and 'D' after it are code, not a comment or debugging line.
    source = (
        "000100\tIDENTIFICATION DIVISION.\n"
        "000200\tPROGRAM-ID. TABS.\n"
        "000300\tPROCEDURE DIVISION.\n"
        '000400\tDISPLAY "X".\n'
        "000500\tSTOP RUN.\n"
    )
    assert _kinds(source) == ["DisplayStatement", "StopStatement"]


def test_mixed_tabs_and_blanks() -> None:
    source = (
        "000100\tIDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. MIXED.\n"
        "000300 \tPROCEDURE DIVISION.\n"
        '      \t    DISPLAY "A".\n'
        '000500        DISPLAY "B".\n'
        "000600\t\tSTOP RUN.\n"
    )
    assert detect_fixed_format(source)
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None and result.ast.program_name == "MIXED"
    assert _kinds(source) == ["DisplayStatement", "DisplayStatement", "StopStatement"]


FREE_WITH_TABS = {
    "level numbers then a tab": (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        + "".join(f"01\tWS-{c} PIC X.\n" for c in "ABCDEF")
        + "PROCEDURE DIVISION.\n"
        "\tDISPLAY WS-A\n"
        "\tSTOP RUN.\n"
    ),
    "verbs then a tab": (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 WS-A PIC X.\n"
        "PROCEDURE DIVISION.\n"
        + "".join(f"MOVE\t'{c}' TO WS-A\n" for c in "ABCDE")
        + "STOP\tRUN.\n"
    ),
    "body indented with tabs": (
        "*> a free-format program\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "PROCEDURE DIVISION.\n"
        '\tDISPLAY "A"\n'
        '\tDISPLAY "B"\n'
        "\tSTOP RUN.\n"
    ),
    "entries indented with a tab": (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        + "".join(f"\t01 WS-{c} PIC X.\n" for c in "ABCDEF")
        + "PROCEDURE DIVISION.\n"
        "\tSTOP RUN.\n"
    ),
    "statements indented with a tab": (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "PROCEDURE DIVISION.\n"
        + "".join(f'\tDISPLAY "{c}"\n' for c in "ABCDEF")
        + "\tSTOP RUN.\n"
    ),
    "a banner indented with a tab": (
        "".join(f"\t*> banner line {n}\n" for n in range(6))
        + "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREETAB.\n"
        "PROCEDURE DIVISION.\n"
        "\tSTOP RUN.\n"
    ),
}


@pytest.mark.parametrize("source", FREE_WITH_TABS.values(), ids=FREE_WITH_TABS.keys())
def test_free_format_programs_with_tabs_stay_free(source: str) -> None:
    assert not detect_fixed_format(source)
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    assert result.ast is not None and result.ast.program_name == "FREETAB"


@pytest.mark.parametrize(
    "source",
    [TABS, *FREE_WITH_TABS.values()],
    ids=["fixed", *FREE_WITH_TABS.keys()],
)
def test_copybook_expansion_reaches_the_parse_verdict(source: str) -> None:
    assert _looks_program_fixed(source) is detect_fixed_format(source)


def test_a_tab_indented_free_program_expands_its_copybooks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "WSREC.cpy").write_text("\t01 WS-REC PIC X(5).\n")
    program = tmp_path / "FREETAB.cbl"
    program.write_bytes(
        (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. FREETAB.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "\tCOPY WSREC.\n"
            "PROCEDURE DIVISION.\n"
            "\tDISPLAY WS-REC\n"
            "\tDISPLAY WS-REC\n"
            "\tDISPLAY WS-REC\n"
            "\tSTOP RUN.\n"
        ).encode("ascii")
    )
    code = lucille_main(
        [
            "cobol",
            "parse",
            str(program),
            "--copybook-path",
            str(tmp_path),
            "--no-config",
        ]
    )
    out, err = capsys.readouterr()
    assert code == 0, err
    assert json.loads(out)["program_name"] == "FREETAB"
    assert "WS-REC" in out


@pytest.fixture
def tabs_file(tmp_path: Path) -> Path:
    path = tmp_path / "TABS.cbl"
    path.write_bytes(TABS.encode("ascii"))
    return path


def test_cli_parse(tabs_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = lucille_main(["cobol", "parse", str(tabs_file), "--no-config"])
    out, err = capsys.readouterr()
    assert code == 0, err
    assert json.loads(out)["program_name"] == "TABS"


def test_cli_tokenize(tabs_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = lucille_main(["cobol", "tokenize", str(tabs_file), "--no-config"])
    out, err = capsys.readouterr()
    assert code == 0, err
    assert "IDENTIFICATION" in out
    assert "000100" not in out


def test_batch(tabs_file: Path) -> None:
    (result,) = parse_files([tabs_file], workers=1)
    assert result.result is not None and result.result.ast is not None
    assert result.result.ast.program_name == "TABS"
    assert result.result.errors == []


def test_scan(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "TABS.cbl").write_bytes(TABS.encode("ascii"))
    db = tmp_path / "scan.db"
    scan_repository(repo, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        status, error = con.execute(
            "SELECT parse_status, error FROM files WHERE path = 'TABS.cbl'"
        ).fetchone()
        targets = {row[0] for row in con.execute("SELECT target_name FROM connections")}
    finally:
        con.close()
    assert (status, error) == ("ok", None)
    assert "SUBPGM" in targets
