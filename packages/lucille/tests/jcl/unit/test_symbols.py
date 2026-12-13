"""Symbolic parameters: SET, PROC defaults, overrides and substitution."""

from pathlib import Path

import pytest

from lucille.jcl import DictMemberLoader, JCLStructureError, parse_jcl, validate_jcl
from lucille.jcl._statement_parser import _extract_jcllib_order
from lucille.jcl.errors import ProcedureNotFoundError, UndefinedSymbolError
from lucille.jcl.explosion import SymbolScope, explode_job, substitute_symbols
from lucille.jcl.model import Step, iter_execution_steps
from lucille.jcl.proc_loader import DictProcedureLoader

PROC = "//EVIL     PROC\n//S1       EXEC PGM=STOLEN\n//         PEND\n"


@pytest.mark.unit
class TestSymbolExpansionBounds:
    """C3: a self-referencing symbol is a cycle; fan-out is capped."""

    def test_self_reference_left_as_written(self):
        scope = SymbolScope(set_symbols={"A": "&A&A&A&A&A&A"})
        # The unresolved trailing ``&A`` gets its delimiting period, as before.
        # no delimiter after the kept reference at the end of the text
        assert substitute_symbols("X&A", scope) == "X&A&A&A&A&A&A"

    def test_nested_reference_still_resolves(self):
        scope = SymbolScope(set_symbols={"HLQ": "&USER", "USER": "IBMUSER"})
        assert substitute_symbols("&HLQ..DATA", scope) == "IBMUSER.DATA"

    def test_fan_out_over_distinct_symbols_is_capped(self):
        symbols = {f"S{i}": f"&S{i + 1}" * 20 for i in range(7)}
        symbols["S7"] = "X" * 20
        scope = SymbolScope(set_symbols=symbols)
        with pytest.raises(JCLStructureError, match="expand to more than"):
            substitute_symbols("&S0", scope, strict=True)
        # Lenient (#70): left unresolved, with a warning.
        warnings: list[str] = []
        assert substitute_symbols("&S0", scope, warnings=warnings) == "&S0"
        assert any("expand to more than" in w for w in warnings)

    def test_self_referencing_proc_default_is_fast(self):
        jcl = (
            "//J        JOB (A),'B'\n"
            "//P        PROC A='&A&A&A&A&A'\n"
            "//S        EXEC PGM=X\n"
            "//DD1      DD DSN=&A,DISP=SHR\n"
            "//         PEND\n"
            "//RUN      EXEC P\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        dsn = exploded.steps[0].dd_statements[0].dataset_name
        assert len(dsn) < 100


@pytest.mark.unit
class TestStrictSymbolsOnPlainSteps:
    """H5: strict_symbols covers EXEC parameters of non-PROC steps too."""

    JCL = "//J        JOB (A),'B'\n//S1       EXEC PGM=X,PARM='&NOPE'\n"

    def test_strict_raises(self):
        with pytest.raises(UndefinedSymbolError):
            explode_job(parse_jcl(self.JCL), strict_symbols=True)

    def test_lenient_warns(self):
        exploded = explode_job(parse_jcl(self.JCL))
        assert any("&NOPE" in w for w in exploded.warnings)


# ---------------------------------------------------------------------------
# 7. SET symbol substitution in DD dataset_name after parse
# ---------------------------------------------------------------------------


class TestSetSymbolSubstitution:
    """
    SET statements define symbolic parameters at the job level.  Their values
    must be substituted into DD dataset_name (and disposition) fields so that
    callers see resolved names rather than raw ``&VARNAME..`` tokens.
    """

    def test_basic_set_symbol_resolved_in_dsn(self):
        """&LBNM..CNTL(DB2CREAT) → MYLIB.CNTL(DB2CREAT) when SET LBNM=MYLIB."""
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET LBNM=MYLIB
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&LBNM..CNTL(DB2CREAT),DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "MYLIB.CNTL(DB2CREAT)"

    def test_set_after_dd_still_resolved(self):
        """SET symbol defined *after* the DD that uses it is still resolved."""
        jcl = """\
//MYJOB   JOB CLASS=A
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&PREFIX..DATA,DISP=SHR
//         SET PREFIX=PROD
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "PROD.DATA"

    def test_multiple_symbols_in_single_dsn(self):
        """Multiple SET symbols within one DSN are all substituted."""
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET HLQ=CORP
//         SET LLQ=CNTL
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&HLQ..MYLIB.&LLQ.,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "CORP.MYLIB.CNTL"

    def test_undefined_symbol_left_as_is(self):
        """An undefined symbol is quietly elided (strict=False, no exception).

        The substitute_symbols() engine replaces unknown ``&VAR.`` tokens with
        an empty string when ``strict=False``.  The defined symbol must still
        be substituted correctly; the undefined one produces no text.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET KNOWN=VALUE
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&KNOWN..&UNKNOWN..SUFFIX,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        # Defined symbol substituted; undefined symbol elided (→ empty)
        assert "VALUE" in dd.dataset_name
        assert "&" not in dd.dataset_name  # no raw symbol tokens remain

    def test_no_set_statements_leaves_dsn_unchanged(self):
        """JCL with no SET statements returns literal DSN unchanged."""
        jcl = """\
//MYJOB   JOB CLASS=A
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=PROD.DATA.SET,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "PROD.DATA.SET"

    def test_multiple_steps_all_dds_substituted(self):
        """Symbol substitution applies to DD statements across all job steps."""
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET BASE=MY.LIB
//STEP1   EXEC PGM=PROG1
//DD1     DD   DSN=&BASE..INPUT,DISP=SHR
//STEP2   EXEC PGM=PROG2
//DD2     DD   DSN=&BASE..OUTPUT,DISP=(NEW,CATLG)
"""
        job = parse_jcl(jcl)
        dds = {dd.name: dd.dataset_name for dd in job.get_dd_statements()}
        assert dds["DD1"] == "MY.LIB.INPUT"
        assert dds["DD2"] == "MY.LIB.OUTPUT"

    # ------------------------------------------------------------------
    # Chained SET symbol resolution ("symbol of a symbol")
    # ------------------------------------------------------------------

    def test_chained_set_forward_declared(self):
        """SET B=&A. declared before SET A=VALUE is fully resolved.

        In real JCL, SET statements are processed left-to-right, so a forward
        reference (&A. inside B's value) is stored unresolved at parse time.
        The post-parse pre-resolution pass must fix it.

        Given:
            SET B=&A..SUFFIX   (forward reference – A not yet known)
            SET A=CORP
            DD DSN=&B..DATA

        When: parse_jcl() is called.

        Then: DSN resolves to CORP.SUFFIX.DATA (not &A..SUFFIX.DATA).
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET B=&A..SUFFIX
//         SET A=CORP
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&B..DATA,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "CORP.SUFFIX.DATA"

    def test_chained_set_backward_declared(self):
        """SET A=VALUE before SET B=&A. is already resolved at parse time.

        _resolve_set_value handles backward references during the main parse
        loop.  This test verifies that the pre-resolution pass does not break
        values that were already resolved.

        Given:
            SET A=CORP         (backward – defined first)
            SET B=&A..SUFFIX
            DD DSN=&B..DATA

        When: parse_jcl() is called.

        Then: DSN resolves to CORP.SUFFIX.DATA.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET A=CORP
//         SET B=&A..SUFFIX
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&B..DATA,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "CORP.SUFFIX.DATA"

    def test_three_level_chain(self):
        """Three-level chain: DSN=&C. where C=&B., B=&A., A=VALUE.

        Each symbol transitively depends on the one before it.  Forward or
        backward declaration order must not matter after pre-resolution.

        Given:
            SET A=CORP                 ← leaf value
            SET B=&A..LIB              ← depends on A
            SET C=&B..PDS              ← depends on B (and transitively A)
            DD DSN=&C..DATA

        When: parse_jcl() is called.

        Then: DSN resolves to CORP.LIB.PDS.DATA.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET A=CORP
//         SET B=&A..LIB
//         SET C=&B..PDS
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&C..DATA,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "CORP.LIB.PDS.DATA"

    def test_three_level_chain_all_forward(self):
        """Three-level chain where every symbol is forward-declared.

        Given:
            SET C=&B..PDS              ← forward ref to B
            SET B=&A..LIB              ← forward ref to A
            SET A=CORP                 ← leaf (last)
            DD DSN=&C..DATA

        When: parse_jcl() is called.

        Then: DSN resolves to CORP.LIB.PDS.DATA.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET C=&B..PDS
//         SET B=&A..LIB
//         SET A=CORP
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&C..DATA,DISP=SHR
"""
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        assert dd.dataset_name == "CORP.LIB.PDS.DATA"

    def test_circular_set_symbols_no_crash(self):
        """Circular SET references (A=&B., B=&A.) must not cause an infinite loop.

        The pre-resolution pass is capped at 10 iterations.  After the cap the
        table may still contain unresolved tokens, but the parser must return
        without error.  The DD dataset_name should not contain raw ``&``
        tokens (they are silently elided by strict=False during DD substitution).

        Given:
            SET A=&B.
            SET B=&A.
            DD DSN=&A..SUFFIX

        When: parse_jcl() is called.

        Then: No exception; no raw ``&`` symbols remain in dataset_name.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET A=&B.
//         SET B=&A.
//STEP1   EXEC PGM=IEFBR14
//MYDD    DD   DSN=&A..SUFFIX,DISP=SHR
"""
        # Must not raise.
        job = parse_jcl(jcl)
        dd = job.get_dd_statements()[0]
        # The cyclic symbols can't resolve – they collapse to empty string.
        assert "&" not in dd.dataset_name

    def test_mixed_resolved_and_chained(self):
        """A job combining simple and chained symbols resolves all correctly.

        Given:
            SET HLQ=CORP               ← simple literal
            SET LIB=&HLQ..DATA         ← one-level chain
            SET FULL=&LIB..PDS         ← two-level chain
            DD1 DSN=&HLQ..PLAIN
            DD2 DSN=&LIB..SUFFIX
            DD3 DSN=&FULL..MEMBER

        When: parse_jcl() is called.

        Then: all three DDs resolve to the fully-expanded names.
        """
        jcl = """\
//MYJOB   JOB CLASS=A
//         SET HLQ=CORP
//         SET LIB=&HLQ..DATA
//         SET FULL=&LIB..PDS
//STEP1   EXEC PGM=IEFBR14
//DD1     DD   DSN=&HLQ..PLAIN,DISP=SHR
//DD2     DD   DSN=&LIB..SUFFIX,DISP=SHR
//DD3     DD   DSN=&FULL..MEMBER,DISP=SHR
"""
        job = parse_jcl(jcl)
        dds = {dd.name: dd.dataset_name for dd in job.get_dd_statements()}
        assert dds["DD1"] == "CORP.PLAIN"
        assert dds["DD2"] == "CORP.DATA.SUFFIX"
        assert dds["DD3"] == "CORP.DATA.PDS.MEMBER"


_JOB = "//J JOB (A),'X'\n"


def _messages(jcl: str, level: str = "semantic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


# ---------------------------------------------------------------------------
# Pass 2
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSymbolValuesAreRescanned:
    def test_set_value_with_operands(self):
        jcl = _JOB + "// SET V='A.B,DISP=SHR'\n//S EXEC PGM=A\n//D DD DSN=&V\n"
        dd = parse_jcl(jcl, strict_mode=True).steps[0].dd_statements[0]
        assert dd.parameters == {"DSN": "A.B", "DISP": "SHR"}
        assert dd.dataset_name == "A.B"
        assert dd.disposition == "SHR"
        assert dd.coded_dataset_name == "&V"
        assert _messages(jcl) == []

    def test_whole_keyword_list(self):
        jcl = _JOB + "// SET P='DSN=A.B,DISP=SHR'\n//S EXEC PGM=A\n//D DD &P\n"
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters == {"DSN": "A.B", "DISP": "SHR"}
        assert dd.dataset_name == "A.B"
        assert _messages(jcl) == []

    def test_parenthesised_disp_is_a_list(self):
        jcl = _JOB + "// SET D=(NEW,CATLG)\n//S1 EXEC PGM=A\n//O DD DSN=A.B,DISP=&D\n"
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.disposition == ["NEW", "CATLG"]
        assert dd.parameters["DISP"] == ["NEW", "CATLG"]

    def test_cond_on_exec(self):
        jcl = _JOB + "// SET C=(0,LE)\n//S1 EXEC PGM=A,COND=&C\n"
        assert parse_jcl(jcl).steps[0].parameters["COND"] == ["0", "LE"]

    def test_parm_value_is_kept_whole(self):
        jcl = _JOB + "// SET P='A,B'\n//S1 EXEC PGM=A,PARM=&P\n"
        assert parse_jcl(jcl).steps[0].parameters["PARM"] == "A,B"

    def test_coded_keyword_wins_over_rescanned_one(self):
        jcl = _JOB + "// SET V='A.B,DISP=OLD'\n//S EXEC PGM=A\n//D DD DSN=&V,DISP=SHR\n"
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters == {"DSN": "A.B", "DISP": "SHR"}

    def test_explosion_path(self):
        jcl = _JOB + (
            "// SET C=(0,LE)\n"
            "//P PROC D=(NEW,CATLG),V='X.Y,DISP=OLD'\n"
            "//PS EXEC PGM=B,COND=&C\n"
            "//O DD DSN=&V\n"
            "//O2 DD DSN=Q,DISP=&D\n"
            "// PEND\n"
            "//S2 EXEC P\n"
        )
        step = explode_job(parse_jcl(jcl)).steps[0]
        assert step.parameters["COND"] == ["0", "LE"]
        o, o2 = step.dd_statements
        assert (o.dataset_name, o.disposition) == ("X.Y", "OLD")
        assert o2.disposition == ["NEW", "CATLG"]

    def test_quoted_value_with_comma_untouched(self):
        jcl = _JOB + "// SET V='''A,B'''\n//S EXEC PGM=A,PARM=X\n//D DD DSN=&V\n"
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert list(dd.parameters) == ["DSN"]


@pytest.mark.unit
class TestSymbolInsideCodedGroup:
    def test_dcb_group_rescanned(self):
        jcl = (
            _JOB
            + "// SET X='RECFM=FB,LRECL=80'\n//S1 EXEC PGM=A\n"
            + "//D DD DSN=A,DISP=SHR,DCB=(&X,BLKSIZE=0)\n"
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["DCB"] == ["RECFM=FB", "LRECL=80", "BLKSIZE=0"]
        assert dd.dcb.subparameters["LRECL"] == "80"

    def test_acct_group_rescanned(self):
        jcl = _JOB + "// SET A='1,2'\n//S1 EXEC PGM=A,ACCT=(&A)\n"
        assert parse_jcl(jcl).steps[0].parameters["ACCT"] == ["1", "2"]

    def test_through_proc(self):
        jcl = _JOB + (
            "//P PROC X='RECFM=FB,LRECL=80'\n//S EXEC PGM=A\n"
            "//D DD DSN=A,DISP=SHR,DCB=(&X)\n// PEND\n//R EXEC P\n"
        )
        step = explode_job(parse_jcl(jcl)).steps[0]
        assert step.dd_statements[0].parameters["DCB"] == ["RECFM=FB", "LRECL=80"]


@pytest.mark.unit
class TestInstreamSymbols:
    JCL = "//J1 JOB (A),'X'\n" + (
        "// EXPORT SYMLIST=(H)\n// SET H=PROD\n// SET Q=SECRET\n"
        "//S EXEC PGM=IDCAMS\n//SYSIN DD *,SYMBOLS=JCLONLY\n"
        "  DEFINE CLUSTER (NAME(&H..KSDS)) &Q\n/*\n"
    )

    def test_exported_symbols_substituted(self):
        dd = parse_jcl(self.JCL).steps[0].dd_statements[0]
        # Q is not exported, so it stays as coded.
        assert dd.inline_data == "  DEFINE CLUSTER (NAME(PROD.KSDS)) &Q"

    def test_lineage_sees_the_dataset(self):
        from lucille.jcl.program_profiles.idcams import idcams_dataset_uses

        step = parse_jcl(self.JCL).steps[0]
        assert idcams_dataset_uses(step) == [("write", "PROD.KSDS", "SYSIN")]

    def test_without_symbols_keyword_untouched(self):
        jcl = self.JCL.replace(",SYMBOLS=JCLONLY", "")
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert "&H..KSDS" in dd.inline_data

    def test_symlist_star_and_proc_body(self):
        jcl = "//J1 JOB (A),'X'\n" + (
            "// EXPORT SYMLIST=*\n// SET H=PROD\n//P PROC\n//S EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=(EXECSYS,LOG)\n  NAME(&H..X)\n/*\n// PEND\n"
            "//R EXEC P\n"
        )
        dd = explode_job(parse_jcl(jcl)).steps[0].dd_statements[0]
        assert dd.inline_data == "  NAME(PROD.X)"


# ---------------------------------------------------------------------------
# Pass 15
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSymbolsInIfCondition:
    def test_job_set_substituted(self):
        jcl = _JOB + (
            "// SET ST=S1\n//S1 EXEC PGM=A\n// IF &ST..RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n// ENDIF\n"
        )
        job = parse_jcl(jcl)
        block = job.steps[1]
        assert block.condition == "S1.RC = 0"
        assert block.condition_ast is not None
        assert explode_job(job).steps[1].condition_ast is not None

    def test_proc_parameter_substituted(self):
        jcl = _JOB + (
            "//P PROC ST=PS1\n//PS1 EXEC PGM=A\n// IF &ST..RC = 0 THEN\n"
            "//PS2 EXEC PGM=B\n// ENDIF\n// PEND\n//R EXEC P\n"
        )
        block = explode_job(parse_jcl(jcl)).steps[1]
        assert block.condition == "R.PS1.RC = 0"
        assert block.condition_ast.step_name == "R.PS1"

    def test_rc_analysis_uses_substituted_guard(self):
        from lucille.jcl.rc_analysis import compute_feasible_paths

        jcl = _JOB + (
            "// SET LIM=4\n//S1 EXEC PGM=A\n// IF S1.RC > &LIM THEN\n"
            "// IF S1.RC < 2 THEN\n//S2 EXEC PGM=B\n// ENDIF\n// ENDIF\n"
        )
        assert compute_feasible_paths(parse_jcl(jcl)).unreachable_steps == ["S2"]

    def test_unresolved_symbol_left_as_written(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n// IF &NOPE..RC = 0 THEN\n//S2 EXEC PGM=B\n"
        jcl += "// ENDIF\n"
        block = parse_jcl(jcl).steps[1]
        assert block.condition == "&NOPE..RC = 0"
        assert block.condition_ast is None


def _steps(job) -> dict[str, Step]:
    return {s.name: s for s in iter_execution_steps(job.steps)}


def _dd(job, step: str, dd: str):
    return next(d for d in _steps(job)[step].dd_statements if d.name == dd)


@pytest.mark.unit
class TestSetInsideProc:
    def test_set_in_cataloged_proc_applies_on_expansion(self) -> None:
        loader = DictProcedureLoader(
            {
                "EXT": (
                    "//EXT PROC\n// SET Q=INPROC\n//E1 EXEC PGM=Z\n"
                    "//D1 DD DSN=&Q..X,DISP=SHR\n// PEND\n"
                )
            }
        )
        job = explode_job(parse_jcl("//J JOB\n//S1 EXEC EXT\n"), proc_loader=loader)
        assert _dd(job, "S1.E1", "D1").dataset_name == "INPROC.X"

    def test_set_in_uncalled_instream_proc_does_not_leak(self) -> None:
        jcl = (
            "//J JOB\n// SET LIB=JOB.LIB\n//P PROC\n// SET LIB=PROC.LIB\n"
            "//PS1 EXEC PGM=X\n//D1 DD DSN=&LIB,DISP=SHR\n// PEND\n"
            "//S0 EXEC PGM=Y\n//D1 DD DSN=&LIB,DISP=SHR\n//S1 EXEC P\n"
        )
        job = parse_jcl(jcl)
        assert job.set_statements == {"LIB": "JOB.LIB"}
        assert job.get_procedure("P").set_statements == {"LIB": "PROC.LIB"}
        assert _dd(job, "S0", "D1").dataset_name == "JOB.LIB"
        exploded = explode_job(job)
        assert _dd(exploded, "S0", "D1").dataset_name == "JOB.LIB"
        # Inside the procedure its own SET is in effect.
        assert _dd(exploded, "S1.PS1", "D1").dataset_name == "PROC.LIB"

    # A SET inside a PROC takes effect from where it is coded, as at job
    # level: a step coded before a later SET redefined a symbol still sees
    # the earlier value. Every PROC step used to see the last value.
    PROC_BODY = (
        "// SET A=ONE\n"
        "//PS1 EXEC PGM=X,PARM='&A'\n//D1 DD DSN=&A..DATA,DISP=SHR\n"
        "// SET A=TWO\n"
        "//PS2 EXEC PGM=Y,PARM='&A'\n//D1 DD DSN=&A..DATA,DISP=SHR\n"
    )
    PROC_SET_REDEFINED = "//J JOB\n//P PROC\n" + PROC_BODY + "// PEND\n//S1 EXEC P\n"

    def test_set_redefined_inside_proc_applies_from_that_point(self) -> None:
        exploded = explode_job(parse_jcl(self.PROC_SET_REDEFINED))
        steps = _steps(exploded)
        assert steps["S1.PS1"].parameters["PARM"] == "ONE"
        assert _dd(exploded, "S1.PS1", "D1").dataset_name == "ONE.DATA"
        assert steps["S1.PS2"].parameters["PARM"] == "TWO"
        assert _dd(exploded, "S1.PS2", "D1").dataset_name == "TWO.DATA"

    def test_set_redefined_inside_cataloged_proc(self) -> None:
        loader = DictProcedureLoader(
            {"EXT": "//EXT PROC\n" + self.PROC_BODY + "// PEND\n"}
        )
        job = explode_job(parse_jcl("//J JOB\n//S1 EXEC EXT\n"), proc_loader=loader)
        assert _dd(job, "S1.PS1", "D1").dataset_name == "ONE.DATA"
        assert _dd(job, "S1.PS2", "D1").dataset_name == "TWO.DATA"
        assert _steps(job)["S1.PS1"].parameters["PARM"] == "ONE"


@pytest.mark.unit
def test_symbols_in_exec_overrides_of_proc_call_are_substituted() -> None:
    jcl = (
        "//J JOB\n// SET RC=4\n//P PROC\n//PS1 EXEC PGM=X\n//PS2 EXEC PGM=Z\n"
        "// PEND\n//S1 EXEC P,PARM.PS1='&SYSUID',COND.PS2=(&RC,LT)\n"
    )
    steps = _steps(explode_job(parse_jcl(jcl)))
    assert "&" not in steps["S1.PS1"].parameters["PARM"]
    assert steps["S1.PS1"].parameters["PARM"]
    assert "&RC" not in str(steps["S1.PS2"].parameters["COND"])
    assert "4" in str(steps["S1.PS2"].parameters["COND"])


@pytest.mark.unit
def test_include_member_name_resolves_set_symbol() -> None:
    loader = DictMemberLoader({"MEMA": "//INC1 EXEC PGM=INCPGM\n"})
    job = parse_jcl(
        "//J JOB\n// SET M=MEMA\n// INCLUDE MEMBER=&M\n//S2 EXEC PGM=Y\n",
        include_loader=loader,
    )
    assert [s.program for s in job.steps] == ["INCPGM", "Y"]
    assert job.includes == ["MEMA"]


@pytest.mark.unit
class TestInstreamSymbolsAtTheDD:
    """#197: in-stream data gets the SET value in effect at its DD."""

    SRC = (
        "//J JOB 1\n"
        "// EXPORT SYMLIST=*\n"
        "// SET H=PROD\n"
        "//S1 EXEC PGM=IDCAMS\n"
        "//IN DD DSN=&H..KSDS,DISP=SHR\n"
        "//SYSIN DD *,SYMBOLS=JCLONLY\n"
        " DELETE &H..OLD CLUSTER &L..X\n"
        "/*\n"
        "// SET H=TEST\n"
        "// SET L=LATE\n"
        "//S2 EXEC PGM=IEFBR14\n"
    )

    def _sysin(self, job):
        step = job.steps[0]
        return next(dd for dd in step.dd_statements if dd.name == "SYSIN")

    def test_parse_uses_the_value_at_the_dd(self):
        job = parse_jcl(self.SRC)
        assert self._sysin(job).inline_data.strip() == "DELETE PROD.OLD CLUSTER &L..X"
        assert job.steps[0].dd_statements[0].dataset_name == "PROD.KSDS"

    def test_explode_keeps_it(self):
        from lucille.jcl.explosion import explode_job

        job = explode_job(parse_jcl(self.SRC))
        assert self._sysin(job).inline_data.strip() == "DELETE PROD.OLD CLUSTER &L..X"

    def test_explode_proc_uses_step_set_and_proc_params(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=*\n"
            "// SET H=PROD\n"
            "//P PROC ENV=DEV\n"
            "//PS1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &H..&ENV..KSDS\n"
            "/*\n"
            "// PEND\n"
            "//S1 EXEC P,ENV=QA\n"
            "// SET H=TEST\n"
            "//S2 EXEC P\n"
        )
        job = explode_job(parse_jcl(src))
        assert _dd(job, "S1.PS1", "SYSIN").inline_data.strip() == "DELETE PROD.QA.KSDS"
        assert _dd(job, "S2.PS1", "SYSIN").inline_data.strip() == "DELETE TEST.DEV.KSDS"

    def test_explode_proc_params_without_job_set_statements(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=(HLQ)\n"
            "//P PROC HLQ=PROD\n"
            "//PS1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DEFINE CLUSTER (NAME(&HLQ..KSDS))\n"
            "/*\n"
            "// PEND\n"
            "//S1 EXEC P,HLQ=STAGE\n"
        )
        job = explode_job(parse_jcl(src))
        assert (
            _dd(job, "S1.PS1", "SYSIN").inline_data.strip()
            == "DEFINE CLUSTER (NAME(STAGE.KSDS))"
        )

    def test_explode_proc_local_reassigned_set(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=*\n"
            "//P PROC\n"
            "// SET A=ONE\n"
            "//PS1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &A..X\n"
            "/*\n"
            "// SET A=TWO\n"
            "//PS2 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &A..X\n"
            "/*\n"
            "// PEND\n"
            "//S1 EXEC P\n"
        )
        job = explode_job(parse_jcl(src))
        assert _dd(job, "S1.PS1", "SYSIN").inline_data.strip() == "DELETE ONE.X"
        assert _dd(job, "S1.PS2", "SYSIN").inline_data.strip() == "DELETE TWO.X"

    def test_explode_proc_future_set_not_visible_to_earlier_step(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=*\n"
            "//P PROC\n"
            "//PS1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &L..X\n"
            "/*\n"
            "// SET L=LATE\n"
            "//PS2 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &L..X\n"
            "/*\n"
            "// PEND\n"
            "//S1 EXEC P\n"
        )
        job = explode_job(parse_jcl(src))
        assert _dd(job, "S1.PS1", "SYSIN").inline_data.strip() == "DELETE &L..X"
        assert _dd(job, "S1.PS2", "SYSIN").inline_data.strip() == "DELETE LATE.X"

    def test_explode_nested_proc_future_set_not_visible_to_inner_sysin(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=*\n"
            "//INNER PROC\n"
            "//IN1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &L..X\n"
            "/*\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//CALL1 EXEC INNER\n"
            "// SET L=LATE\n"
            "// PEND\n"
            "//S1 EXEC OUTER\n"
        )
        job = explode_job(parse_jcl(src))
        assert _dd(job, "S1.CALL1.IN1", "SYSIN").inline_data.strip() == "DELETE &L..X"

    def test_explode_nested_proc_earlier_set_visible_to_inner_sysin(self):
        src = (
            "//J JOB 1\n"
            "// EXPORT SYMLIST=*\n"
            "//INNER PROC\n"
            "//IN1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &L..X\n"
            "/*\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "// SET L=EARLY\n"
            "//CALL1 EXEC INNER\n"
            "// SET L=LATE\n"
            "// PEND\n"
            "//S1 EXEC OUTER\n"
        )
        job = explode_job(parse_jcl(src))
        assert _dd(job, "S1.CALL1.IN1", "SYSIN").inline_data.strip() == "DELETE EARLY.X"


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
@pytest.mark.parametrize("set_stmt", ["", "// SET ENV=PROD\n"])
def test_override_symbols_resolve_in_called_proc_issue_126(set_stmt):
    src = _job(
        "//R EXEC P,HLQ=TEST,PARM.S1='&HLQ'\n",
        "//S1.IN DD DSN=&HLQ..OVR,DISP=SHR\n",
        set_stmt,
    )
    step, job = _exploded_s1(src)
    assert step.parameters["PARM"] == "TEST"
    assert step.get_dd("IN").dataset_name == "TEST.OVR"
    assert job.warnings == []


@pytest.mark.unit
def test_proc_default_used_when_call_does_not_set_symbol_issue_126():
    src = _job("//R EXEC P,PARM.S1='&HLQ'\n", "//S1.IN DD DSN=&HLQ..OVR,DISP=SHR\n")
    step, _ = _exploded_s1(src)
    assert step.parameters["PARM"] == "PROD"
    assert step.get_dd("IN").dataset_name == "PROD.OVR"


@pytest.mark.unit
def test_proc_symbol_shadows_job_set_in_overrides_issue_126():
    src = _job(
        "//R EXEC P,HLQ=TEST,PARM.S1='&HLQ'\n",
        "//S1.IN DD DSN=&HLQ..OVR,DISP=SHR\n",
        "// SET HLQ=JOBVAL\n",
    )
    step, _ = _exploded_s1(src)
    assert step.parameters["PARM"] == "TEST"
    assert step.get_dd("IN").dataset_name == "TEST.OVR"


@pytest.mark.unit
def test_job_set_still_resolves_in_overrides_and_symbolic_values_issue_126():
    src = _job(
        "//R EXEC P,HLQ=&ENV,PARM.S1='&ENV'\n",
        "//S1.IN DD DSN=&ENV..OVR,DISP=SHR\n",
        "// SET ENV=QA\n",
    )
    job = parse_jcl(src)
    call = job.steps[0]
    assert call.parameters == {"HLQ": "QA", "PARM.S1": "QA"}
    assert call.dd_overrides["S1.IN"].dataset_name == "QA.OVR"
    step, _ = _exploded_s1(src)
    assert step.parameters["PARM"] == "QA"
    assert step.get_dd("IN").dataset_name == "QA.OVR"


@pytest.mark.unit
def test_parse_keeps_proc_symbols_in_overrides_unresolved_issue_126():
    src = _job(
        "//R EXEC P,HLQ=TEST,PARM.S1='&HLQ'\n",
        "//S1.IN DD DSN=&HLQ..OVR,DISP=SHR\n",
        "// SET HLQ=JOBVAL\n",
    )
    job = parse_jcl(src)
    call = job.steps[0]
    assert call.parameters["PARM.S1"] == "&HLQ"
    assert call.dd_overrides["S1.IN"].dataset_name == "&HLQ..OVR"
    assert job.warnings == []


@pytest.mark.unit
def test_undefined_symbol_is_kept_not_blanked_and_does_not_nullify_issue_126():
    src = _job(
        "//R EXEC P,PARM.S1='&NOPE'\n",
        "//S1.IN DD DSN=&NOPE..OVR,DISP=SHR\n",
        "// SET ENV=PROD\n",
    )
    step, job = _exploded_s1(src)
    assert step.parameters["PARM"] == "&NOPE"
    assert step.get_dd("IN").dataset_name == "&NOPE..OVR"
    assert any("&NOPE" in w and "left as written" in w for w in job.warnings)


@pytest.mark.unit
def test_undefined_symbol_in_override_raises_with_strict_symbols_issue_126():
    src = _job("//R EXEC P,PARM.S1='&NOPE'\n", "")
    with pytest.raises(UndefinedSymbolError):
        explode_job(parse_jcl(src), strict_symbols=True)


@pytest.mark.unit
def test_proc_unknown_at_parse_time_keeps_symbols_for_explode_issue_126():
    # Review of #137: with the PROC only known to explode_job's loader, a
    # job SET must not pre-empt the PROC's default at parse time.
    from lucille.jcl import DictProcedureLoader

    src = "//J JOB\n// SET HLQ=JOBSET\n//C EXEC MYPROC\n//S1.IN DD DSN=&HLQ..OVR\n"
    loader = DictProcedureLoader(
        {"MYPROC": "//MYPROC PROC HLQ=PROD\n//S1 EXEC PGM=A\n//IN DD DSN=X\n// PEND\n"}
    )
    job = parse_jcl(src, enable_external_procs=False)
    assert job.steps[0].dd_overrides["S1.IN"].dataset_name == "&HLQ..OVR"
    (step,) = explode_job(job, proc_loader=loader).steps
    assert step.get_dd("IN").dataset_name == "PROD.OVR"


@pytest.mark.unit
def test_nested_call_symbolic_value_still_from_outer_proc_issue_126():
    src = """//J JOB
//INNER PROC Y=INNERVAL
//IS1 EXEC PGM=A,PARM='&Y'
// PEND
//OUTER PROC HLQ=OUTER
//OS EXEC INNER,Y=&HLQ
// PEND
//S1 EXEC OUTER
"""
    (step,) = explode_job(parse_jcl(src)).steps
    assert step.parameters["PARM"] == "OUTER"


_PROC_2 = """//J1       JOB (A),'X',CLASS=A
//MYP      PROC PROG=,LIB='A.SRC'
//         SET Q=1
//C1       EXEC PGM=IGYCRCTL,PARM='&Q'
//SYSIN    DD DSN=&LIB(&PROG),DISP=SHR
//         PEND
"""


def _messages_2(src: str) -> list[str]:
    return [e.message for e in validate_jcl(src) if "IEFC657I" in e.message]


@pytest.mark.unit
class TestUnusedProcSymbolsIssues172_173:
    def test_unused_symbolics_are_reported(self):
        src = _PROC_2 + "//S1       EXEC MYP,MEMBER=PAYROLL,PLIB='X.Y'\n"
        tail = (
            " is not used by procedure 'MYP' (IEFC657I); the procedure's defaults apply"
        )
        assert _messages_2(src) == [
            f"Step 'S1': symbol MEMBER{tail}",
            f"Step 'S1': symbol PLIB{tail}",
        ]
        exploded = explode_job(parse_jcl(src))
        assert exploded.warnings == [
            "EXEC S1: symbol(s) MEMBER, PLIB not used by PROC MYP (IEFC657I); its "
            + "defaults apply"
        ]

    def test_declared_referenced_and_keyword_overrides_pass(self):
        src = (
            _PROC_2
            + "//S1       EXEC MYP,PROG=PAY,LIB='B.SRC',Q=2,PARM.C1=X,"
            + "COND=(4,LT)\n"
            + "//S2       EXEC PROC=MYP,PROG=X,REGION.C1=4M\n"
        )
        assert _messages_2(src) == []
        assert not [w for w in explode_job(parse_jcl(src)).warnings if "IEFC657I" in w]

    def test_symbol_used_only_in_a_dd_or_condition_counts(self):
        src = """//J1       JOB (A),'X',CLASS=A
//MYP      PROC
//C1       EXEC PGM=IEFBR14
//         IF (C1.RC = &RCX) THEN
//C2       EXEC PGM=IEFBR14
//OUT      DD DSN=&&TMP,UNIT=&U
//         ENDIF
//         PEND
//S1       EXEC MYP,U=SYSDA,RCX=0
"""
        assert _messages_2(src) == []

    def test_escaped_ampersand_is_not_a_reference(self):
        src = """//J1       JOB (A),'X',CLASS=A
//MYP      PROC
//C1       EXEC PGM=IEFBR14
//OUT      DD DSN=&&TMP,DISP=(NEW,PASS)
//         PEND
//S1       EXEC MYP,TMP=X
"""
        assert len(_messages_2(src)) == 1


# Issue #176: a symbolic used only in an overriding/added DD is used.

_PROC_3 = """//J1 JOB 1
//MYP  PROC HLQ=A
//PS1  EXEC PGM=IEFBR14
//DD1  DD DSN=&HLQ..X,DISP=SHR
//     PEND
"""


@pytest.mark.unit
@pytest.mark.parametrize(
    "call",
    [
        "//S1   EXEC MYP,HLQ=B,ENV=T\n//PS1.DD2 DD DSN=&ENV..Y,DISP=SHR\n",
        "//S1   EXEC MYP,HLQ=B,ENV=T\n//PS1.DD1 DD DSN=&ENV..Y,DISP=SHR\n",
        (
            "//S1   EXEC MYP,HLQ=B,ENV=T\n//PS1.DD1 DD DSN=A.B,DISP=SHR\n"
            "//     DD DSN=&ENV..Z,DISP=SHR\n"
        ),
        "//S1   EXEC MYP,HLQ=B,ENV=T,PARM.PS1='&ENV'\n",
    ],
)
def test_symbol_used_in_call_overrides_is_not_reported_issue_176(call: str) -> None:
    src = _PROC_3 + call
    assert _messages_2(src) == []
    assert not any("IEFC657I" in w for w in explode_job(parse_jcl(src)).warnings)


@pytest.mark.unit
def test_override_dd_symbol_is_substituted_issue_176() -> None:
    src = _PROC_3 + "//S1   EXEC MYP,HLQ=B,ENV=T\n//PS1.DD2 DD DSN=&ENV..Y,DISP=SHR\n"
    exploded = explode_job(parse_jcl(src))
    dsns = [d.parameters.get("DSN") for s in exploded.steps for d in s.dd_statements]
    assert "T.Y" in dsns


@pytest.mark.unit
def test_symbol_unused_anywhere_is_still_reported_issue_176() -> None:
    src = _PROC_3 + "//S2   EXEC MYP,HLQ=B,LIB=Z\n//PS1.DD2 DD DSN=&HLQ..Y,DISP=SHR\n"
    assert _messages_2(src) == [
        (
            "Step 'S2': symbol LIB is not used by procedure 'MYP' (IEFC657I); "
            "the procedure's defaults apply"
        )
    ]


LOADER = DictMemberLoader({"MEMB": "//STEPB EXEC PGM=BBB\n"})

CONTINUED = (
    "//J JOB 1,'X'\n"
    "// SET X=1,\n"
    "//* a comment between\n"
    "//   M=MEMB      the member\n"
    "// INCLUDE MEMBER=&M\n"
    "//S9 EXEC PGM=Z,PARM='&M'\n"
)


@pytest.mark.unit
class TestContinuedSetIncludeMemberIssues179_180:
    def test_symbol_on_continuation_record_expands_include(self) -> None:
        job = parse_jcl(CONTINUED, include_loader=LOADER)
        assert [s.name for s in job.steps] == ["STEPB", "S9"]
        assert job.warnings == []

    def test_undefined_symbol_is_named_in_warning(self) -> None:
        job = parse_jcl(
            CONTINUED.replace("MEMBER=&M", "MEMBER=&Q"), include_loader=LOADER
        )
        assert [s.name for s in job.steps] == ["S9"]
        assert job.warnings == [
            (
                "Line 5: INCLUDE member &Q uses a symbol with no SET value before "
                "it; its statements are missing from the job"
            )
        ]

    def test_missing_resolved_member_is_named(self) -> None:
        job = parse_jcl(CONTINUED.replace("M=MEMB", "M=NOPE"), include_loader=LOADER)
        assert job.warnings == [
            (
                "Line 5: INCLUDE member NOPE (from &M) not found in the JCLLIB / "
                "procedure libraries; its statements are missing from the job"
            )
        ]

    def test_continued_set_feeds_jcllib_order(self) -> None:
        from lucille.jcl._statement_parser import _extract_jcllib_order

        src = "// SET A=1,\n//   LIB=MY.PROCS\n//J JCLLIB ORDER=&LIB\n"
        assert _extract_jcllib_order(src) == ["MY.PROCS"]


def _parms(job) -> dict[str, str | None]:
    return {s.name: s.parameters.get("PARM") for s in job.steps}


_OUTER = "//OUTER PROC\n//S1 EXEC PGM=IEFBR14\n// PEND\n"


@pytest.fixture
def proc_base(tmp_path: Path) -> Path:
    base = tmp_path / "base"
    (base / "MY.PROCLIB").mkdir(parents=True)
    (base / "MY.PROCLIB" / "OUTER.jcl").write_text(_OUTER)
    # A library outside the base directory that must never be reached.
    (tmp_path / "OUT").mkdir()
    (tmp_path / "OUT" / "OUTER.jcl").write_text(_OUTER)
    return base


@pytest.mark.unit
class TestDoubleAmpersandInSymbolValues:
    """#127: ``&&`` inside a symbol value collapses like a literal ``&&``."""

    @staticmethod
    def _job(value: str):
        src = (
            "//J JOB\n"
            f"// SET X='{value}'\n"
            f"//P PROC Y='{value}'\n"
            "//PS1 EXEC PGM=A,PARM='&X'\n"
            "//PS2 EXEC PGM=A,PARM='&Y'\n"
            f"//PS3 EXEC PGM=A,PARM='{value}'\n"
            "//PS4 EXEC PGM=A,PARM='&X.C'\n"
            "// PEND\n"
            "//PLAIN EXEC PGM=A,PARM='&X'\n"
            "//R EXEC P\n"
        )
        return explode_job(parse_jcl(src))

    def test_collapses_in_proc_and_plain_steps(self) -> None:
        parms = _parms(self._job("A&&B"))
        assert parms["PLAIN"] == "A&B"
        assert parms["R.PS1"] == "A&B"
        assert parms["R.PS2"] == "A&B"
        assert parms["R.PS3"] == "A&B"
        assert parms["R.PS4"] == "A&BC"

    def test_collapses_exactly_once(self) -> None:
        parms = _parms(self._job("A&&&&B"))
        assert parms["PLAIN"] == "A&&B"
        assert parms["R.PS1"] == "A&&B"
        assert parms["R.PS2"] == "A&&B"
        assert parms["R.PS3"] == "A&&B"
        assert parms["R.PS4"] == "A&&BC"

    def test_exec_override_and_nested_symbolic_value(self) -> None:
        src = (
            "//J JOB\n"
            "// SET X='A&&B'\n"
            "//P PROC\n//PS1 EXEC PGM=A\n//PS2 EXEC PGM=A\n// PEND\n"
            "//I PROC TT='&&TMP2'\n//IS1 EXEC PGM=A\n"
            "//D DD DSN=&TT,DISP=(NEW,PASS)\n// PEND\n"
            "//O PROC\n//OS1 EXEC I,TT='&&TMP2'\n// PEND\n"
            "//R EXEC P,PARM.PS1='&X',PARM.PS2='A&&B'\n"
            "//R2 EXEC O\n"
        )
        job = explode_job(parse_jcl(src))
        parms = _parms(job)
        # A keyword override collapses && whether coded or from a symbol...
        assert parms["R.PS1"] == parms["R.PS2"] == "A&B"
        # ...while a nested EXEC procname's symbolic value keeps it.
        inner = next(s for s in job.steps if s.name == "R2.OS1.IS1")
        assert inner.dd_statements[0].dataset_name == "&&TMP2"
        assert not job.warnings

    def test_dsn_double_ampersand_untouched(self) -> None:
        src = (
            "//J JOB\n"
            "// SET X='A&&B'\n"
            "//P PROC T='&&TMP',U='A&&B'\n"
            "//PS1 EXEC PGM=A\n"
            "//D1 DD DSN=&&TEMP,DISP=(NEW,PASS)\n"
            "//D2 DD DSN=&T,DISP=(NEW,PASS)\n"
            "//D3 DD DSN=&U..X,DISP=SHR\n"
            "//D4 DD DSN=&X..Y,DISP=SHR\n"
            "// PEND\n"
            "//R EXEC P\n"
        )
        step = explode_job(parse_jcl(src)).steps[0]
        dsns = {d.name: d.dataset_name for d in step.dd_statements}
        assert dsns == {
            "D1": "&&TEMP",
            "D2": "&&TMP",
            "D3": "A&&B.X",
            "D4": "A&&B.Y",
        }
        assert step.get_dd("D1").is_temporary()
        assert step.get_dd("D2").is_temporary()


@pytest.mark.unit
class TestJcllibOrderSymbols:
    """#128: SET symbols in effect at JCLLIB are resolved in ORDER."""

    def test_set_symbol_resolved_and_proc_found(self, proc_base: Path) -> None:
        src = (
            "//J JOB\n// SET LIB=MY.PROCLIB\n//L JCLLIB ORDER=(&LIB)\n//R EXEC OUTER\n"
        )
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["MY.PROCLIB"]
        assert not job.warnings
        assert [s.name for s in explode_job(job).steps] == ["R.S1"]

    def test_period_delimiter(self, proc_base: Path) -> None:
        src = "//J JOB\n// SET HLQ=MY\n//L JCLLIB ORDER=&HLQ..PROCLIB\n//R EXEC OUTER\n"
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["MY.PROCLIB"]
        assert [s.name for s in explode_job(job).steps] == ["R.S1"]

    def test_system_symbol_left_with_warning(self, proc_base: Path) -> None:
        src = (
            "//J JOB\n// SET HLQ=MY\n"
            "//L JCLLIB ORDER=(&HLQ..PROCLIB,&SYSUID..PROCLIB)\n//R EXEC OUTER\n"
        )
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["MY.PROCLIB", "&SYSUID..PROCLIB"]
        assert any("&SYSUID..PROCLIB" in w and "unresolved" in w for w in job.warnings)

    def test_set_after_jcllib_not_applied(self, proc_base: Path) -> None:
        src = "//J JOB\n//L JCLLIB ORDER=&LIB\n// SET LIB=MY.PROCLIB\n//R EXEC OUTER\n"
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["&LIB"]
        assert any("JCLLIB ORDER library &LIB" in w for w in job.warnings)
        with pytest.raises(ProcedureNotFoundError):
            explode_job(job)

    def test_set_before_job_statement_applies(self, proc_base: Path) -> None:
        src = (
            "// SET LIB=MY.PROCLIB\n//L JCLLIB ORDER=(&LIB)\n//J JOB\n//R EXEC OUTER\n"
        )
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["MY.PROCLIB"]

    def test_traversal_from_set_value_rejected(self, proc_base: Path) -> None:
        src = "//J JOB\n// SET LIB='../OUT'\n//L JCLLIB ORDER=(&LIB)\n//R EXEC OUTER\n"
        job = parse_jcl(src, proc_base_path=proc_base)
        assert job.jcllib_order == ["../OUT"]
        assert job.get_procedure("OUTER") is None
        with pytest.raises(ProcedureNotFoundError):
            explode_job(job)

    def test_prescan_substitutes_earlier_sets(self) -> None:
        src = (
            "//J JOB\n// SET LIB=MY.PROCLIB\n"
            "//L JCLLIB ORDER=(&LIB,'&LIB..Q',&SYSUID..X,&LATER)\n"
            "// SET LATER=NO\n"
        )
        assert _extract_jcllib_order(src) == [
            "MY.PROCLIB",
            "MY.PROCLIB.Q",
            "&SYSUID..X",
            "&LATER",
        ]

    def test_include_found_through_symbolic_jcllib(self, tmp_path: Path) -> None:
        lib = tmp_path / "MY.INCLIB"
        lib.mkdir()
        (lib / "COMMON.jcl").write_text("//S1 EXEC PGM=FROMINC\n")
        src = (
            "//J JOB\n// SET LIB=MY.INCLIB\n//L JCLLIB ORDER=(&LIB)\n"
            "// INCLUDE MEMBER=COMMON\n"
        )
        job = parse_jcl(src, proc_base_path=tmp_path)
        assert [s.program for s in job.steps] == ["FROMINC"]


class TestUnresolvedSymbolWarning:
    """A &SYMBOL that resolves to nothing is blanked in the dataset name;
    that must now be recorded on Job.warnings."""

    def test_unresolved_symbol_in_dsn_warns(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//S EXEC PGM=X\n//D1 DD DSN=&UNDEF..FILE\n"
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.dataset_name == ".FILE"
        assert any("&UNDEF" in w and "D1" in w for w in job.warnings)

    def test_resolved_symbol_produces_no_warning(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//S EXEC PGM=X\n//D1 DD DSN=&FOO..FILE\n"
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.dataset_name == "BAR.FILE"
        assert job.warnings == []


class TestExecParmSymbolResolution:
    """EXEC PARM=&SYM must resolve the same job-level SET symbols that DD
    dataset names already do -- previously only DD DSN= got substituted at
    parse_jcl() time, leaving PARM= as a literal, unresolved-looking string."""

    def test_parm_and_dsn_resolve_the_same_symbol(self):
        jcl = (
            "//J JOB 1\n"
            "// SET MODE=PROD\n"
            "//STEP1 EXEC PGM=MYPGM,PARM=&MODE\n"
            "//DD1 DD DSN=&MODE..FILE\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].parameters["PARM"] == "PROD"
        assert job.steps[0].dd_statements[0].dataset_name == "PROD.FILE"
        assert job.warnings == []

    def test_unresolved_symbol_in_parm_warns(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//STEP1 EXEC PGM=MYPGM,PARM=&UNDEF\n"
        job = parse_jcl(jcl)
        assert job.steps[0].parameters["PARM"] == ""
        assert any("&UNDEF" in w and "STEP1" in w for w in job.warnings)

    def test_no_set_statements_leaves_parm_literal(self):
        # Without any job SET statement there is nothing to resolve at parse
        # time; PARM stays as the literal source text (consistent with how
        # DD DSN= behaves when the job has no SET statements either).
        jcl = "//J JOB 1\n//STEP1 EXEC PGM=MYPGM,PARM=&MODE\n"
        job = parse_jcl(jcl)
        assert job.steps[0].parameters["PARM"] == "&MODE"
        assert job.warnings == []


class TestExecProgramAndProcSymbolResolution:
    """PGM= and the PROC name are lifted out of ``Step.parameters`` into
    ``Step.program`` / ``Step.procedure``, so the SET pass that resolves the
    other EXEC parameters never reached them: ``EXEC PGM=&PGMNAME`` kept the
    literal "&PGMNAME" and consumers linked the job to a phantom program."""

    def test_set_symbol_in_pgm_is_resolved(self):
        jcl = "//J JOB 1\n// SET PGMNAME=PAYROLL\n//S1 EXEC PGM=&PGMNAME\n"
        assert parse_jcl(jcl).steps[0].program == "PAYROLL"

    def test_set_symbol_in_proc_name_is_resolved(self):
        jcl = "//J JOB 1\n// SET P=SORTPROC\n//S1 EXEC &P\n"
        assert parse_jcl(jcl).steps[0].procedure == "SORTPROC"

    def test_step_inside_if_block_is_resolved(self):
        jcl = (
            "//J JOB 1\n"
            "// SET PGMNAME=PAYROLL\n"
            "//S0 EXEC PGM=IEFBR14\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=&PGMNAME\n"
            "// ENDIF\n"
        )
        block = parse_jcl(jcl).steps[1]
        assert block.then_steps[0].program == "PAYROLL"

    def test_undefined_symbol_in_pgm_is_left_as_written(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//S1 EXEC PGM=&UNDEF\n"
        assert parse_jcl(jcl).steps[0].program == "&UNDEF"


class TestExplosionTimeUndefinedSymbolWarns:
    """Undefined symbols resolved *during* PROC expansion (against PROC
    defaults/EXEC overrides/system symbols) are a separate code path from
    parse_jcl()'s own SET-substitution pass -- parse_jcl() never expands
    PROCs, so it can't see these. None of explode_job()'s internal
    substitute_symbols/substitute_parameters_dict/substitute_dd_statement
    call sites passed warnings=, even though all three already supported
    it, so the undefined symbol silently blanked to '' with no diagnostic
    of any kind."""

    def test_undefined_symbol_inside_proc_body_warns(self):
        jcl = (
            "//J JOB 1\n"
            "//PR PROC\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//D1 DD DSN=&NOTDEFINED..DATA,DISP=SHR\n"
            "//PR PEND\n"
            "//STEP1 EXEC PROC=PR\n"
        )
        job = parse_jcl(jcl)
        exploded = explode_job(job, strict_symbols=False)
        assert exploded.steps[0].dd_statements[0].dataset_name == ".DATA"
        assert any("&NOTDEFINED" in w for w in exploded.warnings)

    def test_undefined_symbol_on_regular_non_proc_step_warns(self):
        # Same code path for a step that isn't a PROC invocation at all --
        # exercises the non-PROC branch of explode_job()'s own _process_steps.
        jcl = "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=&NOTDEFINED..DATA,DISP=SHR\n"
        job = parse_jcl(jcl)
        exploded = explode_job(job, strict_symbols=False)
        assert any("&NOTDEFINED" in w for w in exploded.warnings)
