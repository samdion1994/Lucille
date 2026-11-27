"""Tests for ASTNode and SourceLocation base classes."""

from lucille.asm.models.ast_base import ASTNode, SourceLocation


class ConcreteNode(ASTNode):
    """Concrete node for testing ASTNode."""

    def to_dict(self):
        return {"node_type": self.node_type, "location": self.location.to_dict()}


class TestSourceLocation:
    def test_basic_creation(self):
        loc = SourceLocation(line=10, column=5)
        assert loc.line == 10
        assert loc.column == 5
        assert loc.length is None

    def test_with_length(self):
        loc = SourceLocation(line=1, column=1, length=20)
        assert loc.length == 20

    def test_to_dict_without_length(self):
        loc = SourceLocation(line=3, column=7)
        d = loc.to_dict()
        assert d == {"line": 3, "column": 7}

    def test_to_dict_with_length(self):
        loc = SourceLocation(line=3, column=7, length=15)
        d = loc.to_dict()
        assert "length" in d
        assert d["length"] == 15

    def test_str_representation(self):
        loc = SourceLocation(line=5, column=10)
        s = str(loc)
        assert "5" in s
        assert "10" in s

    def test_str_representation_with_length(self):
        loc = SourceLocation(line=5, column=10, length=4)
        s = str(loc)
        assert "length 4" in s


class TestASTNode:
    def test_node_creation(self):
        loc = SourceLocation(line=1, column=1)
        node = ConcreteNode("TEST", loc)
        assert node.node_type == "TEST"
        assert node.parent is None
        assert node.children == []

    def test_add_child(self):
        loc = SourceLocation(line=1, column=1)
        parent = ConcreteNode("PARENT", loc)
        child = ConcreteNode("CHILD", loc)
        parent.add_child(child)
        assert len(parent.children) == 1
        assert child.parent is parent

    def test_metadata(self):
        loc = SourceLocation(line=1, column=1)
        node = ConcreteNode("TEST", loc)
        node.set_metadata("key", "value")
        assert node.get_metadata("key") == "value"
        assert node.get_metadata("missing", "default") == "default"

    def test_traverse_depth_first(self):
        loc = SourceLocation(line=1, column=1)
        root = ConcreteNode("ROOT", loc)
        child1 = ConcreteNode("CHILD1", loc)
        child2 = ConcreteNode("CHILD2", loc)
        root.add_child(child1)
        root.add_child(child2)
        nodes = list(root.traverse_depth_first())
        assert len(nodes) == 3
        assert nodes[0] is root

    def test_to_json(self):
        import json

        loc = SourceLocation(line=1, column=1)
        node = ConcreteNode("TEST", loc)
        json_str = node.to_json()
        data = json.loads(json_str)
        assert data["node_type"] == "TEST"

    def test_metadata_property(self):
        loc = SourceLocation(line=1, column=1)
        node = ConcreteNode("TEST", loc)
        node.set_metadata("a", 1)
        assert node.metadata == {"a": 1}

    def test_remove_child(self):
        loc = SourceLocation(line=1, column=1)
        parent = ConcreteNode("PARENT", loc)
        child = ConcreteNode("CHILD", loc)
        parent.add_child(child)
        assert parent.remove_child(child) is True
        assert child.parent is None
        assert parent.children == []

    def test_remove_child_not_present(self):
        loc = SourceLocation(line=1, column=1)
        parent = ConcreteNode("PARENT", loc)
        stranger = ConcreteNode("STRANGER", loc)
        assert parent.remove_child(stranger) is False

    def test_add_child_reparents(self):
        loc = SourceLocation(line=1, column=1)
        old_parent = ConcreteNode("OLD", loc)
        new_parent = ConcreteNode("NEW", loc)
        child = ConcreteNode("CHILD", loc)
        old_parent.add_child(child)
        new_parent.add_child(child)
        assert child.parent is new_parent
        assert old_parent.children == []
        assert new_parent.children == [child]

    def test_get_children_by_type(self):
        loc = SourceLocation(line=1, column=1)
        root = ConcreteNode("ROOT", loc)
        a1 = ConcreteNode("A", loc)
        a2 = ConcreteNode("A", loc)
        b1 = ConcreteNode("B", loc)
        for child in (a1, a2, b1):
            root.add_child(child)
        assert root.get_children_by_type("A") == [a1, a2]
        assert root.get_children_by_type("B") == [b1]

    def test_find_all_by_type(self):
        loc = SourceLocation(line=1, column=1)
        root = ConcreteNode("ROOT", loc)
        child = ConcreteNode("TARGET", loc)
        grandchild = ConcreteNode("TARGET", loc)
        root.add_child(child)
        child.add_child(grandchild)
        found = root.find_all_by_type("TARGET")
        assert found == [child, grandchild]

    def test_str_and_repr(self):
        loc = SourceLocation(line=2, column=3)
        node = ConcreteNode("TEST", loc)
        assert "TEST" in str(node)
        assert "TEST" in repr(node)
        assert "children=0" in repr(node)
