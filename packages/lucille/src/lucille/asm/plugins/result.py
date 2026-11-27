"""The HLASM parse result.

``ParseResult`` subclasses :class:`lucille.core.frontend.ParseResult` (its
``success`` is computed: an AST and no errors).
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lucille.core.frontend import ParseResult as _FrontEndParseResult

from .errors import ParseError
from .options import ParseStatistics

if TYPE_CHECKING:
    from lucille.asm.models.program import HlasmProgram


@dataclass(kw_only=True)
class ParseResult(_FrontEndParseResult["HlasmProgram"]):
    """Result of one HLASM parse (the shared
    :class:`lucille.core.frontend.ParseResult`): ``success`` is computed, an
    AST and no errors.  Keyword-only, so a call written for the old field
    order (``success`` first) fails instead of reading ``success`` as
    ``ast``."""

    ast: "HlasmProgram | None" = None
    errors: list[ParseError] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    statistics: ParseStatistics = field(default_factory=ParseStatistics)
    source_filename: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "ast": self.ast.to_dict() if self.ast is not None else None,
            "errors": [str(e) for e in self.errors],
            "warnings": self.warnings,
            "statistics": self.statistics.to_dict(),
            "source_filename": self.source_filename,
        }


__all__ = ["ParseResult"]
