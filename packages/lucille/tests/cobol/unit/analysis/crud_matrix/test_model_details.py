"""CRUD matrix: flag, entry and output details."""

from lucille.cobol.analysis.crud_matrix import (
    CRUDFlags,
    CRUDMatrix,
    FileEntry,
    TableEntry,
)

# ---------------------------------------------------------------------------
# CRUDFlags – each individual flag in as_string
# ---------------------------------------------------------------------------


class TestCRUDFlagsEachFlag:
    def test_only_create(self):
        assert CRUDFlags(create=True).as_string() == "C---"

    def test_only_read(self):
        assert CRUDFlags(read=True).as_string() == "-R--"

    def test_only_update(self):
        assert CRUDFlags(update=True).as_string() == "--U-"

    def test_only_delete(self):
        assert CRUDFlags(delete=True).as_string() == "---D"

    def test_create_delete(self):
        assert CRUDFlags(create=True, delete=True).as_string() == "C--D"

    def test_read_update(self):
        assert CRUDFlags(read=True, update=True).as_string() == "-RU-"


# ---------------------------------------------------------------------------
# FileEntry – null fields and open_modes deduplication in to_dict
# ---------------------------------------------------------------------------


class TestFileEntryNullFields:
    def test_null_organization_and_access_mode(self):
        entry = FileEntry(program_name="PROG", file_name="F")
        d = entry.to_dict()
        assert d["organization"] is None
        assert d["access_mode"] is None

    def test_open_modes_deduplicated_in_to_dict(self):
        entry = FileEntry("P", "F", open_modes=["INPUT", "INPUT", "I-O"])
        d = entry.to_dict()
        assert d["open_modes"] == ["I-O", "INPUT"]  # sorted(set(...))

    def test_empty_open_modes(self):
        entry = FileEntry("P", "F")
        assert entry.to_dict()["open_modes"] == []


# ---------------------------------------------------------------------------
# TableEntry – empty cursors
# ---------------------------------------------------------------------------


class TestTableEntryEmptyCursors:
    def test_empty_cursors_list(self):
        entry = TableEntry("P", "T")
        assert entry.to_dict()["cursors"] == []

    def test_duplicate_cursors_deduplicated(self):
        entry = TableEntry("P", "T", cursors=["CUR1", "CUR1", "CUR2"])
        d = entry.to_dict()
        assert d["cursors"] == ["CUR1", "CUR2"]  # sorted(set(...))


# ---------------------------------------------------------------------------
# CRUDMatrix – detailed CSV field content and ordering
# ---------------------------------------------------------------------------


class TestCRUDMatrixCSVDetails:
    def test_csv_open_modes_in_extra_column(self):
        fe = FileEntry("P", "INFILE", CRUDFlags(read=True), open_modes=["I-O", "INPUT"])
        m = CRUDMatrix(program_name="P", file_entries=[fe])
        csv_text = m.to_csv()
        # Extra column should contain pipe-separated open modes
        assert "I-O|INPUT" in csv_text

    def test_csv_cursor_names_in_extra_column(self):
        te = TableEntry("P", "ORDERS", CRUDFlags(read=True), cursors=["CUR1", "CUR2"])
        m = CRUDMatrix(program_name="P", table_entries=[te])
        csv_text = m.to_csv()
        assert "CUR1|CUR2" in csv_text

    def test_csv_organization_in_organization_column(self):
        fe = FileEntry(
            "P", "IDX", CRUDFlags(read=True), organization="INDEXED", open_modes=[]
        )
        m = CRUDMatrix(program_name="P", file_entries=[fe])
        csv_text = m.to_csv()
        assert "INDEXED" in csv_text

    def test_csv_empty_flags_shown_as_blank(self):
        fe = FileEntry("P", "F", CRUDFlags())  # no CRUD at all
        m = CRUDMatrix(program_name="P", file_entries=[fe])
        csv_text = m.to_csv()
        data_line = [ln for ln in csv_text.strip().splitlines() if "FILE" in ln][0]
        # C, R, U, D columns should be empty (not "C"/"R"/"U"/"D")
        assert "----" in data_line


class TestCRUDMatrixEntriesOrdering:
    def test_files_sorted_alphabetically(self):
        fe1 = FileEntry("P", "ZFILE", CRUDFlags())
        fe2 = FileEntry("P", "AFILE", CRUDFlags())
        m = CRUDMatrix(program_name="P", file_entries=[fe1, fe2])
        names = [e.file_name for e in m.entries]
        assert names == sorted(names)

    def test_tables_sorted_alphabetically(self):
        te1 = TableEntry("P", "ZTABLE", CRUDFlags())
        te2 = TableEntry("P", "ATABLE", CRUDFlags())
        m = CRUDMatrix(program_name="P", table_entries=[te1, te2])
        names = [e.table_name for e in m.entries]
        assert names == sorted(names)

    def test_mixed_sorted_together_by_name(self):
        fe = FileEntry("P", "MFILE", CRUDFlags())
        te = TableEntry("P", "ATABLE", CRUDFlags())
        m = CRUDMatrix(program_name="P", file_entries=[fe], table_entries=[te])
        # ATABLE < MFILE alphabetically
        assert m.entries[0].table_name == "ATABLE"  # type: ignore[union-attr]
        assert m.entries[1].file_name == "MFILE"  # type: ignore[union-attr]


class TestCRUDMatrixToJsonCustomIndent:
    def test_indent_4(self):
        import json

        te = TableEntry("P", "T", CRUDFlags(read=True))
        m = CRUDMatrix(program_name="P", table_entries=[te])
        data = json.loads(m.to_json(indent=4))
        assert data["program_name"] == "P"
        assert m.to_json(indent=4).startswith("{\n    ")

    def test_indent_0(self):
        # json.dumps(indent=0) still emits newlines but no leading spaces
        m = CRUDMatrix(program_name="P")
        output = m.to_json(indent=0)
        assert "    " not in output  # no 4-space indentation
        assert '"program_name"' in output


class TestCRUDMatrixProgramNameNone:
    def test_none_program_name_in_json(self):
        import json

        m = CRUDMatrix(program_name=None)
        data = json.loads(m.to_json())
        assert data["program_name"] is None

    def test_none_program_name_in_csv(self):
        fe = FileEntry("", "F", CRUDFlags(read=True))
        m = CRUDMatrix(program_name=None, file_entries=[fe])
        csv_text = m.to_csv()
        assert "FILE" in csv_text  # must not crash
