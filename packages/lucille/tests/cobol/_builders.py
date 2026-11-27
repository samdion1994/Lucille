"""Build and parse small COBOL programs for tests.

Import as ``from tests.cobol._builders import parse, program``; the
``cobol_program`` and ``parse_source`` fixtures in ``tests/cobol/conftest.py``
hand out the same two functions.

``program`` writes the division and section headers a test would otherwise
spell out by hand; ``parse`` is the one call every parser test makes.
"""

from __future__ import annotations

from lucille.cobol import CobolParser, ErrorRecoveryMode, ParseResult

COLLECT_ALL = ErrorRecoveryMode.COLLECT_ALL
FAIL_FAST = ErrorRecoveryMode.FAIL_FAST

# Column 8, Area A: where fixed-format division and section headers start.
_AREA_A = " " * 7


def _block(fragment: str) -> str:
    """Return *fragment* ending in a newline (empty stays empty)."""
    return fragment if not fragment or fragment.endswith("\n") else fragment + "\n"


def program(
    *,
    program_id: str = "TESTPGM",
    environment: str = "",
    file_section: str = "",
    working_storage: str = "",
    linkage: str = "",
    procedure: str = "",
    using: str = "",
    fixed_format: bool = True,
) -> str:
    """Return the source of a COBOL program built from the given fragments.

    The builder writes the headers; each fragment goes in verbatim, so it is
    already in the columns the test wants (``"       01 WS-A PIC X.\n"``,
    ``"           STOP RUN.\n"``). Headers start in column 8 (Area A) when
    *fixed_format* is set and in column 1 otherwise. A division or section
    appears only when its fragment is given; ``DATA DIVISION`` appears when
    any of its sections does. *environment* is the whole body of the
    ENVIRONMENT DIVISION, sections included. *using* names the PROCEDURE
    DIVISION USING items. Every line ends with a newline.
    """
    a = _AREA_A if fixed_format else ""
    out = [f"{a}IDENTIFICATION DIVISION.\n", f"{a}PROGRAM-ID. {program_id}.\n"]
    if environment:
        out += [f"{a}ENVIRONMENT DIVISION.\n", _block(environment)]
    sections = [
        ("FILE SECTION.", file_section),
        ("WORKING-STORAGE SECTION.", working_storage),
        ("LINKAGE SECTION.", linkage),
    ]
    if any(body for _, body in sections):
        out.append(f"{a}DATA DIVISION.\n")
        for header, body in sections:
            if body:
                out += [f"{a}{header}\n", _block(body)]
    if procedure or using:
        clause = f" USING {using}" if using else ""
        out += [f"{a}PROCEDURE DIVISION{clause}.\n", _block(procedure)]
    return "".join(out)


def parse(
    source: str,
    *,
    recovery: ErrorRecoveryMode = COLLECT_ALL,
    filename: str = "<string>",
) -> ParseResult:
    """Parse *source* with a fresh ``CobolParser`` under *recovery*.

    The same result ``parse_cobol(source, filename, error_recovery=...)``
    gives for source text; *filename* defaults to the parser's own default.
    """
    return CobolParser(error_recovery=recovery).parse(source, filename)
