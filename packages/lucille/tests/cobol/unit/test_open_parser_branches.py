"""OPEN statement parsing: the branches the other OPEN tests leave open.

Each case is a real OPEN statement parsed through ``CobolParser`` and checked
on the resulting ``IOOpenStatement`` (files, per-file modes, options) and on
the parse warnings: ``NO`` without ``REWIND``, the ``REPOSITION`` forms, and
a missing period before the next paragraph.
"""

from lucille.cobol import CobolParser, ErrorRecoveryMode
from lucille.cobol.models.statements import IOOpenStatement

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPENBR.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


def _parse(body: str):
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse(PROGRAM + body, "openbr.cbl")
    assert result.ast is not None
    assert result.errors == []
    return result


def _one_open(body: str) -> tuple[object, IOOpenStatement]:
    result = _parse(body)
    stmts = result.ast.find_all_by_type("IOOpenStatement")
    assert len(stmts) == 1, stmts
    return result, stmts[0]


def test_no_without_rewind_still_sets_no_rewind():
    result, stmt = _one_open("           OPEN INPUT F-IN NO.\n           STOP RUN.\n")
    assert stmt.file_names == ["F-IN"]
    assert stmt.no_rewind is True
    assert result.warnings == []


def test_with_reposition_after_the_file():
    result, stmt = _one_open(
        "           OPEN I-O VS-FILE WITH REPOSITION.\n           STOP RUN.\n"
    )
    assert stmt.file_names == ["VS-FILE"]
    assert stmt.file_modes == {"VS-FILE": "I-O"}
    assert stmt.with_reposition is True
    assert result.warnings == []


def test_bare_reposition_between_files():
    _, stmt = _one_open(
        "           OPEN I-O VS-A REPOSITION VS-B.\n           STOP RUN.\n"
    )
    assert stmt.file_names == ["VS-A", "VS-B"]
    assert stmt.with_reposition is True


def test_missing_period_before_the_next_paragraph():
    result = _parse("""\
           OPEN INPUT F-IN
       NEXT-PARA.
           STOP RUN.
""")
    (stmt,) = result.ast.find_all_by_type("IOOpenStatement")
    assert stmt.file_names == ["F-IN"]
    paragraphs = [p.paragraph_name for p in result.ast.get_procedures()]
    assert "NEXT-PARA" in paragraphs
    assert any("NEXT-PARA" in w for w in result.warnings), result.warnings


def test_mode_groups_separators_and_options():
    result, stmt = _one_open(
        "           OPEN INPUT F-A, F-B REVERSED OUTPUT F-C WITH LOCK\n"
        "                EXTEND F-D WITH NO REWIND.\n"
        "           STOP RUN.\n"
    )
    assert stmt.open_mode == "INPUT"
    assert stmt.file_names == ["F-A", "F-B", "F-C", "F-D"]
    assert stmt.file_modes == {
        "F-A": "INPUT",
        "F-B": "INPUT",
        "F-C": "OUTPUT",
        "F-D": "EXTEND",
    }
    assert (stmt.reversed_mode, stmt.with_lock, stmt.no_rewind) == (
        True,
        True,
        True,
    )
    assert result.warnings == []


def test_no_open_mode_records_the_file_without_one():
    _, stmt = _one_open("           OPEN F-IN.\n           STOP RUN.\n")
    assert stmt.open_mode is None
    assert stmt.file_names == ["F-IN"]
    assert stmt.file_modes == {}


def test_open_with_nothing_after_it():
    _, stmt = _one_open("           OPEN.\n           STOP RUN.\n")
    assert stmt.open_mode is None
    assert stmt.file_names == []


def test_missing_period_before_a_keyword_verb():
    result = _parse("           OPEN INPUT F-IN\n           STOP RUN.\n")
    (stmt,) = result.ast.find_all_by_type("IOOpenStatement")
    assert stmt.file_names == ["F-IN"]
    assert result.ast.find_all_by_type("StopStatement")


def test_missing_period_before_a_verb_that_lexes_as_a_word():
    """PURGE has no token type of its own; it still ends the file list."""
    result = _parse("           OPEN INPUT F-IN\n           PURGE CD-1.\n")
    (stmt,) = result.ast.find_all_by_type("IOOpenStatement")
    assert stmt.file_names == ["F-IN"]
