"""The AST node base every language's syntax tree shares.

``lucille.cobol``, ``lucille.pl1`` and ``lucille.asm`` each subclass
:class:`ASTNode` once (their own ``models/ast_base.py``) and parameterize it
with that subclass, so ``parent``, ``children`` and the traversal methods are
typed with the language's node class::

    class ASTNode(core_ast.ASTNode["ASTNode"]):
        ...

What differs per language stays in the subclass: cobol's division context,
class-name matching and deep ``equals``; pl1's shallow ``equals``.
"""

from __future__ import annotations

import json
from abc import abstractmethod
from collections import deque
from collections.abc import Iterator
from typing import Any, Generic, TypeVar, cast

from lucille.core.location import SourceLocation

__all__ = ["ASTNode", "ASTValidator", "SourceLocation", "ValidationResult"]

NodeT = TypeVar("NodeT", bound="ASTNode[Any]")


class ASTNode(Generic[NodeT]):
    """A node of a syntax tree: a type name, a location, a parent, children.

    ``find_all_by_type`` results are cached per node type; ``add_child`` and
    ``remove_child`` drop the cache on the node and its ancestors. A caller
    that edits ``children`` directly must call :meth:`_invalidate_type_cache`.
    """

    #: Whether the class lacks its own ``to_dict``, so cannot be made.
    _abstract = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._abstract = getattr(cls.to_dict, "__isabstractmethod__", False)

    def __init__(self, node_type: str, location: SourceLocation):
        # Not an ``abc.ABC``: an isinstance() against an ABC subclass runs
        # Python code, and the analyzers make millions of them against node
        # classes (about a tenth of a scan's time). The abstract method is
        # enforced here instead.
        if self._abstract:
            raise TypeError(
                f"Can't instantiate abstract class {type(self).__name__} "
                "without an implementation for abstract method 'to_dict'"
            )
        self.node_type = node_type
        self.location = location
        self.parent: NodeT | None = None
        self.children: list[NodeT] = []
        self._metadata: dict[str, Any] = {}
        self._type_cache: dict[str, list[NodeT]] | None = None

    def _as_node(self) -> NodeT:
        """``self``, typed as the language's node class."""
        return cast(NodeT, self)

    @property
    def metadata(self) -> dict[str, Any]:
        """Get metadata dictionary for this node."""
        return self._metadata

    def _clear_caches(self) -> None:
        """Drop what this node caches about its subtree (extend to add more)."""
        self._type_cache = None

    def _invalidate_type_cache(self) -> None:
        """Drop the caches of this node and all its ancestors."""
        node: ASTNode[Any] | None = self
        while node is not None:
            node._clear_caches()
            node = node.parent

    def add_child(self, child: NodeT) -> None:
        """Add a child node and set its parent reference."""
        if child.parent is not None:
            child.parent.remove_child(child)
        child.parent = self._as_node()
        self.children.append(child)
        self._invalidate_type_cache()

    def remove_child(self, child: NodeT) -> bool:
        """Remove a child node and clear its parent reference."""
        if child in self.children:
            child.parent = None
            self.children.remove(child)
            self._invalidate_type_cache()
            return True
        return False

    def get_child_at(self, index: int) -> NodeT | None:
        """Get child at specific index, or None if index is invalid."""
        if 0 <= index < len(self.children):
            return self.children[index]
        return None

    def get_children_by_type(self, node_type: str) -> list[NodeT]:
        """Get all direct children of a specific node type."""
        return [child for child in self.children if child.node_type == node_type]

    def traverse_depth_first(self) -> Iterator[NodeT]:
        """Traverse the AST in depth-first order starting from this node."""
        yield self._as_node()
        for child in self.children:
            yield from child.traverse_depth_first()

    def traverse_breadth_first(self) -> Iterator[NodeT]:
        """Traverse the AST in breadth-first order starting from this node."""
        queue: deque[NodeT] = deque([self._as_node()])
        while queue:
            node = queue.popleft()
            yield node
            queue.extend(node.children)

    def _matches_type(self, node_type: str) -> bool:
        """True if this node is identified by *node_type* (its ``node_type``)."""
        return self.node_type == node_type

    def find_first_by_type(self, node_type: str) -> NodeT | None:
        """Find the first node of a specific type in the subtree."""
        for node in self.traverse_depth_first():
            if node._matches_type(node_type):
                return node
        return None

    def find_all_by_type(self, node_type: str) -> list[NodeT]:
        """Find all nodes of a specific type in the subtree.

        Matches what :meth:`_matches_type` accepts. Results are cached per
        node type; a fresh copy is returned on every call so a caller
        mutating the result cannot corrupt the cache.
        """
        if self._type_cache is None:
            self._type_cache = {}
        if node_type not in self._type_cache:
            self._type_cache[node_type] = [
                node
                for node in self.traverse_depth_first()
                if node._matches_type(node_type)
            ]
        return list(self._type_cache[node_type])

    def get_root(self) -> NodeT:
        """Get the root node of the AST."""
        node = self._as_node()
        while node.parent is not None:
            node = node.parent
        return node

    def get_path_from_root(self) -> list[NodeT]:
        """Get the path from the root to this node."""
        path: list[NodeT] = []
        node: NodeT | None = self._as_node()
        while node is not None:
            path.insert(0, node)
            node = node.parent
        return path

    def set_metadata(self, key: str, value: Any) -> None:
        """Set metadata for this node."""
        self.metadata[key] = value

    def get_metadata(self, key: str, default: Any = None) -> Any:
        """Get metadata for this node."""
        return self._metadata.get(key, default)

    def has_metadata(self, key: str) -> bool:
        """Check if node has specific metadata."""
        return key in self._metadata

    @abstractmethod
    def to_dict(self) -> dict[str, Any]:
        """Convert node to dictionary representation."""

    def to_json(self, indent: int | None = None) -> str:
        """Convert node to JSON representation."""
        return json.dumps(self.to_dict(), indent=indent)

    def __str__(self) -> str:
        """String representation of the node."""
        return f"{self.node_type} at {self.location}"

    def __repr__(self) -> str:
        """Detailed string representation of the node."""
        return (
            f"{self.__class__.__name__}(type={self.node_type}, "
            f"location={self.location}, children={len(self.children)})"
        )


class ValidationResult:
    """Result of AST validation with errors and warnings."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    @property
    def is_valid(self) -> bool:
        """Return True if validation passed (no errors)."""
        return len(self.errors) == 0

    def add_error(self, message: str) -> None:
        """Add a validation error."""
        self.errors.append(message)

    def add_warning(self, message: str) -> None:
        """Add a validation warning."""
        self.warnings.append(message)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "is_valid": self.is_valid,
            "errors": self.errors,
            "warnings": self.warnings,
        }


class ASTValidator:
    """Base class for AST validation logic."""

    def validate(self, node: ASTNode[Any]) -> ValidationResult:
        """Validate an AST node and its children."""
        result = ValidationResult()
        self._validate_node(node, result)
        return result

    def _validate_node(self, node: ASTNode[Any], result: ValidationResult) -> None:
        """Validate a single node (override in subclasses)."""
        if not hasattr(node, "node_type") or not node.node_type:
            node_id = f"{type(node).__name__}@{id(node)}"
            result.add_error(f"Node missing node_type: {node_id}")
        if not hasattr(node, "location"):
            node_id = f"{type(node).__name__}@{id(node)}"
            result.add_error(f"Node missing location: {node_id}")
        for child in node.children:
            self._validate_node(child, result)
