"""Tests for DependencyNode and DependencyType."""

from lucille.asm.models.ast_base import SourceLocation
from lucille.asm.models.dependencies import DependencyNode, DependencyType


class TestDependencyType:
    def test_all_types_exist(self):
        types = [dt.value for dt in DependencyType]
        assert "subprogram_call" in types
        assert "cics" in types
        assert "ims" in types
        assert "mq" in types
        assert "db2_sql" in types
        assert "zos_service" in types
        assert "copybook" in types


class TestDependencyNode:
    def _make_dep(self, dep_type=DependencyType.SUBPROGRAM_CALL, target="MYRTN"):
        loc = SourceLocation(line=5, column=16)
        return DependencyNode(
            dep_type=dep_type,
            target=target,
            command="CALL",
            raw_operands=f"'{target}',(R1)",
            source_location=loc,
        )

    def test_creation(self):
        dep = self._make_dep()
        assert dep.target == "MYRTN"
        assert dep.dep_type == DependencyType.SUBPROGRAM_CALL
        assert dep.node_type == "DEPENDENCY"

    def test_to_dict(self):
        dep = self._make_dep(DependencyType.MQ, "MQPUT")
        d = dep.to_dict()
        assert d["dep_type"] == "mq"
        assert d["target"] == "MQPUT"
        assert d["command"] == "CALL"
        assert "location" in d

    def test_ims_type(self):
        dep = self._make_dep(DependencyType.IMS, "CBLTDLI")
        assert dep.dep_type == DependencyType.IMS

    def test_location_in_dict(self):
        dep = self._make_dep()
        d = dep.to_dict()
        assert d["location"]["line"] == 5
        assert d["location"]["column"] == 16

    def test_raw_operands_stored(self):
        dep = self._make_dep(target="MYRTN")
        assert "MYRTN" in dep.raw_operands
