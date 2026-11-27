"""The shared syntax-tree node base, ``lucille.core.ast`` (R15)."""

from __future__ import annotations

from typing import Any

from lucille.core.ast import ASTNode, ASTValidator, ValidationResult
from lucille.core.location import SourceLocation


class Node(ASTNode["Node"]):
    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.node_type,
            "children": [c.to_dict() for c in self.children],
        }


def _node(node_type: str, line: int = 1) -> Node:
    return Node(node_type, SourceLocation(line, 1))


def _tree() -> tuple[Node, Node, Node, Node]:
    root, a, b, leaf = _node("Root"), _node("A"), _node("B"), _node("A")
    root.add_child(a)
    root.add_child(b)
    b.add_child(leaf)
    return root, a, b, leaf


def test_traversal_orders() -> None:
    root, a, b, leaf = _tree()
    assert list(root.traverse_depth_first()) == [root, a, b, leaf]
    assert list(root.traverse_breadth_first()) == [root, a, b, leaf]
    assert list(b.traverse_depth_first()) == [b, leaf]


def test_navigation() -> None:
    root, a, b, leaf = _tree()
    assert leaf.get_root() is root
    assert leaf.get_path_from_root() == [root, b, leaf]
    assert root.get_child_at(1) is b
    assert root.get_child_at(2) is None
    assert root.get_child_at(-1) is None
    assert root.get_children_by_type("A") == [a]
    assert root.find_first_by_type("A") is a
    assert root.find_first_by_type("Z") is None


def test_find_all_returns_a_copy_of_its_cache() -> None:
    root, a, _b, leaf = _tree()
    found = root.find_all_by_type("A")
    assert found == [a, leaf]
    found.clear()
    assert root.find_all_by_type("A") == [a, leaf]


def test_changing_children_drops_the_cache_up_the_tree() -> None:
    root, a, b, leaf = _tree()
    assert root.find_all_by_type("A") == [a, leaf]
    extra = _node("A")
    b.add_child(extra)
    assert root.find_all_by_type("A") == [a, leaf, extra]
    assert b.remove_child(leaf)
    assert root.find_all_by_type("A") == [a, extra]
    assert not b.remove_child(leaf)
    assert leaf.parent is None


def test_add_child_moves_a_node_from_its_old_parent() -> None:
    root, a, b, leaf = _tree()
    a.add_child(leaf)
    assert leaf.parent is a
    assert b.children == []
    assert a.children == [leaf]


def test_metadata_text_and_json() -> None:
    node = _node("A", line=3)
    node.set_metadata("k", 1)
    assert node.has_metadata("k") and not node.has_metadata("x")
    assert node.get_metadata("k") == 1 and node.get_metadata("x", 2) == 2
    assert node.metadata == {"k": 1}
    assert str(node) == "A at Line 3, Column 1"
    assert repr(node) == "Node(type=A, location=Line 3, Column 1, children=0)"
    assert node.to_json() == '{"type": "A", "children": []}'


def test_validator() -> None:
    root, *_ = _tree()
    assert ASTValidator().validate(root).is_valid
    root.children[0].node_type = ""
    result = ASTValidator().validate(root)
    assert not result.is_valid
    assert result.errors[0].startswith("Node missing node_type: Node@")
    del root.children[1].location
    assert any("missing location" in e for e in ASTValidator().validate(root).errors)


def test_validation_result() -> None:
    result = ValidationResult()
    result.add_warning("w")
    assert result.to_dict() == {"is_valid": True, "errors": [], "warnings": ["w"]}
    result.add_error("e")
    assert not result.is_valid
