"""Canonical ParseError definition with zero lucille.cobol-internal dependencies.

Both ``lucille.cobol.plugins.errors`` and ``lucille.cobol.frontend.exceptions`` import
from this module so that all ParseError instances share one class hierarchy,
regardless of which import path was used. The message and location handling
live in :class:`lucille.core.errors.ParseError`.
"""

from lucille.core.errors import ParseError as _BaseParseError


class ParseError(_BaseParseError):
    """Base class for all lucille.cobol parsing errors with context information.

    Attributes:
        message: Description of the error
        file_path: Optional source file path
        line_number: Optional line number in source
        column: Optional column number in source
    """
