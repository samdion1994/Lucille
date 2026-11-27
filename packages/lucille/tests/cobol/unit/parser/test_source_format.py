"""CobolParser: division headers, comment entries and numeric literals across lines."""

from pathlib import Path

import pytest

from tests.cobol._builders import FAIL_FAST, parse


def _parse_clean(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
    assert result.ast is not None, "AST is None"
    assert result.errors == [], "parse errors:\n" + "\n".join(
        str(e) for e in result.errors
    )
    return result.ast


class TestSplitDivisionHeaders:
    """NC113M: COBOL words may be separated by newlines, so a division
    header may span source lines."""

    def test_data_division_header_split_across_two_lines(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SPLITHDR.\n"
            "       DATA\n"
            "        DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           STOP RUN.\n"
        )
        names = [d.division_name for d in ast.divisions]
        assert "DATA" in names
        assert "PROCEDURE" in names

    def test_procedure_division_header_split_across_three_lines(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SPLITHDR.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9.\n"
            "       PROCEDURE\n"
            "         DIVISION\n"
            "                  .\n"
            "       P1.\n"
            "           MOVE 1 TO WS-A.\n"
            "           STOP RUN.\n"
        )
        assert ast.procedure_division is not None
        assert len(ast.get_all_statements()) == 2


class TestCommentEntryContainingDivisionKeyword:
    """OBNC1M: IDENTIFICATION DIVISION comment-entries are free text and may
    contain words like DATA or PROCEDURE."""

    def test_installation_comment_entry_containing_data(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CMTDATA.\n"
            "       INSTALLATION.\n"
            "           GENERAL SERVICES ADMINISTRATION\n"
            "           AUTOMATIC DATA AND TELECOMMUNICATION SERVICE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           STOP RUN.\n"
        )
        installation = ast.identification_division.metadata.get("installation")
        assert "AUTOMATIC DATA AND TELECOMMUNICATION SERVICE" in installation

    def test_author_comment_entry_containing_procedure(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CMTPROC.\n"
            "       AUTHOR.\n"
            "           THE PROCEDURE COMPLIANCE TEAM.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           STOP RUN.\n"
        )
        assert "PROCEDURE COMPLIANCE TEAM" in ast.identification_division.metadata.get(
            "author"
        )


class TestNumericLiteralTrailingPeriod:
    """A period after a numeric literal is only a decimal point when
    followed by a digit; otherwise it terminates the sentence."""

    def test_expression_ending_in_integer_does_not_swallow_next_statement(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NUMDOT.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 A PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           COMPUTE A = 174 / 16.\n"
            "           MOVE 5 TO A.\n"
            "           STOP RUN.\n"
        )
        names = [type(s).__name__ for s in ast.get_all_statements()]
        assert names == ["ComputeStatement", "MoveStatement", "StopStatement"]
        compute = ast.get_all_statements()[0]
        assert compute.to_dict()["expression"].strip() == "174 / 16"

    def test_real_decimal_literals_still_parse(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NUMDEC.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 A PIC 9(4)V99.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           COMPUTE A = 3.14 * 2.5.\n"
            "           STOP RUN.\n"
        )
        compute = ast.get_all_statements()[0]
        assert compute.to_dict()["expression"].strip() == "3.14 * 2.5"


@pytest.mark.integration
class TestFixedNistFilesStayFixed:
    """The concrete NIST programs behind these fixes parse error-free."""

    NIST_DIR = (
        Path(__file__).parent.parent.parent.parent.parent / "examples/cobol" / "cobol"
    )

    @pytest.mark.parametrize("name", ["NC113M.CBL", "NC252A.CBL"])
    def test_parses_error_free(self, name: str):
        source = (self.NIST_DIR / name).read_text(encoding="utf-8", errors="ignore")
        result = parse(source, recovery=FAIL_FAST, filename=name)
        assert result.ast is not None
        assert result.errors == []
