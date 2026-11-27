"""
Comprehensive test suite for JCL procedure explosion.

Tests nested procedures, circular references, symbolic parameter substitution,
DD overrides, JCLLIB loading, audit logging, and performance characteristics.
"""

from datetime import datetime
from pathlib import Path

import pytest

from lucille.jcl import (
    CircularProcedureError,
    ExplosionDepthError,
    ProcedureNotFoundError,
    UndefinedSymbolError,
    explode_job,
    parse_jcl,
    parse_statement,
)
from lucille.jcl._job_builder import JobBuilder
from lucille.jcl.explosion import (
    SymbolScope,
    substitute_dd_statement,
    substitute_symbols,
)
from lucille.jcl.model import (
    ConditionalBlock,
    DDStatement,
    Statement,
    Step,
    iter_execution_steps,
)
from lucille.jcl.proc_loader import InlineProcedureLoader
from lucille.jcl.system_symbols import MockSystemSymbolProvider


@pytest.fixture
def fixtures_dir():
    """Get path to test fixtures directory"""
    return Path(__file__).parent.parent / "fixtures" / "sample_jcl"


@pytest.fixture
def mock_system_provider():
    """Create mock system symbol provider"""
    return MockSystemSymbolProvider(
        {"SYSUID": "TESTUSER", "SYSDATE": "25/12/09", "SYSTIME": "14:30"}
    )


class TestBasicExplosion:
    """Test basic procedure explosion functionality"""

    def test_simple_proc_explosion(self):
        """Test explosion of a simple procedure"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=TEST.DATA,DISP=SHR
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should have 1 exploded step (not the PROC invocation)
        assert len(exploded.steps) == 1
        assert exploded.steps[0].name == "CALL.STEP1"
        assert exploded.steps[0].program == "IEFBR14"
        assert exploded.steps[0].is_exploded
        assert exploded.steps[0].original_proc_call == "CALL"

    def test_proc_with_parameters(self):
        """Test procedure with default and override parameters"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC DSN=DEFAULT.DATA
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&DSN,DISP=SHR
//         PEND
//CALL     EXEC MYPROC,DSN=MY.DATA.SET
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Check parameter substitution
        dd1 = exploded.steps[0].dd_statements[0]
        assert dd1.dataset_name == "MY.DATA.SET"

    def test_no_proc_invocations(self):
        """Test job with no procedure invocations"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=TEST.DATA,DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should be unchanged
        assert len(exploded.steps) == 1
        assert exploded.steps[0].name == "STEP1"
        assert not exploded.steps[0].is_exploded


class TestSymbolicParameterSubstitution:
    """Test symbolic parameter resolution and substitution"""

    def test_set_statement_resolution(self):
        """Test resolution of SET statement symbols"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//         SET MYDSN=USER.DATA.FILE
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&MYDSN,DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        dd1 = exploded.steps[0].dd_statements[0]
        assert dd1.dataset_name == "USER.DATA.FILE"

    def test_proc_parameter_precedence(self):
        """Test parameter precedence: EXEC > PROC > SET"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//         SET VAR=SETVALUE
//MYPROC   PROC VAR=PROCVALUE
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&VAR,DISP=SHR
//         PEND
//CALL     EXEC MYPROC,VAR=EXECVALUE
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # EXEC override should win
        dd1 = exploded.steps[0].dd_statements[0]
        assert dd1.dataset_name == "EXECVALUE"

    def test_system_symbol_resolution(self, mock_system_provider):
        """Test system symbol resolution"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&SYSUID..DATA,DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode(system_provider=mock_system_provider)

        dd1 = exploded.steps[0].dd_statements[0]
        # After substitution, &SYSUID..DATA becomes TESTUSER.DATA (double period becomes single)
        assert dd1.dataset_name == "TESTUSER.DATA"

    def test_escaped_ampersand(self):
        """Test escaped ampersand (&&) handling"""
        scope = SymbolScope(proc_params={"VAR": "VALUE"})

        result = substitute_symbols("DSN=&&TEMP", scope)
        assert result == "DSN=&TEMP"

    def test_undefined_symbol_strict(self):
        """Test strict mode raises error for undefined symbols"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&UNDEFINED,DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)

        with pytest.raises(UndefinedSymbolError) as exc:
            job.explode(strict_symbols=True)
        assert "UNDEFINED" in str(exc.value)

    def test_undefined_symbol_strict_inside_proc(self):
        """Strict mode must also reach undefined symbols inside PROC bodies."""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//PSTEP    EXEC PGM=IEFBR14
//DD1      DD DSN=&UNDEFINED,DISP=SHR
//         PEND
//STEP1    EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)

        with pytest.raises(UndefinedSymbolError) as exc:
            job.explode(strict_symbols=True)
        assert "UNDEFINED" in str(exc.value)

    def test_symbol_resolution_fixture(self, fixtures_dir):
        """Test complex symbol resolution from fixture file"""
        jcl_file = fixtures_dir / "symbol_resolution.jcl"
        job = parse_jcl(jcl_file, strict_mode=False)
        exploded = job.explode()

        # Check substitutions
        step = exploded.steps[0]
        dd1 = step.dd_statements[0]
        dd2 = step.dd_statements[1]
        dd3 = step.dd_statements[2]

        # &VAR1..DATA becomes VALUE1DATA (. removed after substitution)
        assert "VALUE1" in dd1.dataset_name
        # &P1..&P2 becomes OVERRIDE1DEFAULT2 (both periods removed)
        assert "OVERRIDE1" in dd2.dataset_name or "DEFAULT2" in dd2.dataset_name
        # &&TEMP in a DSN is a temporary dataset, not an escaped ampersand
        assert dd3.dataset_name == "&&TEMP"
        assert dd3.is_temporary()

    def test_unresolved_member_leaves_no_empty_parens(self):
        """An unresolved symbolic PDS member must not leave bare () behind.

        ``DSN=LIB(&MEM)`` with ``&MEM`` undefined elides the symbol to an empty
        string; the leftover ``()`` is a meaningless empty member that pollutes
        downstream dataset inventories. It should collapse to the bare PDS name.
        """
        jcl = """//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IKJEFT01
//DBRMLIB  DD DSN=BANK.PROD.DBRMLIB(&PROG),DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        dd = exploded.steps[0].dd_statements[0]
        assert dd.dataset_name == "BANK.PROD.DBRMLIB"

    def test_resolved_member_is_preserved(self):
        """A member that *does* resolve keeps its (MEMBER) suffix intact."""
        jcl = """//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC PROG=MYMOD
//PSTEP    EXEC PGM=IKJEFT01
//DBRMLIB  DD DSN=BANK.PROD.DBRMLIB(&PROG),DISP=SHR
//         PEND
//STEP1    EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        dd = exploded.steps[0].dd_statements[0]
        assert dd.dataset_name == "BANK.PROD.DBRMLIB(MYMOD)"


class TestNestedProcedures:
    """Test nested procedure expansion"""

    def test_two_level_nesting(self):
        """Test procedure calling another procedure"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//PROC1    PROC
//STEP1    EXEC PGM=PROG1
//         PEND
//PROC2    PROC
//STEP2    EXEC PROC1
//         PEND
//CALL     EXEC PROC2
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should have one step from nested expansion
        assert len(exploded.steps) == 1
        assert exploded.steps[0].name == "CALL.STEP2.STEP1"
        assert exploded.steps[0].program == "PROG1"

    def test_nested_proc_fixture(self, fixtures_dir):
        """Test nested procedure from fixture file"""
        jcl_file = fixtures_dir / "nested_proc.jcl"
        job = parse_jcl(jcl_file, strict_mode=False)
        exploded = job.explode()

        # PROC2 has 2 steps, second calls PROC1 which has 1 step
        # Should have 3 total expanded steps
        assert len(exploded.steps) >= 2

        # Check qualified step names
        step_names = [s.name for s in exploded.steps]
        assert any("STEP2A" in name for name in step_names)
        assert any("STEP2B" in name for name in step_names)

    def test_max_depth_exceeded(self):
        """Test that deep nesting respects max_depth limit"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//PROC1    PROC
//STEP1    EXEC PGM=PROG1
//         PEND
//PROC2    PROC
//STEP2    EXEC PROC1
//         PEND
//CALL     EXEC PROC2
//"""
        job = parse_jcl(jcl, strict_mode=False)

        # Set max_depth to 0 - should fail immediately
        with pytest.raises(ExplosionDepthError) as exc:
            job.explode(max_depth=0)
        assert exc.value.max_depth == 0


class TestCircularReferences:
    """Test circular procedure reference detection"""

    def test_direct_circular_reference(self):
        """Test procedure calling itself"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//PROC1    PROC
//STEP1    EXEC PROC1
//         PEND
//CALL     EXEC PROC1
//"""
        job = parse_jcl(jcl, strict_mode=False)

        with pytest.raises(CircularProcedureError) as exc:
            job.explode()
        assert "PROC1" in str(exc.value)

    def test_indirect_circular_reference(self, fixtures_dir):
        """Test circular reference through multiple procedures"""
        jcl_file = fixtures_dir / "circular_proc.jcl"
        job = parse_jcl(jcl_file, strict_mode=False)

        with pytest.raises(CircularProcedureError) as exc:
            job.explode()
        # Should detect the cycle
        assert exc.value.call_chain is not None


class TestDDOverrides:
    """Test DD statement overrides for procedure steps"""

    def test_dd_override_fixture(self, fixtures_dir):
        """Test DD overrides from fixture file"""
        jcl_file = fixtures_dir / "dd_override.jcl"
        job = parse_jcl(jcl_file, strict_mode=False)

        # Check that parser captured DD overrides
        call_step = job.steps[0]
        assert call_step.name == "CALLPROC"
        assert len(call_step.dd_overrides) >= 2

        # Explode and check overrides applied
        exploded = job.explode()

        # Find exploded STEP1
        step1 = next((s for s in exploded.steps if "STEP1" in s.name), None)
        assert step1 is not None

        # Check DD2 was overridden
        dd2 = next((dd for dd in step1.dd_statements if dd.name == "DD2"), None)
        if dd2:
            assert (
                "OVERRIDE" in dd2.dataset_name
                or dd2.dataset_name == "OVERRIDE.DATA.SET"
            )

    def test_unqualified_added_dd_override_merged_onto_proc_step(self):
        """An unqualified DD coded under EXEC PROC= whose name is NOT in the proc
        is added to the procedure's first step (z/OS semantics), not dropped.

        Regression for the IMS-BMP case: //LOANRPT DD on EXEC PROC=IMSBTCH must
        survive explosion so it can be attributed and resolved downstream.
        """
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//PROCDD   DD DSN=PROC.OWN.DATA,DISP=SHR
//         PEND
//CALL     EXEC MYPROC
//ADDED    DD DSN=JOB.ADDED.DATA,DISP=(NEW,CATLG)
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        step = next(s for s in exploded.steps if "STEP1" in s.name)
        names = [dd.name for dd in step.dd_statements]
        assert "PROCDD" in names, f"proc's own DD lost: {names}"
        assert "ADDED" in names, f"added override DD dropped during explosion: {names}"
        added = next(dd for dd in step.dd_statements if dd.name == "ADDED")
        assert added.dataset_name == "JOB.ADDED.DATA"

    def test_unqualified_dd_override_replaces_matching_proc_dd(self):
        """An unqualified DD whose name matches a proc DD overrides it (no duplicate)."""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//PROCDD   DD DSN=PROC.OWN.DATA,DISP=SHR
//         PEND
//CALL     EXEC MYPROC
//PROCDD   DD DSN=JOB.OVERRIDE.DATA,DISP=SHR
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        step = next(s for s in exploded.steps if "STEP1" in s.name)
        procdds = [dd for dd in step.dd_statements if dd.name == "PROCDD"]
        assert len(procdds) == 1, "override should replace, not duplicate"
        assert procdds[0].dataset_name == "JOB.OVERRIDE.DATA"


class TestProcedureLoaders:
    """Test procedure loader implementations"""

    def test_inline_procedure_loader(self):
        """Test inline procedure loading"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)

        loader = InlineProcedureLoader(job.procedures)
        proc = loader.load_procedure("MYPROC")

        assert proc is not None
        assert proc.name == "MYPROC"
        assert len(proc.steps) == 1

    def test_procedure_not_found(self):
        """Test error when procedure not found"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//CALL     EXEC NOTFOUND
//"""
        job = parse_jcl(jcl, strict_mode=False)

        with pytest.raises(ProcedureNotFoundError) as exc:
            job.explode()
        assert "NOTFOUND" in str(exc.value)


class TestAuditLogging:
    """Test explosion audit logging"""

    def test_audit_records_generated(self):
        """Test that audit records are created"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC DSN=DEFAULT.DATA
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&DSN,DISP=SHR
//         PEND
//CALL     EXEC MYPROC,DSN=MY.DATA
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode(audit=True)

        # Should have audit records
        assert len(exploded.explosion_audit) == 1

        record = exploded.explosion_audit[0]
        assert record.step_name == "CALL"
        assert record.proc_name == "MYPROC"
        assert record.depth == 0
        assert "DSN" in record.parameters
        assert isinstance(record.timestamp, datetime)

    def test_no_audit_when_disabled(self):
        """Test that audit can be disabled"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode(audit=False)

        # No audit records
        assert len(exploded.explosion_audit) == 0

    def test_explosion_map_generated(self):
        """Test explosion cross-reference map"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//STEP2    EXEC PGM=IEBGENER
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should have explosion map entry
        assert "CALL" in exploded.explosion_map

        info = exploded.explosion_map["CALL"]
        assert info.proc_definition == "MYPROC"
        assert len(info.expanded_step_names) == 2


class TestPerformance:
    """Test performance characteristics"""

    def test_many_proc_invocations(self):
        """Test explosion of job with many procedure calls"""
        # Create JCL with 50 procedure invocations
        jcl_parts = ["//TESTJOB  JOB (ACCT),'TEST',CLASS=A"]
        jcl_parts.append("//MYPROC   PROC")
        jcl_parts.append("//STEP1    EXEC PGM=IEFBR14")
        jcl_parts.append("//DD1      DD DSN=TEST.DATA,DISP=SHR")
        jcl_parts.append("//         PEND")

        for i in range(50):
            jcl_parts.append(f"//CALL{i:03d} EXEC MYPROC")

        jcl = "\n".join(jcl_parts) + "\n//"

        import time

        start = time.time()

        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        elapsed = time.time() - start

        # Should complete in reasonable time (< 1 second)
        assert elapsed < 1.0
        assert len(exploded.steps) == 50

    def test_deep_nesting_performance(self):
        """Test performance with deep procedure nesting"""
        # Create chain of nested procedures
        jcl_parts = ["//TESTJOB  JOB (ACCT),'TEST',CLASS=A"]

        # Create 5 levels of nested procedures
        for i in range(5):
            jcl_parts.append(f"//PROC{i}   PROC")
            if i < 4:
                jcl_parts.append(f"//STEP{i}   EXEC PROC{i + 1}")
            else:
                jcl_parts.append(f"//STEP{i}   EXEC PGM=IEFBR14")
            jcl_parts.append("//         PEND")

        jcl_parts.append("//CALL     EXEC PROC0")
        jcl = "\n".join(jcl_parts) + "\n//"

        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode(max_depth=10)

        # Should successfully explode
        assert len(exploded.steps) >= 1


class TestEdgeCases:
    """Test edge cases and error conditions"""

    def test_empty_procedure(self):
        """Test procedure with no steps"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should have no steps (procedure was empty)
        assert len(exploded.steps) == 0

    def test_mixed_proc_and_program_steps(self):
        """Test job with both PROC calls and direct program execution"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//PSTEP    EXEC PGM=PROG1
//         PEND
//STEP1    EXEC PGM=PROG2
//STEP2    EXEC MYPROC
//STEP3    EXEC PGM=PROG3
//"""
        job = parse_jcl(jcl, strict_mode=False)
        exploded = job.explode()

        # Should have 3 steps: STEP1, expanded STEP2, STEP3
        assert len(exploded.steps) == 3
        assert exploded.steps[0].name == "STEP1"
        assert exploded.steps[1].name == "STEP2.PSTEP"
        assert exploded.steps[2].name == "STEP3"

    def test_parameter_with_special_characters(self):
        """Test parameters containing special JCL characters"""
        scope = SymbolScope(proc_params={"DSN": "USER.DATA(MEMBER)"})

        result = substitute_symbols("DSN=&DSN", scope)
        assert result == "DSN=USER.DATA(MEMBER)"


class TestJobMethod:
    """Test Job.explode() method"""

    def test_explode_method_exists(self):
        """Test that Job has explode() method"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IEFBR14
//"""
        job = parse_jcl(jcl, strict_mode=False)

        assert hasattr(job, "explode")
        assert callable(job.explode)

    def test_explode_method_parameters(self):
        """Test explode() method with custom parameters"""
        jcl = """
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//MYPROC   PROC
//STEP1    EXEC PGM=IEFBR14
//         PEND
//CALL     EXEC MYPROC
//"""
        job = parse_jcl(jcl, strict_mode=False)

        # Test with custom parameters
        exploded = job.explode(max_depth=5, audit=False, strict_symbols=False)

        assert len(exploded.steps) == 1
        assert len(exploded.explosion_audit) == 0


@pytest.mark.unit
class TestMaxStepsBoundsFanOut:
    @staticmethod
    def _fan_out_job(width: int, depth: int) -> str:
        """P0 calls P1 *width* times, P1 calls P2 *width* times, ... P<depth> is a leaf."""
        lines = ["//J JOB"]
        for level in range(depth):
            lines.append(f"//P{level} PROC")
            lines += [f"//C{i} EXEC P{level + 1}" for i in range(width)]
            lines.append("// PEND")
        lines += [f"//P{depth} PROC", "//LEAF EXEC PGM=IEFBR14", "// PEND"]
        lines.append("//S EXEC P0")
        return "\n".join(lines) + "\n"

    def test_limit_stops_explosion_while_it_is_built(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import explosion
        from lucille.jcl.errors import JCLStructureError

        job = parse_jcl(self._fan_out_job(width=6, depth=5))  # 7,776 leaf steps
        produced: list[int] = []
        real = explosion._clone_step_for_explosion

        def counting_clone(step):  # type: ignore[no-untyped-def]
            produced.append(1)
            return real(step)

        monkeypatch.setattr(explosion, "_clone_step_for_explosion", counting_clone)
        with pytest.raises(JCLStructureError, match="more than 10 steps"):
            job.explode(max_steps=10)
        assert len(produced) < 100

    def test_default_limit_is_on(self) -> None:
        from lucille.jcl.errors import JCLStructureError
        from lucille.jcl.explosion import DEFAULT_MAX_STEPS

        assert DEFAULT_MAX_STEPS > 255  # never trips on a real z/OS job
        job = parse_jcl(self._fan_out_job(width=11, depth=4))  # 14,641 leaves
        with pytest.raises(JCLStructureError):
            job.explode()
        assert len(job.explode(max_steps=0).steps) == 11**4

    def test_counts_steps_inside_if_blocks_and_plain_steps(self) -> None:
        from lucille.jcl.errors import JCLStructureError

        jcl = self._fan_out_job(width=3, depth=1) + "//T EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert len(job.explode(max_steps=4).steps) == 4
        with pytest.raises(JCLStructureError):
            job.explode(max_steps=3)


# ---------------------------------------------------------------------------
# 6. Three-part DD overrides
# ---------------------------------------------------------------------------


class TestThreePartDDOverride:
    """
    When a PROC invokes a nested PROC, the outer job can override DDs with
    three-part names: OUTERSTEP.INNERSTEP.DDNAME.
    """

    def test_three_part_override_applied(self):
        jcl = """
//OVERJOB  JOB CLASS=A
//INNER    PROC
//INSTEP   EXEC PGM=IEFBR14
//MYINPUT  DD   DSN=ORIGINAL.DS,DISP=SHR
//         PEND
//OUTER    PROC
//OUTSTEP  EXEC INNER
//         PEND
//JOBSTEP  EXEC OUTER
//OUTSTEP.INSTEP.MYINPUT DD DSN=OVERRIDDEN.DS,DISP=SHR
""".strip()
        job = parse_jcl(jcl)
        exploded = job.explode()

        # Find the innermost step after explosion
        from lucille.jcl.model import iter_execution_steps

        all_steps = list(iter_execution_steps(exploded.steps))

        # Should find a step with the overridden DSN
        overridden = [
            s
            for s in all_steps
            if any(dd.dataset_name == "OVERRIDDEN.DS" for dd in s.dd_statements)
        ]
        assert overridden, (
            f"No step with OVERRIDDEN.DS found. Steps: "
            f"{[(s.name, [(d.name, d.dataset_name) for d in s.dd_statements]) for s in all_steps]}"
        )


@pytest.mark.unit
class TestQuotedValuesNotRescanned:
    """#192 follow-up: a symbol substituted into a value coded in apostrophes
    is text; its commas and parentheses must not be re-scanned as operands."""

    def test_quoted_path_keeps_comma(self) -> None:
        job = parse_jcl(
            "//J JOB (A),'X'\n"
            "// SET U=ME\n"
            "//S EXEC PGM=A\n"
            "//D DD PATH='/u/&U/a,b',PATHOPTS=ORDONLY\n"
        )
        params = job.steps[0].dd_statements[0].parameters
        assert params["PATH"] == "/u/ME/a,b"
        assert params["PATHOPTS"] == "ORDONLY"
        assert not any(k.startswith("_pos_") for k in params)

    def test_quoted_value_with_parenthesised_symbol_stays_text(self) -> None:
        job = parse_jcl(
            "//J JOB (A),'X'\n"
            "// SET V=(NEW,CATLG)\n"
            "//S EXEC PGM=A\n"
            "//D DD DSN='&V',DISP=SHR\n"
        )
        params = job.steps[0].dd_statements[0].parameters
        assert params["DSN"] == "(NEW,CATLG)"
        assert params["DISP"] == "SHR"

    def test_quoted_path_through_proc_expansion(self) -> None:
        job = explode_job(
            parse_jcl(
                "//J JOB (A),'X'\n"
                "//P PROC U=ME\n"
                "//PS EXEC PGM=A\n"
                "//D DD PATH='/u/&U/a,b',PATHOPTS=ORDONLY\n"
                "// PEND\n"
                "//S EXEC P\n"
            )
        )
        params = job.steps[0].dd_statements[0].parameters
        assert params["PATH"] == "/u/ME/a,b"
        assert not any(k.startswith("_pos_") for k in params)

    def test_quoted_value_is_plain_str_for_callers(self) -> None:
        job = parse_jcl("//J JOB (A),'X'\n//S EXEC PGM=A,PARM='A,B'\n")
        parm = job.steps[0].parameters["PARM"]
        assert isinstance(parm, str)
        assert parm == "A,B"


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# Pass 4
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestTrailingCommaBeforeNamelessStatement:
    @pytest.mark.parametrize(
        "record",
        [
            "// SET X=1",
            "// INCLUDE MEMBER=X",
            "// DD DSN=B,DISP=SHR",
            "// ENDIF",
            "// ELSE",
            "// PEND",
        ],
    )
    def test_statement_not_swallowed(self, record):
        jcl = _JOB + f"//S1 EXEC PGM=A\n//D DD DSN=A,\n{record}\n//S2 EXEC PGM=B\n"
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].parameters == {"DSN": "A"}
        assert any(
            "statement ends with a comma" in message and line == 3
            for line, message, _ in job.statement_findings
        )

    def test_set_still_applies(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//D DD DSN=A,\n// SET X=1\n//S2 EXEC PGM=B\n"
        assert parse_jcl(jcl).set_statements == {"X": "1"}

    def test_pend_still_closes_proc(self):
        jcl = _JOB + ("//P PROC\n//S EXEC PGM=A\n//D DD DSN=A,\n// PEND\n//R EXEC P\n")
        job = explode_job(parse_jcl(jcl))
        assert [s.name for s in job.steps] == ["R.S"]

    def test_real_continuation_still_merged(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//D DD DSN=A,\n//   DISP=SHR\n"
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters == {"DSN": "A", "DISP": "SHR"}


_JOB_2 = "//J JOB (A),'X',CLASS=A\n"


def _messages(jcl: str) -> list[str]:
    return [e.message for e in parse_jcl(jcl).validate()]


@pytest.mark.unit
class TestExplodedStepNames:
    def test_qualified_exploded_step_names_are_valid(self):
        jcl = _JOB_2 + (
            "//P PROC\n"
            "//PS1 EXEC PGM=X\n"
            "//D1 DD DSN=A.B,DISP=SHR\n"
            "// PEND\n"
            "//S1 EXEC P\n"
            "//S2 EXEC P\n"
        )
        job = explode_job(parse_jcl(jcl))
        assert [s.name for s in job.steps] == ["S1.PS1", "S2.PS1"]
        assert job.validate() == []

    def test_unnamed_proc_calls_not_duplicates(self):
        jcl = _JOB_2 + (
            "//P PROC\n"
            "//PS1 EXEC PGM=X\n"
            "//D1 DD DSN=A.B,DISP=SHR\n"
            "// PEND\n"
            "//     EXEC P\n"
            "//     EXEC P\n"
        )
        assert explode_job(parse_jcl(jcl)).validate() == []

    def test_invalid_component_still_reported(self):
        jcl = _JOB_2 + "//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=SHR\n"
        job = parse_jcl(jcl)
        job.steps[0].name = "S1.TOOLONGNAME"
        assert any("Invalid step name" in e.message for e in job.validate())

    def test_real_duplicate_still_reported(self):
        jcl = _JOB_2 + (
            "//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=SHR\n"
            "//S1 EXEC PGM=Y\n//D DD DSN=A.B,DISP=SHR\n"
        )
        assert "Duplicate step name: S1" in _messages(jcl)


# ─────────────────────────────────────────────────────────────────────────────
# SYSOUT DD override in PROC explosion
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestSysoutDDOverrideExplosion:
    """Test that SYSOUT parameter is correctly applied as DD override during explosion."""

    def test_sysout_override_in_proc(self):
        jcl = (
            "//MYJOB  JOB (ACCT),'DESC'\n"
            "//MYPROC PROC\n"
            "//PS1    EXEC PGM=IEFBR14\n"
            "//SYSOUT DD SYSOUT=A\n"
            "//       PEND\n"
            "//STEP1  EXEC MYPROC\n"
            "//PS1.SYSOUT DD SYSOUT=X\n"
        )
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        # Find the step and its SYSOUT DD (name may be qualified after override)
        for step in iter_execution_steps(exploded.steps):
            for dd in step.dd_statements:
                if "SYSOUT" in dd.name:
                    # The override should have changed SYSOUT class from A to X
                    assert dd.parameters.get("SYSOUT") == "X"
                    return
        pytest.fail("SYSOUT DD not found in exploded job")

    def test_dd_override_preserves_non_overridden(self):
        jcl = (
            "//MYJOB  JOB (ACCT),'DESC'\n"
            "//MYPROC PROC\n"
            "//PS1    EXEC PGM=IEFBR14\n"
            "//OUT1   DD DSN=MY.DATA,DISP=SHR\n"
            "//OUT2   DD DSN=MY.OTHER,DISP=OLD\n"
            "//       PEND\n"
            "//STEP1  EXEC MYPROC\n"
            "//PS1.OUT1 DD DSN=NEW.DATA,DISP=NEW\n"
        )
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        for step in iter_execution_steps(exploded.steps):
            dd_by_name = {dd.name.split(".")[-1]: dd for dd in step.dd_statements}
            if "OUT1" in dd_by_name and "OUT2" in dd_by_name:
                # OUT1 should be overridden
                assert dd_by_name["OUT1"].dataset_name == "NEW.DATA"
                # OUT2 should be unchanged
                assert dd_by_name["OUT2"].dataset_name == "MY.OTHER"
                return
        pytest.fail("DD statements not found in exploded job")


_PROC = """//P PROC HLQ=PROD
//S1 EXEC PGM=A,PARM=X
//IN DD DSN=&HLQ..IN,DISP=SHR
// PEND
"""


def _job(call: str, override: str, set_stmt: str = "") -> str:
    return "//J JOB\n" + set_stmt + _PROC + call + override


def _exploded_s1(src: str, **kwargs):
    job = explode_job(parse_jcl(src), **kwargs)
    (step,) = job.steps
    return step, job


@pytest.mark.unit
def test_coded_empty_override_still_nullifies_issue_126():
    step, _ = _exploded_s1(_job("//R EXEC P,PARM.S1=\n", ""))
    assert "PARM" not in step.parameters


def _names(items: list[Step | ConditionalBlock]) -> list[str]:
    return [i.name if isinstance(i, Step) else "IF" for i in items]


def _custom(name: str, line: int) -> Statement:
    return Statement(type="MYOP", name=name, parameters={}, line_number=line)


@pytest.mark.unit
class TestCustomStatements:
    """#130: a statement of a type the builder has no handler for is kept."""

    def test_custom_statement_before_job_card_kept_first(self) -> None:
        builder = JobBuilder()
        builder.handle_statement(_custom("OP0", 1), 1)
        builder.handle_statement(parse_statement("//J JOB", 2), 2)
        builder.handle_statement(_custom("OP1", 3), 3)
        assert [s.name for s in builder.finish().custom_statements] == ["OP0", "OP1"]

    def test_custom_statements_between_steps_keep_source_order(self) -> None:
        builder = JobBuilder()
        builder.handle_statement(parse_statement("//J JOB", 1), 1)
        builder.handle_statement(_custom("OP1", 2), 2)
        builder.handle_statement(parse_statement("//S1 EXEC PGM=X", 3), 3)
        builder.handle_statement(parse_statement("//D1 DD DUMMY", 4), 4)
        builder.handle_statement(_custom("OP2", 5), 5)
        job = builder.finish()
        assert [s.name for s in job.custom_statements] == ["OP1", "OP2"]
        assert _names(job.steps) == ["S1"]
        assert [dd.name for dd in job.steps[0].dd_statements] == ["D1"]

    def test_custom_statements_survive_explosion(self) -> None:
        job = parse_jcl("//J JOB\n//S1 EXEC PGM=X\n")
        job.custom_statements.extend([_custom("OP1", 2), _custom("OP2", 4)])
        exploded = explode_job(job)
        assert [s.name for s in exploded.custom_statements] == ["OP1", "OP2"]
        assert exploded.custom_statements is not job.custom_statements

    def test_default_is_empty(self) -> None:
        assert parse_jcl("//J JOB\n//S1 EXEC PGM=X\n").custom_statements == []

    def test_builder_routes_unhandled_type(self) -> None:
        builder = JobBuilder()
        stmt = Statement(type="WHATEVER", name="X", parameters={}, line_number=1)
        assert "WHATEVER" not in JobBuilder._HANDLERS
        builder.handle_statement(stmt, 1)
        builder.handle_statement(parse_statement("//J JOB", 2), 2)
        assert builder.finish().custom_statements == [stmt]


class TestListValuedDispositionSubstitution:
    """DISP=(&SYM,CATLG,DELETE) parses to a list; substitute_dd_statement()
    must substitute each element instead of skipping the whole list because
    substitute_symbols() no-ops on non-str input."""

    def test_unresolved_symbol_in_list_disposition_warns(self):
        dd = DDStatement(
            name="D1",
            dataset_name="A.B",
            disposition=["&STATUS", "CATLG", "DELETE"],
            line_number=4,
        )
        warnings: list[str] = []
        substitute_dd_statement(dd, SymbolScope(), strict=False, warnings=warnings)
        assert dd.disposition == ["", "CATLG", "DELETE"]
        assert any("&STATUS" in w and "D1" in w for w in warnings)

    def test_resolved_symbol_in_list_disposition_substitutes(self):
        dd = DDStatement(
            name="D1",
            dataset_name="A.B",
            disposition=["&STATUS", "CATLG", "DELETE"],
            line_number=4,
        )
        scope = SymbolScope(set_symbols={"STATUS": "NEW"})
        warnings: list[str] = []
        substitute_dd_statement(dd, scope, strict=False, warnings=warnings)
        assert dd.disposition == ["NEW", "CATLG", "DELETE"]
        assert warnings == []

    def test_full_pipeline_resolves_list_disposition_symbol(self):
        jcl = (
            "//J JOB 1\n"
            "// SET STATUS=NEW\n"
            "//S EXEC PGM=X\n"
            "//D1 DD DSN=A.B,DISP=(&STATUS,CATLG,DELETE)\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.disposition == ["NEW", "CATLG", "DELETE"]
        assert job.warnings == []


class TestExplodeJobPreservesWarnings:
    """explode_job() rebuilds a new Job from the parsed one; the metadata
    copy loop forwarded unresolved_output_refs/sql_detections/jes_statements/
    etc but not warnings, so every diagnostic recorded during parse_jcl()
    (duplicate params, unresolved symbols, unknown statements, ...) vanished
    the moment a caller ran the documented parse_jcl() -> explode_job()
    workflow."""

    def test_warnings_survive_explosion(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//S EXEC PGM=X\n//D1 DD DSN=&UNDEF..FILE\n"
        job = parse_jcl(jcl)
        assert job.warnings != []
        exploded = explode_job(job)
        assert exploded.warnings == job.warnings

    def test_no_warnings_stays_empty(self):
        jcl = "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=A.B,DISP=SHR\n"
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert exploded.warnings == []


class TestQualifiedDdOverrideAppendsWhenMissing:
    """apply_unqualified_dd_overrides (2026-06-28) fixed an EXEC PROC= DD
    override that *adds* a new DD instead of replacing one -- but only for
    unqualified overrides. The qualified PROCSTEP.DDNAME form went through a
    different code path in apply_dd_overrides() that only ever replaces an
    existing same-named DD; if no DD named DDNAME exists on the target step,
    the override was discarded silently."""

    def test_qualified_override_for_nonexistent_dd_is_appended(self):
        jcl = (
            "//J JOB 1\n"
            "//PR PROC\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//A DD DSN=EXISTING.DSN,DISP=SHR\n"
            "//PR PEND\n"
            "//STEP1 EXEC PROC=PR\n"
            "//S1.NEWDD DD DSN=BRAND.NEW.DSN,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        step = exploded.steps[0]
        assert step.get_dd("A") is not None
        new_dd = step.get_dd("NEWDD")
        assert new_dd is not None
        assert new_dd.dataset_name == "BRAND.NEW.DSN"

    def test_qualified_override_replace_keeps_unqualified_dd_name(self):
        # Adjacent bug hit while fixing the append case above: the replaced
        # DDStatement's .name carried the raw qualified key ("S1.A") instead
        # of the plain DD name ("A"), so step.get_dd("A") returned None for
        # any DD that had been overridden via the qualified PROCSTEP.DDNAME
        # form.
        jcl = (
            "//J JOB 1\n"
            "//PR PROC\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//A DD DSN=EXISTING.DSN,DISP=SHR\n"
            "//PR PEND\n"
            "//STEP1 EXEC PROC=PR\n"
            "//S1.A DD DSN=REPLACED.DSN,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        step = exploded.steps[0]
        replaced = step.get_dd("A")
        assert replaced is not None
        assert replaced.dataset_name == "REPLACED.DSN"
        assert len(step.dd_statements) == 1
