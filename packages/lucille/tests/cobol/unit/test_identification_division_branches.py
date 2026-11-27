"""IDENTIFICATION DIVISION parsing: the branches the other tests leave open.

Each case is a real compilation unit parsed through ``CobolParser`` and
checked on the IDENTIFICATION division's metadata and the parse errors and
warnings: CLASS-ID with and without its period and the INHERITS forms,
METHOD-ID and FUNCTION-ID with and without their periods (OVERRIDE, AS),
those clauses cut off at the end of the source, a METHOD-ID ending the
comment-entry before it, an AUTHOR keyword with no period, and the
comment-entries of a unit whose header is left out.
"""

import pytest

from lucille.cobol import CobolParser, ErrorRecoveryMode


def _parse(source: str):
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse(source, "idbr.cbl")
    assert result.ast is not None
    return result


def _identification(source: str) -> tuple[object, dict]:
    result = _parse(source)
    assert result.errors == []
    division = result.ast.get_division("IDENTIFICATION")
    keys = ("program_id", "unit_kind", "inherits", "external_name", "author")
    return result, {k: division.get_metadata(k) for k in keys}


def _class(header: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       {header}
       ENVIRONMENT DIVISION.
       END CLASS ACCT.
"""


def _method(header: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       {header}
       PROCEDURE DIVISION.
           GOBACK.
       END METHOD "deposit".
"""


def _function(header: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       {header}
       PROCEDURE DIVISION.
           GOBACK.
       END FUNCTION F1.
"""


class TestClassId:
    @pytest.mark.parametrize(
        "header",
        [
            "CLASS-ID ACCT INHERITS BASE.",
            "CLASS-ID. ACCT INHERITS FROM BASE.",
            "CLASS-ID. ACCT IS INHERITS BASE.",
        ],
    )
    def test_inherits_forms(self, header):
        _, md = _identification(_class(header))
        assert (md["program_id"], md["unit_kind"], md["inherits"]) == (
            "ACCT",
            "CLASS",
            "BASE",
        )

    def test_inherits_with_no_class_name(self):
        _, md = _identification(_class("CLASS-ID. ACCT INHERITS."))
        assert (md["program_id"], md["inherits"]) == ("ACCT", None)

    def test_unknown_word_after_the_class_name_ends_the_clause(self):
        _, md = _identification(_class("CLASS-ID. ACCT FINAL."))
        assert (md["program_id"], md["inherits"]) == ("ACCT", None)


class TestMethodId:
    @pytest.mark.parametrize(
        "header",
        [
            'METHOD-ID "deposit".',
            'METHOD-ID. "deposit" OVERRIDE.',
            "METHOD-ID. deposit",
        ],
    )
    def test_period_and_override_forms(self, header):
        """The name keeps its case; a literal's quotes are dropped."""
        _, md = _identification(_method(header))
        assert (md["program_id"], md["unit_kind"]) == ("deposit", "METHOD")

    def test_method_id_ends_the_comment_entry_before_it(self):
        _, md = _identification("""\
       IDENTIFICATION DIVISION.
       CLASS-ID. ACCT.
       AUTHOR. ME.
       METHOD-ID. "m".
       PROCEDURE DIVISION.
           GOBACK.
       END METHOD "m".
       END CLASS ACCT.
""")
        assert (md["program_id"], md["unit_kind"], md["author"]) == (
            "m",
            "METHOD",
            "ME",
        )


class TestFunctionId:
    def test_as_literal_without_the_header_period(self):
        _, md = _identification(_function('FUNCTION-ID F1 AS "ext-f1".'))
        assert (md["program_id"], md["unit_kind"], md["external_name"]) == (
            "F1",
            "FUNCTION",
            "ext-f1",
        )

    @pytest.mark.parametrize("header", ["FUNCTION-ID. F1 AS.", "FUNCTION-ID. F1"])
    def test_no_external_name(self, header):
        _, md = _identification(_function(header))
        assert (md["program_id"], md["external_name"]) == ("F1", None)


@pytest.mark.parametrize("clause", ["CLASS-ID.", "METHOD-ID.", "FUNCTION-ID."])
def test_unit_name_cut_off_by_the_end_of_the_source(clause):
    result = _parse(f"       IDENTIFICATION DIVISION.\n       {clause}")
    assert [e.message for e in result.errors] == [
        "PROGRAM-ID (or CLASS-ID / METHOD-ID / FUNCTION-ID) is mandatory in "
        "IDENTIFICATION DIVISION"
    ]


def test_author_keyword_without_its_period_is_an_error():
    result = _parse("""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P1.
       AUTHOR SMITH.
       PROCEDURE DIVISION.
           STOP RUN.
""")
    assert "Expected '.' after clause keyword" in [e.message for e in result.errors]


def test_author_cut_off_by_the_end_of_the_source():
    _, md = _identification(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P1.\n       AUTHOR."
    )
    assert (md["program_id"], md["author"]) == ("P1", "")


class TestHeaderOmitted:
    def test_comment_entries_without_interior_periods(self):
        _, md = _identification("""\
       PROGRAM-ID. P1.
       AUTHOR. JOHN SMITH.
       PROCEDURE DIVISION.
           STOP RUN.
""")
        assert (md["program_id"], md["author"]) == ("P1", "JOHN SMITH")

    def test_interior_period_in_a_comment_entry(self):
        _, md = _identification("""\
       PROGRAM-ID. P1.
       AUTHOR. J. SMITH.
       PROCEDURE DIVISION.
           STOP RUN.
""")
        assert md["author"] == "J. SMITH"

    def test_comment_entry_continued_on_the_next_line(self):
        _, md = _identification("""\
       PROGRAM-ID. P1.
       AUTHOR. JOHN
           SMITH.
       PROCEDURE DIVISION.
           STOP RUN.
""")
        assert md["author"] == "JOHN SMITH"

    def test_free_text_is_kept_verbatim(self):
        result = _parse("""\
       PROGRAM-ID. P1.
       AUTHOR. JOHN O'BRIEN.
       DATE-WRITTEN. 01/02/99.
       PROCEDURE DIVISION.
           STOP RUN.
""")
        assert result.errors == []
        assert result.warnings == []
        division = result.ast.get_division("IDENTIFICATION")
        assert division.get_metadata("author") == "JOHN O'BRIEN"
        assert division.get_metadata("date_written") == "01/02/99"
