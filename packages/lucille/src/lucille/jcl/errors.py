"""
Error classes and exception hierarchy for JCL parser.

Provides comprehensive error handling with detailed context information
for syntax errors, validation errors, and parsing failures.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from lucille.core.severity import Severity as Severity


class ErrorType(Enum):
    """Types of errors that can occur during JCL parsing"""

    SYNTAX_ERROR = "syntax_error"
    VALIDATION_ERROR = "validation_error"
    STRUCTURE_ERROR = "structure_error"
    SEMANTIC_ERROR = "semantic_error"


@dataclass(frozen=True)
class ParseError:
    """
    Represents a parsing error with detailed context information.

    Unlike the other languages' ``ParseError`` this is not an exception and
    does not subclass :class:`lucille.core.errors.ParseError`: it is a frozen
    record of one finding, which :func:`~lucille.jcl.parse_jcl` collects and
    :func:`~lucille.jcl.validate_jcl` returns in a list (with a severity, as a
    WARNING finding is still one).  The exception root of this package is
    :class:`JCLParseError`.  The name stays because ``validate_jcl``'s
    callers (and the JSON / SARIF renderers) are typed against it.

    Attributes:
        error_type: Type of error (syntax, validation, etc.)
        message: Human-readable error description
        line_number: Source line where error occurred
        column_number: Character position if available
        context: Surrounding text context
        severity: Error severity level
    """

    error_type: ErrorType
    message: str
    line_number: int
    column_number: int | None = None
    context: str = ""
    severity: Severity = Severity.ERROR


class JCLParseError(Exception):
    """Base exception class for JCL parsing errors"""

    #: Set when the error is about a line read from an ``// INCLUDE`` member:
    #: ``"INCLUDE member NAME, line K"``.  :attr:`line_number` is then the
    #: line of the INCLUDE statement in the main source (issue #118).
    include_note: str = ""

    def __init__(
        self,
        message: str,
        line_number: int = 0,
        context: str = "",
        column_number: int = 0,
    ):
        self.message = message
        self.line_number = line_number
        self.context = context
        self.column_number = column_number
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        """Format error message with context information"""
        if self.line_number <= 0:
            return self.message
        location = f"Line {self.line_number}"
        if self.include_note:
            location += f" ({self.include_note})"
        if self.column_number > 0:
            location += f", column {self.column_number}"
        return f"{location}: {self.message}"

    def __reduce__(self) -> tuple[Any, ...]:
        # Subclasses take different constructor arguments than ``self.args``
        # (the formatted message), so rebuild from the instance state rather
        # than re-running ``__init__`` -- keeps pickle/deepcopy lossless
        # (issue #104).
        return (_restore_error, (type(self), self.args, self.__dict__.copy()))


def _restore_error(
    cls: type[JCLParseError], args: tuple[Any, ...], state: dict[str, Any]
) -> JCLParseError:
    """Unpickle helper for :meth:`JCLParseError.__reduce__`."""
    error = cls.__new__(cls)
    Exception.__init__(error, *args)
    error.__dict__.update(state)
    return error


class JCLSyntaxError(JCLParseError):
    """Exception raised for JCL syntax errors"""


class JCLValidationError(JCLParseError):
    """Exception raised for JCL validation errors"""


class JCLStructureError(JCLParseError):
    """Exception raised for JCL structure errors"""


class UndefinedSymbolError(JCLParseError):
    """Exception raised when a symbolic parameter cannot be resolved"""

    def __init__(
        self,
        symbol: str,
        line_number: int = 0,
        context: str = "",
        source_text: str = "",
    ):
        self.symbol = symbol
        self.source_text = source_text
        message = f"Undefined symbolic parameter: &{symbol}" + (
            f" in '{source_text}'" if source_text else ""
        )
        super().__init__(message, line_number, context)


class ExplosionDepthError(JCLParseError):
    """Exception raised when procedure explosion depth exceeds maximum"""

    def __init__(self, depth: int, max_depth: int, call_chain: list[Any]):
        self.depth = depth
        self.max_depth = max_depth
        self.call_chain = call_chain
        message = f"Procedure explosion depth {depth} exceeds maximum {max_depth}. Call chain: {' -> '.join(call_chain)}"
        super().__init__(message)


class CircularProcedureError(JCLParseError):
    """Exception raised when circular procedure references are detected"""

    def __init__(self, procedure_name: str, call_chain: list[Any]):
        self.procedure_name = procedure_name
        self.call_chain = call_chain
        message = f"Circular procedure reference detected: {procedure_name}. Call chain: {' -> '.join(call_chain)}"
        super().__init__(message)


class ProcedureNotFoundError(JCLParseError):
    """Exception raised when a referenced procedure cannot be found"""

    def __init__(
        self,
        procedure_name: str,
        line_number: int = 0,
        *,
        libraries: Sequence[str] | None = None,
        searched_dirs: Sequence[str | Path] | None = None,
    ):
        self.procedure_name = procedure_name
        self.libraries: tuple[str, ...] = tuple(libraries) if libraries else ()
        self.searched_dirs: tuple[str, ...] = (
            tuple(str(d) for d in searched_dirs) if searched_dirs else ()
        )
        parts = [f"Procedure not found: {procedure_name}"]
        if self.libraries:
            parts.append(f"JCLLIB ORDER libraries: {', '.join(self.libraries)}")
        if self.searched_dirs:
            parts.append(f"searched directories: {', '.join(self.searched_dirs)}")
        message = "; ".join(parts)
        super().__init__(message, line_number)


class ValidationError:
    """Represents a validation error (non-exception form)"""

    def __init__(
        self,
        message: str,
        error_type: ErrorType = ErrorType.VALIDATION_ERROR,
        line_number: int | None = None,
        severity: Severity = Severity.ERROR,
        error_code: str | None = None,
    ):
        self.message = message
        self.error_type = error_type
        self.line_number = line_number
        self.severity = severity
        #: Optional stable identifier for the rule that produced this error
        #: (e.g. ``"JCL-LINT-001"``).  None for core validator errors that
        #: predate the lint framework.
        self.error_code = error_code

    @property
    def is_warning(self) -> bool:
        """True if this is a WARNING-level issue (not necessarily fatal)."""
        return self.severity == Severity.WARNING

    def __str__(self) -> str:
        """String representation of validation error"""
        prefix = (
            f"[{self.severity.value.upper()}] "
            if self.severity != Severity.ERROR
            else ""
        )
        code = f"[{self.error_code}] " if self.error_code else ""
        if self.line_number:
            return f"Line {self.line_number}: {prefix}{code}{self.message}"
        return f"{prefix}{code}{self.message}"
