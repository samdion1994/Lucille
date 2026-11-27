"""Dataset lifecycle across steps: create, catalog, delete, temporaries, concatenation members."""

from pathlib import Path

import pytest

import lucille.jcl as jp
from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.dataset_lifecycle import (
    _library_key,
    analyze_dataset_lifecycle,
    validate_dataset_lifecycle,
)
from lucille.jcl.errors import Severity
from lucille.jcl.model import DDStatement, Step, iter_execution_steps
from lucille.jcl.validators import validate_data_dependencies

# ---------------------------------------------------------------------------
# 2. DISP with omitted first subfield
# ---------------------------------------------------------------------------


class TestDispOmittedFirstSubfield:
    def test_disp_omitted_status_catlg_delete(self):
        """DISP=(,CATLG,DELETE) must preserve the empty first element."""
        jcl = (
            "//DISPJOB  JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//NEWFILE  DD   DSN=MY.NEW.DS,DISP=(,CATLG,DELETE),\n"
            "//              SPACE=(CYL,(1,1))\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("NEWFILE")
        assert dd is not None
        disp = dd.disposition
        assert isinstance(disp, list)
        assert len(disp) == 3
        assert disp[0] == ""  # omitted → empty string
        assert disp[1] == "CATLG"
        assert disp[2] == "DELETE"

    def test_disp_omitted_status_pass(self):
        jcl = (
            "//DISPJOB  JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//PASSDD   DD   DSN=&&TEMP,DISP=(,PASS)\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("PASSDD")
        assert dd is not None
        disp = dd.disposition
        assert isinstance(disp, list)
        assert disp[0] == ""
        assert disp[1] == "PASS"

    def test_disp_all_three_subfields_unchanged(self):
        """Full DISP=(NEW,CATLG,DELETE) must still parse correctly."""
        jcl = (
            "//DISPJOB  JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//OUT      DD   DSN=MY.DS,DISP=(NEW,CATLG,DELETE),SPACE=(CYL,(1,1))\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("OUT")
        disp = dd.disposition
        assert disp == ["NEW", "CATLG", "DELETE"]

    def test_disp_single_value_unchanged(self):
        jcl = (
            "//DISPJOB  JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//IN       DD   DSN=MY.DS,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("IN")
        assert dd.disposition == "SHR"


_JOB = "//J JOB (A),'X'\n"


def _messages(jcl: str, level: str = "semantic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


def _findings(jcl: str, level: str = "semantic") -> list[tuple[str, Severity]]:
    return [(e.message, e.severity) for e in validate_jcl(jcl, level=level)]


# ---------------------------------------------------------------------------
# Pass 1
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestDeletedTemporaryDatasetRead:
    """A temporary dataset deleted by one step and read by a later one."""

    def test_explicit_delete_then_read_warns(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,DELETE),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=SHR\n"
        )
        findings = _findings(jcl)
        assert findings == [
            (
                (
                    "Temporary dataset &&T is read in step S2 after step S1 "
                    "deleted it (DISP=PASS keeps a temporary dataset for later "
                    "steps)"
                ),
                Severity.WARNING,
            )
        ]

    def test_omitted_disp_defaults_to_delete(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=&&T,SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=OLD\n"
        )
        assert any("after step S1 deleted it" in m for m in _messages(jcl))

    def test_old_delete_twice(self):
        jcl = _JOB + (
            "//S0 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S1 EXEC PGM=A\n"
            "//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
        )
        assert _messages(jcl) == [
            (
                "Temporary dataset &&T is read in step S2 after step S1 deleted "
                "it (DISP=PASS keeps a temporary dataset for later steps)"
            )
        ]

    def test_pass_keeps_it(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
        )
        assert _messages(jcl) == []

    def test_delete_in_other_branch_does_not_count(self):
        jcl = _JOB + (
            "//S0 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "// IF RC = 0 THEN\n"
            "//S1 EXEC PGM=A\n"
            "//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
            "// ELSE\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
            "// ENDIF\n"
        )
        assert _messages(jcl) == []

    def test_same_step_reads_before_step_end(self):
        # The disposition runs when the step ends.
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,DELETE),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//I DD DSN=&&T,DISP=SHR\n"
        )
        assert _messages(jcl) == []

    def test_recreated_after_delete_is_readable(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,DELETE),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S2 EXEC PGM=A\n"
            "//O DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S3 EXEC PGM=B\n"
            "//I DD DSN=&&T,DISP=SHR\n"
        )
        assert _messages(jcl) == []


@pytest.mark.unit
class TestBackupDeleteRecreate:
    def test_no_forward_reference_warning(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DSN=A.TRANTYPE.PS,DISP=SHR\n"
            "//S2 EXEC PGM=IEFBR14\n"
            "//D DD DSN=A.TRANTYPE.PS,DISP=(MOD,DELETE),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S3 EXEC PGM=X\n"
            "//O DD DSN=A.TRANTYPE.PS,DISP=(NEW,CATLG),SPACE=(TRK,1),UNIT=SYSDA\n"
        )
        assert validate_dataset_lifecycle(job) == []

    def test_plain_forward_reference_still_warns(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=X\n"
            "//I DD DSN=A.B,DISP=SHR\n"
            "//S2 EXEC PGM=X\n"
            "//O DD DSN=A.B,DISP=(NEW,CATLG),SPACE=(TRK,1),UNIT=SYSDA\n"
        )
        assert len(validate_dataset_lifecycle(job)) == 1


def _messages_2(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


def _has(messages: list[str], fragment: str) -> bool:
    return any(fragment in m for m in messages)


@pytest.mark.unit
class TestGdgGeneration:
    def test_out_of_range_generation(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//G DD DSN=A.G(+1000),DISP=(NEW,CATLG)\n"
        assert _has(_messages_2(jcl), "relative generation +1000 of A.G(+1000)")

    def test_over_classic_limit_is_a_warning(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//G DD DSN=A.G(+256),DISP=(NEW,CATLG)\n"
        (finding,) = validate_jcl(jcl, level="semantic")
        assert finding.severity == Severity.WARNING
        assert "exceeds 255" in finding.message

    def test_new_generation_read_before_created(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//G DD DSN=A.G(+1),DISP=SHR\n"
        assert _messages_2(jcl) == [
            (
                "A.G(+1) is read with DISP=SHR on DD G, but no earlier step of the "
                "job creates generation (+1)"
            )
        ]

    def test_new_generation_read_after_created(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n"
            "//G DD DSN=A.G(+1),DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//S2 EXEC PGM=B\n//G DD DSN=A.G(+1),DISP=SHR\n"
        )
        assert not _has(_messages_2(jcl), "no earlier step")


# ---------------------------------------------------------------------------
# Pass 24
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestTemporaryDatasetCase:
    def test_lowercase_creation_matches_uppercase_use(self):
        jcl = "//J  JOB 1\n" + (
            "//S3 EXEC PGM=X\n"
            "//T  DD DSN=&&tmp,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S4 EXEC PGM=X\n//T  DD DSN=&&TMP,DISP=(OLD,DELETE)\n"
        )
        assert _messages_2(jcl) == []

    def test_second_creation_in_other_case_flagged(self):
        jcl = "//J  JOB 1\n" + (
            "//S3 EXEC PGM=X\n"
            "//T  DD DSN=&&tmp,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//S4 EXEC PGM=X\n"
            "//T  DD DSN=&&TMP,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
        )
        assert _messages_2(jcl) == [
            "Temporary dataset &&TMP created in multiple steps: S3 and S4"
        ]


def _messages_3(jcl: str) -> list[str]:
    return [e.message for e in validate_dataset_lifecycle(parse_jcl(jcl))]


# ---------------------------------------------------------------------------
# dataset_lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestLifecycleModCatlg:
    JCL = (
        "//J JOB 1\n"
        "//DEL EXEC PGM=IEFBR14\n"
        "//DD1 DD DSN=A.B.C,DISP=(MOD,DELETE),SPACE=(TRK,0)\n"
        "//S2 EXEC PGM=B\n"
        "//OUT DD DSN=A.B.C,DISP=(MOD,CATLG),SPACE=(TRK,1)\n"
        "//S3 EXEC PGM=C\n"
        "//IN DD DSN=A.B.C,DISP=SHR\n"
    )

    def test_delete_then_mod_catlg_then_read_is_clean(self):
        assert _messages_3(self.JCL) == []

    def test_old_after_delete_still_warns(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//DEL EXEC PGM=IEFBR14\n"
            "//DD1 DD DSN=A.B.C,DISP=(OLD,DELETE)\n"
            "//S3 EXEC PGM=C\n"
            "//IN DD DSN=A.B.C,DISP=SHR\n"
        )
        assert len(msgs) == 1
        assert "after being deleted" in msgs[0]

    def test_mod_catlg_then_new_catlg_is_duplicate(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//OUT DD DSN=A.B.C,DISP=(MOD,CATLG),SPACE=(TRK,1)\n"
            "//S2 EXEC PGM=B\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
        )
        assert len(msgs) == 1
        assert "already cataloged in step 'S1'" in msgs[0]


@pytest.mark.unit
class TestLifecycleReferbacks:
    JCL = (
        "//J JOB 1\n"
        "//S1 EXEC PGM=A\n"
        "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
        "//S2 EXEC PGM=B\n"
        "//IN DD DSN=*.S1.OUT,DISP=(OLD,DELETE)\n"
        "//S3 EXEC PGM=C\n"
        "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
    )

    def test_referback_recorded_under_target_dataset(self):
        events = analyze_dataset_lifecycle(parse_jcl(self.JCL))
        assert list(events) == ["A.B.C"]
        assert [e.step_name for e in events["A.B.C"]] == ["S1", "S2", "S3"]

    def test_delete_through_referback_allows_recreate(self):
        assert _messages_3(self.JCL) == []


@pytest.mark.unit
class TestLifecycleBranches:
    def test_then_and_else_allocating_same_dataset_is_clean(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ELSE\n"
            "//S3 EXEC PGM=C\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ENDIF\n"
        )
        assert msgs == []

    def test_allocation_after_endif_still_duplicate(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ENDIF\n"
            "//S4 EXEC PGM=D\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
        )
        assert len(msgs) == 1
        assert "already cataloged in step 'S2'" in msgs[0]

    def test_duplicate_within_one_branch_still_reported(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "//S3 EXEC PGM=C\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ENDIF\n"
        )
        assert len(msgs) == 1

    def test_open_in_then_not_forward_reference_to_else_allocation(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "//IN DD DSN=A.B.C,DISP=OLD\n"
            "// ELSE\n"
            "//S3 EXEC PGM=C\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ENDIF\n"
        )
        assert msgs == []

    def test_forward_reference_across_branches_of_different_ifs(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "//IN DD DSN=A.B.C,DISP=OLD\n"
            "// ENDIF\n"
            "// IF S1.RC = 4 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ELSE\n"
            "//S4 EXEC PGM=C\n"
            "//OUT DD DSN=A.B.C,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
            "// ENDIF\n"
        )
        assert len(msgs) == 1
        assert "before it is allocated in a later step" in msgs[0]

    def test_open_in_else_after_then_allocation_not_forward(self):
        msgs = _messages_3(
            "//J JOB 1\n"
            "//S0 EXEC PGM=A\n"
            "//X DD DSN=A.B.C,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
            "// IF S0.RC = 0 THEN\n"
            "//S1 EXEC PGM=B\n"
            "//IN DD DSN=A.B.C,DISP=SHR\n"
            "// ENDIF\n"
        )
        assert msgs == []


_JOB_2 = "//J JOB 1\n//S0 EXEC PGM=X\n"


def _unresolved(reference: str) -> str:
    return f"{reference} does not refer to a DD statement coded before it"


def _backref_warnings(jcl: str, explode: bool = False) -> list[str]:
    job = parse_jcl(jcl)
    if explode:
        job = explode_job(job)
    return [
        e.message
        for e in job.validate()
        if "coded before it" in e.message and e.severity == Severity.WARNING
    ]


@pytest.mark.unit
class TestBackwardReferences:
    def test_valid_references_are_clean(self):
        jcl = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=X\n"
            "//OUT DD DSN=A.B,DISP=(NEW,CATLG)\n"
            "//LOAD DD DSN=L.LOAD,DISP=SHR\n"
            "//S2 EXEC PGM=*.S1.LOAD\n"
            "//IN DD DSN=*.S1.OUT,DISP=SHR\n"
            "//IN2 DD DSN=C.D,DISP=(NEW,CATLG),VOL=REF=*.S1.OUT,DCB=*.IN\n"
            "//IN3 DD DSN=E.F,DISP=(NEW,CATLG),REFDD=*.S1.OUT\n"
        )
        assert _backref_warnings(jcl) == []

    def test_reference_to_a_missing_dd(self):
        jcl = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=X\n"
            "//OUT DD DSN=A.B,DISP=SHR\n"
            "//S2 EXEC PGM=Y\n"
            "//IN DD DSN=*.S1.NOPE,DISP=SHR\n"
        )
        assert _backref_warnings(jcl) == [
            _unresolved("DSN=*.S1.NOPE on DD IN in step S2")
        ]

    def test_forward_references_are_reported(self):
        jcl = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=*.S2.LOAD\n"
            "//IN DD DSN=*.LATER,DISP=SHR\n"
            "//LATER DD DSN=A.B,DISP=SHR\n"
            "//S2 EXEC PGM=Y\n"
            "//LOAD DD DSN=L.LOAD,DISP=SHR\n"
        )
        assert _backref_warnings(jcl) == [
            _unresolved("PGM=*.S2.LOAD on step S1"),
            _unresolved("DSN=*.LATER on DD IN in step S1"),
        ]

    def test_vol_ref_dcb_and_refdd(self):
        jcl = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=X\n"
            "//A DD DSN=A.A,DISP=(NEW,CATLG),VOL=(,,,REF=*.S0.X),\n"
            "//         DCB=(*.S0.Y,LRECL=80),REFDD=*.S0.Z\n"
        )
        assert _backref_warnings(jcl) == [
            _unresolved("VOL=REF=*.S0.X on DD A in step S1"),
            _unresolved("DCB=*.S0.Y on DD A in step S1"),
            _unresolved("REFDD=*.S0.Z on DD A in step S1"),
        ]

    _PROC = (
        "//J JOB 1\n"
        "//P PROC\n"
        "//PS1 EXEC PGM=X\n"
        "//OUT DD DSN=A.B,DISP=(NEW,PASS)\n"
        "//PS2 EXEC PGM=Y\n"
        "//IN DD DSN=*.PS1.OUT,DISP=SHR\n"
        "// PEND\n"
        "//S1 EXEC P\n"
        "//S2 EXEC PGM=Z\n"
    )

    def test_reference_into_unexploded_proc_is_not_checked(self):
        jcl = self._PROC + "//D DD DSN=*.S1.PS9.NOPE,DISP=SHR\n"
        assert _backref_warnings(jcl) == []

    def test_references_in_exploded_job(self):
        ok = self._PROC + "//D DD DSN=*.S1.PS2.IN,DISP=SHR\n"
        assert _backref_warnings(ok, explode=True) == []
        bad = self._PROC + "//D DD DSN=*.S1.PS2.NOPE,DISP=SHR\n"
        assert _backref_warnings(bad, explode=True) == [
            _unresolved("DSN=*.S1.PS2.NOPE on DD D in step S2")
        ]

    def test_symbolic_reference_is_not_checked(self):
        jcl = _JOB_2 + "//S1 EXEC PGM=Y\n//D DD DSN=*.&STEP..OUT,DISP=SHR\n"
        assert _backref_warnings(jcl) == []

    def test_strict_parse_is_not_broken_by_a_warning(self):
        jcl = _JOB_2 + "//S1 EXEC PGM=Y\n//D DD DSN=*.S0.NOPE,DISP=SHR\n"
        parse_jcl(jcl, strict_mode=True)


def _steps(job) -> dict[str, Step]:
    return {s.name: s for s in iter_execution_steps(job.steps)}


def _dd(job, step: str, dd: str):
    return next(d for d in _steps(job)[step].dd_statements if d.name == dd)


@pytest.mark.unit
def test_undefined_bare_symbol_dsn_is_kept_as_temp_dataset() -> None:
    jcl = (
        "//J JOB\n//P PROC\n//PS1 EXEC PGM=X\n"
        "//D1 DD DSN=&TEMP,DISP=(NEW,PASS),UNIT=SYSDA\n// PEND\n"
        "//S0 EXEC PGM=Y\n//D1 DD DSN=&TEMP,DISP=(NEW,PASS)\n//S1 EXEC P\n"
    )
    job = parse_jcl(jcl)
    assert _dd(job, "S0", "D1").dataset_name == "&TEMP"
    exploded = explode_job(job)
    for step in ("S0", "S1.PS1"):
        dd = _dd(exploded, step, "D1")
        assert dd.dataset_name == "&TEMP"
        assert dd.parameters["DSN"] == "&TEMP"
    assert not any("TEMP" in w for w in exploded.warnings)


_JOB_3 = "//J JOB (A),'X',CLASS=A\n"


def _messages_4(jcl: str) -> list[str]:
    return [e.message for e in parse_jcl(jcl).validate()]


@pytest.mark.unit
class TestTemporaryDatasetLifecycle:
    def test_new_with_omitted_normal_disp_defaults_to_delete(self):
        jcl = _JOB_3 + (
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DSN=&&WORK,DISP=NEW,UNIT=SYSDA,SPACE=(CYL,1)\n"
            "//S2 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DSN=&&WORK,DISP=(NEW,,DELETE),UNIT=SYSDA,SPACE=(CYL,1)\n"
            "//S3 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DSN=&&WORK,DISP=NEW,UNIT=SYSDA,SPACE=(CYL,1)\n"
        )
        assert not any("multiple steps" in m for m in _messages_4(jcl))
        parse_jcl(jcl, strict_mode=True)

    def test_passed_temp_recreated_still_reported(self):
        jcl = _JOB_3 + (
            "//S1 EXEC PGM=X\n"
            "//D DD DSN=&&T,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(CYL,1)\n"
            "//S2 EXEC PGM=X\n"
            "//D DD DSN=&&T,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(CYL,1)\n"
        )
        assert any("multiple steps" in m for m in _messages_4(jcl))

    def test_member_suffix_keys_to_dataset(self):
        jcl = _JOB_3 + (
            "//LKED EXEC PGM=IEWL\n"
            "//SYSLMOD DD DSN=&&GOSET(GO),DISP=(NEW,PASS),UNIT=SYSDA,\n"
            "//  SPACE=(CYL,(1,1,1))\n"
            "//COPY EXEC PGM=IEBCOPY\n"
            "//IN DD DSN=&&GOSET,DISP=(OLD,DELETE)\n"
        )
        assert not any("never created" in m for m in _messages_4(jcl))


@pytest.mark.unit
class TestDispDirection:
    @pytest.mark.parametrize(
        ("disp", "is_in", "is_out"),
        [
            ("(SHR,PASS,CATLG)", True, False),
            ("(OLD,KEEP,UNCATLG)", True, False),
            ("(NEW,CATLG)", False, True),
            ("(,CATLG)", False, True),
            ("MOD", False, True),
            ("SHR", True, False),
        ],
    )
    def test_status_only(self, disp, is_in, is_out):
        dd = DDStatement(name="D", dataset_name="A.B", disposition=disp)
        assert dd.is_input() is is_in
        assert dd.is_output() is is_out

    def test_no_disposition(self):
        dd = DDStatement(name="D")
        assert not dd.is_input()
        assert not dd.is_output()


@pytest.mark.unit
class TestUseAfterDelete:
    """#191: VOL=SER only excuses a use after UNCATLG, not after DELETE."""

    @staticmethod
    def _msgs(jcl: str) -> list[str]:
        from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

        return [str(m) for m in validate_dataset_lifecycle(parse_jcl(jcl))]

    def test_use_after_delete_with_vol_ser_is_reported(self):
        msgs = self._msgs(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//D1 DD DSN=A.B.C,DISP=(OLD,DELETE)\n"
            "//S2 EXEC PGM=X\n"
            "//D2 DD DSN=A.B.C,DISP=SHR,VOL=SER=V1,UNIT=3390\n"
        )
        assert len(msgs) == 1
        assert "after being deleted in step 'S1'" in msgs[0]

    def test_use_after_uncatlg_with_vol_ser_is_not_reported(self):
        assert not self._msgs(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//D1 DD DSN=A.B.C,DISP=(OLD,UNCATLG)\n"
            "//S2 EXEC PGM=X\n"
            "//D2 DD DSN=A.B.C,DISP=SHR,VOL=SER=V1,UNIT=3390\n"
        )

    def test_vol_ref_dsname_names_the_volume(self):
        assert not self._msgs(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//D1 DD DSN=A.B.C,DISP=(OLD,UNCATLG)\n"
            "//S2 EXEC PGM=X\n"
            "//D2 DD DSN=A.B.C,DISP=SHR,VOL=REF=OTHER.DS\n"
        )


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
def test_temporary_dataset_in_override_kept_issue_126():
    src = _job("//R EXEC P\n", "//S1.IN DD DSN=&&TEMP,DISP=(OLD,DELETE)\n")
    step, _ = _exploded_s1(src)
    assert step.get_dd("IN").dataset_name == "&&TEMP"


@pytest.mark.unit
class TestVolumeBypassesCatalogIssues183_186:
    @pytest.mark.parametrize(
        "vol", ["VOL=SER=V1,UNIT=3390", "VOL=(,,,,SER=V1),UNIT=3390"]
    )
    def test_open_with_volume_after_uncatalog_is_fine(self, vol: str) -> None:
        from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

        job = parse_jcl(
            "//J1 JOB (1),X\n//S1 EXEC PGM=P\n//D DD DSN=A.B,DISP=(OLD,UNCATLG)\n"
            f"//S2 EXEC PGM=P\n//D DD DSN=A.B,DISP=SHR,{vol}\n"
        )
        assert validate_dataset_lifecycle(job) == []

    def test_open_without_volume_after_uncatalog_still_warns(self) -> None:
        from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

        job = parse_jcl(
            "//J1 JOB (1),X\n//S1 EXEC PGM=P\n//D DD DSN=A.B,DISP=(OLD,UNCATLG)\n"
            "//S2 EXEC PGM=P\n//D DD DSN=A.B,DISP=SHR\n"
        )
        assert any("uncataloged" in str(e) for e in validate_dataset_lifecycle(job))

    def test_forward_reference_with_volume_is_fine(self) -> None:
        from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

        job = parse_jcl(
            "//J1 JOB (1),X\n//S1 EXEC PGM=P\n//D DD DSN=A.B,DISP=OLD,VOL=SER=V1,UNIT=3390\n"
            "//S2 EXEC PGM=P\n//D DD DSN=A.B,DISP=(NEW,CATLG),UNIT=3390\n"
        )
        assert validate_dataset_lifecycle(job) == []


# #224: a temporary reached through a backward reference (``DSN=*.STEP.DD``)
# gets that DD's disposition, so a delete through it ends the temporary.

_COMPILE_LINK_TWICE = """\
//BREF3    JOB (ACCT),'T',CLASS=A
//COMPILE  EXEC PGM=IGYCRCTL
//SYSLIN   DD DSN=&&LOADSET,DISP=(NEW,PASS),SPACE=(TRK,(3,3)),UNIT=SYSDA
//LKED     EXEC PGM=IEWL
//SYSLIN   DD DSN=*.COMPILE.SYSLIN,DISP=(OLD,DELETE)
//COMPILE2 EXEC PGM=IGYCRCTL
//SYSLIN   DD DSN=&&LOADSET,DISP=(NEW,PASS),SPACE=(TRK,(3,3)),UNIT=SYSDA
//LKED2    EXEC PGM=IEWL
//SYSLIN   DD DSN=*.COMPILE2.SYSLIN,DISP=(OLD,DELETE)
"""

_READ_AFTER_DELETE = """\
//J        JOB 1
//STEP1    EXEC PGM=A
//TMP      DD DSN=&&WORK,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA
//STEP2    EXEC PGM=B
//IN       DD DSN=*.STEP1.TMP,DISP=(OLD,DELETE)
//STEP3    EXEC PGM=C
//IN       DD DSN=&&WORK,DISP=OLD
"""


@pytest.mark.unit
def test_delete_through_backward_reference_allows_recreate_issue_224() -> None:
    job = parse_jcl(_COMPILE_LINK_TWICE)
    assert validate_data_dependencies(job) == []
    assert validate_jcl(_COMPILE_LINK_TWICE) == []


@pytest.mark.unit
def test_read_after_delete_through_backward_reference_is_warned_issue_224() -> None:
    findings = validate_data_dependencies(parse_jcl(_READ_AFTER_DELETE))
    assert [f.message for f in findings] == [
        "Temporary dataset &&WORK is read in step STEP3 after step STEP2 "
        "deleted it (DISP=PASS keeps a temporary dataset for later steps)"
    ]


@pytest.mark.unit
def test_same_step_backward_reference_resolves_issue_224() -> None:
    job = parse_jcl(
        "//J        JOB 1\n"
        "//S1       EXEC PGM=A\n"
        "//T        DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
        "//S2       EXEC PGM=B\n"
        "//A        DD DSN=*.S1.T,DISP=(OLD,PASS)\n"
        "//B        DD DSN=*.A,DISP=(OLD,DELETE)\n"
        "//S3       EXEC PGM=C\n"
        "//O        DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
    )
    assert validate_data_dependencies(job) == []


@pytest.mark.unit
def test_backward_reference_to_a_permanent_dataset_is_ignored_issue_224() -> None:
    job = parse_jcl(
        "//J        JOB 1\n"
        "//S1       EXEC PGM=A\n"
        "//P        DD DSN=PROD.DATA,DISP=SHR\n"
        "//S2       EXEC PGM=B\n"
        "//A        DD DSN=*.S1.P,DISP=SHR\n"
        "//B        DD DSN=*.S1.NOPE,DISP=SHR\n"
    )
    assert validate_data_dependencies(job) == []


# Regression tests for issue #81: dataset lifecycle tracked each PDS member
# (and each spelling of a GDG generation) as a dataset of its own.
#
# A DISP applies to the whole library, so ``validate_dataset_lifecycle`` checks
# ``P.L(M1)``, ``P.L(M2)`` and ``P.L`` as one dataset.  Relative generations of
# a GDG stay separate datasets, with ``(+01)`` the same as ``(+1)``.
# ``analyze_dataset_lifecycle`` keeps keying its log by the name as coded.


def _messages_5(src: str) -> list[str]:
    return [e.message for e in validate_dataset_lifecycle(parse_jcl(src))]


@pytest.mark.unit
class TestLibraryKeyIssue81:
    @pytest.mark.parametrize(
        ("dsn", "key"),
        [
            ("P.L", "P.L"),
            ("P.L(M1)", "P.L"),
            ("&&TEMP(MEM)", "&&TEMP"),
            ("P.L(&MEM)", "P.L"),
            ("G.H(0)", "G.H(0)"),
            ("G.H(00)", "G.H(0)"),
            ("G.H(-0)", "G.H(0)"),
            ("G.H(+1)", "G.H(+1)"),
            ("G.H(+01)", "G.H(+1)"),
            ("G.H(-01)", "G.H(-1)"),
        ],
    )
    def test_key(self, dsn: str, key: str) -> None:
        assert _library_key(dsn) == key


@pytest.mark.unit
class TestMembersShareTheLibraryIssue81:
    def test_new_catlg_of_two_members_is_a_duplicate(self) -> None:
        msgs = _messages_5(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=P.L(M1),DISP=(NEW,CATLG),SPACE=(TRK,(1,1,5))\n"
            "//S2 EXEC PGM=B\n"
            "//O DD DSN=P.L(M2),DISP=(NEW,CATLG),SPACE=(TRK,(1,1,5))\n"
        )
        assert len(msgs) == 1
        assert "'P.L' allocated with DISP=NEW,CATLG in step 'S2'" in msgs[0]
        assert "already cataloged in step 'S1'" in msgs[0]

    def test_member_used_after_library_deleted(self) -> None:
        msgs = _messages_5(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//D DD DSN=P.L,DISP=(OLD,DELETE)\n"
            "//S2 EXEC PGM=B\n"
            "//I DD DSN=P.L(M2),DISP=SHR\n"
        )
        assert len(msgs) == 1
        assert "'P.L' opened in step 'S2'" in msgs[0]
        assert "after being deleted in step 'S1'" in msgs[0]

    def test_analyze_keys_unchanged(self) -> None:
        events = analyze_dataset_lifecycle(
            parse_jcl(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "//O DD DSN=P.L(M1),DISP=(NEW,CATLG)\n"
                "//S2 EXEC PGM=B\n"
                "//O DD DSN=P.L(M2),DISP=SHR\n"
            )
        )
        assert list(events) == ["P.L(M1)", "P.L(M2)"]

    def test_member_open_before_library_allocated_later(self) -> None:
        msgs = _messages_5(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//I DD DSN=P.L(M1),DISP=OLD\n"
            "//S2 EXEC PGM=B\n"
            "//O DD DSN=P.L(M2),DISP=(NEW,CATLG)\n"
        )
        assert len(msgs) == 1
        assert "before it is allocated in a later step" in msgs[0]

    def test_errors_ordered_by_event_across_members(self) -> None:
        msgs = _messages_5(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=P.L(M1),DISP=(NEW,CATLG)\n"
            "//S2 EXEC PGM=B\n"
            "//O DD DSN=P.L,DISP=(NEW,CATLG)\n"
            "//S3 EXEC PGM=C\n"
            "//O DD DSN=P.L(M3),DISP=(OLD,DELETE)\n"
            "//S4 EXEC PGM=D\n"
            "//I DD DSN=P.L(M4),DISP=SHR\n"
        )
        assert len(msgs) == 2
        assert "step 'S2'" in msgs[0] and "already cataloged" in msgs[0]
        assert "opened in step 'S4'" in msgs[1]

    def test_temporary_member_still_skipped(self) -> None:
        assert (
            _messages_5(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "//O DD DSN=&&T(M1),DISP=(NEW,CATLG)\n"
                "//S2 EXEC PGM=B\n"
                "//O DD DSN=&&T(M2),DISP=(NEW,CATLG)\n"
            )
            == []
        )


@pytest.mark.unit
class TestGdgGenerationsIssue81:
    def test_padded_generation_is_the_same_dataset(self) -> None:
        msgs = _messages_5(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//O DD DSN=G.H(+01),DISP=(NEW,CATLG)\n"
            "//S2 EXEC PGM=B\n"
            "//O DD DSN=G.H(+1),DISP=(NEW,CATLG)\n"
        )
        assert len(msgs) == 1
        assert "'G.H(+1)' allocated" in msgs[0]

    def test_current_and_next_generation_not_merged(self) -> None:
        assert (
            _messages_5(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "//I DD DSN=G.H(0),DISP=SHR\n"
                "//O DD DSN=G.H(+1),DISP=(NEW,CATLG)\n"
                "//S2 EXEC PGM=B\n"
                "//D DD DSN=G.H(0),DISP=(OLD,DELETE)\n"
                "//S3 EXEC PGM=C\n"
                "//I DD DSN=G.H(+1),DISP=SHR\n"
            )
            == []
        )


# --- #105 -----------------------------------------------------------------


def _dds(text: str):
    return parse_jcl("//J JOB\n//S1 EXEC PGM=SORT\n" + text).steps[0].dd_statements


@pytest.mark.unit
def test_omitted_disp_is_new():
    (dd,) = _dds("//SORTOUT DD DSN=&&SORTED,UNIT=SYSDA,SPACE=(CYL,5)\n")
    assert dd.is_output()
    assert not dd.is_input()


@pytest.mark.unit
def test_omitted_disp_step_outputs():
    job = parse_jcl("//J JOB\n//S1 EXEC PGM=X\n//O DD DSN=A.B,SPACE=(CYL,5)\n")
    (dd,) = job.steps[0].dd_statements
    assert dd.is_output()
    assert dd.dataset_name == "A.B"


@pytest.mark.unit
@pytest.mark.parametrize(
    "dd",
    [
        "//A DD DUMMY\n",
        "//A DD DUMMY,DSN=A.B\n",
        "//A DD SYSOUT=*\n",
        "//A DD DSN=NULLFILE\n",
        "//A DD DSN=*.S0.DD\n",
        "//A DD *\nDATA\n/*\n",
    ],
)
def test_omitted_disp_without_new_data(dd):
    (parsed,) = _dds(dd)
    assert not parsed.is_output()


@pytest.mark.unit
class TestLifecycleAbnormalUncatlg:
    SRC = (
        "//J JOB 1\n"
        "//S1 EXEC PGM=A\n"
        "//DD1 DD DSN=MY.DS,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)\n"
        "//S2 EXEC PGM=A\n"
        "//DD1 DD DSN=MY.DS,DISP={disp}\n"
        "//S3 EXEC PGM=A\n"
        "//DD1 DD DSN=MY.DS,DISP=SHR\n"
    )

    def test_abnormal_uncatlg_is_not_an_uncatalog(self):
        job = parse_jcl(self.SRC.format(disp="(OLD,KEEP,UNCATLG)"))
        assert validate_dataset_lifecycle(job) == []

    def test_normal_uncatlg_still_warns(self):
        job = parse_jcl(self.SRC.format(disp="(OLD,UNCATLG)"))
        errors = validate_dataset_lifecycle(job)
        assert len(errors) == 1
        assert "after being uncataloged" in str(errors[0])


def _lifecycle_warnings(src: str) -> list[tuple[int | None, str]]:
    from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

    return [
        (e.line_number, e.message)
        for e in validate_dataset_lifecycle(jp.parse_jcl(src))
    ]


_CREATE = (
    "//J JOB\n"
    "//S1 EXEC PGM=EXTRACT\n"
    "//OUT DD DSN=PROD.DAILY.EXTRACT,DISP=(NEW,CATLG,DELETE),UNIT=SYSDA,"
    "SPACE=(TRK,1)\n"
)

_DELETE_DD = "//DEL DD DSN=PROD.DAILY.EXTRACT,DISP=(OLD,DELETE,DELETE)\n"

_READ = "//S3 EXEC PGM=LOAD\n//IN DD DSN=PROD.DAILY.EXTRACT,DISP=SHR\n"


@pytest.mark.unit
class TestLifecycleStepCond:
    """#108: a step that COND= can bypass is a THEN branch with no ELSE."""

    def test_cond_only_repro_gives_no_warning(self):
        src = _CREATE + "//S2 EXEC PGM=IEFBR14,COND=ONLY\n" + _DELETE_DD + _READ
        assert _lifecycle_warnings(src) == []

    def test_if_abend_form_agrees(self):
        src = (
            _CREATE
            + "// IF ABEND THEN\n//S2 EXEC PGM=IEFBR14\n"
            + _DELETE_DD
            + "// ENDIF\n"
            + _READ
        )
        assert _lifecycle_warnings(src) == []

    @pytest.mark.parametrize("cond", ["(4,LT)", "((0,NE,S1),EVEN)", "(4,LT,S1)"])
    def test_rc_test_cond_gives_no_warning(self, cond):
        src = _CREATE + f"//S2 EXEC PGM=IEFBR14,COND={cond}\n" + _DELETE_DD + _READ
        assert _lifecycle_warnings(src) == []

    @pytest.mark.parametrize("cond", ["EVEN", "(EVEN)"])
    def test_cond_even_step_always_runs(self, cond):
        src = _CREATE + f"//S2 EXEC PGM=IEFBR14,COND={cond}\n" + _DELETE_DD + _READ
        warnings = _lifecycle_warnings(src)
        assert len(warnings) == 1
        assert "after being deleted in step 'S2'" in warnings[0][1]

    def test_no_cond_still_warns(self):
        src = _CREATE + "//S2 EXEC PGM=IEFBR14\n" + _DELETE_DD + _READ
        assert len(_lifecycle_warnings(src)) == 1

    def test_duplicate_catalog_in_cond_step_still_reported(self):
        # The bypassable step may run, so a second NEW,CATLG in it is still
        # a duplicate of the first.
        src = (
            _CREATE
            + "//S2 EXEC PGM=X,COND=(4,LT)\n"
            + "//OUT DD DSN=PROD.DAILY.EXTRACT,DISP=(NEW,CATLG)\n"
        )
        warnings = _lifecycle_warnings(src)
        assert len(warnings) == 1
        assert "already cataloged" in warnings[0][1]


def _findings_2(source: str, **kwargs: object) -> list[tuple[str, str]]:
    return [
        (e.severity.value, e.message)
        for e in validate_jcl(source, level="semantic", **kwargs)  # type: ignore[arg-type]
    ]


def _messages_6(source: str, **kwargs: object) -> list[str]:
    return [m for _, m in _findings_2(source, **kwargs)]


# ---------------------------------------------------------------------------
# Pass 27: temporaries through a PROC call (checked on the exploded job)
# ---------------------------------------------------------------------------

_PROC_2 = (
    "//J    JOB 1\n"
    "//P    PROC{parms}\n"
    "//PS   EXEC PGM=X\n"
    "//O    DD DSN={dsn},DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
    "{more}"
    "//     PEND\n"
)


@pytest.mark.unit
class TestProcTemporaries:
    def test_override_renaming_dataset_is_not_deleted(self) -> None:
        source = _PROC_2.format(parms="", dsn="&&A", more="") + (
            "//R    EXEC P\n"
            "//PS.O DD DSN=&&B\n"
            "//S2   EXEC PGM=Y\n"
            "//I    DD DSN=&&B,DISP=(OLD,DELETE)\n"
        )
        assert _messages_6(source) == []

    def test_symbolic_temporary_name_substituted(self) -> None:
        source = _PROC_2.format(parms=" T=LOAD", dsn="&&&T", more="") + (
            "//R    EXEC P,T=GOSET\n"
            "//S2   EXEC PGM=Y\n"
            "//I    DD DSN=&&GOSET,DISP=(OLD,DELETE)\n"
        )
        assert _messages_6(source) == []

    def test_temporary_deleted_inside_proc_then_read(self) -> None:
        more = "//PS2  EXEC PGM=X\n//O    DD DSN=&&A,DISP=(OLD,DELETE)\n"
        source = _PROC_2.format(parms="", dsn="&&A", more=more) + (
            "//R    EXEC P\n//S2   EXEC PGM=Y\n//I    DD DSN=&&A,DISP=(OLD,DELETE)\n"
        )
        messages = _messages_6(source)
        assert any(
            "&&A is read in step S2 after step R.PS2 deleted it" in m for m in messages
        )

    def test_same_proc_called_twice_creates_temporary_twice(self) -> None:
        source = _PROC_2.format(parms="", dsn="&&A", more="") + (
            "//R1   EXEC P\n//R2   EXEC P\n"
        )
        assert (
            "Temporary dataset &&A created in multiple steps: R1.PS and R2.PS"
            in _messages_6(source)
        )

    def test_unavailable_proc_falls_back_without_false_findings(self) -> None:
        source = (
            "//J    JOB 1\n"
            "//R    EXEC NOSUCH\n"
            "//S2   EXEC PGM=Y\n"
            "//I    DD DSN=&&GOSET,DISP=(OLD,DELETE)\n"
        )
        assert not any("never created" in m for m in _messages_6(source))

    def test_external_proc_findings_use_the_call_line(self, tmp_path: Path) -> None:
        lib = tmp_path / "SYS1.PROCLIB"
        lib.mkdir()
        (lib / "EXTP.jcl").write_text(
            "//EXTP PROC\n"
            "//PS   EXEC PGM=X\n"
            "//O    DD DSN=&&A,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
        )
        source = "//J    JOB 1\n//R1   EXEC EXTP\n//R2   EXEC EXTP\n"
        errors = validate_jcl(source, level="structure", proc_base_path=tmp_path)
        duplicate = [e for e in errors if "created in multiple steps" in e.message]
        assert [e.line_number for e in duplicate] == [3]

    def test_gdg_created_in_proc_via_override(self) -> None:
        source = (
            "//J    JOB 1\n"
            "//P    PROC\n"
            "//PS   EXEC PGM=X\n"
            "//O    DD DSN=A.G(+1),DISP=(NEW,CATLG),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//     PEND\n"
            "//R    EXEC P\n"
            "//PS.O DD DSN=B.G(+1)\n"
            "//S2   EXEC PGM=Y\n"
            "//I    DD DSN=B.G(+1),DISP=SHR\n"
        )
        assert not any("no earlier step" in m for m in _messages_6(source))


class TestDoubleAmpersandConsistency:
    """DSN=&&TEMP must stay a literal "&&TEMP" after parse_jcl() regardless
    of whether the job has any (unrelated) SET statements -- "&&" collapsing
    is explode_job()'s job, not plain parsing's."""

    def _dsn(self, jcl):
        return parse_jcl(jcl).steps[0].dd_statements[0]

    def test_double_amp_literal_with_no_set_statements(self):
        jcl = "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=&&TEMP\n"
        dd = self._dsn(jcl)
        assert dd.dataset_name == "&&TEMP"
        assert dd.is_temporary()

    def test_double_amp_literal_with_unrelated_set_statement(self):
        jcl = "//J JOB 1\n// SET FOO=BAR\n//S EXEC PGM=X\n//D1 DD DSN=&&TEMP\n"
        dd = self._dsn(jcl)
        assert dd.dataset_name == "&&TEMP"
        assert dd.is_temporary()

    def test_set_value_containing_double_amp_survives_to_referencing_dd(self):
        # SET MYTEMP=&&WORK must reach a DD referencing &MYTEMP as the
        # literal "&&WORK" -- not collapsed during SET-value processing, not
        # collapsed during the post-parse resolution pass, and not excluded
        # from the resolved-symbol table just because it contains "&".
        jcl = "//J JOB 1\n// SET MYTEMP=&&WORK\n//S EXEC PGM=X\n//D1 DD DSN=&MYTEMP\n"
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.dataset_name == "&&WORK"
        assert dd.is_temporary()
        assert job.warnings == []

    def test_job_set_statements_preserves_double_amp(self):
        # job.set_statements is a public Tier-1 attribute; it must show the
        # SET value as written, not with "&&" already collapsed.
        jcl = "//J JOB 1\n// SET VAR=&&PREFIX.DATA\n//S EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert job.set_statements["VAR"] == "&&PREFIX.DATA"

    def test_genuine_set_cycle_still_excluded_and_warns(self):
        # A real unresolvable cycle (not just an escaped "&&") must still be
        # excluded from the resolved scope and reported.
        jcl = (
            "//J JOB 1\n"
            "// SET A=&B.\n"
            "// SET B=&A.\n"
            "//S EXEC PGM=X\n"
            "//D1 DD DSN=&A..FILE\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.dataset_name == ".FILE"
        assert any("&A" in w for w in job.warnings)


BRANCH_TEMP_JCL = """\
//J JOB
//S1 EXEC PGM=A
// IF S1.RC = 0 THEN
//S2 EXEC PGM=B
//O DD DSN=&&T,DISP=(NEW,PASS)
// ELSE
//S3 EXEC PGM=C
//O DD DSN=&&T,DISP=(NEW,PASS)
// ENDIF
//S4 EXEC PGM=D
//I DD DSN=&&T,DISP=(OLD,DELETE)
"""


def _temp_errors(job):
    from lucille.jcl.validators import validate_data_dependencies

    return [e for e in validate_data_dependencies(job) if e.severity == Severity.ERROR]


def _lifecycle_messages(src):
    from lucille.jcl import validate_dataset_lifecycle

    return [e.message for e in validate_dataset_lifecycle(parse_jcl(src))]


@pytest.mark.unit
class TestTempDatasetInIfBranches:
    """#60: THEN and ELSE are mutually exclusive for temporary datasets."""

    def test_creation_in_then_and_else_is_not_a_duplicate(self):
        assert _temp_errors(parse_jcl(BRANCH_TEMP_JCL)) == []

    def test_strict_parse_accepts_it(self):
        job = parse_jcl(BRANCH_TEMP_JCL, strict_mode=True)
        assert job.name == "J"

    def test_sequential_duplicate_still_error(self):
        src = (
            "//J JOB\n//S1 EXEC PGM=A\n//O DD DSN=&&T,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=B\n//O DD DSN=&&T,DISP=(NEW,PASS)\n"
        )
        errors = _temp_errors(parse_jcl(src))
        assert [e.message for e in errors] == [
            "Temporary dataset &&T created in multiple steps: S1 and S2"
        ]

    def test_duplicate_within_one_branch_still_error(self):
        src = (
            "//J JOB\n//S1 EXEC PGM=A\n// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n//O DD DSN=&&T,DISP=(NEW,PASS)\n"
            "//S3 EXEC PGM=C\n//O DD DSN=&&T,DISP=(NEW,PASS)\n// ENDIF\n"
        )
        errors = _temp_errors(parse_jcl(src))
        assert [e.message for e in errors] == [
            "Temporary dataset &&T created in multiple steps: S2 and S3"
        ]

    def test_creation_in_branch_then_again_after_endif_is_error(self):
        src = (
            "//J JOB\n//S1 EXEC PGM=A\n// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n//O DD DSN=&&T,DISP=(NEW,PASS)\n// ENDIF\n"
            "//S3 EXEC PGM=C\n//O DD DSN=&&T,DISP=(NEW,PASS)\n"
        )
        errors = _temp_errors(parse_jcl(src))
        assert [e.message for e in errors] == [
            "Temporary dataset &&T created in multiple steps: S2 and S3"
        ]


@pytest.mark.unit
class TestLifecycleDispositionAtStepEnd:
    """#65 item 2: dispositions take effect at step end, not per DD."""

    def test_delete_then_use_in_same_step_is_clean(self):
        src = (
            "//J JOB\n//S3 EXEC PGM=X\n"
            "//D3 DD DSN=PROD.B,DISP=(OLD,DELETE)\n"
            "//D4 DD DSN=PROD.B,DISP=SHR\n"
        )
        assert _lifecycle_messages(src) == []

    def test_delete_then_use_in_next_step_still_warns(self):
        src = (
            "//J JOB\n//S3 EXEC PGM=X\n"
            "//D3 DD DSN=PROD.B,DISP=(OLD,DELETE)\n"
            "//S4 EXEC PGM=Y\n"
            "//D4 DD DSN=PROD.B,DISP=SHR\n"
        )
        assert _lifecycle_messages(src) == [
            (
                "Dataset 'PROD.B' opened in step 'S4' (DD D4) after being "
                "deleted in step 'S3'"
            )
        ]

    def test_delete_and_recatalog_in_one_step_leaves_it_cataloged(self):
        # D1 deletes, D2 re-catalogs: at step end the dataset is cataloged,
        # so S2 reading it is clean and a later NEW,CATLG is a duplicate.
        src = (
            "//J JOB\n//S1 EXEC PGM=X\n"
            "//D1 DD DSN=PROD.B,DISP=(OLD,DELETE)\n"
            "//D2 DD DSN=PROD.B,DISP=(MOD,CATLG)\n"
            "//S2 EXEC PGM=Y\n//D DD DSN=PROD.B,DISP=SHR\n"
            "//S3 EXEC PGM=Z\n//D DD DSN=PROD.B,DISP=(NEW,CATLG)\n"
        )
        messages = _lifecycle_messages(src)
        assert not [m for m in messages if "after being" in m]
        dup = [m for m in messages if "already cataloged" in m]
        assert len(dup) == 1
        assert "in step 'S3'" in dup[0]
        assert "already cataloged in step 'S1'" in dup[0]
