"""Regression tests for confirmed defs (DDL, CSD, BMS) bugs fixed in audit pass."""

from __future__ import annotations

from lucille.defs import parse_bms, parse_csd, parse_ddl
from lucille.defs.bms import BmsField, BmsMap

# ---------------------------------------------------------------------------
# Bug 21: CREATE TABLE IN DATABASE <db> and later IN (...) predicates
# ---------------------------------------------------------------------------


def test_create_table_in_database_does_not_set_tablespace_to_database() -> None:
    """CREATE TABLE ... IN DATABASE MYDB must not record tablespace='DATABASE'."""
    ddl = parse_ddl(
        """\
CREATE TABLE APP.CUST (
    ID INT NOT NULL
) IN DATABASE MYDB;
"""
    )
    table = ddl.table("APP.CUST")
    assert table is not None
    assert table.tablespace is None


def test_create_table_later_in_predicate_does_not_clear_tablespace() -> None:
    """A later CHECK (... IN (...)) must not overwrite table.tablespace with None."""
    ddl = parse_ddl(
        """\
CREATE TABLE APP.ORD (
    ID INT NOT NULL
) IN MYDB.MYTS
  CHECK (ID IN (1, 2, 3));
"""
    )
    table = ddl.table("APP.ORD")
    assert table is not None
    assert table.tablespace == "MYDB.MYTS"


# ---------------------------------------------------------------------------
# Bug 22: CREATE UNIQUE WHERE NOT NULL INDEX
# ---------------------------------------------------------------------------


def test_create_unique_where_not_null_index() -> None:
    """CREATE UNIQUE WHERE NOT NULL INDEX is parsed as a unique index."""
    ddl = parse_ddl(
        """\
CREATE TABLE APP.EMP (
    EMPNO CHAR(6) NOT NULL,
    SSN   CHAR(9)
);
CREATE UNIQUE WHERE NOT NULL INDEX APP.IX_EMP_SSN
    ON APP.EMP (SSN ASC);
"""
    )
    assert len(ddl.indexes) == 1
    idx = ddl.indexes[0]
    assert idx["name"] == "APP.IX_EMP_SSN"
    assert idx["table"] == "APP.EMP"
    assert idx["columns"] == ["SSN"]
    assert idx["unique"] is True

    table = ddl.table("APP.EMP")
    assert table is not None
    assert len(table.indexes) == 1


# ---------------------------------------------------------------------------
# Bug 23: ALTER TABLE ... ADD stops at ',' and ALTER/DROP/RENAME/ADD
# ---------------------------------------------------------------------------


def test_alter_table_add_stops_at_commas_and_other_actions() -> None:
    """ALTER TABLE ADD must stop default/clause scanning at ',' and DROP/ALTER/RENAME."""
    ddl = parse_ddl(
        """\
CREATE TABLE APP.ACCT (
    ID INT NOT NULL
);
ALTER TABLE APP.ACCT
    ADD BAL DECIMAL(10, 2) NOT NULL DEFAULT 0.00
    DROP COLUMN OLD_COL
    ALTER COLUMN ID SET DATA TYPE BIGINT
    RENAME COLUMN X TO Y;
ALTER TABLE APP.ACCT
    ADD CODE CHAR(4) DEFAULT 'NONE',
    ADD FLAG CHAR(1) DEFAULT 'Y',
    DROP COLUMN TEMP_COL;
"""
    )
    table = ddl.table("APP.ACCT")
    assert table is not None
    bal = table.column("BAL")
    assert bal is not None
    assert bal.data_type == "DECIMAL(10, 2)"
    assert bal.default == "0.00"
    assert bal.nullable is False

    code = table.column("CODE")
    assert code is not None
    assert code.data_type == "CHAR(4)"
    assert code.default == "NONE"

    flag = table.column("FLAG")
    assert flag is not None
    assert flag.data_type == "CHAR(1)"
    assert flag.default == "Y"


# ---------------------------------------------------------------------------
# Bug 24: CSD APPEND LIST(L1) TO(L2)
# ---------------------------------------------------------------------------


def test_csd_append_list_to_list() -> None:
    """APPEND LIST(L1) TO(L2) appends L1's groups to L2 without duplicates."""
    csd = parse_csd(
        """\
ADD GROUP(G1) LIST(L1)
ADD GROUP(G2) LIST(L1)
ADD GROUP(G0) LIST(L2)
ADD GROUP(G1) LIST(L2)
APPEND LIST(L1) TO(L2)
APPEND LIST(L1) TO(L3)
APPEND LIST(L1) TO(L1)
"""
    )
    assert csd.lists["L1"] == ["G1", "G2"]
    assert csd.lists["L2"] == ["G0", "G1", "G2"]
    assert csd.lists["L3"] == ["G1", "G2"]


# ---------------------------------------------------------------------------
# Bug 25: BmsMap.title ignores / deprioritizes unpositioned constants
# ---------------------------------------------------------------------------


def test_bms_map_title_prefers_positioned_constants_over_unpositioned() -> None:
    """Unpositioned constants (row=None) must not beat positioned headings."""
    bms_map = BmsMap(
        name="CUSTMAP",
        rows=24,
        columns=80,
        line=1,
        fields=[
            BmsField(
                name=None,
                line=2,
                row=None,
                column=None,
                length=12,
                attributes=["ASKIP"],
                initial="UNPOSITIONED",
            ),
            BmsField(
                name=None,
                line=3,
                row=2,
                column=10,
                length=10,
                attributes=["ASKIP"],
                initial="SECOND ROW",
            ),
            BmsField(
                name=None,
                line=4,
                row=1,
                column=20,
                length=12,
                attributes=["ASKIP"],
                initial="MAIN HEADING",
            ),
        ],
    )
    assert bms_map.title == "MAIN HEADING"

    # Fallback when all constants are unpositioned
    unpos_only = BmsMap(
        name="ONLYUNPOS",
        rows=24,
        columns=80,
        line=1,
        fields=[
            BmsField(
                name=None,
                line=2,
                row=None,
                column=None,
                length=8,
                attributes=["ASKIP"],
                initial="FALLBACK",
            ),
        ],
    )
    assert unpos_only.title == "FALLBACK"

    # End-to-end via parse_bms
    parsed = parse_bms(
        """\
CUSTMS   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
CUSTM1   DFHMDI SIZE=(24,80)
         DFHMDF LENGTH=10,INITIAL='NO POS HERE'
         DFHMDF POS=(1,25),LENGTH=16,INITIAL='CUSTOMER INQUIRY'
         DFHMSD TYPE=FINAL
"""
    )
    assert parsed.mapsets[0].maps[0].title == "CUSTOMER INQUIRY"
