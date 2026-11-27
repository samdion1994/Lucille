"""Integration tests against realistic enterprise PL/1 programs."""

import json
from pathlib import Path

import pytest

from lucille.pl1.parser import PL1Parser

SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples/pl1"


@pytest.fixture
def parser():
    return PL1Parser()


# -- Banking batch: ACCTUPDT --


class TestEnterpriseBanking:
    @pytest.fixture
    def prog(self, parser):
        return parser.parse_file(SAMPLES_DIR / "enterprise_banking.pl1").ast

    def test_program_name(self, prog):
        assert prog.program_name == "ACCTUPDT"

    def test_includes(self, prog):
        members = [i.member_name for i in prog.includes]
        assert "SQLCA" in members
        assert "ACCTMSTR" in members
        assert "TXNREC" in members
        assert "AUDITREC" in members
        assert "ERRCODES" in members
        assert "COMMAREA" in members
        assert "DATEUTIL" in members
        assert len(prog.includes) == 7

    def test_key_call_targets(self, prog):
        targets = prog.call_targets
        expected = [
            "BATCH_INIT",
            "SQLCONN",
            "SQLDISCONN",
            "BATCH_CLOSE",
            "TXNVALID",
            "DB2_FETCH_ACCT",
            "DB2_UPDATE_ACCT",
            "DB2_COMMIT",
            "DB2_ROLLBACK",
            "FRAUD_CHECK",
            "FRAUD_ALERT",
            "DB2_FREEZE_ACCT",
            "OVERDRAFT_CHECK",
            "LOG_ERROR",
            "WRITE_AUDIT",
            "ABEND_HANDLER",
            "REG_REPORT",
        ]
        for t in expected:
            assert t in targets, f"{t} not found in call targets"
        # PLIRETC is a built-in subroutine, not a program (#42).
        assert "PLIRETC" not in targets

    def test_top_level_calls(self, prog):
        top = [c for c in prog.calls if len(c.nesting) == 0]
        top_targets = {c.target for c in top}
        assert "BATCH_INIT" in top_targets
        assert "SQLCONN" in top_targets
        assert "SQLDISCONN" in top_targets
        assert "BATCH_CLOSE" in top_targets
        assert "PLIRETC" in top_targets

    def test_calls_inside_main_loop(self, prog):
        in_loop = [c for c in prog.calls if any(n.type == "DO" for n in c.nesting)]
        assert len(in_loop) > 10

    def test_fraud_check_is_conditional(self, prog):
        fraud = [c for c in prog.calls if c.target == "FRAUD_CHECK"]
        assert len(fraud) == 1
        types = [n.type for n in fraud[0].nesting]
        assert "IF" in types or "DO" in types

    def test_else_if_chain_does_not_leak(self, prog):
        reg = [c for c in prog.calls if c.target == "REG_REPORT"]
        assert len(reg) == 1
        types = [n.type for n in reg[0].nesting]
        assert "ELSE" not in types

    def test_json_roundtrip(self, prog):
        data = json.loads(prog.to_json())
        assert data["program_name"] == "ACCTUPDT"
        assert data["statistics"]["total_calls"] > 20
        assert data["statistics"]["total_includes"] == 7


# -- Insurance CICS: POLCLAIM --


class TestEnterpriseInsurance:
    @pytest.fixture
    def prog(self, parser):
        return parser.parse_file(SAMPLES_DIR / "enterprise_insurance.pl1").ast

    def test_program_name(self, prog):
        assert prog.program_name == "POLCLAIM"

    def test_includes(self, prog):
        members = [i.member_name for i in prog.includes]
        assert "DFHAID" in members
        assert "SQLCA" in members
        assert "CLAIMREC" in members
        assert "MQHDR" in members
        assert len(prog.includes) == 8

    def test_internal_proc_filtered(self, prog):
        targets = prog.call_targets
        assert "PROCESS_CLAIM" not in targets
        assert "VALIDATE_CLAIM" in targets
        assert "DB2_FETCH_POLICY" in targets
        assert "CALC_PAYMENT" in targets
        assert "MQ_PUT" in targets

    def test_select_when_nesting(self, prog):
        send_help = [c for c in prog.calls if c.target == "SEND_HELP_MAP"]
        assert len(send_help) == 1
        types = [n.type for n in send_help[0].nesting]
        assert "SELECT" in types
        assert "WHEN" in types

    def test_otherwise_nesting(self, prog):
        otherwise_calls = [
            c for c in prog.calls if any(n.type == "OTHERWISE" for n in c.nesting)
        ]
        targets = {c.target for c in otherwise_calls}
        assert "SEND_ERROR_MAP" in targets

    def test_cics_return_calls(self, prog):
        returns = [c for c in prog.calls if c.target == "CICS_RETURN_TRANS"]
        assert len(returns) >= 5

    def test_key_call_targets(self, prog):
        targets = prog.call_targets
        expected = [
            "CICS_INIT",
            "CICS_RECEIVE_MAP",
            "CICS_RETURN_TRANS",
            "SEND_ERROR_MAP",
            "SEND_EMPTY_MAP",
            "SEND_HELP_MAP",
            "VALIDATE_CLAIM",
            "DB2_FETCH_POLICY",
            "DB2_INSERT_CLAIM",
            "DB2_COMMIT",
            "DB2_ROLLBACK",
            "CALC_PAYMENT",
            "COVERAGE_CHECK",
            "DUPL_CLAIM_CHECK",
            "FORMAT_MQ_MSG",
            "MQ_PUT",
            "SEND_CONFIRM_MAP",
        ]
        for t in expected:
            assert t in targets, f"{t} not found in call targets"


# -- Payroll batch: PAYROLL --


class TestEnterprisePayroll:
    @pytest.fixture
    def prog(self, parser):
        return parser.parse_file(SAMPLES_DIR / "enterprise_payroll.pl1").ast

    def test_program_name(self, prog):
        assert prog.program_name == "PAYROLL"

    def test_includes(self, prog):
        members = [i.member_name for i in prog.includes]
        assert "SQLCA" in members
        assert "EMPMSTR" in members
        assert "TAXRATE" in members
        assert "GLPOST" in members
        assert "DATEUTIL" in members
        assert "MATHUTIL" in members
        assert len(prog.includes) == 10

    def test_select_when_do_blocks(self, prog):
        hourly = [c for c in prog.calls if c.target == "CALC_HOURLY_PAY"]
        salary = [c for c in prog.calls if c.target == "CALC_SALARY_PAY"]
        commission = [c for c in prog.calls if c.target == "CALC_COMMISSION_PAY"]

        assert len(hourly) == 1
        assert len(salary) == 1
        assert len(commission) == 1

        for call in [hourly[0], salary[0], commission[0]]:
            types = [n.type for n in call.nesting]
            assert "DO" in types
            assert "WHEN" in types or "SELECT" in types

    def test_conditional_fica_calculation(self, prog):
        fica = [c for c in prog.calls if c.target == "CALC_FICA"]
        medicare = [c for c in prog.calls if c.target == "CALC_MEDICARE_ONLY"]

        assert len(fica) == 1
        assert len(medicare) == 1

        fica_types = [n.type for n in fica[0].nesting]
        assert "IF" in fica_types

        med_types = [n.type for n in medicare[0].nesting]
        assert "ELSE" in med_types

    def test_direct_deposit_vs_check(self, prog):
        dd = [c for c in prog.calls if c.target == "WRITE_DD_RECORD"]
        check = [c for c in prog.calls if c.target == "WRITE_CHECK_RECORD"]

        assert len(dd) == 1
        assert len(check) == 1

        dd_types = [n.type for n in dd[0].nesting]
        check_types = [n.type for n in check[0].nesting]

        assert "IF" in dd_types
        assert "ELSE" in check_types

    def test_gl_post_after_db2_update(self, prog):
        gl = [c for c in prog.calls if c.target == "GL_POST_ENTRY"]
        assert len(gl) == 1
        types = [n.type for n in gl[0].nesting]
        assert "DO" in types
        assert "IF" not in types
        assert "ELSE" not in types

    def test_wrap_up_calls_are_top_level(self, prog):
        top = {c.target for c in prog.calls if len(c.nesting) == 0}
        assert "SQLDISCONN" in top
        assert "PRINT_CONTROL_TOTALS" in top
        assert "GEN_941_REPORT" in top
        assert "PAY_CLOSE" in top
        assert "PLIRETC" in top

    def test_total_calls(self, prog):
        assert len(prog.calls) >= 30

    def test_unique_dependencies(self, prog):
        assert len(prog.dependencies) >= 30


# -- Cross-program: ELSE IF chain pattern --


class TestElseIfChainPattern:
    def test_else_if_chain_three_deep(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN DO;
            CALL PATH_A;
          END;
          ELSE IF RC = 4 THEN DO;
            CALL PATH_B;
          END;
          ELSE IF RC = 8 THEN DO;
            CALL PATH_C;
          END;
          ELSE DO;
            CALL PATH_DEFAULT;
          END;
          CALL AFTER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        m = {c.target: [n.type for n in c.nesting] for c in prog.calls}

        assert "IF" in m["PATH_A"]
        assert "ELSE" in m["PATH_B"]
        assert "ELSE" in m["PATH_C"]
        assert "ELSE" in m["PATH_DEFAULT"]
        assert m["AFTER"] == []

    def test_else_if_with_single_statements(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL PATH_A;
          ELSE IF RC = 4 THEN
            CALL PATH_B;
          ELSE
            CALL PATH_C;
          CALL AFTER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        m = {c.target: [n.type for n in c.nesting] for c in prog.calls}

        assert m["PATH_A"] == ["IF"]
        assert "ELSE" in m["PATH_B"]
        assert "ELSE" in m["PATH_C"]
        assert m["AFTER"] == []

    def test_else_if_mixed_do_and_single(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN DO;
            CALL A1;
            CALL A2;
          END;
          ELSE IF RC = 4 THEN
            CALL B;
          ELSE DO;
            CALL C1;
            CALL C2;
          END;
          CALL AFTER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        m = {c.target: [n.type for n in c.nesting] for c in prog.calls}

        assert "IF" in m["A1"]
        assert "ELSE" in m["B"]
        assert "ELSE" in m["C1"]
        assert m["AFTER"] == []
