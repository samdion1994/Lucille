"""Base AST node class for the COBOL parser.

The node base, ``ValidationResult`` and ``ASTValidator`` are
:mod:`lucille.core.ast`'s. COBOL adds the division / section context, matching
a node by its class name as well as its ``node_type``, and a deep ``equals``.
"""

from typing import Any

from lucille.core import ast as _core_ast
from lucille.core.ast import ASTValidator, ValidationResult
from lucille.core.location import SourceLocation as SourceLocation


class ASTNode(_core_ast.ASTNode["ASTNode"]):
    """Base class for all AST nodes in the COBOL parser."""

    def __init__(self, node_type: str, location: SourceLocation):
        super().__init__(node_type, location)
        self._division_name: str | None = None  # Track division context
        self._section_name: str | None = None  # Track section context

    def set_division_context(
        self, division_name: str | None, section_name: str | None = None
    ) -> None:
        """Set the division and section context for this node."""
        self._division_name = division_name
        self._section_name = section_name

    @property
    def division_name(self) -> str | None:
        """Get the division this node belongs to.

        Returns the division name if set directly, otherwise traverses
        up the parent chain to find it.
        """
        # Check if this node has its own division_name attribute (like CobolDivision)
        if hasattr(self, "_own_division_name"):
            return str(self._own_division_name)

        if self._division_name:
            return self._division_name
        # Fallback: traverse up to find division
        if self.parent:
            return self.parent.division_name
        return None

    @property
    def section_name(self) -> str | None:
        """Get the section this node belongs to.

        Returns the section name if set directly, otherwise traverses
        up the parent chain to find it.
        """
        # Check if this node has its own section_name attribute (like CobolSection)
        if hasattr(self, "_own_section_name"):
            return str(self._own_section_name)

        if self._section_name:
            return self._section_name
        # Fallback: traverse up to find section
        if self.parent:
            return self.parent.section_name
        return None

    def _matches_type(self, node_type: str) -> bool:
        """True if this node is identified by *node_type*.

        A node matches either its ``node_type`` attribute (e.g. ``"Statement"``,
        ``"DataItem"``) or its concrete class name (e.g. ``"MoveStatement"``,
        ``"CallStatement"``). Statement subclasses all share the generic
        ``node_type`` ``"Statement"``, so the class name is the only way to
        select a specific statement kind.
        """
        return self.node_type == node_type or type(self).__name__ == node_type

    def _comparable_dict(self) -> dict[str, Any]:
        """This node's ``to_dict()`` with every source ``location`` removed.

        The basis of :meth:`equals`. Subclasses whose ``to_dict()`` adds
        derived or volatile data (``CobolProgram``'s statistics block)
        override it to leave that out.
        """
        data = self.to_dict()
        _strip_location_keys(data)
        return data

    def _shape(self) -> tuple[Any, ...]:
        """The tree of node types under this node, children in order."""
        return (
            self.node_type,
            tuple(child._shape() for child in self.children),
        )

    def equals(self, other: object) -> bool:
        """Check if this node is structurally equal to another node.

        Two nodes are equal when they have the same node type, the same tree
        of child node types, and the same ``to_dict()`` content with source
        locations ignored -- names, levels, PICTUREs, VALUEs, statements and
        their operands, metadata all count. Where in the source a node sits
        does not, so a reparse of the same program text is equal to the
        original while two different programs are not. (It used to compare
        node types and child counts only, so any two programs with the same
        number of divisions were "equal", issue #273.)
        """
        if not isinstance(other, ASTNode):
            return False
        if self.node_type != other.node_type:
            return False
        if self._shape() != other._shape():
            return False
        return self._comparable_dict() == other._comparable_dict()


def _strip_location_keys(node: Any) -> None:
    """Drop every nested ``location`` key of a ``to_dict()`` result in place."""
    stack: list[Any] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            current.pop("location", None)
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


# Module exports
__all__ = [
    "SourceLocation",
    "ASTNode",
    "ValidationResult",
    "ASTValidator",
]
