"""Findings from the larger open-source corpus (2026-11-15): CORPUS-C7..C15
and META-C13, found by parser-harness. CORPUS-C16 (COPY in a free-format
program) is left open on purpose."""

from pathlib import Path

import pytest

from lucille.cobol._source_text.normalize import CopybookNotFoundError
from lucille.cobol.preprocess.copybook_expander import expand_copybooks
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import PathResolver
from tests.cobol._builders import parse


def _parse(body: str, data: str = "", head: str = ""):
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n" + head + "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n" + data + "       PROCEDURE DIVISION.\n"
        "       P1.\n" + body
    )
    result = parse(source)
    assert result.ast is not None
    return result, result.ast.to_dict()


def _statements(tree, paragraph=0):
    return tree["divisions"]["PROCEDURE"]["paragraphs"][paragraph]["statements"]


class TestC7CopyMemberNamedLikeAProgram:
    def _layout(self, tmp_path: Path) -> tuple[Path, Path]:
        src = tmp_path / "src"
        copy = tmp_path / "copy"
        src.mkdir()
        copy.mkdir()
        (copy / "INQ.cpy").write_text("       01 INQ-REC PIC X(10).\n")
        program = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INQ.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY INQ.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        (src / "INQ.cbl").write_text(program)
        (src / "OTHER.cbl").write_text(
            program.replace("PROGRAM-ID. INQ", "PROGRAM-ID. OTHER")
        )
        return src, copy

    def test_the_program_being_expanded_is_not_its_own_member(self, tmp_path):
        src, copy = self._layout(tmp_path)
        path = src / "INQ.cbl"
        result = expand_copybooks(
            path.read_text(),
            [str(src), str(copy)],
            skip_missing_copybooks=True,
            source_file=str(path),
        )
        assert "INQ-REC" in result.expanded_source
        assert result.expanded_source.count("PROGRAM-ID") == 1

    def test_another_program_is_not_taken_before_the_copybook(self, tmp_path):
        src, copy = self._layout(tmp_path)
        path = src / "OTHER.cbl"
        result = expand_copybooks(
            path.read_text(),
            [str(src), str(copy)],
            skip_missing_copybooks=True,
            source_file=str(path),
        )
        assert "INQ-REC" in result.expanded_source
        assert result.expanded_source.count("PROGRAM-ID") == 1

    def test_a_program_file_is_never_a_copybook(self, tmp_path):
        # Bug hunt 2026-12-09 (scan #5): COPY X with no copybook X used to
        # expand the whole program X.cbl. A file with a PROGRAM-ID is a
        # program, never a member to copy.
        src, _ = self._layout(tmp_path)
        resolver = PathResolver(CopybookSearchPath(directories=[str(src)]))
        with pytest.raises(CopybookNotFoundError):
            resolver.resolve("OTHER")

    def test_a_resolver_without_exclude_still_works(self, tmp_path):
        _, copy = self._layout(tmp_path)
        calls = []

        class OldResolver(PathResolver):
            def resolve(self, member_name, library_qualifier=None):
                calls.append(member_name)
                return super().resolve(member_name, library_qualifier)

        result = expand_copybooks(
            "       WORKING-STORAGE SECTION.\n       COPY INQ.\n",
            [str(copy)],
            path_resolver=OldResolver(CopybookSearchPath(directories=[str(copy)])),
        )
        assert calls == ["INQ"]
        assert "INQ-REC" in result.expanded_source


def test_c8_dfhvalue_argument_is_not_a_verb():
    result, tree = _parse(
        "           IF M EQUAL DFHVALUE(DELETE)\n"
        "               DISPLAY 'D'\n"
        "           END-IF\n"
        "           GOBACK.\n",
        data="       01 M PIC S9(8) COMP.\n",
    )
    stmts = _statements(tree)
    assert [s["statement_type"] for s in stmts] == ["IF", "GOBACK"]
    assert stmts[0]["then_statements"][0]["statement_type"] == "DISPLAY"
    assert not result.warnings


def test_c9_contained_program_opened_with_id_division():
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTER.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           CALL 'INNER'\n"
        "           GOBACK.\n"
        "       ID DIVISION.\n"
        "       PROGRAM-ID. INNER COMMON.\n"
        "       PROCEDURE DIVISION.\n"
        "       INNER-PARA.\n"
        "           GOBACK.\n"
        "       END PROGRAM INNER.\n"
        "       END PROGRAM OUTER.\n"
    )
    result = parse(source)
    tree = result.ast.to_dict()
    assert [p["program_name"] for p in tree["contained_programs"]] == ["INNER"]
    assert len(tree["divisions"]["PROCEDURE"]["paragraphs"]) == 1


@pytest.mark.parametrize(
    "body",
    [
        "           PERFORM P2 UNTIL EXIT.\n",
        "           PERFORM P2 WITH TEST AFTER UNTIL EXIT.\n",
    ],
)
def test_c10_perform_until_exit(body):
    _, tree = _parse(body + "       P2.\n           STOP RUN.\n")
    stmts = _statements(tree)
    assert len(stmts) == 1
    assert stmts[0]["target_paragraph"] == "P2"
    assert stmts[0]["until_condition"] is not None


def test_c10_inline_perform_until_exit():
    _, tree = _parse(
        "           PERFORM UNTIL EXIT\n"
        "               ADD 1 TO I\n"
        "               IF I > 5 EXIT PERFORM END-IF\n"
        "           END-PERFORM\n"
        "           STOP RUN.\n",
        data="       01 I PIC 9.\n",
    )
    stmts = _statements(tree)
    assert [s["statement_type"] for s in stmts] == ["PERFORM", "STOP"]
    assert len(stmts[0]["inline_statements"]) == 2


def test_c11_divide_function_result():
    result, tree = _parse(
        "           DIVIDE FUNCTION INTEGER-OF-DATE(D) BY 7 GIVING Q REMAINDER R\n"
        "           STOP RUN.\n",
        data=("       01 D PIC 9(8).\n       01 Q PIC 9(8).\n       01 R PIC 9.\n"),
    )
    stmts = _statements(tree)
    assert [s["statement_type"] for s in stmts] == ["DIVIDE", "STOP"]
    assert stmts[0]["operands"][0] == "FUNCTION INTEGER-OF-DATE(D)"
    assert not result.errors


def test_c12_end_perform_ends_an_open_evaluate():
    _, tree = _parse(
        "           PERFORM VARYING I FROM 1 BY 1 UNTIL I > 3\n"
        "               EVALUATE C\n"
        "               WHEN 'A'\n"
        "                   DISPLAY 'A'\n"
        "               WHEN OTHER\n"
        "                   DISPLAY 'O'\n"
        "           END-PERFORM.\n"
        "       P2.\n"
        "           STOP RUN.\n",
        data="       01 I PIC 99.\n       01 C PIC X.\n",
    )
    paragraphs = tree["divisions"]["PROCEDURE"]["paragraphs"]
    assert [p["paragraph_name"] for p in paragraphs] == ["P1", "P2"]
    perform = paragraphs[0]["statements"][0]
    assert [s["statement_type"] for s in perform["inline_statements"]] == ["EVALUATE"]


def test_c13_comment_entry_right_after_its_period():
    result, tree = _parse(
        "           STOP RUN.\n",
        head="       DATE-WRITTEN.26/9/85.\n       AUTHOR. A. N. OTHER.\n",
    )
    assert tree["program_name"] == "T"
    assert not result.errors


def test_c14_separator_commas_in_perform_varying():
    result, tree = _parse(
        "           PERFORM P2 VARYING I\n"
        "                   FROM 1, BY 1,\n"
        "                   UNTIL I > 3.\n"
        "           STOP RUN.\n"
        "       P2.\n"
        "           DISPLAY I.\n",
        data="       01 I PIC 99.\n",
    )
    stmt = _statements(tree)[0]
    assert stmt["perform_type"] == "VARYING"
    assert stmt["varying_clause"] is not None
    assert not result.warnings


def test_c15_exhibit_after_an_if_condition():
    _, tree = _parse(
        "           IF S NOT = '  '\n"
        "               EXHIBIT NAMED F\n"
        "               MOVE ' ' TO F.\n"
        "           STOP RUN.\n",
        data="       01 F PIC X.\n       01 S PIC XX.\n",
    )
    stmt = _statements(tree)[0]
    assert stmt["condition"]["right_operand"] == "'  '"
    assert [s["statement_type"] for s in stmt["then_statements"]] == [
        "EXHIBIT",
        "MOVE",
    ]


def test_meta_c13_title_literal_on_the_next_line():
    result, tree = _parse(
        "           DISPLAY 'ONE'.\n"
        "       TITLE\n"
        "           'SECOND PAGE'.\n"
        "       P2.\n"
        "           STOP RUN.\n"
    )
    paragraphs = tree["divisions"]["PROCEDURE"]["paragraphs"]
    assert [len(p["statements"]) for p in paragraphs] == [1, 1]
    assert not result.warnings
