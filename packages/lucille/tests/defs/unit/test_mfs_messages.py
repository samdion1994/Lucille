"""`parse_mfs_messages` (`lucille.defs.mfs`): IMS MFS formats and messages."""

from pathlib import Path

from lucille.defs import (
    MfsDefinitions,
    detect_definition_kind,
    parse_definitions,
    parse_mfs_messages,
)

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens" / "mfs"


def test_the_example_member_reads_whole():
    report = parse_mfs_messages((EXAMPLE / "ACCTMFS.mfs").read_text())

    assert report.warnings == []
    assert [f.name for f in report.formats] == ["ACCTF", "UPDF"]
    assert [m.name for m in report.messages] == ["ACCTIN", "ACCTOUT", "UPDIN", "UPDOUT"]
    inquiry = report.format("acctf")
    assert inquiry is not None
    assert (inquiry.rows, inquiry.columns) == (24, 80)
    assert inquiry.pfk_field == "PFKEY"
    assert inquiry.pfk_literals == {3: "EXIT    ", 5: "DEPOSIT "}
    assert inquiry.sysmsg_field == "MSG"
    account = inquiry.device_field("ACCTNO")
    assert account is not None
    assert (account.row, account.column, account.length) == (3, 19, 6)
    assert account.kind == "input"
    assert inquiry.device_field("NAME").kind == "output"
    title = inquiry.fields[0]
    assert (title.literal, title.kind, title.length) == (
        "ACCOUNT INQUIRY",
        "constant",
        15,
    )


def test_input_and_output_messages():
    report = parse_mfs_messages((EXAMPLE / "ACCTMFS.mfs").read_text())

    mid = report.message("ACCTIN")
    assert (mid.type, mid.format, mid.next) == ("INPUT", "ACCTF", None)
    fields = mid.segments[0].fields
    assert (fields[0].source, fields[0].literal, fields[0].length) == (
        None,
        "ACCTINQ ",
        8,
    )
    assert (fields[1].source, fields[1].literal) == ("PFKEY", "INQUIRE ")
    assert (fields[2].source, fields[2].justify, fields[2].fill) == ("ACCTNO", "R", "0")
    mod = report.message("ACCTOUT")
    assert (mod.type, mod.next) == ("OUTPUT", "ACCTIN")
    assert mod.segments[0].length == 6 + 30 + 12 + 40 * 3 + 79
    assert report.to_dict()["kind"] == "MFS"


def test_keyword_and_positional_function_keys_hex_literals_and_attributes():
    source = """\
FMT1     FMT
         DEV   TYPE=(3270,1),PFK=(KEYS,'ONE','TWO',,'FOUR')
         DFLD  X'C1C2',POS=(1,1)
F1       DFLD  POS=(2,1),LTH=5,ATTR=(PROT,NODISP)
         FMTEND
MOD1     MSG   TYPE=OUTPUT,SOR=FMT1,NXT=MID1
         MFLD  F1,LTH=5,ATTR=(YES,1)
         MFLD  (,LTNAME),LTH=8
         MSGEND
MID1     MSG   TYPE=IN,SOR=(FMT1,IGNORE)
         MFLD  (F1,'DFLT'),LTH=5,FILL=NULL
         MFLD  (KEYS,DATE9),LTH=3
         MSGEND
"""
    report = parse_mfs_messages(source)

    fmt = report.format("FMT1")
    assert (fmt.rows, fmt.columns) == (12, 40)
    assert fmt.pfk_literals == {1: "ONE", 2: "TWO", 4: "FOUR"}
    assert fmt.fields[0].literal == "AB"
    assert fmt.device_field("F1").kind == "output"
    mod = report.message("MOD1")
    assert mod.segments[0].fields[0].attribute_bytes == 4
    assert mod.segments[0].fields[1].system == "LTNAME"
    mid = report.message("MID1")
    assert mid.type == "INPUT"
    assert (mid.segments[0].fields[0].literal, mid.segments[0].fields[0].fill) == (
        "DFLT",
        "\x00",
    )
    assert report.warnings == [
        {"line": 12, "message": "MFLD system literal DATE9 is not known"}
    ]


def test_what_is_not_modelled_is_a_warning():
    source = """\
FMT1     FMT
         DEV   TYPE=(3270,2)
         DPAGE
F1       DFLD  POS=(2,1),LTH=5
         DPAGE
F2       DFLD  POS=(3,1),LTH=5
         DEV   TYPE=(3270,1)
         FMTEND
T1       TABLE
         DFLD  POS=(1,1),LTH=2
         MFLD  F1
         SEG
"""
    report = parse_mfs_messages(source)

    assert [f.name for f in report.format("FMT1").fields] == ["F1"]
    assert [w["message"] for w in report.warnings] == [
        "format FMT1: only the first DPAGE is read",
        "format FMT1: only the first DEV is read",
        "TABLE is not modelled",
        "DFLD outside a FMT",
        "MFLD outside a MSG",
        "SEG outside a MSG",
    ]


def test_the_kind_is_detected():
    source = (EXAMPLE / "ACCTMFS.mfs").read_text()

    assert detect_definition_kind(source) == "MFS"
    report = parse_definitions(source)
    assert isinstance(report, MfsDefinitions)
    assert [f.name for f in report.formats] == ["ACCTF", "UPDF"]
    assert detect_definition_kind("OUT1     MSG   TYPE=OUTPUT,SOR=F\n") == "MFS"


def test_fill_divisions_and_comments():
    from lucille.defs import parse_mfs_messages as parse

    report = parse(
        "F1       FMT\n         DEV   TYPE=(3270,2)\n         DIV   TYPE=INOUT\n"
        "A        DFLD  POS=(1,1),LTH=4\n         DIV   TYPE=OUTPUT\n"
        "B        DFLD  POS=(1,1),LTH=4\n         FMTEND\n"
        "I1       MSG   TYPE=INPUT,SOR=F1\n"
        "         MFLD  A,LTH=6,JUST=R,FILL='0'\n         MSGEND\n"
    )

    assert [f.name for f in report.formats[0].fields] == ["A"]
    assert report.warnings[0]["message"] == "format F1: only the first DIV is read"
    assert report.messages[0].segments[0].fields[0].fill == "0"
    quoted = parse(
        "I2       MSG   TYPE=INPUT\n"
        "         MFLD  'FILL=NULL',LTH=12,FILL=PT\n         MSGEND\n"
    )
    assert quoted.messages[0].segments[0].fields[0].fill == " "
    assert (
        detect_definition_kind("* FMT DEFINITIONS\nDEFINE FILE(X) GROUP(G)\n") != "MFS"
    )
    assert (
        parse_definitions((EXAMPLE / "ACCTMFS.mfs").read_text()).to_dict()["kind"]
        == "MFS"
    )
