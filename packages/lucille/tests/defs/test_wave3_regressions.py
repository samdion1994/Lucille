"""Wave-3 regression tests for lucille.defs (CSD, MFS messages, DB2 DDL)."""

from __future__ import annotations

from lucille.defs import parse_csd, parse_ddl, parse_mfs_messages


def test_csd_rename_move_view_terminate_preceding_define() -> None:
    csd_src = """\
DEFINE PROGRAM(PGM1) GROUP(GRP1) LANGUAGE(COBOL)
RENAME PROGRAM(PGM2) GROUP(GRP2) AS(PGM3)
DEFINE TRANSACTION(TRN1) GROUP(GRP1) PROGRAM(PGM1)
VIEW TRANSACTION(TRN2) GROUP(GRP3)
MOVE PROGRAM(PGM1) GROUP(GRP1) TO(GRP4)
DISPLAY GROUP(GRP1)
"""
    csd = parse_csd(csd_src)
    pgm1 = csd.of_type("PROGRAM")[0]
    trn1 = csd.of_type("TRANSACTION")[0]
    assert pgm1.group == "GRP1"
    assert pgm1.attributes == {"LANGUAGE": "COBOL"}
    assert trn1.group == "GRP1"
    assert trn1.attributes == {"PROGRAM": "PGM1"}
    assert csd.ignored_statements == {"RENAME": 1, "VIEW": 1, "MOVE": 1, "DISPLAY": 1}
    assert any("RENAME" in w["message"] for w in csd.warnings)
    assert any("MOVE" in w["message"] for w in csd.warnings)


def test_mfs_messages_lowercase_hex_and_char_literals() -> None:
    mfs_src = """\
MYFMT    FMT
         DEV   TYPE=(3270,2)
         DIV   TYPE=INOUT
         DPAGE
F1       DFLD  POS=(1,1),LTH=5
         FMTEND
INM      MSG   TYPE=INPUT,SOR=(MYFMT,IGNORE)
         SEG
         MFLD  x'c1c2',LTH=2
         MFLD  c'abc',LTH=3
         MFLD  F1,LTH=5,FILL=x'40'
         MFLD  F1,LTH=5,FILL=c'0'
         MSGEND
"""
    msgs = parse_mfs_messages(mfs_src)
    fields = msgs.messages[0].segments[0].fields
    assert (fields[0].source, fields[0].literal) == (None, "AB")
    assert (fields[1].source, fields[1].literal) == (None, "abc")
    assert (fields[2].source, fields[2].fill) == ("F1", " ")
    assert (fields[3].source, fields[3].fill) == ("F1", "0")


def test_ddl_alter_table_column_named_add_no_phantom_columns() -> None:
    ddl_src = """\
CREATE TABLE APP.T2 (
    A INTEGER,
    ADD INTEGER
);
ALTER TABLE APP.T2 ALTER COLUMN ADD SET DATA TYPE BIGINT;
ALTER TABLE APP.T2 RENAME COLUMN ADD TO ADD_RENAMED;
ALTER TABLE APP.T2 DROP COLUMN ADD;
ALTER TABLE APP.T2 ALTER COLUMN ADD SET NOT NULL ADD COLUMN REAL_COL CHAR(4);
"""
    ddl = parse_ddl(ddl_src)
    t2 = ddl.table("APP.T2")
    assert t2 is not None
    assert [c.name for c in t2.columns] == ["A", "ADD", "REAL_COL"]


def test_ddl_alter_table_add_column_literally_named_add() -> None:
    ddl_src = """\
CREATE TABLE APP.T3 (A INTEGER);
ALTER TABLE APP.T3 ADD COLUMN ADD INTEGER;
"""
    ddl = parse_ddl(ddl_src)
    t3 = ddl.table("APP.T3")
    assert t3 is not None
    assert [c.name for c in t3.columns] == ["A", "ADD"]
