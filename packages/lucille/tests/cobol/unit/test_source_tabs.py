"""Tab-indented fixed-format lines (`expand_source_tabs`).

AWS CardDemo's CUSTREC.cpy indents its fields with two tabs and five
spaces: expanded at 8-column stops the PICTURE ran past column 72 and was
cut (``PIC X(2``), so every program copying it lost its customer fields.
"""

from __future__ import annotations

from pathlib import Path

from lucille.cobol._source_text.normalize import (
    expand_source_tabs,
    normalize_fixed_format,
)
from lucille.cobol.preprocess import expand_copybooks
from lucille.core.lines import split_source_lines

TABBED = "\t\t     05  CUST-FIRST-NAME                         PIC X(25)."


def test_a_tab_indented_line_that_overflows_starts_in_area_b() -> None:
    line = expand_source_tabs(TABBED)
    assert line == " " * 11 + "05  CUST-FIRST-NAME                         PIC X(25)."
    assert len(line) <= 72


def test_tabs_that_fit_keep_their_eight_column_stops() -> None:
    assert expand_source_tabs("\t   05  A PIC X.") == "           05  A PIC X."
    assert expand_source_tabs("       MOVE A\tTO B") == "       MOVE A   TO B"
    assert expand_source_tabs("no tab here") == "no tab here"


def test_a_line_too_long_even_in_area_b_is_left_to_the_column_rule() -> None:
    long_code = "05  X " + "Y" * 70
    assert expand_source_tabs("\t" + long_code) == ("\t" + long_code).expandtabs(8)


def test_normalize_keeps_the_whole_picture() -> None:
    source = "\n".join(
        ["       01  CUSTOMER-RECORD.", "           05  CUST-ID PIC 9(09).", TABBED]
    )
    text = normalize_fixed_format(split_source_lines(source))
    assert "PIC X(25)." in text


def test_copybook_expansion_keeps_the_whole_picture(tmp_path: Path) -> None:
    (tmp_path / "CUSTREC.cpy").write_text(
        "       01  CUSTOMER-RECORD.\n"
        "           05  CUST-ID                                 PIC 9(09).\n"
        f"{TABBED}\n"
    )
    program = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY CUSTREC.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    result = expand_copybooks(program, copybook_paths=[str(tmp_path)])
    line = next(t for t in result.expanded_source.split("\n") if "CUST-FIRST-NAME" in t)
    assert line.rstrip().endswith("PIC X(25).")
