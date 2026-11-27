"""DL/I calls joined to the program's PSB (`ims-dli --psb`).

The rules under test: PCB parameters are mapped only when the I/O PCB's
place is certain (CMPAT=YES, or exactly one parameter more than the PSB
declares), a segment with no SENSEG and a function the PROCOPT lacks are
findings, and everything that could not be checked is a caveat.
"""

from __future__ import annotations

from lucille.cobol.analysis.ims_psb_check import IO_PCB, check_against_psb
from lucille.cobol.analysis.ims_segment_analyzer import IMSSegmentAnalyzer
from lucille.defs import parse_psb
from tests.cobol._builders import FAIL_FAST, parse

HEAD = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PSBTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU      PIC X(4) VALUE 'GU  '.
       01  DLI-GN      PIC X(4) VALUE 'GN  '.
       01  DLI-REPL    PIC X(4) VALUE 'REPL'.
       01  DLI-ISRT    PIC X(4) VALUE 'ISRT'.
       01  DLI-DLET    PIC X(4) VALUE 'DLET'.
       01  DLI-FUNC    PIC X(4).
       01  CUST-SSA    PIC X(9) VALUE 'CUSTOMER '.
       01  ORDER-SSA   PIC X(9) VALUE 'ORDER    '.
       01  ANY-SSA     PIC X(9).
       01  IO-AREA     PIC X(120).
       01  AIB         PIC X(64).
       LINKAGE SECTION.
       01  IO-PCB      PIC X(32).
       01  DB-PCB      PIC X(32).
       01  DB2-PCB     PIC X(32).
       PROCEDURE DIVISION{using}.
{entry}{body}           GOBACK.
"""


def _program(body: str, *, using: str = "", entry: str = "") -> object:
    source = HEAD.format(
        using=f" USING {using}" if using else "",
        entry=f"           ENTRY 'DLITCBL' USING {entry}.\n" if entry else "",
        body="".join(f"           {line}\n" for line in body.strip().splitlines()),
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


def _psb(pcbs: str, *, cmpat: bool = False) -> object:
    text = pcbs.strip("\n") + (
        "\n         PSBGEN LANG=COBOL,PSBNAME=PSBTEST"
        + (",CMPAT=YES" if cmpat else "")
        + "\n"
    )
    return parse_psb(text).psbs[0]


CUST_DB = """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0
         SENSEG NAME=ADDRESS,PARENT=CUSTOMER
"""


def test_one_parameter_more_than_the_psb_is_the_io_pcb():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.io_pcb_passed is True
    assert report.pcb_parameters["IO-PCB"] == IO_PCB
    assert report.pcb_parameters["DB-PCB"].dbdname == "CUSTDB"
    assert report.call_pcbs[0]["dbdname"] == "CUSTDB"
    assert report.findings == []
    assert report.caveats == []


def test_procedure_division_using_is_read_too():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.",
        using="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.call_pcbs[0]["name"] == "CUSTPCB"


def test_an_equal_count_without_cmpat_is_left_unmapped():
    # DL/I batch (no I/O PCB) or an online program that left a PCB out:
    # the PSB and the program cannot tell which, so nothing is mapped.
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.",
        entry="DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.io_pcb_passed is None
    assert report.pcb_parameters == {}
    assert report.call_pcbs == [None]
    assert report.findings == []
    assert any("region type" in c for c in report.caveats)


def test_cmpat_yes_puts_the_io_pcb_first_even_with_fewer_parameters():
    second = CUST_DB.replace("CUSTDB", "ORDDB").replace("CUSTPCB", "ORDPCB")
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB + second, cmpat=True))

    assert report.io_pcb_passed is True
    assert report.pcb_parameters["DB-PCB"].dbdname == "CUSTDB"
    assert report.caveats == []


def test_more_parameters_than_the_psb_has_are_a_caveat():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB2-PCB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB DB2-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB, cmpat=True))

    assert "DB2-PCB" not in report.pcb_parameters
    assert any("extra parameter" in c for c in report.caveats)
    assert any("DB2-PCB is not one of" in c for c in report.caveats)


def test_no_pcb_parameters_is_a_caveat():
    ast = _program("CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.")
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.pcb_parameters == {}
    assert any("no PCB parameters" in c for c in report.caveats)


def test_a_segment_with_no_senseg_is_a_finding():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA ORDER-SSA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    (finding,) = report.findings
    assert finding.kind == "segment-not-sensitive"
    assert finding.segment == "ORDER"
    assert finding.to_dict()["location"]["line"] > 0


def test_procopt_rules():
    ast = _program(
        """
CALL 'CBLTDLI' USING DLI-GN DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-ISRT DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-DLET DB-PCB IO-AREA CUST-SSA.
""",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert [f.function_code for f in report.findings] == ["REPL", "ISRT", "DLET"]
    assert all(f.kind == "procopt" for f in report.findings)


def test_the_senseg_procopt_wins_over_the_pcbs():
    pcb = """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=A
"""
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB",
    )
    assert check_against_psb(ast, _psb(pcb)).findings == []


def test_replace_and_delete_include_get():
    # IMS: PROCOPT R and D each include G, so a get before the REPL or DLET
    # is allowed; I alone does not include G.
    ast = _program(
        """
CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-GN DB-PCB IO-AREA CUST-SSA.
""",
        entry="IO-PCB DB-PCB",
    )
    for procopt in ("R", "D"):
        pcb = CUST_DB.replace("PROCOPT=G", f"PROCOPT={procopt}")
        assert check_against_psb(ast, _psb(pcb)).findings == [], procopt
    insert_only = CUST_DB.replace("PROCOPT=G", "PROCOPT=I")
    findings = check_against_psb(ast, _psb(insert_only)).findings
    assert [f.function_code for f in findings] == ["GU", "GN"]


def test_an_inherited_procopt_is_named_on_the_pcb():
    # The SENSEG has no PROCOPT of its own: the message names the PCB whose
    # PROCOPT it inherits, not the SENSEG.
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB",
    )
    [finding] = check_against_psb(ast, _psb(CUST_DB)).findings
    assert "PCB CUSTPCB has PROCOPT=G" in finding.message
    own = CUST_DB.replace("PARENT=0", "PARENT=0,PROCOPT=G").replace(
        "PROCOPT=G,PCBNAME", "PROCOPT=A,PCBNAME"
    )
    [finding] = check_against_psb(ast, _psb(own)).findings
    assert "SENSEG CUSTOMER has PROCOPT=G" in finding.message


# #553: a REPL or DLET with no SSA acts on the segment the last get-hold
# call retrieved, whose SENSEG PROCOPT overrides the PCB's.
HELD = """
CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA.
CALL 'CBLTDLI' USING DLI-DLET DB-PCB IO-AREA.
"""


def _held(pcb: str):
    ast = _program(HELD, entry="IO-PCB DB-PCB")
    return check_against_psb(ast, _psb(pcb))


def test_held_call_granted_by_the_only_senseg_issue_553():
    # PCB G, the one SENSEG A: IMS accepts the REPL and the DLET.
    report = _held(
        """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=A
"""
    )
    assert report.findings == []
    assert report.caveats == []


def test_held_call_the_sensegs_disagree_on_is_a_caveat_issue_553():
    # The issue's PSB: CUSTOMER grants A, ADDRESS inherits the PCB's G. Which
    # one the REPL replaces is not tracked, so it is not judged.
    report = _held(
        """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=A
         SENSEG NAME=ADDRESS,PARENT=CUSTOMER
"""
    )
    assert report.findings == []
    assert len(report.caveats) == 2
    repl, dlet = report.caveats
    assert "REPL has no SSA, so it acts on the segment the last get-hold" in repl
    assert "PROCOPT R (replace)" in repl
    assert "CUSTOMER grant it, ADDRESS do not" in repl
    assert "DLET has no SSA" in dlet and "PROCOPT D (delete)" in dlet


def test_held_call_with_an_unresolved_ssa_says_so_issue_553():
    # The SSA's segment name is not known statically: the caveat gives that
    # reason, not the get-hold one.
    ast = _program(
        """
CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA ANY-SSA.
""",
        entry="IO-PCB DB-PCB",
    )
    pcb = """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=A
         SENSEG NAME=ADDRESS,PARENT=CUSTOMER
"""
    report = check_against_psb(ast, _psb(pcb))
    assert report.findings == []
    (held,) = [c for c in report.caveats if "differ on PROCOPT" in c]
    assert "REPL names its segment in an SSA that could not be resolved" in held
    assert "get-hold" not in held


def test_held_call_refused_by_the_only_senseg_issue_553():
    # The reverse: PCB A, the one SENSEG G. IMS refuses both (AM).
    report = _held(
        """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=G
"""
    )
    assert [(f.kind, f.function_code) for f in report.findings] == [
        ("procopt", "REPL"),
        ("procopt", "DLET"),
    ]
    assert "SENSEG CUSTOMER has PROCOPT=G" in report.findings[0].message
    assert report.caveats == []


def test_held_call_refused_by_every_senseg_issue_553():
    # Own PROCOPTs, none with R or D: refused whichever segment is held.
    report = _held(
        """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=G
         SENSEG NAME=ADDRESS,PARENT=CUSTOMER,PROCOPT=GI
"""
    )
    assert [f.function_code for f in report.findings] == ["REPL", "DLET"]
    message = report.findings[0].message
    assert "no SENSEG of PCB CUSTPCB grants it (CUSTOMER=G, ADDRESS=GI)" in message
    assert report.findings[0].segment is None
    assert report.caveats == []


def test_held_call_every_senseg_inherits_the_pcbs_procopt_issue_553():
    # No SENSEG has a PROCOPT of its own: they all agree with the PCB, and
    # the finding names the PCB as before.
    report = _held(CUST_DB)
    assert [f.function_code for f in report.findings] == ["REPL", "DLET"]
    assert "PCB CUSTPCB has PROCOPT=G" in report.findings[0].message
    granted = _held(CUST_DB.replace("PROCOPT=G", "PROCOPT=A"))
    assert granted.findings == [] and granted.caveats == []


def test_held_call_every_senseg_grants_issue_553():
    report = _held(
        """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=A
         SENSEG NAME=ADDRESS,PARENT=CUSTOMER,PROCOPT=GRD
"""
    )
    assert report.findings == []
    assert report.caveats == []


def test_calls_naming_their_segment_are_unchanged_issue_553():
    # A REPL / DLET with a segment SSA, and an ISRT, are still judged by
    # that segment's SENSEG even when the other SENSEGs disagree.
    pcb = """
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A,PCBNAME=CUSTPCB
         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=G
         SENSEG NAME=ORDER,PARENT=CUSTOMER
"""
    ast = _program(
        """
CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-DLET DB-PCB IO-AREA ORDER-SSA.
CALL 'CBLTDLI' USING DLI-ISRT DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-ISRT DB-PCB IO-AREA ORDER-SSA.
""",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(pcb))
    assert [(f.function_code, f.segment) for f in report.findings] == [
        ("REPL", "CUSTOMER"),
        ("ISRT", "CUSTOMER"),
    ]
    assert report.caveats == []


def test_no_procopt_means_all_and_load_allows_inserts():
    default = "         PCB   TYPE=DB,DBDNAME=CUSTDB\n         SENSEG NAME=CUSTOMER\n"
    load = default.replace("CUSTDB", "CUSTDB,PROCOPT=LS")
    ast = _program(
        """
CALL 'CBLTDLI' USING DLI-ISRT DB-PCB IO-AREA CUST-SSA.
CALL 'CBLTDLI' USING DLI-REPL DB-PCB IO-AREA CUST-SSA.
""",
        entry="IO-PCB DB-PCB",
    )
    assert check_against_psb(ast, _psb(default)).findings == []
    assert [f.function_code for f in check_against_psb(ast, _psb(load)).findings] == [
        "REPL"
    ]


def test_unresolved_function_and_segment_are_caveats():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-FUNC DB-PCB IO-AREA ANY-SSA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.findings == []
    assert any("function code" in c for c in report.caveats)
    assert any("segment name" in c for c in report.caveats)


def test_aibtdli_is_a_caveat():
    ast = _program(
        "CALL 'AIBTDLI' USING DLI-GU AIB IO-AREA CUST-SSA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.call_pcbs == [None]
    assert any("AIBTDLI" in c for c in report.caveats)


def test_calls_on_the_io_pcb_are_not_checked_as_database_calls():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU IO-PCB IO-AREA.",
        entry="IO-PCB DB-PCB",
    )
    report = check_against_psb(ast, _psb(CUST_DB))

    assert report.call_pcbs[0]["type"] == "IO"
    assert report.findings == []


def test_exec_dli_pcb_numbers_need_cmpat():
    ast = _program(
        """
EXEC DLI GU USING PCB(2) SEGMENT(ORDER) INTO(IO-AREA)
END-EXEC.
EXEC DLI GU USING PCB(9) SEGMENT(CUSTOMER) INTO(IO-AREA)
END-EXEC.
""",
        using="IO-PCB DB-PCB",
    )
    without = check_against_psb(ast, _psb(CUST_DB))
    assert without.findings == []
    assert sum("counts the I/O PCB" in c for c in without.caveats) == 2

    with_cmpat = check_against_psb(ast, _psb(CUST_DB, cmpat=True))
    assert [f.kind for f in with_cmpat.findings] == ["segment-not-sensitive"]
    assert any("past the PSB" in c for c in with_cmpat.caveats)


def test_to_dict_shape():
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ORDER-SSA.",
        entry="IO-PCB DB-PCB",
    )
    out = check_against_psb(ast, _psb(CUST_DB)).to_dict()

    assert out["name"] == "PSBTEST"
    assert out["cmpat"] is False
    assert out["finding_count"] == 1
    assert out["pcb_parameters"][0] == {
        "parameter": "IO-PCB",
        "pcb": {
            "type": "IO",
            "name": None,
            "dbdname": None,
            "procopt": None,
            "sensitive_segments": [],
        },
    }
    assert out["findings"][0]["severity"] == "error"
    assert out["caveats"] == []


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program_2(procedure: str, working_storage: str = "", head: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        f"{head}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# IMSSegmentAnalyzer
# ---------------------------------------------------------------------------


def test_ims_qualified_move_into_ssa_segment_name_is_tracked():
    ast = _parse(
        _program_2(
            "       P1.\n"
            "           MOVE 'ORDER   ' TO SEG-NAME OF SSA2\n"
            "           CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA1\n"
            "           CALL 'CBLTDLI' USING DLI-GN DB-PCB IO-AREA SSA2\n"
            "           GOBACK.\n",
            "       01 DLI-GU PIC X(4) VALUE 'GU  '.\n"
            "       01 DLI-GN PIC X(4) VALUE 'GN  '.\n"
            "       01 IO-AREA PIC X(100).\n"
            "       01 DB-PCB PIC X(40).\n"
            "       01 SSA1.\n"
            "          05 SEG-NAME PIC X(8) VALUE 'CUSTOMER'.\n"
            "          05 FILLER PIC X VALUE SPACE.\n"
            "       01 SSA2.\n"
            "          05 SEG-NAME PIC X(8) VALUE 'ADDRESS '.\n"
            "          05 FILLER PIC X VALUE SPACE.\n",
        )
    )
    calls = IMSSegmentAnalyzer().analyze(ast)
    assert [c.segment_names for c in calls] == [["CUSTOMER"], ["ADDRESS/ORDER"]]


# #216: a PCB with ``LIST=NO`` is left out of the PCB list IMS passes to the
# program, so it takes no positional slot (ENTRY/USING parameters, EXEC DLI
# ``PCB(n)``); it is reachable only by name through the AIB.

PSB = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,PCBNAME=CUSTPCB,LIST=NO
         SENSEG NAME=CUSTOMER,PARENT=0
         PCB   TYPE=DB,DBDNAME=ORDDB,PROCOPT=A
         SENSEG NAME=ORDER,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=ORDUPD{cmpat}
         END
"""

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDUPD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-ISRT    PIC X(4) VALUE 'ISRT'.
       01  ORD-SSA     PIC X(9) VALUE 'ORDER    '.
       01  IO-AREA     PIC X(120).
       LINKAGE SECTION.
       01  IO-PCB      PIC X(32).
       01  ORD-PCB     PIC X(32).
       PROCEDURE DIVISION.
{body}           GOBACK.
"""


def _psb_2(cmpat: bool = True) -> object:
    return parse_psb(PSB.format(cmpat=",CMPAT=YES" if cmpat else "")).psbs[0]


def _ast(body: str) -> object:
    lines = "".join(f"           {line}\n" for line in body.strip().splitlines())
    result = parse(PROGRAM.format(body=lines), recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


def test_list_no_is_read_issue_216() -> None:
    pcbs = parse_psb(PSB.format(cmpat="")).psbs[0].pcbs
    assert [p.listed for p in pcbs] == [False, True]
    assert [p.to_dict()["listed"] for p in pcbs] == [False, True]
    listed_yes = PSB.replace("LIST=NO", "LIST=YES").format(cmpat="")
    assert parse_psb(listed_yes).psbs[0].pcbs[0].listed


def test_unlisted_pcb_takes_no_parameter_slot_issue_216() -> None:
    ast = _ast(
        "ENTRY 'DLITCBL' USING IO-PCB ORD-PCB.\n"
        "CALL 'CBLTDLI' USING DLI-ISRT ORD-PCB IO-AREA ORD-SSA."
    )
    report = check_against_psb(ast, _psb_2(cmpat=False))
    assert report.io_pcb_passed is True
    assert report.pcb_parameters["IO-PCB"] == IO_PCB
    assert report.pcb_parameters["ORD-PCB"].dbdname == "ORDDB"
    assert report.call_pcbs[0]["dbdname"] == "ORDDB"
    assert report.findings == []
    assert report.caveats == []


def test_exec_dli_pcb_number_skips_unlisted_pcb_issue_216() -> None:
    ast = _ast("EXEC DLI ISRT USING PCB(2) SEGMENT(ORDER) FROM(IO-AREA)\nEND-EXEC.")
    report = check_against_psb(ast, _psb_2())
    assert report.call_pcbs[0]["dbdname"] == "ORDDB"
    assert report.findings == []


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA4IMSMovedSegmentName:
    def test_move_to_ssa_child_field_is_merged_with_static_value(self):
        ast = _parse_2("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSMOVE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 GU-FUNC PIC X(4) VALUE 'GU  '.
       01 SSA1.
          05 SSA1-SEG-NAME PIC X(8) VALUE 'SEGA    '.
       LINKAGE SECTION.
       01 DB-PCB PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'SEGB    ' TO SSA1-SEG-NAME.
           CALL 'CBLTDLI' USING GU-FUNC DB-PCB IO-AREA SSA1.
           STOP RUN.
""")
        calls = IMSSegmentAnalyzer().analyze(ast)
        assert len(calls) == 1
        # Both the static VALUE and the MOVEd name are candidates, reported
        # via the "/" multi-candidate convention.
        assert calls[0].segment_names == ["SEGA/SEGB"]


# ── #595: CALL 'CBLTDLI' function-code resolution ────────────────────────────


def _function_codes(value_clause: str, *moves: str) -> list[str | None]:
    calls = "".join(
        f"           MOVE '{code}' TO FUNC.\n"
        "           CALL 'CBLTDLI' USING FUNC IOPCB IOA.\n"
        for code in moves
    )
    source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMS3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 FUNC PIC X(4) {value_clause}.
       01 IOA PIC X(100).
       LINKAGE SECTION.
       01 IOPCB PIC X(40).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IOPCB.
           CALL 'CBLTDLI' USING FUNC IOPCB IOA.
{calls}           GOBACK.
"""
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return [call.function_code for call in IMSSegmentAnalyzer().analyze(result.ast)]


def test_no_valid_code_is_filtered_out_issue_595():
    assert _function_codes("VALUE 'GU  '", "CHNG", "ROLB") == ["CHNG/GU/ROLB"] * 3


def test_value_spaces_is_not_the_word_spaces_issue_595():
    assert _function_codes("VALUE SPACES", "CHNG", "ROLB") == ["CHNG/ROLB"] * 3


def test_only_blank_values_resolve_to_nothing_issue_595():
    assert _function_codes("VALUE SPACES") == [None]


def test_single_value_still_resolves_to_itself_issue_595():
    assert _function_codes("VALUE 'ISRT'") == ["ISRT"]


def test_inline_literal_of_a_newly_listed_code_issue_595():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMS4.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IOA PIC X(100).
       LINKAGE SECTION.
       01 IOPCB PIC X(40).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IOPCB.
           CALL 'CBLTDLI' USING 'ROLB' IOPCB IOA.
           GOBACK.
"""
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    (call,) = IMSSegmentAnalyzer().analyze(result.ast)
    assert call.function_code == "ROLB"
