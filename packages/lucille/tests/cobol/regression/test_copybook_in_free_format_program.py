"""A copybook copied into a free-format program keeps its own columns (#30).

CORPUS-C16 (CobolCraft ``json-parse.cob``): a procedure copybook written in
free format, with some lines from column 1 and the rest indented by four, was
read as fixed format. The indented lines put a blank (or ``D``) in column 7,
so they outvoted the column-1 lines, and expansion cut columns 1-7 from every
line: ``PERFORM UNTIL`` became ``M UNTIL`` and ``END-PERFORM`` became
``RFORM``.

Under a free-format parent a member is now read as fixed only when something
in it can only be fixed format (a column-7 comment, a numbered sequence area)
or nothing in it can only be free format; a word that starts in columns 1-6
and runs into column 7, or a ``*>`` comment opening before column 7, is
free-only.
"""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import expand_copybooks, parse_cobol_with_expansion
from lucille.cobol._source_text.source_format import detect_member_fixed_format

_SKIP_WS = (
    "*> --- Copybook: skip whitespace ---\n"
    "PERFORM UNTIL IDX > LEN\n"
    '    IF NOT (STR(IDX:1) = X"20" OR X"09")\n'
    "        EXIT PERFORM\n"
    "    END-IF\n"
    "    ADD 1 TO IDX\n"
    "END-PERFORM\n"
)

_FREE_PROGRAM = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. SKIPWS.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "    01 WS-LEN  PIC 9(4) VALUE 5.\n"
    "    01 WS-IDX  PIC 9(4) VALUE 1.\n"
    "    01 WS-STR  PIC X(5) VALUE '  AB '.\n"
    "PROCEDURE DIVISION.\n"
    "    COPY SKIPWS REPLACING ==STR== BY ==WS-STR== ==LEN== BY ==WS-LEN==\n"
    "        ==IDX== BY ==WS-IDX==.\n"
    "    DISPLAY WS-IDX\n"
    "    GOBACK.\n"
)

# A fixed-format member: column-7 comment, code from column 8.
_FIXED_MEMBER = (
    "      * A FIXED-FORMAT PROCEDURE MEMBER\n"
    "           PERFORM UNTIL WS-IDX > WS-LEN\n"
    "               ADD 1 TO WS-IDX\n"
    "           END-PERFORM\n"
)


def _write(tmp_path: Path, name: str, text: str) -> list[str]:
    (tmp_path / f"{name}.cpy").write_text(text, newline="\n")
    return [str(tmp_path)]


class TestDetector:
    def test_free_member_under_a_free_parent(self) -> None:
        assert detect_member_fixed_format(_SKIP_WS, default=False) is False

    def test_fixed_member_under_a_free_parent(self) -> None:
        assert detect_member_fixed_format(_FIXED_MEMBER, default=False) is True

    def test_numbered_member_under_a_free_parent(self) -> None:
        numbered = (
            "000100 PERFORM UNTIL X > 1\n000200     ADD 1 TO X\n000300 END-PERFORM\n"
        )
        assert detect_member_fixed_format(numbered, default=False) is True

    def test_standalone_default_is_unchanged(self) -> None:
        # No including program: the majority still decides, as before.
        assert detect_member_fixed_format(_SKIP_WS) is True


class TestExpansion:
    def test_free_member_keeps_its_columns(self, tmp_path: Path) -> None:
        paths = _write(tmp_path, "SKIPWS", _SKIP_WS)
        result = expand_copybooks(_FREE_PROGRAM, paths)
        lines = [line.strip() for line in result.expanded_source.split("\n")]
        assert "PERFORM UNTIL WS-IDX > WS-LEN" in lines
        assert "END-PERFORM" in lines
        assert "ADD 1 TO WS-IDX" in lines
        assert not any(line in ("RFORM", "M UNTIL WS-IDX > WS-LEN") for line in lines)

    def test_fixed_member_under_a_free_parent_is_still_stripped(
        self, tmp_path: Path
    ) -> None:
        paths = _write(tmp_path, "SKIPWS", _FIXED_MEMBER)
        result = expand_copybooks(_FREE_PROGRAM, paths)
        assert "A FIXED-FORMAT PROCEDURE MEMBER" not in result.expanded_source
        lines = [line.strip() for line in result.expanded_source.split("\n")]
        assert "PERFORM UNTIL WS-IDX > WS-LEN" in lines

    def test_parse_keeps_the_copied_statements(self, tmp_path: Path) -> None:
        paths = _write(tmp_path, "SKIPWS", _SKIP_WS)
        result = parse_cobol_with_expansion(
            _FREE_PROGRAM, "skipws.cob", copybook_paths=paths
        )
        assert result.ast is not None
        assert not [w for w in result.warnings if "drop" in w.lower()]
        performs = result.ast.find_all_by_type("PerformStatement")
        assert performs, "the copied PERFORM UNTIL was lost"
        verbs = {type(s).__name__ for s in result.ast.find_all_by_type("AddStatement")}
        assert verbs == {"AddStatement"}
