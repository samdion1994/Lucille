"""The surface other subpackages import from lucille.pl1."""

from lucille.pl1 import api


def test_api_exports_the_parser_and_the_suffixes() -> None:
    result = api.parse_pl1("P: PROC; END P;", "P.pli")
    assert isinstance(result, api.ParseResult)
    assert isinstance(result.ast, api.PL1Program)
    assert set(api.SOURCE_SUFFIXES) <= set(api.MEMBER_SUFFIXES)
    assert "PL/I" in api.LIMITS
    assert api.ErrorRecoveryMode.COLLECT_ALL
