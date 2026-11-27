"""IMS DBD and PSB parsing."""

from pathlib import Path

from lucille.defs import detect_definition_kind, parse_dbd, parse_psb
from lucille.defs._asm import read_statements

# #154: a remark continued onto the next record (column 72 marked after an
# operand field that ended at a blank, with no trailing comma) is a remark, not
# more operands, so it must not be glued onto the last operand.


def _rec(text: str, cont: str = " ") -> str:
    return text.ljust(71)[:71] + cont


def test_dbd_segm_continued_remark_keeps_bytes_issue_154() -> None:
    source = "\n".join(
        [
            _rec("         DBD   NAME=CUSTDBD,ACCESS=HIDAM"),
            _rec("         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=40   the root", "X"),
            _rec("               next records hold remarks"),
            _rec("         FIELD NAME=(CUSTNO,SEQ,U),BYTES=8,START=1"),
        ]
    )
    database = parse_dbd(source).databases[0]
    segment = database.segments[0]
    assert segment.name == "CUSTOMER"
    assert segment.bytes == 40
    assert [f.name for f in segment.fields] == ["CUSTNO"]


# Definition detection, DDL views/defaults and PSB NAME= (#800, #801, #802).

# ---------------------------------------------------------------------------
# #802: PSB NAME=
# ---------------------------------------------------------------------------

_PSB = """         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G
         SENSEG NAME=CUSTOMER,PARENT=0
         PCB   TYPE=DB,NAME=ACCTDB,PROCOPT=A,PROCSEQ=ACCTX
         SENSEG NAME=ACCT
         PCB   TYPE=DB,PROCOPT=A
         PSBGEN LANG=COBOL,PSBNAME=PSB1
         END
"""


def test_db_pcb_name_keyword_is_the_dbd_name() -> None:
    report = parse_psb(_PSB).to_dict()
    psb = report["psbs"][0]
    assert psb["databases"] == ["ACCTDB", "CUSTDB"]
    assert [p["dbdname"] for p in psb["pcbs"]] == ["CUSTDB", "ACCTDB", None]
    assert [p["procseq"] for p in psb["pcbs"]] == [None, "ACCTX", None]
    assert report["warnings"] == [
        {"line": 5, "message": "TYPE=DB PCB without a DBD name"}
    ]


# ---------------------------------------------------------------------------
# Full DBDGEN keyword sets: logical relationships, secondary indexes, logical DBDs
# ---------------------------------------------------------------------------

IMS = Path(__file__).parents[1] / "samples" / "ims"


def _ims(name: str) -> str:
    return (IMS / name).read_text(encoding="utf-8")


def test_dbd_logical_child_parent_pointer_and_rules() -> None:
    report = parse_dbd(_ims("ORDDB.dbd"))
    assert report.warnings == [] and report.ignored_statements == {}
    db = report.databases[0]
    assert (db.organization, db.is_logical, db.is_index) == ("HIDAM", False, False)
    order, item = db.segments
    assert order.pointer == "TWINBWD" and order.level == 1
    assert item.parent == "ORDER" and item.parent_pointer == "SNGL"
    assert item.logical_parent == {
        "segment": "PART",
        "pointer": "VIRTUAL",
        "database": "PARTDB",
    }
    assert item.rules == "LLV,LAST" and item.level == 2
    assert item.keywords["PARENT"] == "((ORDER,SNGL),(PART,VIRTUAL,PARTDB))"
    assert [lc["database"] for lc in order.lchildren] == ["ORDIX", "ORDCUSX"]
    assert order.xdfields[0]["search_fields"] == ["CUSTNO"]
    assert [s.name for s in db.path("ITEM")] == ["ORDER", "ITEM"]
    assert db.path("NOPE") == []


def test_continued_comment_is_not_a_statement() -> None:
    # ORDDB.dbd has a '*' comment marked in column 72 whose next record
    # (columns 1-15 blank) continues the comment.
    report = parse_dbd(_ims("ORDDB.dbd"))
    assert "CONCATENATED" not in report.ignored_statements
    source = "\n".join(
        [
            _rec("* A COMMENT THAT GOES ON TO COLUMN 71".ljust(70, ".") + "-", "X"),
            _rec("               BYTES=99 STILL THE COMMENT"),
            "         DBD   NAME=D,ACCESS=HDAM",
        ]
    )
    statements = read_statements(source)
    assert [s.operation for s in statements] == ["DBD"]


def test_dbd_randomizer_pairing_and_source() -> None:
    db = parse_dbd(_ims("PARTDB.dbd")).databases[0]
    assert db.randomizer == {
        "module": "DFSHDC40",
        "anchors": 2,
        "rbn": 100,
        "bytes": 800,
    }
    assert db.dataset_groups[0].keywords["BLOCK"] == "4096"
    part, pairing = db.segments
    assert part.lchildren[0]["pair"] == "PARTITEM"
    assert part.lchildren[0]["pointer"] == "DBLE"
    assert pairing.sources == [{"segment": "ITEM", "mode": "DATA", "database": "ORDDB"}]
    assert pairing.source == ["ITEM", "DATA", "ORDDB"]


def test_logical_dbd_concatenated_segment() -> None:
    db = parse_dbd(_ims("ORDLDB.dbd")).databases[0]
    assert db.is_logical and db.dataset_groups[0].logical
    assert db.datasets == []
    assert db.segments[1].sources == [
        {"segment": "ITEM", "mode": "DATA", "database": "ORDDB"},
        {"segment": "PART", "mode": "DATA", "database": "PARTDB"},
    ]
    assert db.to_dict()["organization"] == "LOGICAL"


def test_index_dbd_and_lchild_index() -> None:
    db = parse_dbd(_ims("ORDCUSX.dbd")).databases[0]
    assert db.is_index and db.access == ["INDEX", "VSAM", "PROT"]
    lchild = db.segments[0].lchildren[0]
    assert (lchild["segment"], lchild["database"], lchild["index"]) == (
        "ORDER",
        "ORDDB",
        "XCUST",
    )
    assert db.segments[0].key_field is not None
    assert db.segments[0].fields[0].unique is False


def test_dbd_system_fields_and_xdfld_keywords() -> None:
    source = "\n".join(
        [
            "         DBD   ACCESS=HDAM,NAME=EMPDB",
            "         SEGM  NAME=EMP,PARENT=0,BYTES=(100,20),TYPE=DIR,COMPRTN=(CMP1,DATA)",
            "         FIELD NAME=(EMPNO,SEQ,U),BYTES=6,START=1,EXTERNALNAME=EMP_NO",
            "         FIELD NAME=DEPT,BYTES=4,START=7",
            "         FIELD NAME=/SX1",
            "         FIELD NAME=/CK1,BYTES=6,START=1",
            "         XDFLD NAME=XDEPT,SEGMENT=EMP,SRCH=DEPT,SUBSEQ=/SX1,DDATA=EMPNO,"
            "NULLVAL=BLANK,CONST=C'A',EXTRTN=SPARSE1",
            "         DFSMARSH ENCODING=CP037",
            "         DBDGEN",
        ]
    )
    report = parse_dbd(source)
    assert report.warnings == []
    assert report.ignored_statements == {"DFSMARSH": 1}
    emp = report.databases[0].segments[0]
    assert (emp.bytes, emp.min_bytes, emp.segment_type, emp.compression) == (
        100,
        20,
        "DIR",
        "CMP1",
    )
    assert [f.system for f in emp.fields] == [None, None, "SX", "CK"]
    assert emp.fields[0].keywords["EXTERNALNAME"] == "EMP_NO"
    xd = emp.xdfields[0]
    assert xd["segment"] == "EMP" and xd["subsequence_fields"] == ["/SX1"]
    assert xd["data_fields"] == ["EMPNO"] and xd["null_value"] == "BLANK"
    assert xd["constant"] == "C'A'" and xd["exit_routine"] == "SPARSE1"


def test_dbd_structure_warnings() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=D,ACCESS=HDAM",
            "         SEGM  NAME=A,PARENT=0",
            "         FIELD NAME=(K1,SEQ,U),BYTES=2,START=1",
            "         FIELD NAME=(K2,SEQ,U),BYTES=2,START=3",
            "         XDFLD NAME=X1,SRCH=NOFLD",
            "         XDFLD NAME=X2,SEGMENT=NOSEG,SRCH=K1",
            "         SEGM  NAME=B,PARENT=GHOST",
            "         SEGM  NAME=A,PARENT=0",
        ]
    )
    messages = [w["message"] for w in parse_dbd(source).warnings]
    assert messages == [
        "FIELD K2: segment A already has the sequence field K1",
        "SEGM B: PARENT=GHOST is not an earlier SEGM",
        "SEGM A is defined twice in DBD D",
        "XDFLD X1: search field NOFLD is not a FIELD of segment A",
        "XDFLD X2: SEGMENT=NOSEG is not a segment of DBD D",
    ]


def test_xdfld_source_segment_defined_after_the_target() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=D,ACCESS=HIDAM",
            "         SEGM  NAME=ROOT,PARENT=0",
            "         XDFLD NAME=XDEP,SEGMENT=DEP,SRCH=DEPF",
            "         SEGM  NAME=DEP,PARENT=ROOT",
            "         FIELD NAME=DEPF,BYTES=2,START=1",
        ]
    )
    assert parse_dbd(source).warnings == []


# ---------------------------------------------------------------------------
# Full PSBGEN keyword sets: SENFLD, VIRFLD, PSBGEN options
# ---------------------------------------------------------------------------


def test_psb_field_sensitivity_and_options() -> None:
    report = parse_psb(_ims("ORDPSB.psb"))
    assert report.warnings == [] and report.ignored_statements == {}
    (psb,) = report.psbs
    assert psb.keywords["MAXQ"] == "2" and psb.keywords["IOASIZE"] == "2048"
    alt, ordpcb, cusx, logical = psb.pcbs
    assert alt.lterm == "PRINTER1" and alt.keywords["EXPRESS"] == "YES"
    assert ordpcb.pos == "S" and ordpcb.label == "ORDPCB"
    order = ordpcb.sensitive_segments[0]
    assert [(f.name, f.start, f.replace) for f in order.fields] == [
        ("ORDNO", 1, False),
        ("CUSTNO", 9, True),
    ]
    (virtual,) = order.virtual_fields
    assert (virtual.name, virtual.bytes, virtual.type, virtual.value) == (
        "STATUS",
        1,
        "C",
        "C'N'",
    )
    assert cusx.procseq == "ORDCUSX"
    assert cusx.sensitive_segments[0].indices == ["ORDCUSX"]
    assert logical.listed is False
    data = ordpcb.to_dict()
    assert data["sensitive_segments"][0]["fields"][0]["name"] == "ORDNO"


def test_psb_structure_warnings() -> None:
    source = "\n".join(
        [
            "         SENFLD NAME=EARLY",
            "         PCB   TYPE=TP,NAME=DEST",
            "         SENSEG NAME=TPSEG,PARENT=0",
            "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=4,LIST=N",
            "         VIRFLD NAME=NOSEG",
            "         SENSEG NAME=A,PARENT=0",
            "         SENSEG NAME=B,PARENT=GHOST",
            "         SENSEG NAME=C,PARENT=0",
            "         SENSEG NAME=A,PARENT=0",
            "         PSBGEN PSBNAME=P,CMPAT=Y",
        ]
    )
    report = parse_psb(source)
    assert [w["message"] for w in report.warnings] == [
        "SENFLD outside a SENSEG",
        "SENSEG TPSEG under a TYPE=TP PCB",
        "VIRFLD outside a SENSEG",
        "SENSEG B: PARENT=GHOST is not an earlier SENSEG of the PCB",
        "SENSEG C: a second root SENSEG in the PCB",
        "SENSEG A: a second root SENSEG in the PCB",
        "SENSEG A appears twice in the PCB",
    ]
    assert report.psbs[0].cmpat is True
    assert report.psbs[0].pcbs[1].listed is False


def test_psb_ignored_statements() -> None:
    source = "         PCB   TYPE=DB,DBDNAME=D\n         MYMACRO X\n         END\n"
    assert parse_psb(source).ignored_statements == {"MYMACRO": 1}


def test_boxed_comment_does_not_swallow_the_next_statement() -> None:
    # '*' closing a box in column 72 after blanks is not a continuation mark.
    source = "\n".join(
        [
            "*  ORDER DB".ljust(71) + "*",
            " " * 15 + "DBD   NAME=X,ACCESS=HDAM",
            " " * 15 + "SEGM  NAME=R,PARENT=0",
        ]
    )
    assert [d.name for d in parse_dbd(source).databases] == ["X"]


def test_comment_banner_to_column_80_does_not_swallow_the_next_statement() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=ORDDB,ACCESS=HDAM",
            "*" * 80,
            "\t\tSEGM  NAME=ORDER,PARENT=0",
            "*" + "-" * 79,
            "               FIELD NAME=(ORDKEY,SEQ,U),BYTES=8,START=1",
        ]
    )
    report = parse_dbd(source)
    assert report.warnings == []
    (segment,) = report.databases[0].segments
    assert segment.name == "ORDER" and segment.key == "ORDKEY"


def test_logical_parent_with_the_pointer_word_left_out() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=ORDDB,ACCESS=HIDAM",
            "         SEGM  NAME=ORDER,PARENT=0",
            "         SEGM  NAME=ITEM,PARENT=((ORDER,SNGL),(PART,,PARTDB))",
        ]
    )
    item = parse_dbd(source).databases[0].segments[1]
    assert item.logical_parent == {
        "segment": "PART",
        "pointer": None,
        "database": "PARTDB",
    }


def test_unclosed_list_does_not_swallow_the_next_statement() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=X,ACCESS=HIDAM",
            "         SEGM  NAME=A,PARENT=0,BYTES=(10,",
            "         SEGM  NAME=B,PARENT=A,BYTES=5",
        ]
    )
    assert [s.name for s in parse_dbd(source).databases[0].segments] == ["A", "B"]


def test_long_prose_comment_does_not_swallow_the_next_statement() -> None:
    source = "\n".join(
        [
            "               DBD   NAME=CUSTDB,ACCESS=HIDAM",
            "* This DBD defines the customer database used by the online orders "
            "entry programs",
            "               SEGM  NAME=CUST,PARENT=0,BYTES=100",
            "               FIELD NAME=(CUSTNO,SEQ,U),BYTES=8,START=1",
        ]
    )
    report = parse_dbd(source)
    assert report.warnings == []
    assert report.databases[0].segments[0].key == "CUSTNO"


def test_short_continued_comment() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=D,ACCESS=HDAM",
            _rec("* THIS COMMENT CONTINUES", "X"),
            _rec("               ORDER IS THE ROOT SEGMENT"),
            "         SEGM  NAME=ORDER,PARENT=0",
        ]
    )
    report = parse_dbd(source)
    assert report.warnings == [] and report.ignored_statements == {}
    assert [s.name for s in report.databases[0].segments] == ["ORDER"]


def test_comment_to_column_72_keeps_the_next_statement() -> None:
    source = "\n".join(
        ["*" + "ABCDEFG" * 10 + "A", "               SEGM  NAME=A,PARENT=0,BYTES=10"]
    )
    assert len(source.splitlines()[0]) == 72
    assert [s.operation for s in read_statements(source)] == ["SEGM"]


def test_nameless_statements_do_not_adopt_what_follows() -> None:
    dbd = "\n".join(
        [
            "         DBD   NAME=DB1,ACCESS=HDAM",
            "         SEGM  NAME=ROOT,PARENT=0",
            "         DBD   ACCESS=INDEX",
            "         SEGM  NAME=ROOT,PARENT=0",
            "         FIELD NAME=F",
        ]
    )
    report = parse_dbd(dbd)
    assert [s.name for s in report.databases[0].segments] == ["ROOT"]
    assert [w["message"] for w in report.warnings] == [
        "DBD without NAME=",
        "SEGM after a DBD without NAME=",
        "FIELD outside a SEGM",
    ]
    psb = "\n".join(
        [
            "         PCB   TYPE=DB,DBDNAME=DB1",
            "         SENSEG NAME=ROOT,PARENT=0",
            "         SENSEG PARENT=ROOT",
            "         SENFLD NAME=C1",
        ]
    )
    report_psb = parse_psb(psb)
    assert report_psb.psbs[0].pcbs[0].sensitive_segments[0].fields == []
    assert [w["message"] for w in report_psb.warnings][:2] == [
        "SENSEG without NAME=",
        "SENFLD outside a SENSEG",
    ]


def test_statement_without_keyword_after_a_marked_comment() -> None:
    source = "\n".join(
        [
            "         DBD   NAME=L,ACCESS=LOGICAL",
            "*" + "COMMENTS" * 8 + "ABCDEFS",
            "               DATASET LOGICAL",
            _rec("* NOTE CONTINUED BELOW".ljust(70, ".") + "-", "X"),
            "               DBA NOTE=OLD SEGMENT REMOVED",
        ]
    )
    report = parse_dbd(source)
    assert report.databases[0].dataset_groups[0].logical
    assert report.ignored_statements == {}


def test_lower_case_statement_after_a_marked_comment_is_kept() -> None:
    marked = "*  DATABASE DEFINITION".ljust(71) + "X"
    source = "\n".join(
        [
            "ORDDB    dbd   name=d1",
            marked,
            "               segm  name=root,parent=0,bytes=10",
            "         dbdgen",
        ]
    )
    ops = [s.operation for s in read_statements(source)]
    assert ops == ["DBD", "SEGM", "DBDGEN"]


def test_gsam_dbd_with_lower_case_first_operand_is_detected() -> None:
    source = "G1       DBD   name=G1,ACCESS=GSAM\n         DBDGEN\n"
    assert detect_definition_kind(source) == "DBD"
