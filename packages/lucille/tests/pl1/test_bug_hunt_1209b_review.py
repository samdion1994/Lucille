"""CodeRabbit on PR 142: the PL/I preprocessor's values, quotes, groups and
one-statement branches."""

from __future__ import annotations

from lucille.pl1._preprocess import apply_preprocessor


def _lines(text: str) -> list[str]:
    return [line.strip() for line in apply_preprocessor(text).splitlines()]


def test_a_name_takes_the_value_it_holds_at_each_statement() -> None:
    out = _lines(" %DCL T CHAR;\n %T = 'AAA';\n CALL T;\n %T = 'BBB';\n CALL T;\n")
    assert out[2] == "CALL AAA;"
    assert out[4] == "CALL BBB;"


def test_double_quoted_strings_are_not_substituted() -> None:
    out = _lines(" %DCL T CHAR;\n %T = 'AAA';\n PUT (\"T\", T);\n")
    assert out[2] == 'PUT ("T", AAA);'


def test_an_assignment_in_an_unknown_branch_makes_the_name_unknown() -> None:
    out = _lines(
        " %DCL T CHAR;\n %DCL D CHAR;\n %T = 'AAA';\n"
        " %IF D = 'Y' %THEN %T = 'BBB';\n CALL T;\n"
    )
    assert out[4] == "CALL T;"


def test_a_taken_one_statement_body_loses_its_prefix() -> None:
    out = _lines(
        " %DCL D CHAR;\n %D = 'Y';\n %IF D = 'Y' %THEN CALL A;\n"
        " %IF D = 'N' %THEN CALL X; %ELSE CALL Q;\n"
    )
    assert out[2] == "CALL A;"
    assert out[3] == "CALL Q;"


def test_a_standalone_do_group_nests() -> None:
    out = _lines(
        " %DCL D CHAR;\n %D = 'N';\n %IF D = 'Y' %THEN %DO;\n"
        " %DO;\n CALL A;\n %END;\n CALL B;\n %END;\n CALL C;\n"
    )
    assert "CALL A;" not in out
    assert "CALL B;" not in out
    assert "CALL C;" in out


def test_an_unclosed_comment_runs_to_the_end() -> None:
    text = " %DCL T CHAR; /* " + "/* " * 2000
    assert apply_preprocessor(text).startswith(" %DCL T CHAR;")


def test_a_semicolon_in_a_double_quoted_string_splits_nothing() -> None:
    out = _lines(" %DCL T CHAR;\n %T = 'AAA';\n PUT(\"x;T\", T);\n")
    assert out[2] == 'PUT("x;T", AAA);'


def test_a_value_saved_before_the_name_became_unknown_still_applies() -> None:
    out = _lines(
        " %DCL T CHAR;\n %DCL D CHAR;\n %T = 'AAA';\n CALL T;\n"
        " %IF D = 'Y' %THEN %T = 'BBB';\n"
    )
    assert out[3] == "CALL AAA;"
