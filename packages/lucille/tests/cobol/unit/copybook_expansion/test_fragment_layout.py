"""A copybook fragment with no 01 is laid out at its real offsets (#555).

A copybook of subordinate items only (``05`` with no ``01``) is meant to be
COPY'd inside a record. gen-data and decode wrapped its items in one made-up
record, ``<STEM>-RECORD``, so they followed each other; ``data-items`` and
the MCP layout answers laid out each top-level ``05`` as a record of its own,
every one at offset 0, with no caveat. And a copybook with ``05`` items before
its first ``01`` lost them from ``generate data --list-records`` silently.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.api import (
    group_fragment_records,
    parse_cobol,
    parse_copybook_records,
    wrap_copybook_fragment,
)
from lucille.cobol.cli.parse import main
from lucille.cobol.config.project import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace

F3 = (
    "           05  FA   PIC X(3).\n"
    "           05  FB   PIC 9(2).\n"
    "           05  FC   PIC X(4).\n"
)

GROUPS = (
    "           05  HDR.\n"
    "               10  H-TYPE  PIC X.\n"
    "               10  H-DATE  PIC 9(8).\n"
    "           05  AMT         PIC S9(7)V99 COMP-3.\n"
    "           05  TRL.\n"
    "               10  T-CNT   PIC 9(4) COMP.\n"
)

REDEFINES_OCCURS = (
    "           05  FA          PIC X(3).\n"
    "           05  FB.\n"
    "               10  FB1     PIC 9(2).\n"
    "               10  FB2     PIC S9(5) COMP-3.\n"
    "           05  FB-X REDEFINES FB PIC X(5).\n"
    "           05  FT          OCCURS 3 TIMES.\n"
    "               10  FT1     PIC X(2).\n"
    "           05  FFLAG       PIC X.\n"
    "               88  FF-ON   VALUE 'Y'.\n"
)

#: Expected (offset, length) of each data-items entry, by qualified name.
FRAGMENTS = {
    "F3": (
        F3,
        {
            "F3-RECORD": (0, 9),
            "F3-RECORD.FA": (0, 3),
            "F3-RECORD.FB": (3, 2),
            "F3-RECORD.FC": (5, 4),
        },
    ),
    "GROUPS": (
        GROUPS,
        {
            "GROUPS-RECORD": (0, 16),
            "GROUPS-RECORD.HDR": (0, 9),
            "GROUPS-RECORD.HDR.H-TYPE": (0, 1),
            "GROUPS-RECORD.HDR.H-DATE": (1, 8),
            "GROUPS-RECORD.AMT": (9, 5),
            "GROUPS-RECORD.TRL": (14, 2),
            "GROUPS-RECORD.TRL.T-CNT": (14, 2),
        },
    ),
    "REDEF": (
        REDEFINES_OCCURS,
        {
            "REDEF-RECORD": (0, 15),
            "REDEF-RECORD.FA": (0, 3),
            "REDEF-RECORD.FB": (3, 5),
            "REDEF-RECORD.FB.FB1": (3, 2),
            "REDEF-RECORD.FB.FB2": (5, 3),
            "REDEF-RECORD.FB-X": (3, 5),
            "REDEF-RECORD.FT": (8, 2),
            "REDEF-RECORD.FT.FT1": (8, 2),
            "REDEF-RECORD.FFLAG": (14, 1),
            "REDEF-RECORD.FFLAG.FF-ON": (14, 1),
        },
    ),
}

#: A normal copybook: one 01, unchanged by the fix.
NORMAL = (
    "       01  REC.\n"
    "           05  HDR       PIC X(2).\n"
    "           05  BODY      PIC X(10).\n"
    "           05  TAIL      PIC X(3).\n"
)

#: ``05`` items before the first ``01``.
LEADING = (
    "           05  FA   PIC X(3).\n"
    "           05  FB   PIC 9(2).\n"
    "       01  REC-B.\n"
    "           05  OA   PIC X(4).\n"
)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with patch.object(sys, "argv", ["lucille cobol", "--no-config", *argv]):
        try:
            main()
            code = 0
        except SystemExit as exc:
            code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _data_items(path: Path, capsys: pytest.CaptureFixture[str]) -> dict:
    code, out, _ = _run(["data-items", str(path)], capsys)
    assert code == 0
    return json.loads(out)


_HEX_ROW = re.compile(r"^([0-9A-F]{6})\s+(\d+)\s+(\S+)", re.MULTILINE)


def _hex_rows(path: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, tuple]:
    """``generate data --format hex``: each elementary field's (offset,
    length), the first occurrence of a table's."""
    code, out, _ = _run(
        ["gen-data", str(path), "--format", "hex", "--rows", "1", "--seed", "1"],
        capsys,
    )
    assert code == 0
    rows: dict[str, tuple[int, int]] = {}
    for offset, length, field in _HEX_ROW.findall(out):
        rows.setdefault(field.split("(")[0], (int(offset, 16), int(length)))
    return rows


@pytest.mark.parametrize("stem", sorted(FRAGMENTS))
def test_data_items_lays_out_a_fragment_under_one_record(
    stem: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source, expected = FRAGMENTS[stem]
    path = tmp_path / f"{stem.lower()}.cpy"
    path.write_text(source)
    output = _data_items(path, capsys)
    got = {
        item["qualified_name"]: (item["byte_offset"], item["byte_length"])
        for item in output["items"]
    }
    assert got == expected
    assert output["unresolved"] == []
    (made,) = [
        c for c in output["caveats"] if c.startswith(f"{stem}-RECORD: a made-up 01")
    ]
    assert "SYNC slack" in made


@pytest.mark.parametrize("stem", sorted(FRAGMENTS))
def test_data_items_and_generate_data_agree_on_a_fragment(
    stem: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source, _ = FRAGMENTS[stem]
    path = tmp_path / f"{stem.lower()}.cpy"
    path.write_text(source)
    items = _data_items(path, capsys)["items"]
    code, out, _ = _run(["gen-data", str(path), "--describe", "--rows", "1"], capsys)
    assert code == 0
    described = json.loads(out)
    assert described["record_name"] == items[0]["qualified_name"]
    lengths = {i["qualified_name"]: i["byte_length"] for i in items}
    for field in described["fields"]:
        assert lengths[field["qualified_name"]] == field["storage_size"]
    # The byte offsets gen-data writes each field at.
    elementary = {
        i["name"]: (i["byte_offset"], i["byte_length"])
        for i in items
        if not i["is_group"] and i["level"] != 88 and not i["redefines_chain"]
    }
    assert _hex_rows(path, capsys) == elementary


def test_a_normal_copybook_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "normal.cpy"
    path.write_text(NORMAL)
    output = _data_items(path, capsys)
    assert [
        (i["qualified_name"], i["byte_offset"], i["byte_length"])
        for i in output["items"]
    ] == [
        ("REC", 0, 15),
        ("REC.HDR", 0, 2),
        ("REC.BODY", 2, 10),
        ("REC.TAIL", 12, 3),
    ]
    assert output["caveats"] == []
    code, out, err = _run(["gen-data", str(path), "--list-records"], capsys)
    assert json.loads(out)["records"] == [{"name": "REC", "level": 1, "size": 15}]
    assert "warning" not in err


def test_level_77_items_stay_records_of_their_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "flags.cpy"
    path.write_text(
        "       77  CTR   PIC 9(4).\n"
        "       77  FLG   PIC X.\n"
        "           88  FLG-ON VALUE 'Y'.\n"
    )
    output = _data_items(path, capsys)
    assert [(i["qualified_name"], i["byte_offset"]) for i in output["items"]] == [
        ("CTR", 0),
        ("FLG", 0),
        ("FLG.FLG-ON", 0),
    ]
    assert output["caveats"] == []


def test_items_before_the_first_01_are_named_not_dropped_silently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "leading.cpy"
    path.write_text(LEADING)
    code, out, err = _run(["gen-data", str(path), "--list-records"], capsys)
    assert code == 0
    # The records and the default record are what they were ...
    assert [r["name"] for r in json.loads(out)["records"]] == ["REC-B"]
    # ... and the items left out are named.
    assert "FA, FB: subordinate item(s) (level 02-49) outside every 01" in err
    output = _data_items(path, capsys)
    assert [(i["qualified_name"], i["byte_offset"]) for i in output["items"]] == [
        ("FA", 0),
        ("FB", 0),
        ("REC-B", 0),
        ("REC-B.OA", 0),
    ]
    assert [line.split(":")[0] for line in output["unresolved"]] == ["FA", "FB"]
    assert all("outside any 01 record" in line for line in output["unresolved"])


def test_parse_copybook_records_shares_the_rule() -> None:
    (record,) = parse_copybook_records(F3, filename="F3.cpy")
    assert record.name == "F3-RECORD"
    assert [c.name for c in record.children] == ["FA", "FB", "FC"]
    warnings: list[str] = []
    records = parse_copybook_records(LEADING, filename="L.cpy", warnings=warnings)
    assert [r.name for r in records] == ["REC-B"]
    assert warnings == [
        "L.cpy: FA, FB: subordinate item(s) (level 02-49) outside every 01 / 77 "
        "record, left out of every record layout"
    ]


def test_group_fragment_records_edits_the_tree_once() -> None:
    wrapped = wrap_copybook_fragment(F3)
    assert wrapped is not None
    ast = parse_cobol(wrapped, filename="dir/f3.cpy").ast
    (record,) = group_fragment_records(ast, "dir/f3.cpy")
    section = ast.get_division("DATA").get_section_by_name("WORKING-STORAGE")
    assert section.data_items == [record]
    assert [c for c in section.children if c.node_type == "DataItem"] == [record]
    assert record.parent is section
    assert all(child.parent is record for child in record.children)
    assert [i.name for i in ast.find_all_by_type("DataItem")] == [
        "F3-RECORD",
        "FA",
        "FB",
        "FC",
    ]
    # A second pass finds a record already there.
    assert group_fragment_records(ast, "dir/f3.cpy") == []


def test_mcp_layout_answers_use_the_fragment_record(tmp_path: Path) -> None:
    (tmp_path / "F3.cpy").write_text(F3)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    result = tools.record_layout("F3.cpy", "FB")
    (record,) = result["answer"]["records"]
    assert (record["byte_offset"], record["byte_length"]) == (3, 2)
    assert record["qualified_name"] == "FB OF F3-RECORD"
    assert record["declared_at"]["line"] == 2
    (made,) = [c for c in result["caveats"] if "made-up one, F3-RECORD" in c["detail"]]
    assert "SYNC slack" in made["effect"]
    whole = tools.record_layout("F3.cpy", "F3-RECORD")["answer"]["records"][0]
    assert [(f["name"], f["byte_offset"]) for f in whole["fields"]] == [
        ("FA", 0),
        ("FB", 3),
        ("FC", 5),
    ]
    symbol = tools.explain_symbol("F3.cpy", "FC")["answer"]["symbols"][0]
    assert (symbol["layout"]["byte_offset"], symbol["layout"]["byte_length"]) == (5, 4)


def test_mcp_names_an_item_outside_any_record(tmp_path: Path) -> None:
    (tmp_path / "LEADING.cpy").write_text(LEADING)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    for result in (
        tools.record_layout("LEADING.cpy", "FB"),
        tools.explain_symbol("LEADING.cpy", "FB"),
    ):
        assert any(
            c["detail"].startswith("FB: level 05 item outside any 01 record")
            for c in result["caveats"]
        )
    result = tools.record_layout("LEADING.cpy", "REC-B")
    assert not any("outside any 01" in c["detail"] for c in result["caveats"])
