"""HLASM (High Level Assembler) parser for IBM mainframe source code."""

import logging

from lucille import __version__  # one version for the whole package

from .lexer import HlasmLexer, tokenize_hlasm
from .macros import (
    CompositeMacroLibrary,
    DictMacroLibrary,
    DirectoryMacroLibrary,
    MacroInvocation,
    MacroLibrary,
    MacroOrigin,
)
from .models.ast_base import ASTNode, SourceLocation
from .models.program import HlasmProgram
from .parser import HlasmParser, parse_hlasm
from .plugins.errors import ParseError
from .plugins.options import ErrorRecoveryMode, ParseStatistics
from .plugins.result import ParseResult

__all__ = [
    "__version__",
    "HlasmParser",
    "parse_hlasm",
    "HlasmLexer",
    "tokenize_hlasm",
    "ErrorRecoveryMode",
    "ParseError",
    "ParseResult",
    "ParseStatistics",
    "ASTNode",
    "SourceLocation",
    "HlasmProgram",
    "MacroLibrary",
    "DictMacroLibrary",
    "DirectoryMacroLibrary",
    "CompositeMacroLibrary",
    "MacroInvocation",
    "MacroOrigin",
]

# Configure default logging for the package. As a library we attach a
# NullHandler so importing applications control handler configuration and we
# never emit "No handlers could be found" warnings.
_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())
