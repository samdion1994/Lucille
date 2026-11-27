"""Macro libraries and macro expansion (the assembler's SYSLIB and macro phase)."""

from .expander import (
    ExpandedStatement,
    ExpansionResult,
    MacroDefinition,
    MacroExpander,
    MacroInvocation,
    MacroOrigin,
    SourceStatement,
)
from .expressions import ExpressionError
from .library import (
    MACLIB_PATH_ENV,
    CompositeMacroLibrary,
    DictMacroLibrary,
    DirectoryMacroLibrary,
    MacroLibrary,
    library_from_env,
)

__all__ = [
    "MACLIB_PATH_ENV",
    "CompositeMacroLibrary",
    "DictMacroLibrary",
    "DirectoryMacroLibrary",
    "ExpandedStatement",
    "ExpansionResult",
    "ExpressionError",
    "MacroDefinition",
    "MacroExpander",
    "MacroInvocation",
    "MacroLibrary",
    "MacroOrigin",
    "SourceStatement",
    "library_from_env",
]
