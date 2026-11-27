"""ACBGEN control statements and the IMS cross-check (link_ims)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.defs import (
    AcbDefinitions,
    detect_definition_kind,
    link_ims,
    parse_acb,
    parse_dbd,
    parse_definitions,
    parse_psb,
)

IMS = Path(__file__).parents[1] / "samples" / "ims"


def _ims(name: str) -> str:
    return (IMS / name).read_text(encoding="utf-8")


def _members() -> list:
    return [
        (path.name, parse_definitions(path.read_text(encoding="utf-8")))
        for path in sorted(IMS.iterdir())
    ]


# ---------------------------------------------------------------------------
# ACBGEN
# ---------------------------------------------------------------------------


def test_acbgen_statements() -> None:
    report = parse_acb(_ims("ACBGEN.acb"))
    assert report.warnings == []
    assert [(s.action, s.psbs, s.dbds, s.bldpsb) for s in report.statements] == [
        ("BUILD", ["ORDPSB"], [], True),
        # continued from column 72 onto column 16, after a remark
        ("BUILD", [], ["PARTDB", "ORDDB"], True),
        # coded from column 1
        ("BUILD", [], ["ORDCUSX"], False),
        ("DELETE", ["OLDPSB"], [], True),
    ]
    data = report.to_dict()
    assert data["kind"] == "ACB"
    assert data["build_psbs"] == ["ORDPSB"]
    assert data["build_dbds"] == ["PARTDB", "ORDDB", "ORDCUSX"]
    assert data["delete_psbs"] == ["OLDPSB"] and data["delete_dbds"] == []
    assert data["build_all_psbs"] is False


def test_acbgen_inside_a_job_and_build_all() -> None:
    job = "\n".join(
        [
            "//ACBGEN   JOB (ACCT),CLASS=A",
            "//STEP1    EXEC ACBGEN,SOUT=*",
            "//SYSIN    DD *",
            "  BUILD PSB=ALL",
            "  build dbd=(custdb)",
            "/*",
        ]
    )
    report = parse_acb(job)
    assert report.warnings == [] and report.ignored_statements == {}
    first, second = report.statements
    assert first.all_psbs and first.psbs == [] and first.line == 4
    assert second.dbds == ["CUSTDB"]
    assert report.to_dict()["build_all_psbs"] is True
    # A job is JCL to the detector; only parse_acb (or --kind acb) reads it.
    assert detect_definition_kind(job) is None


def test_acbgen_warnings() -> None:
    report = parse_acb(" BUILD\n DELETE PSB=X,FOO=1\n REBUILD PSB=Y\n")
    assert [w["message"] for w in report.warnings] == [
        "BUILD without PSB= or DBD=",
        "DELETE: unknown operand(s) FOO",
    ]
    assert report.ignored_statements == {"REBUILD": 1}


def test_acbgen_detection() -> None:
    assert detect_definition_kind(_ims("ACBGEN.acb")) == "ACB"
    assert isinstance(parse_definitions(_ims("ACBGEN.acb")), AcbDefinitions)
    assert parse_definitions(" BUILD PSB=X", "ACB") is not None


def test_dbd_detected_when_name_is_not_first() -> None:
    source = "         DBD   ACCESS=HDAM,NAME=D\n         SEGM  NAME=S,PARENT=0\n"
    assert detect_definition_kind(source) == "DBD"


# ---------------------------------------------------------------------------
# link_ims
# ---------------------------------------------------------------------------


def test_sample_application_links_cleanly() -> None:
    links = link_ims(_members())
    assert links.findings == []
    assert links.databases_of("ORDPSB") == [
        "ORDCUSX",
        "ORDDB",
        "ORDIX",
        "ORDLDB",
        "PARTDB",
    ]
    assert links.psbs_using("partdb") == ["ORDPSB"]
    assert links.databases_of("NOPE") == []
    data = links.to_dict()
    assert data["summary"] == {"error": 0, "warning": 0, "info": 0}
    by_name = {d["name"]: d for d in data["databases"]}
    assert by_name["ORDLDB"]["references"] == ["ORDDB", "PARTDB"]
    assert by_name["ORDDB"]["source_file"] == "ORDDB.dbd"
    builds = {(a["line"]): a for a in data["acb"]}
    assert builds[3]["rebuilds_psbs"] == ["ORDPSB"]
    # BLDPSB=NO: the index is rebuilt alone.
    assert builds[5]["rebuilds_psbs"] == []
    assert "rebuilds_psbs" not in builds[6]


def _codes(*sources: str) -> list[tuple[str, str]]:
    members = [parse_definitions(s) for s in sources]
    return [(f.severity, f.code) for f in link_ims(members).findings]


_DBD = """\
         DBD   NAME=D,ACCESS=HIDAM
         SEGM  NAME=ROOT,PARENT=0
         FIELD NAME=(RK,SEQ,U),BYTES=10,START=1
         SEGM  NAME=KID,PARENT=ROOT
         FIELD NAME=(KK,SEQ,U),BYTES=5,START=1
         FIELD NAME=AMT,BYTES=5,START=6
         SEGM  NAME=OTHER,PARENT=ROOT
         DBDGEN
"""


def _psb(body: str) -> str:
    return body + "         PSBGEN PSBNAME=P,LANG=COBOL\n"


def test_pcb_checks_against_the_dbd() -> None:
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=10\n"
        "         SENSEG NAME=ROOT,PARENT=0\n"
        "         SENSEG NAME=OTHER,PARENT=ROOT\n"
        "         SENSEG NAME=KID,PARENT=ROOT\n"
        "         SENFLD NAME=NOPE,START=1\n"
        "         SENSEG NAME=GONE,PARENT=ROOT\n"
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=10\n"
        "         SENSEG NAME=ROOT,PARENT=0\n"
        "         SENSEG NAME=KID,PARENT=0\n"
        "         PCB   TYPE=GSAM,DBDNAME=D,PROCOPT=LS\n"
        "         PCB   TYPE=DB,DBDNAME=MISSING,PROCOPT=G\n"
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G\n"
        "         SENSEG NAME=ROOT,PARENT=0\n"
    )
    findings = link_ims([parse_dbd(_DBD), parse_psb(psb)]).findings
    assert [(f.severity, f.code, f.line) for f in findings] == [
        ("error", "senseg-order", 4),
        ("error", "field-not-in-segment", 5),
        ("error", "segment-not-in-dbd", 6),
        ("error", "keylen-too-short", 1),
        ("error", "senseg-parent-mismatch", 9),
        ("error", "keylen-too-short", 7),
        ("error", "pcb-type-mismatch", 10),
        ("warning", "dbd-not-found", 11),
        ("warning", "keylen-missing", 12),
    ]
    assert findings[0].message == (
        "PSB P: SENSEG KID comes after SENSEG OTHER, but precedes it in DBD D; "
        "SENSEGs follow the DBD's hierarchic order"
    )
    assert findings[3].message.endswith("of D is 15 bytes")
    assert findings[8].message.endswith("(the sensitive segments need 10)")
    assert all(f.psb == "P" and f.source_file is None for f in findings)


_INDEX = """\
         DBD   NAME=DX,ACCESS=(INDEX,VSAM)
         SEGM  NAME=XSEG,PARENT=0,BYTES=5
         FIELD NAME=(XK,SEQ,M),BYTES=5,START=1
         LCHILD NAME=(ROOT,D),INDEX=XAMT
"""


def test_procseq_checks() -> None:
    other = _INDEX.replace("DX", "DY").replace("(ROOT,D)", "(ROOT,ELSEWHERE)")
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=1,PROCSEQ=DX\n"
        "         SENSEG NAME=KID,PARENT=0\n"
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,PROCSEQ=D\n"
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,PROCSEQ=DY\n"
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,PROCSEQ=NOIDX\n"
    )
    findings = link_ims(
        [parse_dbd(_DBD), parse_dbd(_INDEX), parse_dbd(other), parse_psb(psb)]
    ).findings
    assert [(f.code, f.line) for f in findings] == [
        # the index DBD's LCHILD INDEX= names no XDFLD or FIELD of D's ROOT
        ("xdfld-not-found", 4),
        ("dbd-not-found", 4),
        ("procseq-not-an-index", 3),
        ("procseq-index-mismatch", 4),
        ("dbd-not-found", 5),
    ]
    # Through PROCSEQ the index target is the root: no parent or KEYLEN claim.
    assert findings[3].message == "PSB P: PROCSEQ=DY indexes ELSEWHERE, not DBD D"


def test_dbd_cross_references() -> None:
    logical = """\
         DBD   NAME=L,ACCESS=LOGICAL
         DATASET LOGICAL
         SEGM  NAME=LR,PARENT=0,SOURCE=((ROOT,DATA,D))
         SEGM  NAME=LK,PARENT=LR,SOURCE=((NOSEG,DATA,D),(X,KEY,GONE))
"""
    physical = """\
         DBD   NAME=P2,ACCESS=HDAM
         SEGM  NAME=R,PARENT=0
         SEGM  NAME=C,PARENT=((R,SNGL),(MISSING,PHYSICAL,D))
         LCHILD NAME=(SELF,P2)
"""
    findings = link_ims(
        [("d.dbd", parse_dbd(_DBD)), ("l.dbd", parse_dbd(logical)), parse_dbd(physical)]
    ).findings
    assert [(f.severity, f.code, f.dbd, f.source_file) for f in findings] == [
        ("error", "segment-not-in-dbd", "L", "l.dbd"),
        ("warning", "dbd-not-found", "L", "l.dbd"),
        ("error", "segment-not-in-dbd", "P2", None),
        ("error", "segment-not-in-dbd", "P2", None),
    ]


def test_hidam_primary_index_names_the_sequence_field() -> None:
    primary = _INDEX.replace("INDEX=XAMT", "INDEX=RK")
    assert link_ims([parse_dbd(_DBD), parse_dbd(primary)]).findings == []


def test_logical_pcb_skips_field_and_keylen_checks() -> None:
    logical = "\n".join(
        [
            "         DBD   NAME=L,ACCESS=LOGICAL",
            "         SEGM  NAME=LR,PARENT=0,SOURCE=((ROOT,DATA,D))",
            "         SEGM  NAME=LK,PARENT=LR,SOURCE=((KID,DATA,D))",
        ]
    )
    index = _INDEX.replace("INDEX=XAMT", "INDEX=XR")
    physical = _DBD.replace(
        "         SEGM  NAME=KID",
        "         XDFLD NAME=XR,SRCH=RK\n         SEGM  NAME=KID",
    )
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=L,PROCOPT=G,PROCSEQ=DX\n"
        "         SENSEG NAME=LR,PARENT=0\n"
        "         SENFLD NAME=ANY,START=1\n"
    )
    members = [
        parse_dbd(physical),
        parse_dbd(logical),
        parse_dbd(index),
        parse_psb(psb),
    ]
    # PROCSEQ through an index of the physical DBD behind the logical one is fine.
    assert link_ims(members).findings == []


def test_duplicates_acb_checks_and_bad_member() -> None:
    gsam = "         DBD   NAME=G,ACCESS=GSAM\n         DATASET DD1=IN,RECFM=FB\n"
    psb = _psb("         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=15\n")
    acb = parse_acb(" BUILD PSB=(P,NOPSB)\n BUILD DBD=(G,NODBD)\n DELETE DBD=(D)\n")
    links = link_ims(
        [
            ("a.dbd", parse_dbd(_DBD)),
            ("b.dbd", parse_dbd(_DBD)),
            parse_dbd(gsam),
            parse_psb(psb),
            parse_psb(psb),
            acb,
        ]
    )
    assert [(f.code, f.message) for f in links.findings] == [
        (
            "duplicate-dbd",
            "DBD D is defined again (first in a.dbd); the first one is used",
        ),
        (
            "duplicate-psb",
            "PSB P is defined again (first in an earlier member); the first one "
            "is used",
        ),
        ("psb-not-found", "ACBGEN BUILD PSB=NOPSB: no such PSB among the members"),
        ("acb-gsam", "ACBGEN BUILD DBD=G: ACBs cannot be prebuilt for a GSAM DBD"),
        ("dbd-not-found", "ACBGEN BUILD DBD=NODBD: no such DBD among the members"),
    ]
    assert links.acb[0]["needs_dbds"] == ["D"]
    with pytest.raises(TypeError, match="not an IMS report"):
        link_ims([object()])  # type: ignore[list-item]


# -- review follow-ups ----------------------------------------------------------


def _card(text: str, mark: str = " ") -> str:
    return text.ljust(71)[:71] + mark


def test_acbgen_column_one_statement_keeps_its_continuation() -> None:
    source = "\n".join(
        [
            _card("BUILD DBD=(PARTDB,", "X"),
            _card("               ORDDB),BLDPSB=NO") + "00000020",
        ]
    )
    report = parse_acb(source)
    assert report.ignored_statements == {}
    (stmt,) = report.statements
    assert (stmt.dbds, stmt.bldpsb) == (["PARTDB", "ORDDB"], False)


def test_procseqd_pcb_is_not_measured_against_the_dedb_root() -> None:
    dedb = """\
         DBD   NAME=DE,ACCESS=DEDB,RMNAME=DBFHDC44
         AREA  DD1=AREA1,SIZE=4096
         SEGM  NAME=R,PARENT=0,BYTES=20,TYPE=DIR
         FIELD NAME=(RK,SEQ,U),BYTES=20,START=1
         SEGM  NAME=C,PARENT=R,BYTES=10
"""
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=DE,PROCOPT=G,KEYLEN=4,PROCSEQD=DXI\n"
        "         SENSEG NAME=C,PARENT=0\n"
    )
    findings = link_ims([parse_dbd(dedb), parse_psb(psb)]).findings
    assert [(f.code, f.message) for f in findings] == [
        ("dbd-not-found", "PSB P: PROCSEQD=DXI is not among the members")
    ]
    db = parse_dbd(dedb).databases[0]
    assert db.randomizer == {
        "module": "DBFHDC44",
        "anchors": None,
        "rbn": None,
        "bytes": None,
    }
    assert db.datasets == ["AREA1"] and db.dataset_groups[0].statement == "AREA"


def test_pcbs_without_psbgen_are_still_checked() -> None:
    psb = "         PCB   TYPE=DB,DBDNAME=NOPE,PROCOPT=G\n         SENSEG NAME=X\n"
    findings = link_ims([("p.psb", parse_psb(psb))]).findings
    assert [(f.code, f.psb, f.source_file) for f in findings] == [
        ("dbd-not-found", "(no PSBGEN)", "p.psb")
    ]


def test_index_lchild_without_a_database_is_not_a_mismatch() -> None:
    index = (
        "         DBD   NAME=DX,ACCESS=INDEX\n         SEGM  NAME=XS\n"
        "         LCHILD NAME=ROOT,INDEX=RK\n"
    )
    psb = _psb("         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,PROCSEQ=DX\n")
    findings = link_ims([parse_dbd(_DBD), parse_dbd(index), parse_psb(psb)]).findings
    # The LCHILD itself is reported (no DBD name: it is read as DX's own
    # segment); the PCB gets no empty "indexes , not DBD D" mismatch.
    assert [(f.code, f.dbd) for f in findings] == [("segment-not-in-dbd", "DX")]


def test_senseg_order_uses_the_first_definition_of_a_segment() -> None:
    dbd = "\n".join(
        [
            "         DBD   NAME=D,ACCESS=HDAM",
            "         SEGM  NAME=A,PARENT=0",
            "         SEGM  NAME=B,PARENT=A",
            "         SEGM  NAME=C,PARENT=A",
            "         SEGM  NAME=B,PARENT=A",
        ]
    )
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=1\n"
        "         SENSEG NAME=A,PARENT=0\n"
        "         SENSEG NAME=B,PARENT=A\n"
        "         SENSEG NAME=C,PARENT=A\n"
    )
    assert link_ims([parse_dbd(dbd), parse_psb(psb)]).findings == []


def test_pcb_without_sensegs_makes_no_keylen_claim() -> None:
    psb = _psb("         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G\n")
    assert link_ims([parse_dbd(_DBD), parse_psb(psb)]).findings == []


def test_closures_are_computed_once() -> None:
    links = link_ims(_members())
    first = links.databases_of("ORDPSB")
    first.append("CHANGED")  # a copy: the memo is not exposed
    assert links.databases_of("ORDPSB") == first[:-1]
    assert links.psbs_using("ORDIX") == ["ORDPSB"]
    assert links.psbs_using("NOPE") == []


def test_acbgen_list_continued_without_a_mark() -> None:
    report = parse_acb(" BUILD PSB=(PSB1,PSB2,\n               PSB3)\n BUILD PSB=X\n")
    assert report.warnings == [] and report.ignored_statements == {}
    assert [s.psbs for s in report.statements] == [["PSB1", "PSB2", "PSB3"], ["X"]]


def test_acbgen_all_with_other_names_and_odd_names() -> None:
    report = parse_acb(" BUILD PSB=(ALL,EXTRA)\n BUILD DBD=(A,B\n")
    assert report.statements[0].all_psbs
    assert [w["message"] for w in report.warnings] == [
        "BUILD PSB=ALL with other names: they are ignored",
        "BUILD: (A,B is not a member name (an operand list continued without a "
        "column-72 mark?)",
    ]


def test_refresh_forgets_the_memo() -> None:
    links = link_ims(_members())
    assert links.psbs_using("ORDDB") == ["ORDPSB"]
    del links.psbs["ORDPSB"]
    assert links.psbs_using("ORDDB") == ["ORDPSB"]  # memo
    links.refresh()
    assert links.psbs_using("ORDDB") == []


def test_xdfld_not_found_names_the_dbd_searched() -> None:
    index = "\n".join(
        [
            "         DBD   NAME=DX,ACCESS=INDEX",
            "         SEGM  NAME=ORDER,PARENT=0",
            "         LCHILD NAME=ORDER,INDEX=XBAD",
        ]
    )
    (finding,) = link_ims([parse_dbd(index)]).findings
    assert finding.message.endswith(
        "segment ORDER of DBD DX has no XDFLD XBAD, and XBAD is not the root "
        "sequence field of a HIDAM database this INDEX DBD can be the primary "
        "index of"
    )


def _index_over(
    field_cards: list[str],
    index_name: str,
    access: str = "HIDAM",
    index_access: str = "INDEX",
) -> list[str]:
    return [
        f"         DBD   NAME=ORDDB,ACCESS={access}",
        "         SEGM  NAME=ORDER,PARENT=0,BYTES=40",
        *field_cards,
        f"         DBD   NAME=DX,ACCESS={index_access}",
        "         SEGM  NAME=XSEG,PARENT=0,BYTES=10",
        f"         LCHILD NAME=(ORDER,ORDDB),INDEX={index_name}",
    ]


def test_lchild_index_naming_a_plain_field_is_not_an_index_key() -> None:
    lines = _index_over(["         FIELD NAME=AMOUNT,BYTES=8,START=9"], "AMOUNT")
    members = [parse_dbd("\n".join(lines[:3])), parse_dbd("\n".join(lines[3:]))]
    codes = [f.code for f in link_ims(members).findings]
    assert codes == ["xdfld-not-found"]


def test_lchild_index_naming_the_sequence_field_is_fine() -> None:
    lines = _index_over(
        ["         FIELD NAME=(ORDKEY,SEQ,U),BYTES=8,START=1"], "ORDKEY"
    )
    members = [parse_dbd("\n".join(lines[:3])), parse_dbd("\n".join(lines[3:]))]
    assert "xdfld-not-found" not in [f.code for f in link_ims(members).findings]


def test_lchild_index_naming_the_sequence_field_of_an_hdam_root_is_reported() -> None:
    lines = _index_over(
        ["         FIELD NAME=(ORDKEY,SEQ,U),BYTES=8,START=1"], "ORDKEY", "HDAM"
    )
    members = [parse_dbd("\n".join(lines[:3])), parse_dbd("\n".join(lines[3:]))]
    assert "xdfld-not-found" in [f.code for f in link_ims(members).findings]


def test_no_type_mismatch_claim_without_access() -> None:
    dbd = "         DBD   NAME=G1\n"
    psb = _psb("         PCB   TYPE=GSAM,DBDNAME=G1,PROCOPT=LS\n")
    assert link_ims([parse_dbd(dbd), parse_psb(psb)]).findings == []


def test_gsam_dbd_and_continued_name_are_detected() -> None:
    gsam = "         DBD   NAME=GSAMDB,ACCESS=(GSAM,BSAM)\n         DATASET DD1=IN\n"
    assert detect_definition_kind(gsam) == "DBD"
    continued = "\n".join(
        [
            _card("         DBD   ACCESS=(HIDAM,OSAM),", "X"),
            "               NAME=ORDDB",
            "         SEGM  NAME=R,PARENT=0",
        ]
    )
    assert detect_definition_kind(continued) == "DBD"
    assert parse_dbd(continued).databases[0].name == "ORDDB"


def test_open_list_does_not_take_a_one_word_statement() -> None:
    source = (
        "         DBD   NAME=D\n         SEGM  NAME=S\n"
        "         FIELD NAME=(K,SEQ,\n         DBDGEN\n"
    )
    from lucille.defs._asm import read_statements

    statements = read_statements(source)
    assert [s.operation for s in statements] == ["DBD", "SEGM", "FIELD", "DBDGEN"]
    assert statements[2].operand_text == "NAME=(K,SEQ,"


def test_acbgen_list_continued_in_column_one() -> None:
    report = parse_acb("BUILD PSB=(P1,\nP2)\nBUILD DBD=D\n")
    assert report.warnings == [] and report.ignored_statements == {}
    assert [(s.psbs, s.dbds) for s in report.statements] == [
        (["P1", "P2"], []),
        ([], ["D"]),
    ]


def test_procseq_on_a_primary_index() -> None:
    primary = _INDEX.replace("INDEX=XAMT", "INDEX=RK")
    psb = _psb("         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,PROCSEQ=DX\n")
    findings = link_ims([parse_dbd(_DBD), parse_dbd(primary), parse_psb(psb)]).findings
    assert [(f.code, f.message) for f in findings] == [
        (
            "procseq-not-an-index",
            "PSB P: PROCSEQ=DX is a primary (HIDAM) index, not a secondary index",
        )
    ]


def test_gsam_access_on_a_continuation_record() -> None:
    source = "\n".join(
        [
            _card("         DBD   NAME=G1,", "X"),
            "               ACCESS=(GSAM,BSAM),RECFM=FB",
            "         DBDGEN",
        ]
    )
    assert detect_definition_kind(source) == "DBD"


def test_symbolic_keylen_makes_no_claim() -> None:
    psb = _psb(
        "         PCB   TYPE=DB,DBDNAME=D,PROCOPT=G,KEYLEN=&KL\n"
        "         SENSEG NAME=ROOT,PARENT=0\n"
    )
    assert link_ims([parse_dbd(_DBD), parse_psb(psb)]).findings == []


def test_acbgen_column_one_operand_record_after_a_trailing_comma() -> None:
    report = parse_acb(" BUILD PSB=(P1),\nBLDPSB=NO\n BUILD DBD=D1\n")
    assert report.warnings == []
    assert [s.psbs for s in report.statements] == [["P1"], []]
    assert report.statements[0].bldpsb is False


def test_a_psindex_naming_a_phidam_root_key_is_reported() -> None:
    lines = _index_over(
        ["         FIELD NAME=(ORDKEY,SEQ,U),BYTES=8,START=1"],
        "ORDKEY",
        "PHIDAM",
        "PSINDEX",
    )
    members = [parse_dbd("\n".join(lines[:3])), parse_dbd("\n".join(lines[3:]))]
    assert "xdfld-not-found" in [f.code for f in link_ims(members).findings]
