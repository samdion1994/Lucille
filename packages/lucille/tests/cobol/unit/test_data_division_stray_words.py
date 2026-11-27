"""A stray division word between DATA DIVISION entries.

``DATA`` (and ``PROCEDURE`` / ``ENVIRONMENT`` / ``IDENTIFICATION``) lexes
with its own token type. A stray one between entries, such as a line of
prose read as words, used to end the section, and the division loop then
skipped every entry up to the next header with no diagnostic. Now the word
is reported and skipped and the entries after it are kept. A data entry the
division loop still has to skip is reported too.
"""

from lucille.cobol import parse_cobol
from lucille.cobol.plugins.options import ErrorRecoveryMode


def _parse(body: str):
    src = (
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. T.\nDATA DIVISION.\n"
        + body
        + "PROCEDURE DIVISION.\n    STOP RUN.\n"
    )
    result = parse_cobol(
        src, error_recovery=ErrorRecoveryMode.COLLECT_ALL, free_form=True
    )
    assert result.errors == []
    return result


def _items(result) -> list[tuple[int, str]]:
    return [(i.level, i.name) for i in result.ast.get_data_items()]


def test_stray_data_word_keeps_the_entries_after_it():
    result = _parse(
        "WORKING-STORAGE SECTION.\n"
        "01 REC.\n"
        "   02 A PIC X(5).\n"
        "   02 X PIC X. DATA ITEM\n"
        "   02 B PIC 9(4).\n"
        "   02 C PIC X.\n"
        "LINKAGE SECTION.\n"
        "01 L PIC X.\n"
    )
    assert _items(result) == [
        (1, "REC"),
        (2, "A"),
        (2, "X"),
        (2, "B"),
        (2, "C"),
        (1, "L"),
    ]
    assert result.warnings[0] == (
        "Unexpected word 'DATA' at line 7 in WORKING-STORAGE SECTION skipped"
    )


def test_stray_procedure_word_is_read_past():
    # PROCEDURE away from DIVISION lexes as a plain word, so it never ended
    # the section; pinned so the entries after it stay.
    result = _parse(
        "WORKING-STORAGE SECTION.\n01 A PIC X. PROCEDURE NOTES\n01 B PIC X.\n"
    )
    assert _items(result) == [(1, "A"), (1, "B")]


def test_division_header_split_over_two_lines_still_ends_the_section():
    src = (
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. T.\nDATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n01 A PIC X.\n"
        "PROCEDURE\nDIVISION.\n    DISPLAY A.\n    STOP RUN.\n"
    )
    result = parse_cobol(
        src, error_recovery=ErrorRecoveryMode.COLLECT_ALL, free_form=True
    )
    assert result.errors == []
    assert result.warnings == []
    assert _items(result) == [(1, "A")]
    statements = result.ast.get_procedures()[0].statements
    assert [type(s).__name__ for s in statements][:1] == ["DisplayStatement"]


def test_entry_outside_any_section_is_reported():
    result = _parse("01 A PIC X.\nWORKING-STORAGE SECTION.\n01 B PIC X.\n")
    assert (1, "B") in _items(result)
    assert any(
        "Data entry '01 A' at line 4 is not inside a section" in w
        for w in result.warnings
    ), result.warnings
