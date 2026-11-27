"""Line-break findings from the parser-harness split-lines rewrite (META-C8..C12).

Moving a sentence's first separator space onto a line break must not change
the parse. Each test parses the one-line and the two-line form and expects
the same result, with no diagnostic.
"""

from __future__ import annotations

from typing import Any

from lucille.cobol import CobolParser, ErrorRecoveryMode


def _parse(source: str, free_form: bool = False) -> Any:
    result = CobolParser(
        error_recovery=ErrorRecoveryMode.COLLECT_ALL, free_form=free_form
    ).parse(source)
    assert result.errors == []
    return result


def _program(data: str = "", procedure: str = "           GOBACK.\n") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"{procedure}"
    )


def _data_items(result: Any) -> list[Any]:
    return list(result.ast.get_data_items())


def _paragraph_names(result: Any) -> list[str]:
    return [p.paragraph_name for p in result.ast.find_all_by_type("CobolParagraph")]


def test_c8_goto_data_name_on_the_line_after_its_level_number() -> None:
    # CORPUS-C2 made GOTO a user-defined word, but only beside its level number.
    for data in (
        "       77  GOTO PIC X.\n",
        "       77\n           GOTO PIC X.\n",
    ):
        result = _parse(_program(data))
        assert result.warnings == []
        assert [i.name for i in _data_items(result)] == ["GOTO"]


def test_c9_end_program_over_two_lines_before_a_process_card() -> None:
    # The option card for the next program in a batch compile is still
    # removed when END and PROGRAM sit on separate lines.
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. A.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END\n"
        "      * a comment line between\n"
        "           PROGRAM A.\n"
        "       PROCESS ARITH(EXTEND),OPT\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. B.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END PROGRAM B.\n"
    )
    result = _parse(source)
    assert [p.program_name for p in result.ast.contained_programs] == ["B"]


def test_c10_area_b_word_after_an_open_sentence_is_not_a_paragraph() -> None:
    # ``STOP ERROR`` (a GnuCOBOL extension) split over two lines: ERROR is the
    # rest of the STOP sentence, not a paragraph named ERROR.
    one_line = _parse(_program(procedure="           STOP ERROR.\n"))
    two_lines = _parse(_program(procedure="           STOP\n           ERROR.\n"))
    assert _paragraph_names(one_line) == _paragraph_names(two_lines) == ["MAIN-PARA"]
    assert len(one_line.warnings) == len(two_lines.warnings) == 1


def test_c10_area_a_header_after_a_missing_period_is_still_a_paragraph() -> None:
    # Control: only Area B continues the open sentence.
    result = _parse(_program(procedure="           DISPLAY 'A'\n       NEXT-PARA.\n"))
    assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]


def test_c10_free_format_keeps_an_indented_header() -> None:
    source = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "    DISPLAY 'A'\n"
        "    NEXT-PARA.\n"
        "    GOBACK.\n"
    )
    assert "NEXT-PARA" in _paragraph_names(_parse(source, free_form=True))


def test_c11_synchronized_and_justified_direction_on_the_next_line() -> None:
    for data in (
        "       77  N PIC 9(10) SYNCHRONIZED\n           RIGHT COMPUTATIONAL.\n",
        "       77  N PIC 9(10) SYNC IS\n           LEFT COMP.\n",
        "       77  N PIC X(10) JUSTIFIED\n           RIGHT.\n",
    ):
        result = _parse(_program(data))
        assert result.warnings == [], data
        assert [i.name for i in _data_items(result)] == ["N"]


def test_c12_scope_terminator_is_never_a_paragraph() -> None:
    # ``END-DISPLAY`` then ``.`` on the next line, after DISPLAY phrases the
    # parser skips, opened a paragraph END-DISPLAY in free format.
    source = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "PROCEDURE DIVISION.\n"
        "    DISPLAY 'A' AT COLUMN 5\n"
        "        ON EXCEPTION GOBACK\n"
        "    END-DISPLAY\n"
        "    .\n"
    )
    assert "END-DISPLAY" not in _paragraph_names(_parse(source, free_form=True))
