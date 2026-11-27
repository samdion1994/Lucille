"""Base AST node class for the HLASM parser.

The node base itself is :class:`zlens.core.ast.ASTNode`; this module binds it
to the assembler's node class.
"""

from zlens.core import ast as _core_ast

# Re-exported: callers import SourceLocation from here.
from zlens.core.location import SourceLocation


class ASTNode(_core_ast.ASTNode["ASTNode"]):
    """Base class for all AST nodes in the HLASM parser."""


__all__ = [
    "SourceLocation",
    "ASTNode",
]
