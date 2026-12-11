"""Regression tests for bugs found in the 2026-12-10 lucille.jcl bug hunt."""

from __future__ import annotations

import pytest

from lucille.jcl import (
    FileType,
    detect_file_type,
    explode_job,
    parse_condition,
    parse_jcl,
    parse_statement,
    validate_jcl,
)
from lucille.jcl._source_scanner import merge_source_lines
from lucille.jcl.backward_refs import (
    resolve_backward_reference,
    resolve_dataset_reference,
)
from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle
from lucille.jcl.deps import _command_dataset
from lucille.jcl.include_loader import DictMemberLoader
from lucille.jcl.lint import lint_job
from lucille.jcl.proc_loader import DictProcedureLoader
from lucille.jcl.rc_analysis import always_bypassed_steps, compute_feasible_paths
from lucille.jcl.sql_detector import detect_sql_in_step
from lucille.jcl.validators import validate_backward_references

pytestmark = pytest.mark.unit


class TestSymbolicPositionalProc:
    """Bug 1: Positional symbolic PROC names with dot delimiter misclassified as PGM."""

    def test_exec_symbolic_proc_with_trailing_dot(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET P=MYPROC\n"
            "//MYPROC PROC\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "// PEND\n"
            "//RUN EXEC &P.\n"
        )
        job = parse_jcl(jcl)
        step = job.steps[0]
        assert step.procedure == "MYPROC"
        assert step.program is None
        assert step.is_procedure
        exploded = explode_job(job)
        assert [s.name for s in exploded.steps] == ["RUN.S1"]
        assert exploded.steps[0].program == "IEFBR14"

    def test_exec_symbolic_proc_with_prefix_dot_suffix(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET PFX=MY\n"
            "//MYPROC PROC\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "// PEND\n"
            "//RUN EXEC &PFX.PROC\n"
        )
        job = parse_jcl(jcl)
        step = job.steps[0]
        assert step.procedure == "MYPROC"
        assert step.program is None
        exploded = explode_job(job)
        assert [s.name for s in exploded.steps] == ["RUN.S1"]


class TestStatementParameterQuotesAndParens:
    """Bug 2: _is_quoted and outer-paren stripping corrupt non-single-span values."""

    def test_concatenated_quoted_segments_not_stripped(self) -> None:
        stmt = parse_statement("//S1 EXEC PGM=X,PARM='A'&SYM'B'")
        assert stmt is not None
        assert stmt.parameters["PARM"] == "'A'&SYM'B'"

    def test_adjacent_paren_groups_not_stripped_into_unbalanced_item(self) -> None:
        stmt = parse_statement("//S1 EXEC PGM=X,PARM=(A)(B)")
        assert stmt is not None
        assert stmt.parameters["PARM"] == "(A)(B)"

    def test_list_item_concatenated_quotes_not_stripped(self) -> None:
        stmt = parse_statement("//S1 EXEC PGM=X,PARM=('A'&SYM'B','OK')")
        assert stmt is not None
        assert stmt.parameters["PARM"] == ["'A'&SYM'B'", "OK"]


class TestInstreamDdContinuationWithoutTrailingComma:
    """Bug 3: DD DATA / DD * continued via unclosed paren fails to open in-stream data."""

    def test_dd_data_continued_with_unclosed_paren_protects_payload(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DATA,DCB=(LRECL=80\n"
            "//         ,RECFM=FB),DLM=$$\n"
            "//DATA LINE WITH   TRAILING TEXT\n"
            "// INCLUDE MEMBER=BOOM\n"
            "$$\n"
            "//S2 EXEC PGM=IEFBR14\n"
        )
        scanned = merge_source_lines(jcl)
        # Lines 5, 6, 7 (0-based 4, 5, 6) are all in-stream data records.
        assert {4, 5, 6}.issubset(scanned.inline_data_indices)
        loader = DictMemberLoader({"BOOM": "//BOOM EXEC PGM=EXPLODED\n"})
        job = parse_jcl(jcl, include_loader=loader)
        dd = job.steps[0].get_dd("SYSUT1")
        assert dd is not None
        assert dd.inline_data == (
            "//DATA LINE WITH   TRAILING TEXT\n// INCLUDE MEMBER=BOOM"
        )
        assert len(job.steps) == 2


class TestCardImageAllBlankQuoteContinuation:
    """Bug 4: All-blank fixed-format continuation card inside quoted string over-pads."""

    def test_all_blank_continuation_card_pads_cols_16_to_71_only(self) -> None:
        c1 = "//S1 EXEC PGM=X,PARM='A".ljust(71) + "X00000010"
        c2 = "//".ljust(71) + "X00000020"
        c3 = ("//" + " " * 13 + "B'").ljust(71) + " 00000030"
        job = parse_jcl(f"//J1 JOB CLASS=A\n{c1}\n{c2}\n{c3}\n")
        parm = job.steps[0].parameters["PARM"]
        # Card 1: 'A' + 48 spaces (cols 24-71); Card 2: 56 spaces (cols 16-71); Card 3: 'B'
        assert parm == "A" + " " * (48 + 56) + "B"


class TestInstreamSymbolsFutureSetLeak:
    """Bug 5: SYMBOLS=JCLONLY substitutes SET symbols defined after the step."""

    def test_future_set_not_substituted_into_earlier_instream_dd(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// EXPORT SYMLIST=*\n"
            "//S1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &LATER..FILE\n"
            "/*\n"
            "// SET LATER=PROD\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("SYSIN")
        assert dd is not None
        assert dd.inline_data == "  DELETE &LATER..FILE"

    def test_earlier_set_substituted_but_future_set_left_unresolved(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// EXPORT SYMLIST=*\n"
            "// SET EARLY=APP\n"
            "//S1 EXEC PGM=IDCAMS\n"
            "//SYSIN DD *,SYMBOLS=JCLONLY\n"
            "  DELETE &EARLY..&LATER..FILE\n"
            "/*\n"
            "// SET LATER=PROD\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("SYSIN")
        assert dd is not None
        assert dd.inline_data == "  DELETE APP.&LATER..FILE"


class TestJoblibSetSubstitution:
    """Bug 6: JOBLIB DDs skip SET substitution on parse and use redefined SET on explode."""

    def test_parse_jcl_substitutes_set_in_joblib(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET HLQ=PROD\n"
            "//JOBLIB DD DSN=&HLQ..LOADLIB,DISP=SHR\n"
            "//S1 EXEC PGM=MYPGM\n"
        )
        job = parse_jcl(jcl)
        assert job.joblib == ["PROD.LOADLIB"]

    def test_joblib_uses_active_set_before_redefinition(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET HLQ=PROD\n"
            "//JOBLIB DD DSN=&HLQ..LOADLIB,DISP=SHR\n"
            "// SET HLQ=TEST\n"
            "//S1 EXEC PGM=MYPGM\n"
            "//IN DD DSN=&HLQ..DATA,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        assert job.joblib == ["PROD.LOADLIB"]
        assert job.steps[0].get_dd("IN").dataset_name == "TEST.DATA"
        exploded = explode_job(job)
        assert exploded.joblib == ["PROD.LOADLIB"]
        assert exploded.steps[0].get_dd("IN").dataset_name == "TEST.DATA"


class TestQualifyCondWithEvenOnlyAndTwoTests:
    """Bug 7: _qualify_cond_parameter fails when EVEN/ONLY precedes two RC tests."""

    def test_cond_even_with_two_proc_step_tests_is_qualified(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//PS1 EXEC PGM=A\n"
            "//PS2 EXEC PGM=B,COND=(EVEN,(4,LT,PS1),(8,EQ,PS1))\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        assert exploded.steps[1].parameters["COND"] == [
            "EVEN",
            "(4,LT,RUN.PS1)",
            "(8,EQ,RUN.PS1)",
        ]

    def test_cond_only_with_two_proc_step_tests_is_qualified(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//PS1 EXEC PGM=A\n"
            "//PS2 EXEC PGM=B,COND=(ONLY,(4,LT,PS1),(8,EQ,PS1))\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        assert exploded.steps[1].parameters["COND"] == [
            "ONLY",
            "(4,LT,RUN.PS1)",
            "(8,EQ,RUN.PS1)",
        ]


class TestExplodedJobConditionals:
    """Bug 8: explode_job leaves stale unexploded job.conditionals on exploded job."""

    def test_exploded_job_conditionals_match_exploded_steps(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// PEND\n"
            "//R1 EXEC P1\n"
            "//R2 EXEC P1\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        assert [c.condition for c in exploded.conditionals] == [
            "R1.S1.RC = 0",
            "R2.S1.RC = 0",
        ]
        assert [c.then_steps[0].name for c in exploded.conditionals] == [
            "R1.S2",
            "R2.S2",
        ]


class TestMultiLevelNestedProcIfCondition:
    """Bug 9: Multi-level qualified step refs (O1.M1.S1.RC) fail condition parse/qualify."""

    def test_parse_condition_supports_four_part_step_ref(self) -> None:
        ast = parse_condition("O1.M1.S1.RC = 0")
        assert ast is not None
        assert ast.evaluate({"O1.M1.S1": (0, False)}) is True
        assert ast.evaluate({"O1.M1.S1": (4, False)}) is False

    def test_validate_no_false_step_ref_warning_for_three_level_nested_proc(
        self,
    ) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INNER PROC\n"
            "//S1 EXEC PGM=A\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//M1 EXEC INNER\n"
            "// IF M1.S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// PEND\n"
            "//O1 EXEC OUTER\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        block = exploded.conditionals[0]
        assert block.condition == "O1.M1.S1.RC = 0"
        assert block.condition_ast is not None
        warnings = [
            e.message
            for e in exploded.validate()
            if "not a step coded before it" in e.message
        ]
        assert warnings == []


class TestIncludeAndJcllibPrescanBugs:
    """Bug 10: PROC SET leaks into job INCLUDE/JCLLIB; quoted INCLUDE MEMBER fails."""

    def test_proc_local_set_does_not_leak_to_job_include(self) -> None:
        loader = DictMemberLoader(
            {
                "JOBMEM": "//S1 EXEC PGM=FROMJOB\n",
                "PROCMEM": "//S1 EXEC PGM=FROMPROC\n",
            }
        )
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET M=JOBMEM\n"
            "//MYPROC PROC\n"
            "// SET M=PROCMEM\n"
            "//PS1 EXEC PGM=A\n"
            "// PEND\n"
            "// INCLUDE MEMBER=&M\n"
        )
        job = parse_jcl(jcl, include_loader=loader)
        assert job.includes == ["JOBMEM"]
        assert job.steps[0].program == "FROMJOB"

    def test_proc_local_set_does_not_leak_to_jcllib_order(self) -> None:
        from lucille.jcl._statement_parser import jcllib_order

        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET LIB=JOB.PROCLIB\n"
            "//MYPROC PROC\n"
            "// SET LIB=PROC.PROCLIB\n"
            "//PS1 EXEC PGM=A\n"
            "// PEND\n"
            "// JCLLIB ORDER=&LIB\n"
        )
        assert jcllib_order(jcl) == ["JOB.PROCLIB"]

    def test_quoted_include_member_is_expanded(self) -> None:
        loader = DictMemberLoader({"MYMEM": "//S1 EXEC PGM=IEFBR14\n"})
        jcl = "//J1 JOB CLASS=A\n// INCLUDE MEMBER='MYMEM'\n"
        job = parse_jcl(jcl, include_loader=loader)
        assert job.includes == ["MYMEM"]
        assert len(job.steps) == 1
        assert job.steps[0].program == "IEFBR14"


class TestDetectFileTypeEdgeCases:
    """Bug 11: detect_file_type misclassifies nameless EXEC and keyword-named JOB."""

    def test_nameless_exec_is_proc_and_loads(self) -> None:
        content = "// EXEC PGM=IEFBR14\n"
        assert detect_file_type(content) == FileType.PROC
        loader = DictProcedureLoader({"BARE": content})
        proc = loader.load_procedure("BARE")
        assert proc is not None
        assert proc.steps[0].program == "IEFBR14"

    def test_nameless_exec_calling_job_prefixed_proc_is_proc(self) -> None:
        content = "// EXEC JOBINIT\n"
        assert detect_file_type(content) == FileType.PROC
        loader = DictProcedureLoader({"CALLJ": content})
        proc = loader.load_procedure("CALLJ")
        assert proc is not None
        assert proc.steps[0].procedure == "JOBINIT"

    def test_job_named_set_or_if_is_jcl(self) -> None:
        assert detect_file_type("//SET JOB CLASS=A\n//S1 EXEC PGM=A\n") == FileType.JCL
        assert detect_file_type("//IF JOB CLASS=A\n//S1 EXEC PGM=A\n") == FileType.JCL


class TestBackwardReferenceResolution:
    """Bug 12: resolve_backward_reference ignores missing '*.'; nested PROC ancestor scope."""

    def test_non_referback_string_returns_none(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DSN=MY.LIB(P1),DISP=SHR\n"
            "//S2 EXEC PGM=B\n"
        )
        job = parse_jcl(jcl)
        assert (
            resolve_backward_reference("FOO.S1.DD1", job.steps[1], [job.steps[0]])
            is None
        )

    def test_nested_proc_resolves_outer_proc_step_referback(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INNER PROC\n"
            "//IN1 EXEC PGM=*.S1.SYSLMOD\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//S1 EXEC PGM=IEWL\n"
            "//SYSLMOD DD DSN=MY.LOAD(MOD1),DISP=SHR\n"
            "//MID EXEC INNER\n"
            "// PEND\n"
            "//RUN EXEC OUTER\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        ref = resolve_backward_reference(
            exploded.steps[1].program or "", exploded.steps[1], [exploded.steps[0]]
        )
        assert ref is not None
        assert ref.dataset == "MY.LOAD(MOD1)"
        assert (
            resolve_dataset_reference(
                "*.S1.SYSLMOD", "RUN.MID.IN1", {"RUN.S1.SYSLMOD": "MY.LOAD(MOD1)"}
            )
            == "MY.LOAD(MOD1)"
        )
        assert validate_backward_references(exploded) == []


class TestGdgUnsignedRelativeLifecycle:
    """Bug 13: dataset_lifecycle._library_key does not normalize G.H(1) to G.H(+1)."""

    def test_unsigned_and_signed_gdg_duplicate_allocation_detected(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//S1 EXEC PGM=A\n"
            "//O1 DD DSN=A.GDG(+1),DISP=(NEW,CATLG)\n"
            "//S2 EXEC PGM=B\n"
            "//O2 DD DSN=A.GDG(1),DISP=(NEW,CATLG)\n"
        )
        errors = validate_dataset_lifecycle(parse_jcl(jcl))
        assert any("already cataloged" in e.message for e in errors)


class TestDepsCommandDatasetDummy:
    """Bug 14: deps._command_dataset misses positional DUMMY when DSN= is also coded."""

    def test_systsin_dummy_with_dsn_returns_none(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD DUMMY,DSN=MY.CMDS\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("SYSTSIN")
        assert dd is not None
        assert _command_dataset(dd) is None


class TestSqlDetectorEmptyInstreamSystsin:
    """Bug 15: Empty in-stream //SYSTSIN DD * treated as unread external dataset."""

    def test_empty_instream_systsin_not_treated_as_db2(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//S1 EXEC PGM=IKJEFT01\n"
            "//SYSTSIN DD *\n"
            "/*\n"
            "//SYSIN DD *\n"
            "DELETE FROM PROD.T;\n"
            "/*\n"
        )
        result = detect_sql_in_step(parse_jcl(jcl).steps[0])
        assert not result.is_db2_program
        assert result.sql_statements == []


class TestReparseDdSymbolListDsn:
    """Bug 16: _reparse_dd_symbol_values leaves stale dataset_name when DSN reparses to list."""

    def test_symbol_expanding_to_paren_dsn_and_disp_updates_dataset_name(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "// SET D='(A.B),DISP=SHR'\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DSN=&D\n"
        )
        dd = parse_jcl(jcl).steps[0].get_dd("DD1")
        assert dd is not None
        assert dd.dataset_name == "(A.B)"
        assert dd.disposition == "SHR"


class TestLintSuppressInJes3Dataset:
    """Bug 17: lint suppressions inside JES3 //*DATASET data blocks are not ignored."""

    def test_disable_file_inside_jes3_dataset_ignored(self) -> None:
        src = (
            "//J1 JOB CLASS=A\n"
            "//*DATASET DDNAME=IN\n"
            "//* jcl-lint: disable-file=all\n"
            "//*ENDDATASET\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DSN=PROD.FILE,DISP=SHR\n"
        )
        findings = lint_job(parse_jcl(src), source=src)
        assert any(f.error_code == "JCL-LINT-001" for f in findings)


class TestUnqualifiedDdOverrideValidation:
    """Bug 18: Unqualified DD overrides under EXEC proc falsely fail data-source check."""

    def test_unqualified_disp_override_under_exec_proc_valid(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.FILE,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
            "//IN DD DISP=OLD\n"
        )
        errors = validate_jcl(jcl)
        assert not any("must specify a data source" in e.message for e in errors)

    def test_unqualified_empty_concat_override_under_exec_proc_valid(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//S1 EXEC PGM=A\n"
            "//STEPLIB DD DSN=LIB.ONE,DISP=SHR\n"
            "//        DD DSN=LIB.TWO,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
            "//STEPLIB DD\n"
            "//        DD DSN=LIB.OVR,DISP=SHR\n"
        )
        errors = validate_jcl(jcl)
        assert not any("must specify a data source" in e.message for e in errors)


class TestRcAnalysisNeverRunAndUnnamedPred:
    """Bug 19: rc_analysis skips else_steps in never_run and unnamed certain predecessor."""

    def test_always_skipped_else_step_propagates_to_never_run(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//S1 EXEC PGM=A\n"
            "// IF (1 EQ 1) THEN\n"
            "//T1 EXEC PGM=B\n"
            "// ELSE\n"
            "//E1 EXEC PGM=C\n"
            "// ENDIF\n"
            "// IF E1.RUN THEN\n"
            "//AFTER EXEC PGM=D\n"
            "// ENDIF\n"
        )
        report = compute_feasible_paths(parse_jcl(jcl))
        assert "E1" in report.always_skipped
        assert "AFTER" in report.unreachable_steps

    def test_always_bypassed_after_unnamed_first_step(self) -> None:
        jcl = "//J1 JOB CLASS=A\n// EXEC PGM=A\n//S2 EXEC PGM=B,COND=(0,LE)\n"
        assert [s.name for s in always_bypassed_steps(parse_jcl(jcl))] == ["S2"]


class TestJobCaseInsensitiveLookups:
    """Bug 20: Job.get_procedure and Job.get_step are case-sensitive."""

    def test_get_procedure_and_get_step_are_case_insensitive(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//MYPROC PROC\n"
            "//S1 EXEC PGM=A\n"
            "// PEND\n"
            "//RUN EXEC myproc\n"
        )
        job = parse_jcl(jcl)
        assert job.get_procedure("myproc") is not None
        assert job.get_procedure("MYPROC") is not None
        assert job.get_step("run") is not None
        assert job.get_step("RUN") is not None
        errors = validate_jcl(jcl, level="structure")
        assert not any("not found" in e.message for e in errors)


class TestParameterAstValidation:
    """Bug 21: SPACEParameter rejects ABSTR; DCBParameter is case-sensitive on RECFM/DSORG."""

    def test_space_abstr_unit_is_valid(self) -> None:
        from lucille.jcl.parameter_ast import ParameterParser

        space = ParameterParser().parse_space("(ABSTR,(10,5))")
        assert space.validate() == []

    def test_dcb_validate_handles_lowercase_recfm_and_dsorg(self) -> None:
        from lucille.jcl.parameter_ast import DCBParameter

        dcb = DCBParameter(
            raw_value="",
            subparameters={
                "RECFM": "fb",
                "LRECL": "80",
                "BLKSIZE": "85",
                "DSORG": "ps",
            },
        )
        errors = dcb.validate()
        assert not any("Invalid DSORG" in e for e in errors)
        assert any("multiple of LRECL" in e for e in errors)


class TestPr144ReviewFixes:
    """Regression tests for PR #144 CodeRabbit review findings in lucille.jcl."""

    def test_incremental_continuation_state_avoids_prefix_rescan(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import _source_scanner

        scanned_chars = 0
        original = _source_scanner._operand_open_state

        def counting(
            operands: str, depth: int = 0, in_quotes: bool = False
        ) -> tuple[int, bool]:
            nonlocal scanned_chars
            scanned_chars += len(operands)
            return original(operands, depth, in_quotes)

        monkeypatch.setattr(_source_scanner, "_operand_open_state", counting)

        cont_lines = ["//         A,B,C,D,E,F,G,H,"] * 400
        jcl = "\n".join(
            [
                "//J1 JOB CLASS=A",
                "//S1 EXEC PGM=IEBGENER",
                "//SYSUT1 DD DATA,DLM=$$,",
                *cont_lines,
                "//         DCB=(LRECL=80,RECFM=FB)",
                "//DATA PAYLOAD",
                "$$",
                "//S2 EXEC PGM=IEFBR14",
                "",
            ]
        )
        scanned = merge_source_lines(jcl)
        # Incremental scanning processes each fragment once (O(N)), not O(N^2).
        assert scanned_chars < len(jcl)
        # Payload line and delimiter line are marked as in-stream data.
        payload_idx = 3 + len(cont_lines) + 1
        assert {payload_idx, payload_idx + 1}.issubset(scanned.inline_data_indices)

    def test_cond_triple_qualifies_steps_named_even_or_only(self) -> None:
        jcl_even = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//EVEN EXEC PGM=A\n"
            "//PS2 EXEC PGM=B,COND=(0,LE,EVEN)\n"
            "// PEND\n"
            "//CALL EXEC P1\n"
        )
        exploded_even = explode_job(parse_jcl(jcl_even))
        assert exploded_even.steps[1].parameters["COND"] == ["0", "LE", "CALL.EVEN"]
        assert [s.name for s in always_bypassed_steps(exploded_even)] == ["CALL.PS2"]

        jcl_only = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//ONLY EXEC PGM=A\n"
            "//PS2 EXEC PGM=B,COND=(0,LE,ONLY)\n"
            "// PEND\n"
            "//CALL EXEC P1\n"
        )
        exploded_only = explode_job(parse_jcl(jcl_only))
        assert exploded_only.steps[1].parameters["COND"] == ["0", "LE", "CALL.ONLY"]
        assert [s.name for s in always_bypassed_steps(exploded_only)] == ["CALL.PS2"]

        # Job-level step named EVEN also parses as a single test in cond_tests.
        jcl_plain = (
            "//J1 JOB CLASS=A\n//EVEN EXEC PGM=A\n//S2 EXEC PGM=B,COND=(0,LE,EVEN)\n"
        )
        plain_job = parse_jcl(jcl_plain)
        assert [s.name for s in always_bypassed_steps(plain_job)] == ["S2"]
        assert not any("COND" in e.message for e in plain_job.validate())

    def test_proc_call_added_dd_without_source_is_rejected(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.FILE,DISP=SHR\n"
            "//S2 EXEC PGM=B\n"
            "//OUT DD DSN=PROD.OUT,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
            "//IN DD DISP=OLD\n"
            "//NEWDD DD DISP=OLD\n"
            "//OUT DD DISP=OLD\n"
        )
        job = parse_jcl(jcl)
        missing = [
            e.message
            for e in job.validate()
            if "must specify a data source" in e.message
        ]
        assert any("DD NEWDD " in m for m in missing)
        # OUT belongs to S2, not P1's first step S1, so unqualified //OUT adds a DD to S1.
        assert any("DD OUT " in m for m in missing)
        assert not any("DD IN " in m for m in missing)

    def test_proc_call_extra_concat_member_without_source_is_rejected(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P1 PROC\n"
            "//S1 EXEC PGM=A\n"
            "//STEPLIB DD DSN=LIB.ONE,DISP=SHR\n"
            "//        DD DSN=LIB.TWO,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC P1\n"
            "//STEPLIB DD\n"
            "//        DD\n"
            "//        DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert len(missing) == 1
        assert "STEPLIB, concatenation member 3" in missing[0]

    def test_proc_call_unavailable_proc_exempts_unqualified_dd_override(self) -> None:
        jcl = "//J1 JOB CLASS=A\n//RUN EXEC EXTPROC\n//IN DD DISP=OLD\n"
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert missing == []

    def test_nested_proc_call_inherits_inner_first_step_dds(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INNER PROC\n"
            "//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.FILE,DISP=SHR\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//MID EXEC INNER\n"
            "// PEND\n"
            "//RUN EXEC OUTER\n"
            "//IN DD DISP=OLD\n"
            "//NEWDD DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert any("DD NEWDD " in m for m in missing)
        assert not any("DD IN " in m for m in missing)

    def test_backward_ref_stops_at_nearest_matching_step(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INPROC PROC\n"
            "//TARGET EXEC PGM=A\n"
            "//OTHER DD DSN=MY.OTHER,DISP=SHR\n"
            "//GO EXEC PGM=*.TARGET.OUT\n"
            "//IN DD DSN=*.TARGET.OUT,DISP=SHR\n"
            "// PEND\n"
            "//OUTPROC PROC\n"
            "//TARGET EXEC PGM=A\n"
            "//OUT DD DSN=MY.LOAD(MOD1),DISP=SHR\n"
            "//INNER EXEC INPROC\n"
            "// PEND\n"
            "//CALL EXEC OUTPROC\n"
        )
        exploded = explode_job(parse_jcl(jcl))
        go_step = exploded.get_step("CALL.INNER.GO")
        assert go_step is not None
        earlier = [s for s in exploded.steps if s is not go_step]
        assert (
            resolve_backward_reference(go_step.program or "", go_step, earlier) is None
        )
        warnings = [e.message for e in validate_backward_references(exploded)]
        assert any("PGM=*.TARGET.OUT" in w for w in warnings)
        assert any("DSN=*.TARGET.OUT" in w for w in warnings)

    def test_backward_ref_stops_at_later_duplicate_step_without_dd(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//TARGET EXEC PGM=A\n"
            "//OUT DD DSN=MY.OUT,DISP=SHR\n"
            "//TARGET EXEC PGM=B\n"
            "//OTHER DD DSN=MY.OTHER,DISP=SHR\n"
            "//GO EXEC PGM=C\n"
            "//IN DD DSN=*.TARGET.OUT,DISP=SHR\n"
        )
        warnings = [e.message for e in validate_backward_references(parse_jcl(jcl))]
        assert any("DSN=*.TARGET.OUT" in w for w in warnings)

    def test_lint_suppress_preserves_directives_in_jes2_dialect(self) -> None:
        from lucille.jcl.plugins import ParserConfig

        src = (
            "//J1 JOB CLASS=A\n"
            "//*DATASET DDNAME=IN\n"
            "//* jcl-lint: disable-file=all\n"
            "//*ENDDATASET\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DSN=PROD.FILE,DISP=SHR\n"
        )
        jes2_job = parse_jcl(src, config=ParserConfig(dialect="jes2"))
        assert not any(
            f.error_code == "JCL-LINT-001" for f in lint_job(jes2_job, source=src)
        )
        assert not any(
            f.error_code == "JCL-LINT-001"
            for f in lint_job(jes2_job.explode(), source=src)
        )
        # Standard / JES3 still treat //*DATASET as a data block.
        jes3_job = parse_jcl(src, config=ParserConfig(dialect="jes3"))
        assert any(
            f.error_code == "JCL-LINT-001" for f in lint_job(jes3_job, source=src)
        )

    def test_get_step_and_get_procedure_prefer_exact_case_match(self) -> None:
        from lucille.jcl.model import Job, Procedure, Step

        s_upper = Step(name="STEP1", program="A")
        s_lower = Step(name="step1", program="B")
        p_upper = Procedure(name="MYPROC")
        p_lower = Procedure(name="myproc")
        job = Job(name="J1", steps=[s_upper, s_lower], procedures=[p_upper, p_lower])

        assert job.get_step("step1") is s_lower
        assert job.get_step("STEP1") is s_upper
        assert job.get_step("Step1") is s_upper

        assert job.get_procedure("myproc") is p_lower
        assert job.get_procedure("MYPROC") is p_upper
        assert job.get_procedure("MyProc") is p_upper

    def test_proc_call_inherits_source_from_own_qualified_override(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P PROC\n"
            "//S EXEC PGM=A\n"
            "//S2 EXEC PGM=B\n"
            "// PEND\n"
            "//RUN EXEC P\n"
            "//S.IN DD DSN=PROD.FILE,DISP=SHR\n"
            "//S2.OUT DD DSN=PROD.OUT,DISP=SHR\n"
            "//S.NOSRC DD DISP=OLD\n"
            "//IN DD DISP=OLD\n"
            "//OUT DD DISP=OLD\n"
            "//NOSRC DD DISP=OLD\n"
            "//NEWDD DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert not any("DD IN " in m for m in missing)
        assert any("DD OUT " in m for m in missing)
        assert any("DD NOSRC " in m for m in missing)
        assert any("DD NEWDD " in m for m in missing)

        # Strict parse succeeds when only sourced qualified override + unqualified override are coded.
        valid_jcl = (
            "//J1 JOB CLASS=A\n"
            "//P PROC\n"
            "//S EXEC PGM=A\n"
            "// PEND\n"
            "//RUN EXEC P\n"
            "//S.IN DD DSN=PROD.FILE,DISP=SHR\n"
            "//IN DD DISP=OLD\n"
        )
        job = parse_jcl(valid_jcl, strict_mode=True)
        exploded = explode_job(job)
        in_dd = exploded.steps[0].get_dd("IN")
        assert in_dd is not None
        assert in_dd.dataset_name == "PROD.FILE"
        assert in_dd.disposition == "OLD"

    def test_proc_call_qualified_concat_override_bounds_unqualified_members(
        self,
    ) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//P PROC\n"
            "//S EXEC PGM=A\n"
            "// PEND\n"
            "//RUN EXEC P\n"
            "//S.STEPLIB DD DSN=LIB.ONE,DISP=SHR\n"
            "//          DD DSN=LIB.TWO,DISP=SHR\n"
            "//STEPLIB DD\n"
            "//        DD\n"
            "//        DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert len(missing) == 1
        assert "STEPLIB, concatenation member 3" in missing[0]

    def test_three_part_nested_override_supplies_first_step_slot(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INNER PROC\n"
            "//S EXEC PGM=A\n"
            "// PEND\n"
            "//MIDDLE PROC\n"
            "//LEAF EXEC INNER\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//MID EXEC MIDDLE\n"
            "//LEAF.S.IN DD DSN=PROD.FILE,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC OUTER\n"
            "//IN DD DISP=OLD\n"
        )
        job = parse_jcl(jcl, strict_mode=True)
        assert not any(
            "must specify a data source" in e.message for e in job.validate()
        )
        exploded = explode_job(job)
        in_dd = exploded.steps[0].get_dd("IN")
        assert in_dd is not None
        assert in_dd.dataset_name == "PROD.FILE"
        assert in_dd.disposition == "OLD"

    def test_three_part_override_targeting_non_first_inner_step_not_inherited(
        self,
    ) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//INNER PROC\n"
            "//S1 EXEC PGM=A\n"
            "//S2 EXEC PGM=B\n"
            "// PEND\n"
            "//MIDDLE PROC\n"
            "//LEAF EXEC INNER\n"
            "// PEND\n"
            "//OUTER PROC\n"
            "//MID EXEC MIDDLE\n"
            "//LEAF.S2.IN DD DSN=PROD.FILE,DISP=SHR\n"
            "// PEND\n"
            "//RUN EXEC OUTER\n"
            "//IN DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl)
            if "must specify a data source" in e.message
        ]
        assert any("DD IN " in m for m in missing)

    def test_unused_deep_acyclic_proc_chain_does_not_hit_recursion_error(self) -> None:
        chain_len = 1150
        lines = ["//J1 JOB CLASS=A"]
        for i in range(chain_len):
            lines.append(f"//P{i:04d} PROC")
            if i + 1 < chain_len:
                lines.append(f"//S1 EXEC P{i + 1:04d}")
            else:
                lines.append("//S1 EXEC PGM=IEFBR14")
            lines.append("// PEND")
        lines.append("//RUN EXEC PGM=IEFBR14")
        jcl = "\n".join(lines) + "\n"

        errors = validate_jcl(jcl)
        assert not any("must specify a data source" in e.message for e in errors)

    def test_circular_unused_procs_preserve_override_exemption(self) -> None:
        jcl = (
            "//J1 JOB CLASS=A\n"
            "//PA PROC\n"
            "//S1 EXEC PB\n"
            "//IN DD DISP=OLD\n"
            "// PEND\n"
            "//PB PROC\n"
            "//S2 EXEC PA\n"
            "// PEND\n"
            "//RUN EXEC PGM=IEFBR14\n"
        )
        errors = validate_jcl(jcl)
        assert not any("must specify a data source" in e.message for e in errors)

    def test_nullification_only_override_does_not_supply_inherited_source(
        self,
    ) -> None:
        from lucille.jcl import JCLValidationError

        jcl_dsn_null = (
            "//J1 JOB CLASS=A\n"
            "//P PROC\n"
            "//S EXEC PGM=A\n"
            "// PEND\n"
            "//RUN EXEC P\n"
            "//S.IN DD DSN=\n"
            "//IN DD DISP=OLD\n"
        )
        missing = [
            e.message
            for e in validate_jcl(jcl_dsn_null)
            if "must specify a data source" in e.message
        ]
        assert any("DD IN " in m for m in missing)
        with pytest.raises(JCLValidationError):
            parse_jcl(jcl_dsn_null, strict_mode=True)

        jcl_other_nulls = (
            "//J1 JOB CLASS=A\n"
            "//P PROC\n"
            "//S EXEC PGM=A\n"
            "// PEND\n"
            "//RUN EXEC P\n"
            "//S.OUT DD SYSOUT=\n"
            "//S.TMP DD UNIT=\n"
            "//S.VALID DD DSN=,UNIT=SYSDA\n"
            "//S.REAL DD DSN=PROD.FILE\n"
            "//OUT DD DISP=OLD\n"
            "//TMP DD DISP=OLD\n"
            "//VALID DD DISP=OLD\n"
            "//REAL DD DISP=OLD\n"
        )
        missing_other = [
            e.message
            for e in validate_jcl(jcl_other_nulls)
            if "must specify a data source" in e.message
        ]
        assert any("DD OUT " in m for m in missing_other)
        assert any("DD TMP " in m for m in missing_other)
        assert not any("DD VALID " in m for m in missing_other)
        assert not any("DD REAL " in m for m in missing_other)
