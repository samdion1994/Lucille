"""Generating a record through one of its REDEFINES views."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.cli.parse import main as cli_main
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
    parse_copybook_records,
)
from lucille.cobol.layout.errors import CopybookLayoutError
from lucille.cobol.layout.options import DataGeneratorOptions

CUSTREC = """\
       01  CUST-REC.
           05  CUST-ID            PIC 9(6).
           05  CUST-DATA          PIC X(20).
           05  CUST-PERSON REDEFINES CUST-DATA.
               10  CP-NAME        PIC X(15).
               10  CP-AGE         PIC 9(3).
               10  FILLER         PIC X(2).
           05  CUST-BAL           PIC S9(7)V99 COMP-3.
"""


def _record() -> object:
    (record,) = parse_copybook_records(CUSTREC)
    return record


def test_a_view_puts_the_overlay_fields_in_place_of_the_redefined_ones() -> None:
    gen = CopybookDataGenerator(DataGeneratorOptions(rows=3, seed=5))
    data = gen.generate_from_record(_record(), view="CUST-PERSON")
    assert data.header == ["CUST-ID", "CP-NAME", "CP-AGE", "CUST-BAL"]
    assert all(int(row[2]) <= 999 for row in data.rows)
    # the qualified path names it too, and no view is the record as declared
    same = gen.generate_from_record(_record(), view="cust-rec.cust-person")
    assert same.header == data.header
    assert gen.generate_from_record(_record(), view="CUST-REC").header == [
        "CUST-ID",
        "CUST-DATA",
        "CUST-BAL",
    ]


def test_a_view_record_image_keeps_every_byte() -> None:
    options = DataGeneratorOptions(rows=2, seed=5).for_record_image()
    data = CopybookDataGenerator(options).generate_from_record(
        _record(), view="CUST-PERSON"
    )
    assert "FILLER" in data.header
    assert len(data.to_records()) == 2 * 31


def test_an_unknown_view_names_the_views() -> None:
    gen = CopybookDataGenerator(DataGeneratorOptions(rows=1))
    with pytest.raises(CopybookLayoutError, match="CUST-REC.CUST-PERSON"):
        gen.generate_from_record(_record(), view="NOPE")


def test_gen_data_view_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    book = tmp_path / "CUSTREC.cpy"
    book.write_text(CUSTREC)
    args = ["gen-data", str(book), "-n", "2", "--seed", "1", "--view", "CUST-PERSON"]
    monkeypatch.setattr("sys.argv", ["lucille cobol", *args])
    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code in (0, None)
    assert capsys.readouterr().out.splitlines()[0] == "CUST-ID,CP-NAME,CP-AGE,CUST-BAL"


TABLE = """\
       01  T-REC.
           05  K                  PIC 9(2).
           05  T                  PIC X(4) OCCURS 5.
           05  D                  PIC X(4).
           05  DV REDEFINES D.
               10  A              PIC XX.
               10  B              PIC XX.
"""
COUNTED = """\
       01  C-REC.
           05  HDR.
               10  N              PIC 9(2).
               10  F              PIC X(3).
           05  HDRX REDEFINES HDR PIC X(5).
           05  T                  PIC X OCCURS 1 TO 5 DEPENDING ON N.
"""


@pytest.mark.parametrize(
    "options",
    [
        DataGeneratorOptions(max_occurs=2),
        DataGeneratorOptions(expand_occurs=False),
        DataGeneratorOptions(include_redefines=True),
    ],
)
def test_a_view_refuses_options_it_cannot_honour(options: object) -> None:
    (record,) = parse_copybook_records(TABLE)
    gen = CopybookDataGenerator(options)  # type: ignore[arg-type]
    with pytest.raises(CopybookLayoutError, match="cannot apply"):
        gen.generate_from_record(record, view="DV")
    # as declared they still apply
    assert gen.generate_from_record(record).header


def test_a_view_over_a_depending_on_counter_is_refused() -> None:
    (record,) = parse_copybook_records(COUNTED)
    gen = CopybookDataGenerator(DataGeneratorOptions(rows=1).for_record_image())
    with pytest.raises(CopybookLayoutError, match="DEPENDING ON counter N"):
        gen.generate_from_record(record, view="HDRX")
