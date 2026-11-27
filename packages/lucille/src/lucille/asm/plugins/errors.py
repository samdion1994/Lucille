"""The HLASM parse error.

``ParseError`` subclasses :class:`lucille.core.errors.ParseError`, so the shared
base catches it too.
"""

from typing import TYPE_CHECKING, Optional

from lucille.core.errors import ParseError as _BaseParseError

if TYPE_CHECKING:
    from lucille.core.location import SourceLocation


class ParseError(_BaseParseError):
    """An HLASM parse error: ``line`` and ``column`` (0 when unknown), and
    ``"Line L, Column C: message"`` as its text."""

    def __init__(
        self,
        message: str,
        line: int | str = 0,
        column: int | str = 0,
        location: Optional["SourceLocation"] = None,
    ):
        Exception.__init__(self, message)
        self.message = message
        self.code: str | None = None
        self.file_path: str | None = None
        self._line = 0
        self._column = 0

        if location is not None:
            self._set_line(getattr(location, "line", 0))
            self._set_column(getattr(location, "column", 0))
        else:
            self._set_line(line)
            self._set_column(column)

    def _set_line(self, value: int | str | None) -> None:
        try:
            self._line = int(value) if value is not None else 0
        except (ValueError, TypeError):
            self._line = 0

    def _set_column(self, value: int | str | None) -> None:
        try:
            self._column = int(value) if value is not None else 0
        except (ValueError, TypeError):
            self._column = 0

    @property
    def line(self) -> int:
        return self._line

    @property
    def column(self) -> int:
        return self._column

    @column.setter
    def column(self, value: int | str | None) -> None:
        self._set_column(value)

    @property
    def line_number(self) -> int | None:
        """The shared base's name for :attr:`line`: ``None`` when unknown
        (:attr:`line` is then 0), as on the base."""
        return self._line or None

    @line_number.setter
    def line_number(self, value: int | str | None) -> None:
        self._set_line(value)

    def __str__(self) -> str:
        if self._line > 0:
            return f"Line {self._line}, Column {self._column}: {self.message}"
        return self.message


__all__ = ["ParseError"]
