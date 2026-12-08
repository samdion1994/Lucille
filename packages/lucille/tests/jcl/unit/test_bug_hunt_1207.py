"""Regression tests for the JCL findings of the 2026-12-07 bug hunt."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.jcl import build_lineage, load_job_stream, parse_jcl

pytestmark = pytest.mark.unit


def _edges(report) -> list[tuple[str, str]]:
    return [(d.producer, d.consumer) for d in report.dependencies]


def test_reading_back_its_own_new_generation_is_no_consumer() -> None:
    # J1: JOBB writes MY.GDG(+1) and reads (+1) back; it reads its own
    # generation, not the one JOBA made.
    joba = parse_jcl(
        "//JOBA JOB 1\n//S1 EXEC PGM=X\n//O DD DSN=MY.GDG(+1),DISP=(NEW,CATLG)\n"
    )
    jobb = parse_jcl(
        "//JOBB JOB 1\n//S1 EXEC PGM=X\n//O DD DSN=MY.GDG(+1),DISP=(NEW,CATLG)\n"
        "//S2 EXEC PGM=Y\n//I DD DSN=MY.GDG(+1),DISP=SHR\n"
    )
    assert _edges(build_lineage({"JOBA": joba, "JOBB": jobb})) == []
    # A read of the current generation (0) still depends on the writer.
    jobc = parse_jcl("//JOBC JOB 1\n//S1 EXEC PGM=Y\n//I DD DSN=MY.GDG(0),DISP=SHR\n")
    assert ("JOBA", "JOBC") in _edges(build_lineage({"JOBA": joba, "JOBC": jobc}))


@pytest.mark.parametrize(
    ("program", "dds", "sysin"),
    [
        ("SORT", "//SORTOUT DD DSN=OUT.DS,DISP=SHR\n", "  SORT FIELDS=COPY\n"),
        (
            "SORT",
            "//SORTOUT DD SYSOUT=*\n//REPT DD DSN=OUT.DS,DISP=OLD\n",
            "  SORT FIELDS=COPY\n  OUTFIL FNAMES=REPT\n",
        ),
        ("IEBGENER", "//SYSUT2 DD DSN=OUT.DS,DISP=OLD\n", ""),
    ],
)
def test_utility_output_dd_coded_shr_is_a_write(program, dds, sysin) -> None:
    # J4: an existing dataset loaded by SORTOUT / OUTFIL / SYSUT2.
    writer = parse_jcl(
        f"//W JOB 1\n//S1 EXEC PGM={program}\n//SORTIN DD DSN=IN.DS,DISP=SHR\n"
        "//SYSUT1 DD DSN=IN.DS,DISP=SHR\n"
        + dds
        + "//SYSIN DD *\n"
        + (sysin or "  GENERATE\n")
        + "/*\n"
    )
    reader = parse_jcl("//R JOB 1\n//S1 EXEC PGM=Y\n//I DD DSN=OUT.DS,DISP=SHR\n")
    report = build_lineage({"W": writer, "R": reader})
    assert _edges(report) == [("W", "R")]
    assert "OUT.DS" not in report.external_inputs


def test_lint_reports_references_missing_and_circular_procs(tmp_path: Path) -> None:
    # J2: lint passed JCL that --validate warns about.
    from lucille.jcl.checks import invalid_jcl_findings
    from lucille.jcl.lint import LintConfig

    text = (
        "//J JOB 1\n//S1 EXEC PGM=A\n//DD1 DD DSN=A.B,DISP=SHR\n"
        "//S2 EXEC PGM=B,COND=(4,LT,S9)\n//DD2 DD DSN=*.S7.DD1,DISP=SHR\n"
        "//S3 EXEC NOSUCH\n"
    )
    found = {
        (f.line_number, f.severity.name)
        for f in invalid_jcl_findings(text, LintConfig())
    }
    assert {(4, "WARNING"), (5, "WARNING")} <= found
    # A missing PROC counts only when the run is given the libraries.
    assert not any(line == 6 for line, _ in found)
    with_lib = invalid_jcl_findings(text, LintConfig(), proc_base_path=tmp_path)
    assert (6, "WARNING") in {(f.line_number, f.severity.name) for f in with_lib}
    (tmp_path / "SELF.prc").write_text("//SELF PROC\n//P1 EXEC SELF\n")
    circular = invalid_jcl_findings(
        "//J JOB 1\n//S1 EXEC SELF\n", LintConfig(), proc_base_path=tmp_path
    )
    assert any("Circular" in f.message and f.severity.name == "ERROR" for f in circular)


DELETE_DEFINE_LOAD = """\
//ACCTFILE JOB 1
//STEP05 EXEC PGM=IEFBR14
//DD1 DD DSN=AWS.ACCT.KSDS,DISP=(MOD,DELETE),SPACE=(TRK,0)
//STEP10 EXEC PGM=IDCAMS
//SYSIN DD *
  DEFINE CLUSTER (NAME(AWS.ACCT.KSDS) KEYS(11 0) INDEXED)
/*
//STEP15 EXEC PGM=IDCAMS
//IN DD DSN=AWS.ACCT.PS,DISP=SHR
//OUT DD DSN=AWS.ACCT.KSDS,DISP=SHR
//SYSIN DD *
  REPRO INFILE(IN) OUTFILE(OUT)
/*
"""


def test_define_after_delete_is_no_open_after_delete() -> None:
    # J3: the lifecycle read DISP only and missed the DEFINE.
    from lucille.jcl import validate_dataset_lifecycle

    assert validate_dataset_lifecycle(parse_jcl(DELETE_DEFINE_LOAD)) == []
    # Without the DEFINE the warning is still there.
    no_define = DELETE_DEFINE_LOAD.replace(
        "  DEFINE CLUSTER (NAME(AWS.ACCT.KSDS) KEYS(11 0) INDEXED)\n", "  LISTCAT\n"
    )
    assert any(
        "after being deleted" in e.message
        for e in validate_dataset_lifecycle(parse_jcl(no_define))
    )


def test_analyze_datasets_shows_idcams_commands() -> None:
    # J8: analyze datasets ignored IDCAMS.
    from lucille.jcl import analyze_dataset_lifecycle

    events = analyze_dataset_lifecycle(parse_jcl(DELETE_DEFINE_LOAD), idcams=True)
    actions = [(e.action, e.command) for e in events["AWS.ACCT.KSDS"]]
    assert ("DEFINE", "DEFINE CLUSTER") in actions
    assert ("LOAD", "REPRO OUTFILE") in actions
    # The lineage's own view (DISP only) is unchanged.
    plain = analyze_dataset_lifecycle(parse_jcl(DELETE_DEFINE_LOAD))
    assert all(not e.command for e in plain["AWS.ACCT.KSDS"])


def test_lineage_expands_include_members_of_the_directory(tmp_path: Path) -> None:
    # J5: INCLUDE members in the directory, and the missing-member warning.
    (tmp_path / "joba.jcl").write_text(
        "//JOBA JOB 1\n//S1 EXEC PGM=X\n// INCLUDE MEMBER=OUTDD\n"
    )
    (tmp_path / "outdd.jcl").write_text("//O DD DSN=INC.OUT,DISP=(NEW,CATLG)\n")
    (tmp_path / "jobb.jcl").write_text(
        "//JOBB JOB 1\n//S1 EXEC PGM=Y\n//I DD DSN=INC.OUT,DISP=SHR\n"
    )
    (tmp_path / "jobc.jcl").write_text(
        "//JOBC JOB 1\n//S1 EXEC PGM=X\n// INCLUDE MEMBER=NOPE\n"
    )
    stream = load_job_stream(tmp_path)
    assert _edges(stream.lineage()) == [("joba.jcl", "jobb.jcl")]
    assert stream.includes == ["outdd.jcl"]
    assert "outdd.jcl" not in stream.errors
    assert "NOPE" in stream.warnings["jobc.jcl"]


def test_lineage_records_define_path_bldindex_alter_export() -> None:
    # J6: DEFINE PATH, BLDINDEX, ALTER NEWNAME and EXPORT.
    maker = parse_jcl(
        "//MK JOB 1\n//S1 EXEC PGM=IDCAMS\n"
        "//EXP DD DSN=A.EXPORT,DISP=(NEW,CATLG)\n//SYSIN DD *\n"
        "  BLDINDEX INDATASET(A.KSDS) OUTDATASET(A.AIX)\n"
        "  DEFINE PATH (NAME(A.AIX.PATH) PATHENTRY(A.AIX))\n"
        "  ALTER A.OLD NEWNAME(A.NEW)\n"
        "  EXPORT A.KSDS OUTFILE(EXP) TEMPORARY\n/*\n"
    )
    reader = parse_jcl(
        "//RD JOB 1\n//S1 EXEC PGM=Y\n//P DD DSN=A.AIX.PATH,DISP=SHR\n"
        "//N DD DSN=A.NEW,DISP=SHR\n//X DD DSN=A.EXPORT,DISP=SHR\n"
        "//I DD DSN=A.AIX,DISP=SHR\n"
    )
    report = build_lineage({"MK": maker, "RD": reader})
    for dsn in ("A.AIX.PATH", "A.NEW", "A.EXPORT", "A.AIX"):
        assert dsn not in report.external_inputs, dsn
    assert "A.KSDS" in report.external_inputs
    assert report.dependencies[0].datasets == (
        "A.AIX",
        "A.AIX.PATH",
        "A.EXPORT",
        "A.NEW",
    )


def test_proc_member_name_wins_over_another_members_label(tmp_path: Path) -> None:
    # J7: a.prc is labelled REPROC; reproc.prc is the member REPROC.
    (tmp_path / "a.prc").write_text(
        "//REPROC PROC\n//P1 EXEC PGM=X\n//O DD DSN=WRONG.DS,DISP=(NEW,CATLG)\n"
    )
    (tmp_path / "reproc.prc").write_text(
        "//OTHER PROC\n//P1 EXEC PGM=X\n//O DD DSN=RIGHT.DS,DISP=(NEW,CATLG)\n"
    )
    (tmp_path / "job.jcl").write_text("//J JOB 1\n//S1 EXEC REPROC\n")
    report = load_job_stream(tmp_path).lineage()
    assert "RIGHT.DS" in report.datasets
    assert "WRONG.DS" not in report.datasets


def test_dummy_dd_is_no_write() -> None:
    # J9
    job = parse_jcl(
        "//J JOB 1\n//S1 EXEC PGM=X\n//O DD DUMMY,DSN=X.Y,DISP=(NEW,CATLG)\n"
    )
    assert build_lineage({"j": job}).datasets == {}


def test_if_run_of_a_step_always_bypassed_is_unreachable() -> None:
    # J10
    from lucille.jcl.rc_analysis import compute_feasible_paths

    job = parse_jcl(
        "//J JOB 1\n//S1 EXEC PGM=A\n//S2 EXEC PGM=B,COND=(0,LE)\n"
        "//IFX IF S2.RUN THEN\n//S3 EXEC PGM=C\n//    ENDIF\n"
    )
    report = compute_feasible_paths(job)
    assert report.unreachable_steps == ["S3"]


# -- CodeRabbit review on PR 133 ---------------------------------------------


def _lifecycle_messages(text: str) -> list[str]:
    from lucille.jcl import validate_dataset_lifecycle

    return [e.message for e in validate_dataset_lifecycle(parse_jcl(text))]


def test_delete_then_define_in_one_idcams_step_is_no_second_creation() -> None:
    made = "//J JOB 1\n//S0 EXEC PGM=X\n//O DD DSN=A.KSDS,DISP=(NEW,CATLG)\n"
    step = "//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n{}/*\n"
    redefine = made + step.format(
        "  DELETE A.KSDS CLUSTER\n  DEFINE CLUSTER (NAME(A.KSDS) INDEXED)\n"
    )
    assert not any("already cataloged" in m for m in _lifecycle_messages(redefine))
    twice = made + step.format("  DEFINE CLUSTER (NAME(A.KSDS) INDEXED)\n")
    assert any("already cataloged" in m for m in _lifecycle_messages(twice))


def test_an_idcams_read_after_a_delete_is_reported() -> None:
    text = (
        "//J JOB 1\n//S1 EXEC PGM=IEFBR14\n//D DD DSN=A.DS,DISP=(OLD,DELETE)\n"
        "//S2 EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  REPRO INDATASET(A.DS) OUTDATASET(B.DS)\n/*\n"
    )
    assert any(
        "used by IDCAMS" in m and "after being deleted" in m
        for m in _lifecycle_messages(text)
    )


def test_export_of_a_name_holding_temp_deletes_it() -> None:
    from lucille.jcl.program_profiles.idcams import idcams_command_uses

    def roles(sysin: str) -> dict[str, str]:
        job = parse_jcl(
            "//J JOB 1\n//S1 EXEC PGM=IDCAMS\n//EXP DD DSN=E.X,DISP=(NEW,CATLG)\n"
            f"//SYSIN DD *\n{sysin}/*\n"
        )
        step = job.steps[0]
        return {dsn: role for role, dsn, _dd, cmd in idcams_command_uses(step)}

    assert roles("  EXPORT APP.TEMP.DATA OUTFILE(EXP)\n")["APP.TEMP.DATA"] == "delete"
    assert roles("  EXPORT APP.DATA OUTFILE(EXP) TEMPORARY\n")["APP.DATA"] == "read"


def test_a_joinkeys_input_named_sortof_stays_an_input() -> None:
    from lucille.jcl.program_profiles.sort import sort_output_ddnames

    job = parse_jcl(
        "//J JOB 1\n//S1 EXEC PGM=SORT\n//SORTOF1 DD DSN=APP.INPUT,DISP=SHR\n"
        "//SORTJNF2 DD DSN=APP.OTHER,DISP=SHR\n//SORTOUT DD DSN=APP.OUT,DISP=OLD\n"
        "//SORTOF2 DD DSN=APP.SPLIT,DISP=OLD\n//SYSIN DD *\n"
        "  JOINKEYS F1=SORTOF1,FIELDS=(1,10,A)\n"
        "  JOINKEYS FILE=F2,FIELDS=(1,10,A)\n  SORT FIELDS=COPY\n/*\n"
    )
    outputs = sort_output_ddnames(job.steps[0])
    assert "SORTOF1" not in outputs
    assert {"SORTOUT", "SORTOF2"} <= outputs


def test_job_stream_keeps_its_positional_constructor() -> None:
    from lucille.jcl.lineage import JobStream

    stream = JobStream(Path("."), {}, [], {"a": "bad"}, {"b": "warn"})
    assert stream.errors == {"a": "bad"} and stream.warnings == {"b": "warn"}
    assert stream.includes == []


# -- CodeRabbit review round 2 on PR 133 -------------------------------------


def test_repro_from_a_dummy_dd_reads_no_deleted_dataset() -> None:
    text = (
        "//J JOB 1\n//S1 EXEC PGM=IEFBR14\n//D DD DSN=APP.X,DISP=(OLD,DELETE)\n"
        "//S2 EXEC PGM=IDCAMS\n//IN DD DUMMY,DSN=APP.X\n"
        "//OUT DD DSN=APP.Y,DISP=SHR\n//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n/*\n"
    )
    assert not any("APP.X" in m for m in _lifecycle_messages(text))


def test_repro_through_a_dd_naming_its_volume_reads_an_uncataloged_dataset() -> None:
    text = (
        "//J JOB 1\n//S1 EXEC PGM=IEFBR14\n//D DD DSN=APP.X,DISP=(OLD,UNCATLG)\n"
        "//S2 EXEC PGM=IDCAMS\n//IN DD DSN=APP.X,DISP=SHR,VOL=SER=V1\n"
        "//OUT DD DSN=APP.Y,DISP=SHR\n//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n/*\n"
    )
    assert not any("APP.X" in m for m in _lifecycle_messages(text))
    direct = text.replace("INFILE(IN)", "INDATASET(APP.X)")
    assert any("used by IDCAMS" in m for m in _lifecycle_messages(direct))


def test_two_unnamed_calls_of_one_proc_keep_their_own_utility_outputs() -> None:
    # both PROC steps are PROC.P1 with SYSUT2 on one line: IEBGENER's writes,
    # MYREADER's only reads
    writer = parse_jcl(
        "//W JOB 1\n"
        "//P PROC PG=X\n//P1 EXEC PGM=&PG\n//SYSUT1 DD DSN=IN.DS,DISP=SHR\n"
        "//SYSUT2 DD DSN=OUT.DS,DISP=SHR\n//SYSIN DD DUMMY\n// PEND\n"
        "// EXEC P,PG=IEBGENER\n// EXEC P,PG=MYREADER\n"
    ).explode()
    out = build_lineage({"W": writer}).datasets["OUT.DS"]
    assert [u.step_order for u in out.writers] == [0]
    assert [u.step_order for u in out.readers] == [1]


def test_a_malformed_file_sharing_an_include_members_name_keeps_its_error(
    tmp_path: Path,
) -> None:
    (tmp_path / "joba.jcl").write_text(
        "//JOBA JOB 1\n//S1 EXEC PGM=X\n// INCLUDE MEMBER=COMMON\n"
    )
    (tmp_path / "common.jcl").write_text("//O DD DSN=INC.OUT,DISP=(NEW,CATLG)\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "common.jcl").write_text("//BROKEN DD DSN=\n")
    stream = load_job_stream(tmp_path, "**/*.jcl")
    assert stream.includes == ["common.jcl"]
    assert "sub/common.jcl" in stream.errors


# -- CodeRabbit review round 3 on PR 133 -------------------------------------


def test_an_include_a_cataloged_proc_reads_is_no_parse_error(tmp_path: Path) -> None:
    (tmp_path / "job.jcl").write_text("//J JOB 1\n//S EXEC MYPROC\n")
    (tmp_path / "myproc.prc").write_text(
        "//MYPROC PROC\n//P1 EXEC PGM=X\n// INCLUDE MEMBER=COMMON\n"
    )
    (tmp_path / "common.jcl").write_text("//O DD DSN=INC.OUT,DISP=(NEW,CATLG)\n")
    stream = load_job_stream(tmp_path)
    assert stream.errors == {}
    assert stream.includes == ["common.jcl"]


def test_a_library_link_out_of_the_checkout_is_not_followed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = tmp_path_factory.mktemp("checkout")
    outside = tmp_path_factory.mktemp("outside")
    (outside / "SECRET.jcl").write_text("//O DD DSN=OUT.SIDE,DISP=SHR\n")
    try:
        (root / "MY.LIB").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here")
    (root / "job.jcl").write_text(
        "//J JOB 1\n//L JCLLIB ORDER=MY.LIB\n//S1 EXEC PGM=X\n// INCLUDE MEMBER=SECRET\n"
    )
    stream = load_job_stream(root, "*.jcl")
    steps = stream.jobs["job.jcl"].steps
    assert all(dd.dataset_name != "OUT.SIDE" for dd in steps[0].dd_statements)
    assert "SECRET" in stream.warnings["job.jcl"]
