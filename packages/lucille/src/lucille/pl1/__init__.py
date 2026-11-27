"""
PL/1 Parser - A comprehensive PL/1 parser for Python.

This package provides modern Python tools for parsing, analyzing, and working with
PL/1 source code, with focus on dependency extraction and program structure analysis.

Key Features:
- Token-based lexer with 30+ token types
- One-pass statement extraction over the token list
- Control-flow nesting context tracking
- JSON export for cross-platform interoperability
- Error recovery modes (fail-fast vs collect-all)
- Batch multi-file parsing support

Basic Usage:
    >>> from lucille.pl1 import PL1Parser, parse_pl1
    >>>
    >>> # Simple parse
    >>> result = parse_pl1(source, filename="prog.pl1")
    >>> if result.success:
    ...     print(result.ast.to_json())
    >>>
    >>> # Configurable parse
    >>> from lucille.pl1 import ErrorRecoveryMode
    >>> parser = PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    >>> result = parser.parse(source)
"""

# Core parsing errors and configuration
# Batch parsing
# Version info
from lucille import __version__  # one version for the whole package

from .batch import (
    BatchResult,
    parse_files,
)

# Lexer components
from .lexer import (
    Lexer,
    LexerError,
    Token,
    TokenType,
    tokenize_pl1,
)

# AST base classes
from .models.ast_base import (
    ASTNode,
    ASTValidator,
    SourceLocation,
    ValidationResult,
)

# Program model
from .models.program import (
    PL1Block,
    PL1Procedure,
    PL1Program,
)

# Statement models
from .models.statements import (
    CallStatement,
    DoStatement,
    EntryStatement,
    FetchStatement,
    IfStatement,
    IncludeDirective,
    NestingContext,
    PL1Statement,
    ProcedureDecl,
    SelectStatement,
)

# Parser components
from .parser import (
    ParseResult,
    PL1Parser,
    parse_pl1,
)
from .plugins.errors import ParseError
from .plugins.options import (
    ErrorRecoveryMode,
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)

__author__ = "Samuel Dion"

# Public API
__all__ = [
    # Core parsing
    "ParseError",
    "ParseStatistics",
    "ErrorRecoveryMode",
    "MemoryConfiguration",
    "SerializationConfig",
    # Lexer
    "Lexer",
    "Token",
    "TokenType",
    "LexerError",
    "tokenize_pl1",
    # AST
    "ASTNode",
    "ASTValidator",
    "SourceLocation",
    "ValidationResult",
    # Program
    "PL1Program",
    "PL1Procedure",
    "PL1Block",
    # Statements
    "PL1Statement",
    "NestingContext",
    "CallStatement",
    "FetchStatement",
    "IfStatement",
    "DoStatement",
    "SelectStatement",
    "IncludeDirective",
    "ProcedureDecl",
    "EntryStatement",
    # Parser
    "PL1Parser",
    "ParseResult",
    "parse_pl1",
    # Batch
    "parse_files",
    "BatchResult",
    # Metadata
    "__version__",
    "__author__",
]
