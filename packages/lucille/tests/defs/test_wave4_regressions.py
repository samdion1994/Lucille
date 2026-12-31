"""Wave-4 regression tests for lucille.defs DDL constraint lookahead and MFS DO/ENDDO."""

from __future__ import annotations

from lucille.defs import parse_ddl, parse_mfs
from lucille.defs.mfs_messages import parse_mfs_messages


def test_ddl_constraint_keywords_allowed_as_column_names() -> None:
    """Columns named CHECK/UNIQUE/PRIMARY/FOREIGN/CONSTRAINT parse as columns."""
    ddl = """\
CREATE TABLE PROD.ORDERS (
    ID INT PRIMARY KEY,
    CHECK CHAR(1) NOT NULL,
    UNIQUE SMALLINT,
    PRIMARY VARCHAR(20),
    FOREIGN INT,
    CONSTRAINT CHAR(8),
    CONSTRAINT PK_CHK CHECK (ID > 0),
    UNIQUE (CHECK),
    FOREIGN KEY (FOREIGN) REFERENCES PROD.REF (ID)
);
"""
    res = parse_ddl(ddl)
    assert res.warnings == []
    tbl = res.tables[0]
    assert [c.name for c in tbl.columns] == [
        "ID",
        "CHECK",
        "UNIQUE",
        "PRIMARY",
        "FOREIGN",
        "CONSTRAINT",
    ]
    assert tbl.primary_key == ["ID"]
    assert tbl.unique_keys == [["CHECK"]]
    assert len(tbl.foreign_keys) == 1
    assert tbl.foreign_keys[0]["columns"] == ["FOREIGN"]


def test_ddl_column_named_constraint_with_inline_primary_key() -> None:
    """A column named CONSTRAINT with inline PRIMARY KEY is not a table constraint."""
    ddl = """\
CREATE TABLE PROD.T1 (
    CONSTRAINT INT PRIMARY KEY,
    VAL VARCHAR(10)
);
"""
    res = parse_ddl(ddl)
    assert res.warnings == []
    tbl = res.tables[0]
    assert [c.name for c in tbl.columns] == ["CONSTRAINT", "VAL"]
    assert tbl.primary_key == ["CONSTRAINT"]


def test_mfs_do_enddo_expands_dflds_and_mflds() -> None:
    """MFS DO/ENDDO expands repeated DFLDs with row/col increments and MFLDs."""
    mfs = """\
FMT1     FMT
         DEV   TYPE=(3270,2),FEAT=IGNORE,SYSMSG=SYSMSG
         DIV   TYPE=INOUT
         DPAGE CURSOR=((5,10))
         DO    3,1,2
ROWFLD   DFLD  POS=(5,10),LTH=10,ATTR=(NUM,HI)
         ENDDO
SYSMSG   DFLD  POS=(24,2),LTH=78
         FMTEND
MSG1     MSG   TYPE=OUTPUT,SOR=(FMT1,IGNORE),NXT=MSG1I
         SEG
         DO    3
         MFLD  ROWFLD,LTH=10
         ENDDO
         MFLD  SYSMSG,LTH=78
         MSGEND
"""
    defs = parse_mfs(mfs)
    assert defs.warnings == []
    fields = defs.formats[0].pages[0].fields
    assert len(fields) == 4
    assert [f.name for f in fields] == ["ROWFLD01", "ROWFLD02", "ROWFLD03", "SYSMSG"]
    assert [(f.row, f.column) for f in fields[:3]] == [(5, 10), (6, 12), (7, 14)]

    msgs = parse_mfs_messages(mfs)
    assert msgs.warnings == []
    dev_fields = msgs.formats[0].fields
    assert [f.name for f in dev_fields] == [
        "ROWFLD01",
        "ROWFLD02",
        "ROWFLD03",
        "SYSMSG",
    ]
    seg = msgs.messages[0].segments[0]
    assert len(seg.fields) == 4
    assert [f.source for f in seg.fields] == [
        "ROWFLD01",
        "ROWFLD02",
        "ROWFLD03",
        "SYSMSG",
    ]
    assert seg.length == 108


def test_mfs_do_enddo_warnings_for_malformed_groups() -> None:
    """Unmatched DO, stray ENDDO, nested DO, and bad DO counts emit warnings."""
    mfs = """\
FMT1     FMT
         DEV   TYPE=(3270,2)
         DIV   TYPE=INOUT
         ENDDO
         DO    BAD
F1       DFLD  POS=(1,1),LTH=5
         ENDDO
         DO    2,1,0
F2       DFLD  POS=(2,1),LTH=5
         FMTEND
MSG1     MSG   TYPE=INPUT,SOR=(FMT1,IGNORE)
         SEG
         DO    2,SUFF=10
         MFLD  (F2,'DEF'),LTH=5
         ENDDO
         MSGEND
"""
    defs = parse_mfs(mfs)
    warn_texts = [w["message"] for w in defs.warnings]
    assert any("ENDDO without matching DO" in m for m in warn_texts)
    assert any("not supported" in m for m in warn_texts)
    assert any("DO without matching ENDDO" in m for m in warn_texts)

    msgs = parse_mfs_messages(mfs)
    seg = msgs.messages[0].segments[0]
    assert [(f.source, f.literal) for f in seg.fields] == [
        ("F210", "DEF"),
        ("F211", "DEF"),
    ]
