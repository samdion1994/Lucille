"""IMS segment analyzer: real-world programs, PARMCOUNT and target segments."""

from pathlib import Path

import pytest

from lucille.cobol.analysis.ims_segment_analyzer import (
    IMSSegmentAnalyzer,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.ims_segment_analyzer._helpers import (
    _parse,
)

# ── Real-world sample file tests ──────────────────────────────────────────────


@pytest.mark.integration
class TestRealWorldPatientRecords:
    """
    Tests against tests/samples/ims_patient_records.cbl.

    IMS hierarchy: HOSPITAL -> WARD -> PATIENT -> DIAGNOSI
    Interface: CBLTDLI
    Operations: GU, GN (×2), ISRT, GHU, REPL, CHKP
    """

    @pytest.fixture(scope="class")
    def results(self, samples_dir):
        src = (samples_dir / "ims_patient_records.cbl").read_text()
        ast = parse(src, recovery=FAIL_FAST).ast
        assert ast is not None
        analyzer = IMSSegmentAnalyzer()
        calls = analyzer.analyze(ast)
        return analyzer, calls

    @pytest.fixture(scope="class")
    def samples_dir(self):
        from pathlib import Path

        return Path(__file__).parent.parent.parent / "samples"

    def test_call_count(self, results):
        _, calls = results
        # GU, GN, GN (loop), ISRT, GHU, REPL, CHKP
        assert len(calls) == 7

    def test_all_calls_use_cbltdli(self, results):
        _, calls = results
        assert all(c.interface == "CBLTDLI" for c in calls)

    def test_gu_path_call_resolves_hospital_and_patient(self, results):
        _, calls = results
        gu = next(c for c in calls if c.function_code == "GU")
        assert "HOSPITAL" in gu.segment_names
        assert "PATIENT" in gu.segment_names
        assert gu.primary_segment == "PATIENT"

    def test_gn_path_call_resolves_ward_and_diagnosi(self, results):
        _, calls = results
        gn_calls = [c for c in calls if c.function_code == "GN"]
        assert len(gn_calls) == 2  # loop body executes call twice
        for gn in gn_calls:
            assert "WARD" in gn.segment_names
            assert "DIAGNOSI" in gn.segment_names

    def test_isrt_uses_path_ssas(self, results):
        _, calls = results
        isrt = next(c for c in calls if c.function_code == "ISRT")
        assert "HOSPITAL" in isrt.segment_names
        assert "PATIENT" in isrt.segment_names

    def test_ghu_path_call(self, results):
        _, calls = results
        ghu = next(c for c in calls if c.function_code == "GHU")
        assert ghu.segment_names == ["HOSPITAL", "PATIENT"]

    def test_repl_has_zero_ssas(self, results):
        """REPL replaces the currently-held segment - no SSA needed."""
        _, calls = results
        repl = next(c for c in calls if c.function_code == "REPL")
        assert repl.ssa_names == []
        assert repl.segment_names == []
        assert repl.primary_segment is None

    def test_chkp_has_zero_ssas(self, results):
        """Checkpoint call accesses no segment."""
        _, calls = results
        chkp = next(c for c in calls if c.function_code == "CHKP")
        assert chkp.ssa_names == []
        assert chkp.segment_names == []

    def test_all_segment_names(self, results):
        analyzer, calls = results
        assert analyzer.get_all_segment_names(calls) == [
            "DIAGNOSI",
            "HOSPITAL",
            "PATIENT",
            "WARD",
        ]

    def test_function_codes_present(self, results):
        _, calls = results
        found = {c.function_code for c in calls}
        assert {"GU", "GN", "ISRT", "GHU", "REPL", "CHKP"} <= found

    def test_pcb_name_populated(self, results):
        _, calls = results
        # All calls in this program use PATIENT-PCB
        assert all(c.pcb_name == "PATIENT-PCB" for c in calls)


@pytest.mark.integration
class TestRealWorldBankingAccounts:
    """
    Tests against tests/samples/ims_banking_accounts.cbl.

    IMS hierarchy: CUSTOMER -> ACCOUNT -> TRANSACT  (CUST-PCB / BANKDB)
                   AUDITENT                          (AUDIT-PCB / AUDITDB)
    Interface: CBLTDLI
    Operations: GHU, REPL (in an ELSE branch), ISRT (×2, two different PCBs), CHKP

    REPL sits right after an un-punctuated ``SUBTRACT ... FROM ACCT-BALANCE``
    (DEBIT-ACCOUNT paragraph, ELSE branch): before the SubtractStatementParser
    fix, its trailing ``skip_to_period()`` call blindly consumed every token
    up to the next period, silently swallowing the CALL, the nested IF, and
    both END-IF terminators. REPL is correctly present in the ELSE branch now
    that the parser stops at the next statement boundary instead.
    """

    @pytest.fixture(scope="class")
    def results(self, samples_dir):
        src = (samples_dir / "ims_banking_accounts.cbl").read_text()
        ast = parse(src, recovery=FAIL_FAST).ast
        assert ast is not None
        analyzer = IMSSegmentAnalyzer()
        calls = analyzer.analyze(ast)
        return analyzer, calls

    @pytest.fixture(scope="class")
    def samples_dir(self):
        from pathlib import Path

        return Path(__file__).parent.parent.parent / "samples"

    def test_call_count(self, results):
        _, calls = results
        # GHU, REPL, ISRT (CUST-PCB), ISRT (AUDIT-PCB), CHKP
        assert len(calls) == 5

    def test_repl_detected_in_else_branch(self, results):
        """REPL must not vanish when it follows an un-punctuated SUBTRACT."""
        _, calls = results
        repl_calls = [c for c in calls if c.function_code == "REPL"]
        assert repl_calls, "REPL call was silently dropped from the ELSE branch"
        assert repl_calls[0].pcb_name == "CUST-PCB"

    def test_ghu_resolves_customer_and_account(self, results):
        _, calls = results
        ghu = next(c for c in calls if c.function_code == "GHU")
        assert ghu.segment_names == ["CUSTOMER", "ACCOUNT"]

    def test_isrt_three_ssas_for_transact(self, results):
        """ISRT into CUST-PCB uses 3 SSAs: CUSTOMER + ACCOUNT + TRANSACT."""
        _, calls = results
        isrt_calls = [c for c in calls if c.function_code == "ISRT"]
        three_ssa = next(c for c in isrt_calls if len(c.ssa_names) == 3)
        assert three_ssa.segment_names == ["CUSTOMER", "ACCOUNT", "TRANSACT"]

    def test_isrt_one_ssa_for_audit_entry(self, results):
        """ISRT into AUDIT-PCB uses one SSA: AUDITENT."""
        _, calls = results
        isrt_calls = [c for c in calls if c.function_code == "ISRT"]
        one_ssa = next(c for c in isrt_calls if len(c.ssa_names) == 1)
        assert one_ssa.primary_segment == "AUDITENT"

    def test_chkp_zero_ssas(self, results):
        _, calls = results
        chkp = next(c for c in calls if c.function_code == "CHKP")
        assert chkp.segment_names == []

    def test_two_databases_both_represented(self, results):
        """Segments from both BANKDB and AUDITDB appear in the combined output."""
        analyzer, calls = results
        all_segs = analyzer.get_all_segment_names(calls)
        # Main database segments
        assert "CUSTOMER" in all_segs
        assert "ACCOUNT" in all_segs
        assert "TRANSACT" in all_segs
        # Audit database segment
        assert "AUDITENT" in all_segs

    def test_all_segment_names(self, results):
        analyzer, calls = results
        assert analyzer.get_all_segment_names(calls) == [
            "ACCOUNT",
            "AUDITENT",
            "CUSTOMER",
            "TRANSACT",
        ]


@pytest.mark.integration
class TestRealWorldOrderManagement:
    """
    Tests against tests/samples/ims_order_management.cbl.

    IMS hierarchy: ORDER -> LINEITEM -> SHIPMENT
    Interface: CBLTDLI
    Operations: GU, GN (×2 in loop), GNP (×2 in loop), GHU, DLET, ISRT (dynamic SSA)
    """

    @pytest.fixture(scope="class")
    def results(self, samples_dir):
        src = (samples_dir / "ims_order_management.cbl").read_text()
        ast = parse(src, recovery=FAIL_FAST).ast
        assert ast is not None
        analyzer = IMSSegmentAnalyzer()
        calls = analyzer.analyze(ast)
        return analyzer, calls

    @pytest.fixture(scope="class")
    def samples_dir(self):
        from pathlib import Path

        return Path(__file__).parent.parent.parent / "samples"

    def test_call_count(self, results):
        _, calls = results
        # GU, GN, GN, GNP, GNP, GHU, DLET, ISRT(dynamic)
        assert len(calls) == 8

    def test_gu_resolves_order(self, results):
        _, calls = results
        gu = next(c for c in calls if c.function_code == "GU")
        assert gu.primary_segment == "ORDER"
        assert len(gu.ssa_names) == 1

    def test_gn_resolves_lineitem(self, results):
        """Both GN calls (initial + loop) resolve to LINEITEM."""
        _, calls = results
        gn_calls = [c for c in calls if c.function_code == "GN"]
        assert len(gn_calls) == 2
        for gn in gn_calls:
            assert gn.primary_segment == "LINEITEM"

    def test_gnp_resolves_shipment(self, results):
        """GNP (get-next-in-parent) targets SHIPMENT under LINEITEM."""
        _, calls = results
        gnp_calls = [c for c in calls if c.function_code == "GNP"]
        assert len(gnp_calls) == 2
        for gnp in gnp_calls:
            assert gnp.primary_segment == "SHIPMENT"

    def test_ghu_resolves_lineitem(self, results):
        _, calls = results
        ghu = next(c for c in calls if c.function_code == "GHU")
        assert ghu.primary_segment == "LINEITEM"

    def test_dlet_zero_ssas(self, results):
        """DLET after GHU position hold: no SSA parameters."""
        _, calls = results
        dlet = next(c for c in calls if c.function_code == "DLET")
        assert dlet.ssa_names == []
        assert dlet.segment_names == []

    def test_dynamic_ssa_resolved_via_move(self, results):
        """
        SSA-DYNAMIC has no VALUE clause; its segment name is set via:
            MOVE WS-SEGMENT-NAME TO SSA-DYNAMIC
        where WS-SEGMENT-NAME has VALUE 'LINEITEM'.
        The analyzer resolves it to 'LINEITEM' through MOVE tracking.
        """
        _, calls = results
        # The ISRT call in INSERT-SHIPMENT-DYNAMIC uses SSA-DYNAMIC
        isrt = next(c for c in calls if c.function_code == "ISRT")
        assert "SSA-DYNAMIC" in isrt.ssa_names
        assert isrt.primary_segment == "LINEITEM"

    def test_all_segment_names(self, results):
        analyzer, calls = results
        assert analyzer.get_all_segment_names(calls) == [
            "LINEITEM",
            "ORDER",
            "SHIPMENT",
        ]

    def test_order_is_qualified_ssa(self, results):
        """
        SSA-ORDER is a qualified SSA (has '(' condition); the segment name
        must still be extracted correctly from the first child VALUE.
        """
        _, calls = results
        gu = next(c for c in calls if c.function_code == "GU")
        # Segment name = 'ORDER   '[:8].rstrip() = 'ORDER'
        assert gu.primary_segment == "ORDER"


class TestParmcountOperand:
    """``CALL 'CBLTDLI' USING parmcount, function, pcb, ...`` -- the optional
    leading count used to be read as the function code, shifting the PCB,
    I/O area and every SSA one position."""

    _SRC = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 PARM-CT PIC S9(9) COMP VALUE +4.
       01 GU-FUNC PIC X(4) VALUE 'GU  '.
       01 IO-AREA PIC X(100).
       01 SSA1 PIC X(9) VALUE 'CUSTOMER '.
       LINKAGE SECTION.
       01 DB-PCB PIC X(40).
       PROCEDURE DIVISION.
           CALL '{iface}' USING PARM-CT GU-FUNC DB-PCB IO-AREA SSA1.
           GOBACK.
"""

    @pytest.mark.parametrize("iface", ["CBLTDLI", "AIBTDLI"])
    def test_leading_count_is_skipped(self, iface):
        result = parse(self._SRC.format(iface=iface), recovery=FAIL_FAST)
        (call,) = IMSSegmentAnalyzer().analyze(result.ast)
        assert call.function_code == "GU"
        assert call.function_code_var == "GU-FUNC"
        assert call.pcb_name == "DB-PCB"
        assert call.io_area_name == "IO-AREA"
        assert call.ssa_names == ["SSA1"]
        assert call.segment_names == ["CUSTOMER"]

    def test_ceetdli_takes_no_count(self):
        # CEETDLI has no parmcount operand: the positions are left alone.
        result = parse(self._SRC.format(iface="CEETDLI"), recovery=FAIL_FAST)
        (call,) = IMSSegmentAnalyzer().analyze(result.ast)
        assert call.function_code_var == "PARM-CT"


# ── Issue #398: primary_segment is the target (last) segment ─────────────────

_COBOL_ISRT_PATH = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSISRT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC-ISRT           PIC X(4) VALUE 'ISRT'.
       01  DBPCB               PIC S9(9) COMP.
       01  ITEM-IO             PIC X(40).
       01  ORD-SSA             PIC X(9) VALUE 'ORDSEG   '.
       01  ITEM-SSA            PIC X(9) VALUE 'ITEMSEG  '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'CBLTDLI' USING FUNC-ISRT DBPCB ITEM-IO ORD-SSA ITEM-SSA.
           STOP RUN.
"""


_EXECDLI_SAMPLE = (
    Path(__file__).resolve().parents[2] / "samples" / "enterprise" / "EXECDLI.cbl"
)


class TestPrimarySegmentIsTarget:
    def test_call_isrt_under_parent_targets_child(self):
        results = IMSSegmentAnalyzer().analyze(_parse(_COBOL_ISRT_PATH))
        assert results[0].segment_names == ["ORDSEG", "ITEMSEG"]
        assert results[0].primary_segment == "ITEMSEG"

    def test_exec_dli_isrt_targets_last_segment_option(self):
        ast = _parse(_EXECDLI_SAMPLE.read_text())
        isrt = [
            c
            for c in IMSSegmentAnalyzer().analyze(ast)
            if c.function_code == "ISRT" and len(c.segment_names) == 2
        ]
        assert isrt, "EXECDLI.cbl's two-segment ISRT not found"
        assert isrt[0].segment_names == ["CUSTSEG", "NOTESEG"]
        assert isrt[0].primary_segment == "NOTESEG"


_COBOL_INIT_BELOW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITBLW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FUNC          PIC X(4) VALUE 'GU  '.
       01  WS-SEG           PIC X(8) VALUE 'CUSTOMER'.
       01  IO-AREA          PIC X(100).
       01  SSA-1.
           05  SSA-SEG      PIC X(8).
           05  FILLER       PIC X    VALUE SPACE.
       LINKAGE SECTION.
       01  DB-PCB           PIC X(40).
       PROCEDURE DIVISION.
{paras}
"""


_MAIN_PARA = """\
       MAIN-PARA.
           PERFORM INIT-PARA
           MOVE WS-SEG TO SSA-SEG
           CALL 'CBLTDLI' USING WS-FUNC DB-PCB IO-AREA SSA-1
           GOBACK."""


_INIT_PARA = """\
       INIT-PARA.
           MOVE 'ORDER' TO WS-SEG."""


class TestMovePropagationFixpoint:
    """#865: a MOVE written below the CALL still feeds the CALL's SSA."""

    @pytest.mark.parametrize("init_first", [False, True])
    def test_paragraph_order_does_not_change_the_answer(self, init_first):
        paras = [_INIT_PARA, _MAIN_PARA] if init_first else [_MAIN_PARA, _INIT_PARA]
        ast = _parse(_COBOL_INIT_BELOW.format(paras="\n".join(paras)))
        results = IMSSegmentAnalyzer().analyze(ast)
        assert results[0].segment_names == ["CUSTOMER/ORDER"]
