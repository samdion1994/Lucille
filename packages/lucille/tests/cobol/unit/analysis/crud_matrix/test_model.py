"""CRUD matrix: flags, entries and the matrix."""

import json

from lucille.cobol.analysis.crud_matrix import (
    CRUDFlags,
    CRUDMatrix,
    FileEntry,
    TableEntry,
)

# ---------------------------------------------------------------------------
# CRUDFlags unit tests
# ---------------------------------------------------------------------------


class TestCRUDFlags:
    def test_default_all_false(self):
        flags = CRUDFlags()
        assert not flags.create
        assert not flags.read
        assert not flags.update
        assert not flags.delete

    def test_as_string_all_set(self):
        flags = CRUDFlags(create=True, read=True, update=True, delete=True)
        assert flags.as_string() == "CRUD"

    def test_as_string_none_set(self):
        assert CRUDFlags().as_string() == "----"

    def test_as_string_partial(self):
        flags = CRUDFlags(create=True, read=False, update=True, delete=False)
        assert flags.as_string() == "C-U-"

    def test_any_true_when_at_least_one(self):
        assert CRUDFlags(read=True).any()
        assert CRUDFlags(delete=True).any()

    def test_any_false_when_none(self):
        assert not CRUDFlags().any()

    def test_to_dict_keys(self):
        d = CRUDFlags(create=True, read=True).to_dict()
        assert d["create"] is True
        assert d["read"] is True
        assert d["update"] is False
        assert d["delete"] is False
        assert d["summary"] == "CR--"


# ---------------------------------------------------------------------------
# FileEntry unit tests
# ---------------------------------------------------------------------------


class TestFileEntry:
    def test_to_dict_structure(self):
        entry = FileEntry(
            program_name="MYPROG",
            file_name="CUSTOMER-FILE",
            crud=CRUDFlags(create=True, read=True),
            open_modes=["OUTPUT", "INPUT"],
            organization="INDEXED",
            access_mode="DYNAMIC",
        )
        d = entry.to_dict()
        assert d["program_name"] == "MYPROG"
        assert d["resource_type"] == "FILE"
        assert d["resource_name"] == "CUSTOMER-FILE"
        assert d["crud"]["create"] is True
        assert d["crud"]["read"] is True
        assert d["organization"] == "INDEXED"
        assert d["access_mode"] == "DYNAMIC"
        assert sorted(d["open_modes"]) == ["INPUT", "OUTPUT"]


# ---------------------------------------------------------------------------
# TableEntry unit tests
# ---------------------------------------------------------------------------


class TestTableEntry:
    def test_to_dict_structure(self):
        entry = TableEntry(
            program_name="DBPROG",
            table_name="ORDERS",
            crud=CRUDFlags(read=True, update=True),
            cursors=["CUR1"],
        )
        d = entry.to_dict()
        assert d["resource_type"] == "TABLE"
        assert d["resource_name"] == "ORDERS"
        assert d["crud"]["read"] is True
        assert d["crud"]["update"] is True
        assert "CUR1" in d["cursors"]


# ---------------------------------------------------------------------------
# CRUDMatrix unit tests
# ---------------------------------------------------------------------------


class TestCRUDMatrix:
    def _matrix(self):
        fe = FileEntry(
            "PROG",
            "INFILE",
            CRUDFlags(read=True),
            open_modes=["INPUT"],
            organization="SEQUENTIAL",
        )
        te = TableEntry("PROG", "ACCOUNTS", CRUDFlags(read=True, update=True))
        return CRUDMatrix(program_name="PROG", file_entries=[fe], table_entries=[te])

    def test_to_dict_keys(self):
        d = self._matrix().to_dict()
        assert "program_name" in d
        assert "files" in d
        assert "tables" in d
        assert d["summary"]["total_files"] == 1
        assert d["summary"]["total_tables"] == 1
        assert d["summary"]["total_resources"] == 2

    def test_to_json_valid(self):
        data = json.loads(self._matrix().to_json())
        assert data["program_name"] == "PROG"

    def test_to_csv_header_and_rows(self):
        csv_text = self._matrix().to_csv()
        lines = [ln for ln in csv_text.strip().splitlines() if ln]
        assert lines[0].startswith("Program,ResourceType,ResourceName")
        # Header + 2 data rows
        assert len(lines) == 3

    def test_to_csv_file_row(self):
        csv_text = self._matrix().to_csv()
        assert "INFILE" in csv_text
        assert "FILE" in csv_text
        assert "R" in csv_text

    def test_to_csv_table_row(self):
        csv_text = self._matrix().to_csv()
        assert "ACCOUNTS" in csv_text
        assert "TABLE" in csv_text

    def test_entries_property_combined(self):
        m = self._matrix()
        entries = m.entries
        assert len(entries) == 2

    def test_empty_matrix(self):
        m = CRUDMatrix(program_name="EMPTY")
        assert m.to_dict()["summary"]["total_resources"] == 0
        assert m.entries == []
        csv_text = m.to_csv()
        # Only header line
        assert len([ln for ln in csv_text.strip().splitlines() if ln]) == 1
