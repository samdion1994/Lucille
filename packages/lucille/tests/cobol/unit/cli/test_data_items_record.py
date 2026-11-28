"""``lu cobol analyze data-items --record NAME``: one record's layout
instead of every item of the program."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. LAYOUT.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  CUST-REC.\n"
    "           05  CUST-ID          PIC 9(5).\n"
    "           05  CUST-ADDR.\n"
    "               10  CUST-CITY    PIC X(20).\n"
    "               10  CUST-ZIP     PIC X(5).\n"
    "       01  CUST-REC-2.\n"
    "           05  OTHER-ID         PIC 9(5).\n"
    "       01  WS-FLAG              PIC X.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)


@pytest.fixture
def program(tmp_path: Path) -> str:
    path = tmp_path / "layout.cbl"
    path.write_text(PROGRAM)
    return str(path)


def _names(capsys: pytest.CaptureFixture[str], *argv: str) -> list[str]:
    assert lucille_main(["cobol", "analyze", "data-items", *argv]) in (0, None)
    return [item["name"] for item in json.loads(capsys.readouterr().out)["items"]]


def test_without_the_flag_every_item_is_listed(
    program: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert len(_names(capsys, program)) == 8


def test_a_record_keeps_its_own_items_only(
    program: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sorted(_names(capsys, program, "--record", "cust-rec")) == [
        "CUST-ADDR",
        "CUST-CITY",
        "CUST-ID",
        "CUST-REC",
        "CUST-ZIP",
    ]


def test_a_group_and_a_second_name(
    program: str, capsys: pytest.CaptureFixture[str]
) -> None:
    names = _names(capsys, program, "--record", "CUST-ADDR", "--record", "WS-FLAG")
    assert sorted(names) == [
        "CUST-ADDR",
        "CUST-CITY",
        "CUST-ZIP",
        "WS-FLAG",
    ]


def test_offsets_are_those_of_the_whole_record(
    program: str, capsys: pytest.CaptureFixture[str]
) -> None:
    lucille_main(["cobol", "analyze", "data-items", program, "--record", "CUST-ZIP"])
    (item,) = json.loads(capsys.readouterr().out)["items"]
    assert (item["byte_offset"], item["byte_length"]) == (25, 5)


def test_an_unknown_record_is_a_usage_error(
    program: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["cobol", "analyze", "data-items", program, "--record", "NOPE"]
    assert lucille_main(argv) == 2
    assert "no data item named NOPE" in capsys.readouterr().err
