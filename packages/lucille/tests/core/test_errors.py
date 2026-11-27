"""lucille.core.errors: the ParseError base cobol and pl1 subclass."""

from types import SimpleNamespace

import pytest

from lucille.core.errors import ParseError


class TestMessage:
    def test_file_line_and_column(self) -> None:
        err = ParseError("bad", file_path="a.cbl", line_number=3, column=7)
        assert str(err) == "a.cbl:3:7: bad"
        assert err.message == "bad" and err.code is None

    def test_line_without_a_file(self) -> None:
        assert str(ParseError("bad", line_number=3, column=7)) == (
            "line 3, column 7: bad"
        )

    def test_no_location(self) -> None:
        assert str(ParseError("bad")) == "Parse error: bad"

    def test_line_zero_is_no_line(self) -> None:
        assert str(ParseError("bad", file_path="a.cbl", line_number=0)) == "a.cbl: bad"


class TestLocation:
    def test_taken_from_a_location_object(self) -> None:
        err = ParseError("bad", location=SimpleNamespace(line="4", column=2))
        assert (err.line_number, err.column) == (4, 2)

    def test_explicit_values_win(self) -> None:
        err = ParseError(
            "bad", line_number=9, column=1, location=SimpleNamespace(line=4, column=2)
        )
        assert (err.line_number, err.column) == (9, 1)

    def test_unreadable_values_are_ignored(self) -> None:
        err = ParseError("bad", location=SimpleNamespace(line="x", column=None))
        assert (err.line_number, err.column) == (None, None)


def test_each_language_has_its_own_subclass() -> None:
    from lucille.cobol import ParseError as CobolParseError
    from lucille.pl1 import ParseError as Pl1ParseError

    assert issubclass(CobolParseError, ParseError)
    assert issubclass(Pl1ParseError, ParseError)
    with pytest.raises(ParseError):
        raise CobolParseError("bad")
    assert not issubclass(CobolParseError, Pl1ParseError)
    assert not issubclass(Pl1ParseError, CobolParseError)
