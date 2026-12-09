"""Regression: statements that name no program must not become dependencies.

* ``.*`` in columns 1-2 is an HLASM internal (macro) comment. The lexer only
  knew ``*`` comments, so ``.* CALL OLDPGM`` read as label ``.*`` + a real
  ``CALL OLDPGM`` -- a phantom subprogram dependency.
* ``LINK EPLOC=FIELD`` names the *storage field* holding the program name.
  When that field's value cannot be resolved (a DS, a hex constant, or no
  definition at all), the field name itself was reported as the program.
  Like a register-based ``CALL (15)``, there is no extractable name.
"""

from lucille.asm import parse_hlasm, tokenize_hlasm
from lucille.asm.lexer import TokenType


def _targets(source: str) -> list[str]:
    result = parse_hlasm(source)
    assert result.success, result.errors
    return [d.target for d in result.ast.get_dependencies()]


class TestInternalComment:
    def test_dot_star_line_is_a_comment(self):
        src = "P        CSECT\n.* CALL OLDPGM\n         CALL  REALPGM\n         END\n"
        assert _targets(src) == ["REALPGM"]

    def test_dot_star_line_emits_no_statement_tokens(self):
        tokens = tokenize_hlasm(".* LINK EP=OLDPGM\n")
        assert [t.type for t in tokens] == [TokenType.BLANK_COMMENT]

    def test_dot_label_is_still_a_label(self):
        # A sequence symbol (.NAME) in column 1 is a label, not a comment.
        src = "P        CSECT\n.SEQ     ANOP\n         CALL  REALPGM\n         END\n"
        assert _targets(src) == ["REALPGM"]


class TestUnresolvedEploc:
    def test_eploc_to_ds_field_names_no_program(self):
        src = (
            "P        CSECT\n"
            "         LINK  EPLOC=NAMEDS\n"
            "NAMEDS   DS    CL8\n"
            "         END\n"
        )
        assert _targets(src) == []

    def test_eploc_to_hex_constant_names_no_program(self):
        src = (
            "P        CSECT\n"
            "         LINK  EPLOC=NAMEHEX\n"
            "NAMEHEX  DC    XL8'C1C2C3C4C5C6C7C8'\n"
            "         END\n"
        )
        assert _targets(src) == []

    def test_eploc_to_undefined_field_names_no_program(self):
        src = "P        CSECT\n         XCTL  EPLOC=EXTERNAL\n         END\n"
        assert _targets(src) == []

    def test_eploc_to_char_constant_still_resolves(self):
        src = (
            "P        CSECT\n"
            "         LINK  EPLOC=NAMEC\n"
            "NAMEC    DC    CL8'DYNPGM'\n"
            "         END\n"
        )
        assert _targets(src) == ["DYNPGM"]

    def test_ep_literal_and_call_name_unchanged(self):
        src = (
            "P        CSECT\n"
            "         LINK  EP=STATPGM\n"
            "         CALL  CALLPGM\n"
            "         END\n"
        )
        assert _targets(src) == ["STATPGM", "CALLPGM"]

    def test_eploc_inline_literal_resolves(self):
        src = "P        CSECT\n         LINK  EPLOC==CL8'LITPGM'\n         END\n"
        assert _targets(src) == ["LITPGM"]

    def test_dot_star_banner_ending_in_column_71_does_not_swallow_next(self):
        banner = ".*" + "-" * 69
        src = "P        CSECT\n" + banner + "\n         CALL  REALPGM\n         END\n"
        assert _targets(src) == ["REALPGM"]

    def test_dot_star_banner_continued_in_column_72_swallows_next(self):
        # Like a '*' comment, a '.*' comment continued in column 72 makes
        # the next record part of the comment (HLASM Language Reference).
        banner = ".*" + "-" * 69 + "X"
        src = "P        CSECT\n" + banner + "\n         CALL  REALPGM\n         END\n"
        assert _targets(src) == []
