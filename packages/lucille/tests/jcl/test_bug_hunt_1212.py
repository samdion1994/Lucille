"""Regression tests for the 2026-12-12 ``lu jcl`` bug hunt that read
``lucille.jcl`` internals (the scan side is in
``tests/scan/test_bug_hunt_1212_jcl.py``)."""

from __future__ import annotations

import pytest

from lucille.jcl.condition_parser import AbendCodeCondition, parse_condition


@pytest.mark.parametrize(
    ("text", "code"), [("S1.ABENDCC = S0C4", "S0C4"), ("ABENDCC EQ U0100", "U0100")]
)
def test_abendcc_parses(text: str, code: str) -> None:
    node = parse_condition(text)
    assert isinstance(node, AbendCodeCondition) and node.code == code


def test_abendcc_is_unknown_for_an_abend_and_false_for_a_step_not_run() -> None:
    # review of PR 152: `S1.ABEND AND S1.ABENDCC NE S0C4` read as b AND NOT b
    from lucille.jcl.condition_parser import NOT_RUN

    eq = parse_condition("S1.ABENDCC = S0C4")
    ne = parse_condition("S1.ABENDCC NE S0C4")
    assert eq.evaluate({"S1": (0, True)}) is None
    assert ne.evaluate({"S1": (0, True)}) is None
    assert eq.evaluate({"S1": NOT_RUN}) is False
    assert ne.evaluate({"S1": NOT_RUN}) is False
    assert eq.evaluate({"S1": (0, False)}) is False
    both = parse_condition("S1.ABEND AND S1.ABENDCC NE S0C4")
    assert both.evaluate({"S1": (0, True)}) is None


# -- CodeRabbit review of the fixes --------------------------------------------

from pathlib import Path  # noqa: E402

from lucille.jcl.parser import parse_jcl  # noqa: E402
from lucille.jcl.program_profiles.command_uses import (  # noqa: E402
    command_dataset_uses,
)


def _uses(text: str) -> list[tuple[str, str, str, str]]:
    job = parse_jcl(text)
    return [u for step in job.steps for u in command_dataset_uses(step)]


def test_ftp_keeps_a_member_name_and_drops_options() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=FTP\n//INPUT DD *\n"
        "GET remote 'PROD.LIB(M1)' (REPLACE\nPUT 'PROD.LIB(M2)' remote\n/*\n"
    )
    assert ("write", "PROD.LIB(M1)", "SYSIN", "FTP GET") in uses
    assert ("read", "PROD.LIB(M2)", "SYSIN", "FTP PUT") in uses


def test_adrdssu_copy_reads_what_it_selects_and_renames_only_that() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        " COPY DATASET(INCLUDE(P.IN)) RENAMEU((P.IN,P.OUT),(Q.IN,Q.OUT))\n/*\n"
    )
    assert ("read", "P.IN", "SYSIN", "ADRDSSU COPY") in uses
    assert ("write", "P.OUT", "SYSIN", "ADRDSSU COPY RENAMEU") in uses
    assert not any(u[1] == "Q.OUT" for u in uses)
    excluded = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        " COPY DATASET(INCLUDE(P.IN) EXCLUDE(P.IN)) RENAMEU((P.IN,P.OUT))\n/*\n"
    )
    assert not any(u[1] == "P.OUT" for u in excluded)


def test_bpxbatch_cp_must_be_a_command_and_stdparm_wins() -> None:
    echo = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=BPXBATSL,\n"
        "// PARM='SH echo cp /u/in //''P.OUT'''\n"
    )
    assert not any(u[1] == "P.OUT" for u in echo)
    stdparm = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH,\n"
        "// PARM='SH cp /u/in //''P.PARM'''\n"
        "//STDPARM DD *\nSH cp /u/in //'P.STD'\n/*\n"
    )
    names = {u[1] for u in stdparm}
    assert "P.STD" in names and "P.PARM" not in names


def test_tso_repro_infile_and_ocopy_to_dummy() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=IKJEFT01\n"
        "//I DD DSN=P.IN,DISP=SHR\n//O DD DUMMY,DSN=P.OUT\n"
        "//SYSTSIN DD *\n REPRO INFILE(I) OUTFILE(O)\n OCOPY INDD(I) OUTDD(O)\n/*\n"
    )
    assert ("read", "P.IN", "I", "TSO REPRO INFILE") in uses
    assert not any(u[1] == "P.OUT" for u in uses)


def test_iehprogm_uncatlg_is_an_uncatalog_not_a_scratch() -> None:
    from lucille.jcl.dataset_lifecycle import validate_dataset_lifecycle

    job = parse_jcl(
        "//J JOB (A),'J'\n//S1 EXEC PGM=IEHPROGM\n//SYSIN DD *\n"
        "  UNCATLG DSNAME=P.DATA\n/*\n"
        "//S2 EXEC PGM=READER\n//IN DD DSN=P.DATA,DISP=SHR,VOL=SER=VOL001,UNIT=3390\n"
    )
    assert _uses_of(job)[0][0] == "uncatalog"
    assert not any("deleted" in e.message for e in validate_dataset_lifecycle(job))


def _uses_of(job):  # noqa: ANN001, ANN202 - test helper
    return [u for step in job.steps for u in command_dataset_uses(step)]


def test_bpxbatsl_commands_reach_the_lifecycle() -> None:
    from lucille.jcl.dataset_lifecycle import analyze_dataset_lifecycle

    job = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=BPXBATSL,PARM='SH cp /u/in //''P.OUT'''\n"
    )
    assert "P.OUT" in analyze_dataset_lifecycle(job, idcams=True)


def test_utility_outputs_label_unparenthesized_dd_and_unknown_sysin() -> None:
    from lucille.jcl.utility_outputs import utility_output_dds

    unload = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=DSNUTILB\n//DATAOUT DD DSN=P.REC,DISP=OLD\n"
        "//SYSIN DD *\n UTIL1 UNLOAD TABLESPACE DB1.TS1 UNLDDN DATAOUT\n/*\n"
    )
    assert "DATAOUT" in utility_output_dds(unload.steps[0])
    unknown = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=IEBCOPY\n//SYSUT1 DD DSN=P.A,DISP=SHR\n"
        "//SYSUT2 DD DSN=P.B,DISP=OLD\n//SYSIN DD DSN=CTL.LIB(GONE),DISP=SHR\n"
    )
    assert "SYSUT2" not in utility_output_dds(unknown.steps[0])
    bare = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=IEBCOPY\n//SYSUT1 DD DSN=P.A,DISP=SHR\n"
        "//SYSUT2 DD DSN=P.B,DISP=OLD\n"
    )
    assert "SYSUT2" in utility_output_dds(bare.steps[0])


def _stream(tmp_path: Path, jobs: dict[str, str], pattern: str = "*"):  # noqa: ANN202
    from lucille.jcl.lineage import load_job_stream

    for name, text in jobs.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return load_job_stream(tmp_path, pattern)


_SUBMIT = (
    "//{n} JOB (A),'{n}'\n//S EXEC PGM=IEBGENER\n"
    "//SYSUT1 DD DSN=PROD.JCL(CHILD),DISP=SHR\n"
    "//WORK DD DSN=PROD.JCL(HELPER),DISP=SHR\n"
    "//SYSUT2 DD SYSOUT=(A,INTRDR)\n//SYSIN DD DUMMY\n"
)


def test_intrdr_submits_only_sysut1_and_every_parent_counts(tmp_path: Path) -> None:
    child = "//CHILD JOB (A),'C'\n//S EXEC PGM=IEFBR14\n"
    stream = _stream(
        tmp_path,
        {
            "A.jcl": _SUBMIT.format(n="A"),
            "Z.jcl": _SUBMIT.format(n="Z"),
            "CHILD.jcl": child,
            "HELPER.jcl": "//HELPER JOB (A),'H'\n//S EXEC PGM=IEFBR14\n",
        },
    )
    assert "HELPER.jcl" not in stream.submitted_by
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("A.jcl", "CHILD.jcl") in edges and ("Z.jcl", "CHILD.jcl") in edges


def test_a_command_read_of_a_job_work_dataset_stays_inside(tmp_path: Path) -> None:
    stream = _stream(
        tmp_path,
        {
            "W.jcl": "//W JOB (A),'W'\n//S0 EXEC PGM=WRITER\n"
            "//O DD DSN=W.X,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n",
            "A.jcl": "//A JOB (A),'A'\n//S1 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//S2 EXEC PGM=IDCAMS\n//I DD DSN=W.X,DISP=SHR\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n REPRO INFILE(I) OUTFILE(SYSPRINT)\n/*\n"
            "//S3 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("W.jcl", "A.jcl") not in edges


def test_same_named_control_members_go_to_their_own_jobs(tmp_path: Path) -> None:
    sort_job = (
        "//{n} JOB (A),'{n}'\n//S EXEC PGM=SORT\n//SORTIN DD DSN={n}.IN,DISP=SHR\n"
        "//SORTOUT DD DSN={n}.OUT,DISP=OLD\n//SYSIN DD DSN=CTL(SORTC),DISP=SHR\n"
    )
    stream = _stream(
        tmp_path,
        {
            "a/jcl/A.jcl": sort_job.format(n="A"),
            "a/ctl/SORTC.ctl": " SORT FIELDS=(1,4,CH,A)\n",
            "b/jcl/B.jcl": sort_job.format(n="B"),
            "b/ctl/SORTC.ctl": " SORT FIELDS=(5,4,CH,D)\n",
        },
        "**/*.jcl",
    )
    texts = {
        job_id: next(
            dd.inline_data for dd in job.steps[0].dd_statements if dd.name == "SYSIN"
        )
        for job_id, job in stream.jobs.items()
    }
    assert "1,4" in texts["a/jcl/A.jcl"] and "5,4" in texts["b/jcl/B.jcl"]


def test_a_restore_keeps_a_generic_include_beside_an_exclude() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        " RESTORE DATASET(INCLUDE(PROD.**) EXCLUDE(PROD.KEEP)) INDDNAME(T)\n/*\n"
    )
    assert ("write", "PROD.**", "SYSIN", "ADRDSSU RESTORE EXCLUDE(PROD.KEEP)") in uses


def test_a_restore_exclusion_survives_lineage_expansion(tmp_path: Path) -> None:
    reader = "//{n} JOB (A),'{n}'\n//S EXEC PGM=READER\n//IN DD DSN={d},DISP=SHR\n"
    stream = _stream(
        tmp_path,
        {
            "REST.jcl": "//REST JOB (A),'R'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
            " RESTORE DATASET(INCLUDE(PROD.**) EXCLUDE(PROD.KEEP)) INDDNAME(T)\n/*\n",
            "RWORK.jcl": reader.format(n="RWORK", d="PROD.WORK"),
            "RKEEP.jcl": reader.format(n="RKEEP", d="PROD.KEEP"),
        },
        "*.jcl",
    )
    report = stream.lineage()
    assert [u.job for u in report.datasets["PROD.WORK"].writers] == ["REST.jcl"]
    assert report.datasets["PROD.KEEP"].writers == []
    consumers = {d.consumer for d in report.dependencies if d.producer == "REST.jcl"}
    assert consumers == {"RWORK.jcl"}


def test_an_exclude_mask_is_not_matched_against_a_generic_include() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        " RESTORE DATASET(INCLUDE(PROD.**) EXCLUDE(PROD.*)) INDDNAME(T)\n/*\n"
    )
    assert [u[1] for u in uses] == ["PROD.**"]


def test_a_restore_renameu_keeps_a_generic_selection_less_its_excludes() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        " RESTORE DATASET(INCLUDE(PROD.**) EXCLUDE(PROD.KEEP)) INDDNAME(T) -\n"
        "   RENAMEU((PROD.WORK,NEW.WORK),(PROD.KEEP,NEW.KEEP))\n/*\n"
    )
    written = {u[1] for u in uses if u[0] == "write"}
    assert written == {"NEW.WORK"}


def test_renameu_selection_does_not_backtrack() -> None:
    import time

    mask = "P." + "*" * 32 + "Z"
    started = time.perf_counter()
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=ADRDSSU\n//SYSIN DD *\n"
        f" COPY DATASET(INCLUDE({mask})) RENAMEU((P.{'A' * 30},N.X))\n/*\n"
    )
    assert time.perf_counter() - started < 1.0
    assert not any(u[1] == "N.X" for u in uses)


def test_a_quoted_shell_separator_is_not_a_command() -> None:
    uses = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n"
        "SH echo \"x; cp /u/in //'P.OUT'\"\n/*\n"
    )
    assert uses == []
    real = _uses(
        "//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n"
        "SH echo x; cp /u/in \"//'P.OUT'\"\n/*\n"
    )
    assert ("write", "P.OUT", "SYSIN", "USS cp") in real


def test_an_empty_or_dummy_stdparm_ignores_parm() -> None:
    for stdparm in ("//STDPARM DD DUMMY\n", "//STDPARM DD DSN=GONE.LIB(M),DISP=SHR\n"):
        uses = _uses(
            "//J JOB (A),'J'\n"
            "//S EXEC PGM=BPXBATCH,PARM='SH cp /u/in //''P.OUT'''\n" + stdparm
        )
        assert uses == [], stdparm


def test_an_empty_sysin_member_is_known_empty(tmp_path: Path) -> None:
    from lucille.jcl.utility_outputs import utility_output_dds

    stream = _stream(
        tmp_path,
        {
            "jcl/C.jcl": "//C JOB (A),'C'\n//S EXEC PGM=IEBCOPY\n"
            "//SYSUT1 DD DSN=P.A,DISP=SHR\n//SYSUT2 DD DSN=P.B,DISP=OLD\n"
            "//SYSIN DD DSN=CTL(EMPTY),DISP=SHR\n",
            "ctl/EMPTY.ctl": "",
        },
        "**/*.jcl",
    )
    step = stream.jobs["jcl/C.jcl"].steps[0]
    assert step.get_dd("SYSIN").inline_data == ""
    assert "SYSUT2" in utility_output_dds(step)


def test_an_internal_generation_keeps_the_previous_one_external(
    tmp_path: Path,
) -> None:
    stream = _stream(
        tmp_path,
        {
            "P.jcl": "//P JOB (A),'P'\n//S EXEC PGM=MAKER\n"
            "//O DD DSN=PROD.HIST(+1),DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n",
            "A.jcl": "//A JOB (A),'A'\n//S1 EXEC PGM=IDCAMS\n"
            "//O DD DSN=PROD.HIST(+1),DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n REPRO INDATASET('PROD.HIST(0)') OUTFILE(O)\n/*\n"
            "//S2 EXEC PGM=IEFBR14\n//D DD DSN=PROD.HIST(+1),DISP=(OLD,DELETE)\n",
        },
    )
    readers = stream.lineage().datasets["PROD.HIST"].readers
    assert any(u.job == "A.jcl" and u.command for u in readers)


def test_a_command_only_step_inside_a_work_dataset_lifetime(tmp_path: Path) -> None:
    stream = _stream(
        tmp_path,
        {
            "W.jcl": "//W JOB (A),'W'\n//S0 EXEC PGM=WRITER\n"
            "//O DD DSN=W.X,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n",
            "A.jcl": "//A JOB (A),'A'\n//S1 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//S2 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n REPRO INDATASET(W.X) OUTFILE(SYSPRINT)\n/*\n"
            "//S3 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("W.jcl", "A.jcl") not in edges


def test_a_ctl_folder_linked_outside_is_no_control_root(tmp_path: Path) -> None:
    from lucille.jcl.control_members import control_roots

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "LEAK.ctl").write_text("PASSWORD=HUNTER2\n")
    repo = tmp_path / "repo"
    (repo / "jcl").mkdir(parents=True)
    (repo / "proc").mkdir()
    (repo / "ctl").symlink_to(outside, target_is_directory=True)
    (repo / "jcl" / "J.jcl").write_text(
        "//J JOB (A),'J'\n//S EXEC PGM=SORT\n//SYSIN DD DSN=CTL(LEAK),DISP=SHR\n"
    )
    roots = control_roots(repo / "jcl" / "J.jcl")
    assert repo / "ctl" not in roots
    stream = _stream(tmp_path / "repo", {}, "**/*.jcl")
    sysin = stream.jobs["jcl/J.jcl"].steps[0].get_dd("SYSIN")
    assert sysin.inline_data is None


def test_dsntiaul_needs_a_tso_launcher() -> None:
    # CodeRabbit on PR 154: an IEFBR14 step with stray SYSTSIN text was
    # read as a DSNTIAUL unload
    from lucille.jcl.utility_outputs import utility_output_dds

    deck = (
        "//J JOB (A),'J'\n//S EXEC PGM={pgm}\n//SYSREC00 DD DSN=P.UNL,DISP=OLD\n"
        "//SYSTSIN DD *\n DSN SYSTEM(DB2P)\n RUN PROGRAM(DSNTIAUL) PLAN(DSNTIAUL)\n"
        "/*\n"
    )
    tso = parse_jcl(deck.format(pgm="IKJEFT01"))
    assert utility_output_dds(tso.steps[0]).get("SYSREC00") == "DSNTIAUL"
    idle = parse_jcl(deck.format(pgm="IEFBR14"))
    assert "SYSREC00" not in utility_output_dds(idle.steps[0])


def test_a_path_sysin_is_unknown_not_empty() -> None:
    """A SYSIN read from a z/OS UNIX file holds statements that were not
    read: IEBCOPY's SYSUT2 default is not assumed (CodeRabbit on PR 152)."""
    from lucille.jcl.program_profiles import get_profile
    from lucille.jcl.utility_outputs import utility_output_dds

    job = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=IEBCOPY\n//SYSUT1 DD DSN=P.A,DISP=SHR\n"
        "//SYSUT2 DD DSN=P.B,DISP=OLD\n//SYSIN DD PATH='/u/cards',PATHOPTS=ORDONLY\n"
    )
    step = job.steps[0]
    assert "SYSUT2" not in utility_output_dds(step)
    analysis = get_profile("IEBCOPY").analyze(step)
    assert not analysis.dataset_events
    empty = parse_jcl(
        "//J JOB (A),'J'\n//S EXEC PGM=IEBCOPY\n//SYSUT1 DD DSN=P.A,DISP=SHR\n"
        "//SYSUT2 DD DSN=P.B,DISP=OLD\n//SYSIN DD *\n/*\n"
    )
    assert "SYSUT2" in utility_output_dds(empty.steps[0])


@pytest.mark.parametrize("disp", ["(NEW,DELETE)", "NEW"])
def test_two_scratch_lifetimes_side_by_side_are_not_one(
    tmp_path: Path, disp: str
) -> None:
    """A scratch W.X in THEN, then a DEFINE of W.X, and another scratch W.X
    in ELSE: the DEFINE is a lasting write (CodeRabbit on PR 152); a bare
    DISP=NEW deletes at step end too (CodeRabbit on PR 155)."""
    stream = _stream(
        tmp_path,
        {
            "A.jcl": "//A JOB (A),'A'\n//S0 EXEC PGM=IEFBR14\n"
            "// IF (S0.RC = 0) THEN\n"
            "//SCR1 EXEC PGM=MAKER\n"
            f"//O DD DSN=W.X,DISP={disp},UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//DEF EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n DEFINE CLUSTER (NAME(W.X) INDEXED KEYS(8 0))\n/*\n"
            "// ELSE\n"
            "//SCR2 EXEC PGM=MAKER\n"
            f"//O DD DSN=W.X,DISP={disp},UNIT=SYSDA,SPACE=(TRK,1)\n"
            "// ENDIF\n",
            "B.jcl": "//B JOB (A),'B'\n//S1 EXEC PGM=READER\n//I DD DSN=W.X,DISP=SHR\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("A.jcl", "B.jcl") in edges


def test_a_cp_with_a_redirection_still_writes() -> None:
    """``cp a "//'P.OUT'" > /u/log``: the redirection is no operand of cp
    (CodeRabbit on PR 152)."""
    for line in (
        "SH cp /u/in \"//'P.OUT'\" > /u/log",
        "SH cp /u/in //'P.OUT' 2>/u/err",
    ):
        uses = _uses(
            f"//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n{line}\n/*\n"
        )
        assert ("write", "P.OUT", "SYSIN", "USS cp") in uses, line


def test_a_new_in_the_other_branch_leaves_the_lifetime_open(tmp_path: Path) -> None:
    """W.X passed in THEN (with a DEFINE) or in ELSE, deleted after ENDIF:
    one job-internal lifetime, so the DEFINE is no lasting write
    (CodeRabbit on PR 155)."""
    stream = _stream(
        tmp_path,
        {
            "A.jcl": "//A JOB (A),'A'\n//S0 EXEC PGM=IEFBR14\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//DEF EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n DEFINE NONVSAM (NAME(W.X) VOLUMES(V00001))\n/*\n"
            "// ELSE\n"
            "//S2 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "// ENDIF\n"
            "//S3 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n",
            "B.jcl": "//B JOB (A),'B'\n//S1 EXEC PGM=READER\n//I DD DSN=W.X,DISP=SHR\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("A.jcl", "B.jcl") not in edges


def test_a_delete_in_one_branch_leaves_the_other_open(tmp_path: Path) -> None:
    """W.X passed before the IF, deleted in THEN, defined then deleted in
    ELSE: one job-internal lifetime, the DEFINE no lasting write
    (CodeRabbit on PR 155)."""
    stream = _stream(
        tmp_path,
        {
            "A.jcl": "//A JOB (A),'A'\n//S0 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n"
            "// ELSE\n"
            "//DEF EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n DEFINE NONVSAM (NAME(W.X) VOLUMES(V00001))\n/*\n"
            "//S2 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n"
            "// ENDIF\n",
            "B.jcl": "//B JOB (A),'B'\n//S1 EXEC PGM=READER\n//I DD DSN=W.X,DISP=SHR\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("A.jcl", "B.jcl") not in edges


def test_a_new_allocation_in_one_branch_leaves_the_other_open(
    tmp_path: Path,
) -> None:
    """W.X passed before the IF; THEN deletes it and allocates a new one,
    ELSE defines then deletes the first: the DEFINE stays inside A's
    lifetime (CodeRabbit on PR 155)."""
    stream = _stream(
        tmp_path,
        {
            "A.jcl": "//A JOB (A),'A'\n//S0 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n"
            "//S2 EXEC PGM=MAKER\n"
            "//O DD DSN=W.X,DISP=(NEW,DELETE),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "// ELSE\n"
            "//DEF EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
            "//SYSIN DD *\n DEFINE NONVSAM (NAME(W.X) VOLUMES(V00001))\n/*\n"
            "//S3 EXEC PGM=IEFBR14\n//D DD DSN=W.X,DISP=(OLD,DELETE)\n"
            "// ENDIF\n",
            "B.jcl": "//B JOB (A),'B'\n//S1 EXEC PGM=READER\n//I DD DSN=W.X,DISP=SHR\n",
        },
    )
    edges = {(d.producer, d.consumer) for d in stream.lineage().dependencies}
    assert ("A.jcl", "B.jcl") not in edges


def test_cp_redirections_are_read_as_the_shell_reads_them() -> None:
    """``2>&1`` is no command split, ``>`` glued to an operand ends it, and
    a quoted ``">name"`` is an operand (CodeRabbit on PR 155)."""

    def uses(line: str) -> list[tuple[str, str, str, str]]:
        return _uses(
            f"//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n{line}\n/*\n"
        )

    # three operands: /u/dir is the target, P.OUT one of two sources
    assert not any(
        u[0] == "write" for u in uses("SH cp /u/in \"//'P.OUT'\" 2>&1 /u/dir")
    )
    glued = uses("SH cp /u/in //P.OUT>/u/log 2>/u/err")
    assert ("write", "P.OUT", "SYSIN", "USS cp") in glued
    quoted = uses('SH cp ">filename" "//\'P.OUT\'"')
    assert ("write", "P.OUT", "SYSIN", "USS cp") in quoted
    # an escaped > is part of the name; a > with no target runs nothing
    escaped = uses("SH cp \\>filename \"//'P.OUT'\"")
    assert ("write", "P.OUT", "SYSIN", "USS cp") in escaped
    assert uses("SH cp /u/in \"//'P.OUT'\" >") == []
    # >& with no descriptor takes the next word; two operators in a row
    # and a >& with no word are no command the shell runs
    assert uses("SH cp /u/in \"//'P.OUT'\" >& /dev/null") == [
        ("write", "P.OUT", "SYSIN", "USS cp")
    ]
    assert uses("SH cp /u/in \"//'P.OUT'\" 2>&") == []
    assert uses("SH cp /u/in > > \"//'P.OUT'\"") == []


def test_cp_descriptors_and_dup_words_are_read_as_the_shell_reads_them() -> None:
    """``>2>&1`` leaves ``>`` with no target, ``2>&1"x"`` is an ambiguous
    redirect, ``>&1log`` writes file ``1log`` (CodeRabbit on PR 155)."""

    def uses(line: str) -> list[tuple[str, str, str, str]]:
        return _uses(
            f"//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n{line}\n/*\n"
        )

    write = [("write", "P.OUT", "SYSIN", "USS cp")]
    assert uses("SH cp /u/in \"//'P.OUT'\" >2>&1") == []
    assert uses("SH cp /u/in \"//'P.OUT'\" > 2>&1") == []
    assert uses('SH cp /u/in 2>&1"//P.OUT"') == []
    assert uses("SH cp /u/in <&name \"//'P.OUT'\"") == []
    assert uses("SH cp /u/in \"//'P.OUT'\" >&1log") == write
    assert uses('SH cp /u/in "//\'P.OUT\'" 1>&"log"') == write
    assert uses("SH cp /u/in \"//'P.OUT'\" 2>&1 >&2-") == write
    # digits ending a word are no descriptor: name2 stays an operand
    assert uses("SH cp /u/name2>/u/log \"//'P.OUT'\"") == write


def test_cp_descriptor_words_take_escapes_and_need_closed_quotes() -> None:
    """``2>&\\1`` duplicates as ``2>&1`` does; ``2>&"1`` with no closing
    quote runs nothing (CodeRabbit on PR 155)."""

    def uses(line: str) -> list[tuple[str, str, str, str]]:
        return _uses(
            f"//J JOB (A),'J'\n//S EXEC PGM=BPXBATCH\n//STDPARM DD *\n{line}\n/*\n"
        )

    write = [("write", "P.OUT", "SYSIN", "USS cp")]
    assert uses("SH cp /u/in \"//'P.OUT'\" 2>&\\1") == write
    assert uses('SH cp /u/in "//\'P.OUT\'" 2>&"1"') == write
    assert uses('SH cp /u/in "//\'P.OUT\'" 2>&"1') == []


def test_iebcopy_groups_read_whole_statements() -> None:
    from lucille.jcl import api as jcl_api
    from lucille.jcl.utility_outputs import _iebcopy_sources

    # CodeRabbit on PR 192 (2026-12-15)

    text = (
        "//J JOB\n//S EXEC PGM=IEBCOPY\n//SYSIN DD *\n"
        " COPY OUTDD=O1,INDD=I1\n COPY INDD=I2,\n      OUTDD=O2\n"
        " COPY OUTDD=O3,INDD=(A,R)\n COPY OUTDD=O4,INDD=((B,R),C)\n/*\n"
    )
    assert _iebcopy_sources(jcl_api.parse_jcl(text).steps[0]) == {
        "O1": ["I1"],
        "O2": ["I2"],
        "O3": ["A", "R"],
        "O4": ["B", "C"],
    }


def test_iebcopy_carries_an_earlier_groups_sources_into_a_later_one() -> None:
    from lucille.jcl import api as jcl_api
    from lucille.jcl.utility_outputs import _iebcopy_sources

    # CodeRabbit on PR 192: T a temporary library copied on into B
    text = (
        "//J JOB\n//S EXEC PGM=IEBCOPY\n//SYSIN DD *\n"
        " COPY OUTDD=T,INDD=A\n COPY OUTDD=B,INDD=T\n"
        " COPY OUTDD=U\n COPY OUTDD=V,INDD=U\n COPY OUTDD=W,INDD=C\n/*\n"
    )
    assert _iebcopy_sources(jcl_api.parse_jcl(text).steps[0]) == {
        "T": ["A"],
        "B": ["A", "T"],
        "W": ["C"],
    }


def test_iebcopy_composes_a_reused_outdd_in_statement_order() -> None:
    from lucille.jcl import api as jcl_api
    from lucille.jcl.utility_outputs import _iebcopy_sources

    # CodeRabbit on PR 192: T rewritten after B copied it does not reach B,
    # and B's first group (from D) is kept when B is written again
    text = (
        "//J JOB\n//S EXEC PGM=IEBCOPY\n//SYSIN DD *\n"
        " COPY OUTDD=T,INDD=A\n COPY OUTDD=B,INDD=T\n COPY OUTDD=T,INDD=C\n"
        " COPY OUTDD=X,INDD=D\n COPY OUTDD=Y,INDD=E\n COPY OUTDD=X,INDD=Y\n/*\n"
    )
    assert _iebcopy_sources(jcl_api.parse_jcl(text).steps[0]) == {
        "T": ["A", "C"],
        "B": ["A", "T"],
        "X": ["D", "E", "Y"],
        "Y": ["E"],
    }


def test_a_repro_from_a_target_with_unknown_sources_keeps_every_input() -> None:
    from lucille.jcl import api as jcl_api

    # CodeRabbit on PR 192: PRINT C->T makes T's sources unknown, so B too
    text = (
        "//J JOB\n//S EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        " REPRO INFILE(A) OUTFILE(T)\n PRINT INFILE(C) OUTFILE(T)\n"
        " REPRO INFILE(T) OUTFILE(B)\n REPRO INFILE(D) OUTFILE(E)\n/*\n"
    )
    dd_sources, _dsn, _keys = jcl_api.idcams_repro_links(
        jcl_api.parse_jcl(text).steps[0]
    )
    assert dd_sources == {"E": ["D"]}
