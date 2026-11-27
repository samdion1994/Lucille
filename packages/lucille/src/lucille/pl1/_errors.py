"""Canonical ParseError definition with zero lucille.pl1-internal dependencies.

``lucille.pl1.plugins.errors`` re-exports it, so every ParseError shares one
class hierarchy whichever import path was used. The message and location handling
live in :class:`lucille.core.errors.ParseError`.
"""

from lucille.core.errors import ParseError as _BaseParseError


class ParseError(_BaseParseError):
    """Base class for all lucille.pl1 parsing errors with context information.

    Attributes:
        message: Description of the error
        file_path: Optional source file path
        line_number: Optional line number in source
        column: Optional column number in source
    """
