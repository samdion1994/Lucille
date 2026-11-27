"""Copybook expansion through the command line: clean errors, free form and caveats."""

import json
import sys
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol_with_expansion
from lucille.cobol._source_text.source_format import detect_member_fixed_format
from lucille.cobol.cli.parse import main

# Import modules under test


def _program(body: str, data: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"{body}"
        "           STOP RUN.\n"
    )


def _run_main(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["lucille cobol", "--no-config", *argv])
    try:
        main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


# -- CLI: expand ----------------------------------------------------------


def test_expand_missing_copybook_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    # `parse --copybook-path` reported this on one line with exit 1; `expand`
    # let CopybookNotFoundError escape as a traceback.
    src = tmp_path / "p.cbl"
    src.write_text(
        _program("", data="       COPY MISSING.\n"),
        encoding="utf-8",
    )
    # Lenient by default now (C2); --strict-copybooks keeps the clean error.
    code = _run_main(
        monkeypatch,
        "expand",
        str(src),
        "--copybook-path",
        str(tmp_path),
        "--strict-copybooks",
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "Copybook expansion failed" in err
    assert "MISSING" in err


def test_expand_circular_copybook_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    (tmp_path / "A.cpy").write_text("       COPY B.\n", encoding="utf-8")
    (tmp_path / "B.cpy").write_text("       COPY A.\n", encoding="utf-8")
    src = tmp_path / "p.cbl"
    src.write_text(_program("", data="       COPY A.\n"), encoding="utf-8")
    code = _run_main(monkeypatch, "expand", str(src), "--copybook-path", str(tmp_path))
    assert code == 2
    assert "Copybook expansion failed" in capsys.readouterr().err


# Issue #898: a free-form copybook member indented exactly four spaces put
# its level numbers in columns 5-6 and its data names from column 8, and was
# read as fixed format: the levels were cut off and every field came out
# ``ANONYMOUS-n-7``.

PROGRAM = """\
identification division.
program-id. p.
data division.
working-storage section.
01 ws-rec.
    copy rec.
procedure division.
    move 'abc' to ws-a
    display ws-a ws-b
    goback.
"""


def _member(indent: int) -> str:
    pad = " " * indent
    return f"{pad}05 WS-A PIC X(3).\n{pad}05 WS-B PIC 9(4).\n"


@pytest.mark.parametrize("indent", [0, 1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize("default", [False, True])
def test_free_form_indents_detected_free_issue_898(indent, default):
    assert detect_member_fixed_format(_member(indent), default=default) is False


def test_level_at_column_8_stays_fixed_issue_898():
    assert detect_member_fixed_format(_member(7), default=False) is True


@pytest.mark.parametrize(
    "member",
    [
        # A six-digit sequence number before the level number.
        "000100 05 WS-A PIC X.\n000200 05 WS-B PIC X.\n",
        # A short sequence number, then a level number in Area A.
        "    10 01 REC.\n    20     05 A PIC X.\n",
        # Short unpadded sequence numbers before an EJECT / SKIP / COPY in
        # Area A: no level-30 entry (bug hunt after #902).
        "    10 01  REC.\n    20     05  A PIC X.\n    30 EJECT\n"
        "    40     05  B PIC X.\n",
        "    10 01  REC.\n    20 SKIP2\n    30     05  A PIC X.\n",
        "    10 01  REC.\n    20 COPY OTHER.\n    30     05  A PIC X.\n",
    ],
)
def test_sequence_numbers_keep_fixed_issue_898(member):
    assert detect_member_fixed_format(member, default=False) is True


def test_short_sequence_numbers_with_eject_keep_fields_issue_898(tmp_path):
    books = tmp_path / "cb"
    books.mkdir()
    (books / "SEQCPY.cpy").write_text(
        "    10 01  REC.\n    20     05  A PIC X.\n    30 EJECT\n"
        "    40     05  B PIC X.\n"
    )
    program = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. M.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY SEQCPY.\n       PROCEDURE DIVISION.\n"
        "           DISPLAY A B.\n           STOP RUN.\n"
    )
    result = parse_cobol_with_expansion(program, "m.cbl", copybook_paths=[str(books)])
    items = [(d.level, d.name) for d in result.ast.find_all_by_type("DataItem")]
    assert items == [(1, "REC"), (5, "A"), (5, "B")]


def test_fields_keep_their_names_and_levels_issue_898(tmp_path):
    books = tmp_path / "cb"
    books.mkdir()
    (books / "REC.cpy").write_text(_member(4))
    result = parse_cobol_with_expansion(PROGRAM, "P.cbl", copybook_paths=[str(books)])
    items = [
        (i.to_dict()["level"], i.to_dict()["name"])
        for i in result.ast.find_all_by_type("DataItem")
    ]
    assert items == [(1, "ws-rec"), (5, "WS-A"), (5, "WS-B")]
    assert not result.warnings


PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. A.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY MISSING.
       PROCEDURE DIVISION.
           DISPLAY 'X'.
           GOBACK.
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def test_health_subcommand_caveats_a_not_found_member_issue_897(
    tmp_path, capsys, monkeypatch
):
    books = tmp_path / "cb"
    books.mkdir()
    path = _write(tmp_path, "A.cbl", PROGRAM_2)
    argv = ["lucille cobol", "health", str(path), "--copybook-path", str(books)]
    monkeypatch.setattr("sys.argv", [*argv, "--no-config"])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["grade"] is not None
    assert any("MISSING" in c for c in report["caveats"])
