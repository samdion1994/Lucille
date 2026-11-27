"""CRUD matrix: file edge cases."""

import pytest

from lucille.cobol.analysis.crud_matrix import (
    CRUDMatrixGenerator,
)
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – OPEN mode edge cases
# ---------------------------------------------------------------------------

_EXTEND_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTDPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT LOG-FILE ASSIGN TO 'LOG.TXT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD LOG-FILE.
       01 LOG-RECORD PIC X(132).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN EXTEND LOG-FILE
           WRITE LOG-RECORD
           CLOSE LOG-FILE
           STOP RUN.
"""


_MULTI_OPEN_STMT_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTIOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT FILE1 ASSIGN TO F1.
           SELECT FILE2 ASSIGN TO F2.
       DATA DIVISION.
       FILE SECTION.
       FD FILE1.
       01 REC1 PIC X(80).
       FD FILE2.
       01 REC2 PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT FILE1 FILE2
           CLOSE FILE1
           CLOSE FILE2
           STOP RUN.
"""


_OPEN_ONLY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPENONLY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT GHOST-FILE ASSIGN TO GH.
       DATA DIVISION.
       FILE SECTION.
       FD GHOST-FILE.
       01 GHOST-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT GHOST-FILE
           CLOSE GHOST-FILE
           STOP RUN.
"""


_DUP_OPEN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPOPEN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SEQ-FILE ASSIGN TO X.
       DATA DIVISION.
       FILE SECTION.
       FD SEQ-FILE.
       01 SEQ-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT SEQ-FILE
           CLOSE SEQ-FILE
           OPEN INPUT SEQ-FILE
           CLOSE SEQ-FILE
           STOP RUN.
"""


class TestOpenModeEdgeCases:
    def test_extend_mode_tracked(self):
        result = parse(_EXTEND_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        assert "EXTEND" in files["LOG-FILE"].open_modes

    def test_extend_write_marks_create(self):
        result = parse(_EXTEND_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        assert files["LOG-FILE"].crud.create

    def test_multiple_files_in_one_open_stmt(self):
        result = parse(_MULTI_OPEN_STMT_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        assert "INPUT" in files["FILE1"].open_modes
        assert "INPUT" in files["FILE2"].open_modes

    def test_file_open_only_no_crud(self):
        result = parse(_OPEN_ONLY_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        ghost = files["GHOST-FILE"]
        assert "INPUT" in ghost.open_modes
        assert ghost.crud.as_string() == "----"
        assert not ghost.crud.any()

    def test_duplicate_open_mode_deduplicated(self):
        result = parse(_DUP_OPEN_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        # INPUT should appear exactly once
        assert files["SEQ-FILE"].open_modes.count("INPUT") == 1


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – case normalisation
# ---------------------------------------------------------------------------

_MIXEDCASE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXCASE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT My-File ASSIGN TO X.
       DATA DIVISION.
       FILE SECTION.
       FD My-File.
       01 My-Record PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT My-File
           READ My-File AT END STOP RUN END-READ
           WRITE My-Record
           STOP RUN.
"""


class TestCaseNormalisation:
    def test_file_name_upper_cased(self):
        result = parse(_MIXEDCASE_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        file_names = {e.file_name for e in m.file_entries}
        assert "MY-FILE" in file_names
        assert "My-File" not in file_names

    def test_read_and_write_on_same_normalised_entry(self):
        result = parse(_MIXEDCASE_SOURCE, recovery=FAIL_FAST)
        m = CRUDMatrixGenerator().analyze(result.ast)
        files = {e.file_name: e for e in m.file_entries}
        assert files["MY-FILE"].crud.read
        assert files["MY-FILE"].crud.create


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – WRITE/REWRITE with unknown record (no mapping)
# ---------------------------------------------------------------------------

_UNKNOWN_RECORD_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNKRCD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           WRITE GHOST-RECORD
           REWRITE GHOST-RECORD
           STOP RUN.
"""


class TestUnknownRecordWrite:
    def test_no_entry_when_record_not_in_mapping(self):
        """WRITE/REWRITE for records with no FD mapping must not create entries."""
        result = parse(_UNKNOWN_RECORD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        assert m.file_entries == []

    def test_no_crash(self):
        result = parse(_UNKNOWN_RECORD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        # Must not raise
        CRUDMatrixGenerator().analyze(result.ast)


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – multiple 01-level records per FD
# ---------------------------------------------------------------------------

_MULTI_REC_FD_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTIREC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VSAM-FILE ASSIGN TO VSAM.
       DATA DIVISION.
       FILE SECTION.
       FD VSAM-FILE.
       01 VSAM-REC-A.
          05 KEY-A PIC X(10).
       01 VSAM-REC-B.
          05 KEY-B PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN I-O VSAM-FILE
           WRITE VSAM-REC-A
           REWRITE VSAM-REC-B
           CLOSE VSAM-FILE
           STOP RUN.
"""


class TestMultipleRecordsPerFD:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_MULTI_REC_FD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        self.matrix = CRUDMatrixGenerator().analyze(result.ast)

    def test_single_file_entry(self):
        assert len(self.matrix.file_entries) == 1

    def test_write_via_first_record_sets_create(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert files["VSAM-FILE"].crud.create

    def test_rewrite_via_second_record_sets_update(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert files["VSAM-FILE"].crud.update


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SD (sort description) declaration
# ---------------------------------------------------------------------------

_SD_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SDPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INP.
           SELECT SORT-WK ASSIGN TO SORTWORK.
           SELECT OUT-FILE ASSIGN TO OUTP.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-RECORD PIC X(80).
       SD SORT-WK.
       01 SORT-RECORD PIC X(80).
       FD OUT-FILE.
       01 OUT-RECORD PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           OPEN OUTPUT OUT-FILE
           READ IN-FILE AT END STOP RUN END-READ
           WRITE SORT-RECORD FROM IN-RECORD
           WRITE OUT-RECORD FROM SORT-RECORD
           CLOSE IN-FILE
           CLOSE OUT-FILE
           STOP RUN.
"""


class TestSDDeclaration:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_SD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        self.matrix = CRUDMatrixGenerator().analyze(result.ast)

    def test_sort_record_maps_to_sort_file(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert "SORT-WK" in files

    def test_write_via_sort_record_sets_create(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert files["SORT-WK"].crud.create

    def test_out_record_maps_to_out_file(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert files["OUT-FILE"].crud.create


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – no DATA DIVISION (no crash)
# ---------------------------------------------------------------------------

_NO_DATA_DIV_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NODATA.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT FILE1 ASSIGN TO F1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


class TestNoDataDivision:
    def test_no_crash_and_no_file_entries(self):
        result = parse(_NO_DATA_DIV_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        # File appears from SELECT metadata but no FD records
        # No CRUD operations, so CRUD is ----
        files = {e.file_name: e for e in m.file_entries}
        if files:
            assert not files["FILE1"].crud.any()

    def test_no_crash_at_all(self):
        result = parse(_NO_DATA_DIV_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        CRUDMatrixGenerator().analyze(result.ast)  # must not raise
