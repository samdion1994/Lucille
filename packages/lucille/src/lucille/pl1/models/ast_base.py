"""Base AST node class for the PL/1 parser.

The node base, ``ValidationResult`` and ``ASTValidator`` are
:mod:`lucille.core.ast`'s; this module binds the base to PL/I's node class.
"""

from lucille.core import ast as _core_ast
from lucille.core.ast import ASTValidator, ValidationResult

# Re-exported: callers import SourceLocation from here.
from lucille.core.location import SourceLocation


class ASTNode(_core_ast.ASTNode["ASTNode"]):
    """Base class for all AST nodes in the PL/1 parser."""

    def equals(self, other: object) -> bool:
        """Check if this node is structurally equal to another node."""
        if not isinstance(other, ASTNode):
            return False
        if self.node_type != other.node_type or len(self.children) != len(
            other.children
        ):
            return False
        for i in range(len(self.children)):
            if not self.children[i].equals(other.children[i]):
                return False
        return True


__all__ = [
    "SourceLocation",
    "ASTNode",
    "ValidationResult",
    "ASTValidator",
]
