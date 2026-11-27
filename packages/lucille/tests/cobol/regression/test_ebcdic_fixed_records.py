"""EBCDIC members downloaded in binary from RECFM=FB LRECL=80 (#153).

Such a file is a run of 80-byte records with no NL (0x15) or LF (0x25)
between them. It decoded to one line, the fixed-format pass kept columns 8-72
of it, and everything after the first record was dropped with no warning and
a successful parse.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from lucille.cobol import expand_copybooks, parse_cobol_with_expansion
from lucille.cobol.preprocess.copybook_expander import (
    clear_file_cache,
    convert_to_utf8,
    read_program_source,
)
from tests.cobol._builders import FAIL_FAST, parse

_CUSTREC = [
    "       01  CUST-REC.",
    "           05  CUST-ID     PIC X(5).",
    "           05  CUST-NAME   PIC X(20).",
    "           05  CUST-BAL    PIC S9(7)V99 COMP-3.",
]

_PROGRAM = [
    "       IDENTIFICATION DIVISION.",
    "       PROGRAM-ID. PROG80.",
    "       DATA DIVISION.",
    "       WORKING-STORAGE SECTION.",
    "       01  CUST-NAME PIC X(20).",
    "       PROCEDURE DIVISION.",
    "           MOVE SPACES TO CUST-NAME.",
    "           GOBACK.",
]


def _records(lines: list[str], lrecl: int = 80) -> bytes:
    return b"".join(line.ljust(lrecl).encode("cp037") for line in lines)


def test_a_program_of_fixed_records_reads_as_its_lines(tmp_path: Path) -> None:
    path = tmp_path / "prog80.cbl"
    path.write_bytes(_records(_PROGRAM))
    warnings: list[str] = []
    text = read_program_source(str(path), warnings=warnings)
    assert [line.rstrip() for line in text.split("\n")] == _PROGRAM
    assert warnings == []
    result = parse(text, recovery=FAIL_FAST, filename=str(path))
    assert result.success
    assert result.ast.find_all_by_type("MoveStatement")


def test_a_copybook_of_fixed_records_expands_whole(tmp_path: Path) -> None:
    clear_file_cache()
    folder = tmp_path / "cpy80"
    folder.mkdir()
    (folder / "CUSTREC.cpy").write_bytes(_records(_CUSTREC))
    program = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P153.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY CUSTREC.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    expanded = expand_copybooks(program, copybook_paths=[str(folder)])
    assert "CUST-BAL" in expanded.expanded_source
    result = parse_cobol_with_expansion(program, "p.cbl", copybook_paths=[str(folder)])
    names = {item.name for item in result.ast.find_all_by_type("CobolDataItem")}
    assert {"CUST-REC", "CUST-ID", "CUST-NAME", "CUST-BAL"} <= names


def test_the_cli_parses_every_record(tmp_path: Path) -> None:
    path = tmp_path / "prog80.cbl"
    path.write_bytes(_records(_PROGRAM))
    command = ["cobol", "parse", str(path), "--format", "json"]
    run = subprocess.run(
        [sys.executable, "-m", "lucille", *command],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    # Read as one free-format line, every division sat on line 1.
    location = json.loads(run.stdout)["divisions"]["DATA"]["location"]
    assert (location["line"], location["column"]) == (3, 1)


def test_a_trailing_record_separator_still_frames() -> None:
    data = _records(_CUSTREC) + b"\x15"
    text = convert_to_utf8(data, "cp037")
    assert [line.rstrip() for line in text.split("\n") if line] == _CUSTREC


def test_separated_records_are_untouched() -> None:
    data = b"\x15".join(line.encode("cp037") for line in _CUSTREC) + b"\x15"
    assert convert_to_utf8(data, "cp037") == "\n".join(_CUSTREC) + "\n"


def test_ascii_text_is_never_framed() -> None:
    data = "".join(line.ljust(80) for line in _CUSTREC).encode("ascii")
    assert "\n" not in convert_to_utf8(data, "utf-8")


def test_a_single_record_is_left_alone() -> None:
    data = _records(_CUSTREC[:1])
    assert convert_to_utf8(data, "cp037") == _CUSTREC[0].ljust(80)


def test_another_record_length_warns() -> None:
    warnings: list[str] = []
    data = _records(_CUSTREC, lrecl=90)
    text = convert_to_utf8(data, "cp037", source_label="m.cpy", warnings=warnings)
    assert "\n" not in text
    [warning] = warnings
    assert "m.cpy" in warning and "360" in warning and "80" in warning
