"""The shared COBOL test-program builders in ``tests/cobol/_builders.py``."""

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from tests.cobol._builders import COLLECT_ALL, FAIL_FAST, parse, program


def test_program_with_no_fragments_is_just_the_identification_division():
    assert program() == (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. TESTPGM.\n"
    )


def test_program_places_every_fragment_under_its_header_in_order():
    source = program(
        program_id="FULL",
        environment="       CONFIGURATION SECTION.\n",
        file_section="       FD F.\n       01 F-REC PIC X.\n",
        working_storage="       01 WS-A PIC X.\n",
        linkage="       01 LK-A PIC X.\n",
        procedure="           GOBACK.\n",
        using="LK-A",
    )
    assert source.splitlines() == [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. FULL.",
        "       ENVIRONMENT DIVISION.",
        "       CONFIGURATION SECTION.",
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD F.",
        "       01 F-REC PIC X.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-A PIC X.",
        "       LINKAGE SECTION.",
        "       01 LK-A PIC X.",
        "       PROCEDURE DIVISION USING LK-A.",
        "           GOBACK.",
    ]


def test_program_leaves_out_sections_it_was_not_given():
    source = program(linkage="       01 LK-A PIC X.\n")
    assert "DATA DIVISION." in source
    assert "LINKAGE SECTION." in source
    assert "WORKING-STORAGE" not in source
    assert "FILE SECTION" not in source
    assert "ENVIRONMENT" not in source
    assert "PROCEDURE" not in source


def test_program_keeps_fragments_verbatim_and_ends_each_with_a_newline():
    source = program(procedure="       MAIN.\n           STOP RUN.")
    assert source.endswith("       MAIN.\n           STOP RUN.\n")


def test_program_free_format_starts_headers_in_column_one():
    source = program(procedure="STOP RUN.\n", fixed_format=False)
    assert source == (
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. TESTPGM.\n"
        "PROCEDURE DIVISION.\nSTOP RUN.\n"
    )


def test_built_program_parses_cleanly():
    result = parse(
        program(
            working_storage="       01 WS-A PIC X.\n",
            procedure="       MAIN.\n           MOVE 'A' TO WS-A.\n"
            "           STOP RUN.\n",
        )
    )
    assert result.success, result.errors
    assert result.ast.program_name == "TESTPGM"


def _outcome(result):
    return (result.ast.to_dict(), [str(e) for e in result.errors], result.warnings)


_BROKEN = program(procedure="       MAIN.\n           MOVE A TO.\n           MOVE.\n")


def test_parse_defaults_to_collect_all_like_parse_cobol():
    expected = parse_cobol(_BROKEN, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    assert _outcome(parse(_BROKEN)) == _outcome(expected)
    assert parse(_BROKEN).errors
    assert COLLECT_ALL is ErrorRecoveryMode.COLLECT_ALL


def test_parse_fail_fast_matches_parse_cobol_default():
    expected = parse_cobol(_BROKEN, filename="x.cbl")
    assert _outcome(parse(_BROKEN, recovery=FAIL_FAST, filename="x.cbl")) == (
        _outcome(expected)
    )


def test_fixtures_hand_out_the_builders(cobol_program, parse_source):
    assert cobol_program is program
    assert parse_source is parse
