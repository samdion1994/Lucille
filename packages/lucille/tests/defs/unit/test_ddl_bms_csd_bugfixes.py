"""Tests for DDL ALTER TABLE ADD clauses, BMS zero-width SIZE, and CSD DSNA/DSNAM."""

from __future__ import annotations

import pytest

from lucille.defs._asm import AsmStatement
from lucille.defs.bms import _position, parse_bms
from lucille.defs.csd import parse_csd
from lucille.defs.ddl import parse_ddl


class TestDdlAlterTableNonColumnAdd:
    """Non-column ALTER TABLE ... ADD clauses must not become DdlColumn entries."""

    @pytest.mark.parametrize(
        "alter_clause",
        [
            "ADD RESTRICT ON DROP",
            "ADD PARTITION ENDING AT ('2026-12-31')",
            "ADD VERSIONING USE HISTORY TABLE APP.CUST_HIST",
            "ADD PERIOD SYSTEM_TIME (SYS_START, SYS_END)",
            "ADD MATERIALIZED QUERY (SELECT ID FROM APP.OTHER) DATA INITIALLY DEFERRED",
            "ADD ORGANIZE BY HASH UNIQUE (ID)",
            "ADD DATA CAPTURE CHANGES",
            "ADD VOLATILE",
            "ADD NOT VOLATILE",
        ],
    )
    def test_non_column_alter_add_ignored_as_column(self, alter_clause: str) -> None:
        ddl = f"""\
CREATE TABLE APP.CUST (
    ID INTEGER NOT NULL,
    NAME VARCHAR(50)
);
ALTER TABLE APP.CUST {alter_clause};
"""
        result = parse_ddl(ddl)
        table = result.table("APP.CUST")
        assert table is not None
        assert [c.name for c in table.columns] == ["ID", "NAME"]

    def test_alter_add_column_and_constraints_still_parsed(self) -> None:
        ddl = """\
CREATE TABLE APP.CUST (
    ID INTEGER NOT NULL
);
ALTER TABLE APP.CUST ADD RESTRICT ON DROP;
ALTER TABLE APP.CUST ADD EMAIL VARCHAR(100);
ALTER TABLE APP.CUST ADD COLUMN STATUS CHAR(1);
ALTER TABLE APP.CUST ADD CONSTRAINT PK_CUST PRIMARY KEY (ID);
ALTER TABLE APP.CUST ADD FOREIGN KEY (ID) REFERENCES APP.PARENT (ID);
ALTER TABLE APP.CUST ADD UNIQUE (EMAIL);
"""
        result = parse_ddl(ddl)
        table = result.table("APP.CUST")
        assert table is not None
        assert [c.name for c in table.columns] == ["ID", "EMAIL", "STATUS"]
        assert table.primary_key == ["ID"]
        assert len(table.foreign_keys) == 1
        assert table.unique_keys == [["EMAIL"]]


class TestBmsZeroSizeGuard:
    """Zero column width or row height in DFHMSD/DFHMDI must not raise ZeroDivisionError."""

    def test_dfhmsd_zero_width_with_linear_pos(self) -> None:
        bms = """\
MSET     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,SIZE=(24,0)
MAP1     DFHMDI
FLD1     DFHMDF POS=10,LENGTH=8
         DFHMSD TYPE=FINAL
"""
        result = parse_bms(bms)
        assert len(result.mapsets) == 1
        bms_map = result.mapsets[0].maps[0]
        assert bms_map.rows == 24
        assert bms_map.columns == 80
        assert bms_map.fields[0].row == 1
        assert bms_map.fields[0].column == 11

    def test_dfhmsd_zero_height_with_linear_pos(self) -> None:
        bms = """\
MSET     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,SIZE=(0,80)
MAP1     DFHMDI
FLD1     DFHMDF POS=10,LENGTH=8
         DFHMSD TYPE=FINAL
"""
        result = parse_bms(bms)
        bms_map = result.mapsets[0].maps[0]
        assert (bms_map.rows, bms_map.columns) == (24, 80)
        assert (bms_map.fields[0].row, bms_map.fields[0].column) == (1, 11)

    def test_position_helper_guards_zero_width(self) -> None:
        stmt = AsmStatement(
            line=3,
            name="FLD1",
            operation="DFHMDF",
            operand_text="POS=10,LENGTH=8",
            keywords={"POS": "10", "LENGTH": "8"},
        )
        assert _position(stmt, 0) == (None, None)
        assert _position(stmt, -1) == (None, None)


class TestCsdDsnameAbbreviationNormalization:
    """DSNA and DSNAM must normalize to DSNAME despite DSNAME01 in _ATTRIBUTE_NAMES."""

    @pytest.mark.parametrize("abbrev", ["DSNA", "DSNAM", "DSNAME"])
    def test_dsname_abbreviations_normalize(self, abbrev: str) -> None:
        deck = f"DEFINE FILE(CUSTFIL) GROUP(CUSTGRP) {abbrev}(PROD.CUST.KSDS)\n"
        result = parse_csd(deck)
        files = result.of_type("FILE")
        assert len(files) == 1
        assert files[0].attributes["DSNAME"] == "PROD.CUST.KSDS"

    def test_dsname01_still_kept_and_ambiguous_remote_unchanged(self) -> None:
        deck = (
            "DEFINE LIBRARY(APPLIB) GROUP(APPGRP) DSNAME01(PROD.LOADLIB)\n"
            "DEFINE TRANSACTION(TRN1) GROUP(APPGRP) REMOTE(SYS2)\n"
        )
        result = parse_csd(deck)
        libs = result.of_type("LIBRARY")
        assert libs[0].attributes["DSNAME01"] == "PROD.LOADLIB"
        txns = result.of_type("TRANSACTION")
        assert txns[0].attributes["REMOTE"] == "SYS2"
