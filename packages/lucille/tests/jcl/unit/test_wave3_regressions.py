"""Wave-3 regression tests for lucille.jcl."""

from __future__ import annotations

import pytest

from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.condition_parser import AbendCodeCondition, parse_condition
from lucille.jcl.include_loader import DictMemberLoader, resolve_includes_with_origins
from lucille.jcl.program_profiles import analyze_job
from lucille.jcl.program_profiles._launched import (
    IMS_BATCH_REGIONS,
    IMS_UTILITY_REGIONS,
    launched_programs,
)


@pytest.mark.unit
class TestImsUtilityRegions:
    @pytest.mark.parametrize(
        ("region", "pgm", "dbd"),
        [
            ("ULU", "DFSURGU0", "CUSTDBD"),
            ("UDR", "DFSURDB0", "CUSTDBD"),
            ("UPB", "DFSURPR0", "CUSTDBD"),
        ],
    )
    def test_dfsrrc00_utility_regions_extract_program_and_dbd(
        self, region: str, pgm: str, dbd: str
    ) -> None:
        assert region in IMS_UTILITY_REGIONS
        assert region in IMS_BATCH_REGIONS
        jcl = (
            "//IMSUTIL  JOB (ACCT),'IMS UTIL'\n"
            f"//S1       EXEC PGM=DFSRRC00,PARM=({region},{pgm},{dbd})\n"
        )
        (analysis,) = analyze_job(parse_jcl(jcl))
        assert analysis.invoked_programs == [pgm]
        assert f"DBD: {dbd}" in analysis.notes
        (launched,) = launched_programs("DFSRRC00", parm=f"{region},{pgm},{dbd}")
        assert launched.name == pgm
        assert launched.region == region
        assert launched.psb == dbd


@pytest.mark.unit
class TestInstreamDdPositionSymbols:
    def test_set_between_exec_and_instream_dd_direct_and_via_include(self) -> None:
        loader = DictMemberLoader(
            {"SETINC": "// SET V2=FROMINC\n//DD1 DD DSN=APP.&V2,DISP=SHR\n"}
        )
        jcl = """\
//EJOB     JOB (ACCT),'E'
//         EXPORT SYMLIST=*
//         SET V1=BEFORE
//S1       EXEC PGM=IEBGENER
//         SET V1=AFTEREXEC
//         INCLUDE MEMBER=SETINC
//SYSUT1   DD *,SYMBOLS=JCLONLY
V1=&V1 V2=&V2
/*
"""
        job = parse_jcl(jcl, include_loader=loader)
        dds = {d.name: d for d in job.steps[0].dd_statements}
        assert dds["DD1"].dataset_name == "APP.FROMINC"
        assert dds["SYSUT1"].inline_data == "V1=AFTEREXEC V2=FROMINC"

    def test_export_and_set_coded_between_exec_and_instream_dd(self) -> None:
        jcl = """\
//EJOB2    JOB (ACCT),'E2'
//S1       EXEC PGM=IEBGENER
//         EXPORT SYMLIST=(X)
//         SET X=LATEVAL
//SYSUT1   DD *,SYMBOLS=JCLONLY
X=&X
/*
"""
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].inline_data == "X=LATEVAL"

    def test_set_between_exec_and_instream_dd_inside_proc(self) -> None:
        jcl = """\
//PJOB     JOB (ACCT),'P'
//         EXPORT SYMLIST=*
//P1       PROC
//         SET PVAL=BEFORE
//PS1      EXEC PGM=IEBGENER
//         SET PVAL=AFTER
//SYSUT1   DD *,SYMBOLS=JCLONLY
PVAL=&PVAL
/*
//         PEND
//S1       EXEC P1
"""
        exploded = explode_job(parse_jcl(jcl))
        assert exploded.steps[0].dd_statements[0].inline_data == "PVAL=AFTER"


@pytest.mark.unit
class TestIncludeMaxDepthSymbols:
    def test_too_deep_records_expanded_symbol_from_same_member(self) -> None:
        loader = DictMemberLoader(
            {
                "L1": "// SET M=L2\n// INCLUDE MEMBER=&M\n",
                "L2": "//S2 EXEC PGM=IEFBR14\n",
            }
        )
        too_deep: set[str] = set()
        resolve_includes_with_origins(
            "//S1 EXEC PGM=IEFBR14\n// INCLUDE MEMBER=L1\n",
            loader,
            max_depth=1,
            too_deep=too_deep,
        )
        assert too_deep == {"L2"}


@pytest.mark.unit
class TestValueFirstAbendcc:
    @pytest.mark.parametrize(
        ("expr", "step", "code", "op", "negated"),
        [
            ("S0C7 = S1.ABENDCC", "S1", "S0C7", "EQ", False),
            ("U0100 EQ S1.ABENDCC", "S1", "U0100", "EQ", False),
            ("s0c4 ne abendcc", None, "S0C4", "NE", True),
            ("U0010 LT S1.ABENDCC", "S1", "U0010", "GT", False),
            ("S0C7 <= CALL1.PS1.ABENDCC", "CALL1.PS1", "S0C7", "GE", False),
        ],
    )
    def test_value_first_abendcc_forms(
        self, expr: str, step: str | None, code: str, op: str, negated: bool
    ) -> None:
        node = parse_condition(expr)
        assert isinstance(node, AbendCodeCondition)
        assert node.step_name == step
        assert node.code == code
        assert node.operator == op
        assert node.negated is negated

    def test_value_first_abendcc_rejects_bad_rhs(self) -> None:
        assert parse_condition("S0C7 = S1.RC") is None
        assert parse_condition("S0C7") is None


@pytest.mark.unit
class TestUnwrappedMultipleCond:
    def test_exec_unwrapped_multi_cond_flagged(self) -> None:
        jcl = """\
//CBAD     JOB (ACCT),'C'
//S1       EXEC PGM=P1
//S2       EXEC PGM=P2,COND=(4,LT),(8,EQ,S1)
"""
        findings = validate_jcl(jcl)
        assert any("unwrapped" in f.message.lower() for f in findings)

    def test_exec_unwrapped_cond_with_even_flagged(self) -> None:
        jcl = """\
//CBAD2    JOB (ACCT),'C'
//S1       EXEC PGM=P1
//S2       EXEC PGM=P2,COND=(4,LT),EVEN
"""
        findings = validate_jcl(jcl)
        assert any("unwrapped" in f.message.lower() for f in findings)

    def test_job_unwrapped_multi_cond_flagged(self) -> None:
        jcl = """\
//CBAD3    JOB (ACCT),'C',COND=(4,LT),(8,EQ)
//S1       EXEC PGM=P1
"""
        findings = validate_jcl(jcl)
        assert any("unwrapped" in f.message.lower() for f in findings)

    def test_properly_wrapped_multi_cond_clean(self) -> None:
        jcl = """\
//COK      JOB (ACCT),'C'
//S1       EXEC PGM=P1
//S2       EXEC PGM=P2,COND=((4,LT),(8,EQ,S1),EVEN)
"""
        assert validate_jcl(jcl) == []
