"""The surface other subpackages import from lucille.asm."""

from lucille.asm import api


def test_api_exports_the_parser_and_the_suffixes() -> None:
    result = api.parse_hlasm("PGM      CSECT\n         END\n", "PGM.asm")
    assert isinstance(result, api.ParseResult)
    assert isinstance(result.ast, api.HlasmProgram)
    assert ".mac" not in api.SOURCE_SUFFIXES
    assert ".mac" in api.MEMBER_SUFFIXES
    assert "assembler" in api.LIMITS
    assert api.ErrorRecoveryMode.COLLECT_ALL
