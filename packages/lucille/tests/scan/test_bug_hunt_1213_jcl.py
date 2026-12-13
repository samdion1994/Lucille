"""Regression tests for the 2026-12-13 ``lu jcl`` bug hunt (lineage and the
scan's dataset touches; fixtures in ``fixtures/bug_hunt_1213_jcl``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.cobol.api import ProjectConfig
from lucille.jcl import api as jcl_api
from lucille.scan import runner
from lucille.workspace.agent import CobolTools, Workspace

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1213_jcl"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _lineage(folder: Path, **kwargs: object) -> jcl_api.LineageReport:
    return jcl_api.load_job_stream(folder, **kwargs).lineage()  # type: ignore[arg-type]


def _touches(root: Path) -> set[tuple[str, str, str, str]]:
    db = root / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT dataset, job, step, mode FROM dataset_touches")
        return {tuple(r) for r in rows}
    finally:
        con.close()


def test_scan_reads_the_steps_and_dds_of_include_members(tmp_path: Path) -> None:
    root = _copy(tmp_path, "01-scan-skips-include-members")
    touches = _touches(root)
    assert ("PROD.INC.OUT", "A", "INC1", "write") in touches
    assert ("PROD.INC.IN", "A", "S2.W1", "read") in touches


def test_include_member_edit_rescans_the_job(tmp_path: Path) -> None:
    root = _copy(tmp_path, "01-scan-skips-include-members")
    _touches(root)
    member = root / "proclib" / "STEPS.jcl"
    member.write_text(member.read_text().replace("PROD.INC.OUT", "PROD.INC.NEW"))
    touches = _touches(root)
    assert ("PROD.INC.NEW", "A", "INC1", "write") in touches
    assert not {t for t in touches if t[0] == "PROD.INC.OUT" and t[1] == "A"}


def test_bundled_proc_templates_add_no_made_up_datasets(tmp_path: Path) -> None:
    root = _copy(tmp_path, "02-builtin-proc-phantom-datasets")
    report = _lineage(root)
    made_up = ("IGY.", "CEE.", "DSN000.", "IMS.")
    assert not [k for k in report.datasets if k.startswith(made_up)]
    assert "PROD.DB2.UNLOAD" in report.datasets  # the user's own override
    touches = _touches(root)
    assert not [t for t in touches if t[0].startswith(made_up)]
    assert ("PROD.SRC(PGMX)", "A", "C1.COBOL", "read") in touches


def test_dsntiaul_writes_its_unload_datasets(tmp_path: Path) -> None:
    root = _copy(tmp_path, "02-builtin-proc-phantom-datasets")
    report = _lineage(root)
    assert [u.job for u in report.datasets["PROD.TIAUL.OUT"].writers] == ["UNLOAD.jcl"]
    assert [u.job for u in report.datasets["PROD.TIAUL.PUN"].writers] == ["UNLOAD.jcl"]


def test_idcams_failure_only_delete_is_no_cycle(tmp_path: Path) -> None:
    root = _copy(tmp_path, "03-idcams-if-lastcc-delete-cycle")
    report = _lineage(root)
    assert report.cycles == []
    assert report.run_order == ["A.jcl", "B.jcl"]
    (delete,) = [u for u in report.datasets["PROD.SHARED.LOOKUP"].readers if u.deletes]
    assert delete.failure_only


@pytest.mark.parametrize(
    ("sysin", "failure"),
    [
        ("IF LASTCC > 0 THEN DELETE X.Y", True),
        ("IF MAXCC NE 0 THEN DELETE X.Y", True),
        ("IF LASTCC = 0 THEN DELETE X.Y", False),
        ("IF LASTCC = 0 THEN LISTCAT\n  ELSE DELETE X.Y", True),
        ("IF LASTCC = 0 THEN LISTCAT\n  ELSE DO\n  DELETE X.Y\n  END", True),
        ("IF LASTCC <= 4 THEN DELETE X.Y", False),
        ("DELETE X.Y", False),
    ],
)
def test_idcams_branch_marks_failure_cleanup(sysin: str, failure: bool) -> None:
    job = jcl_api.parse_jcl(
        f"//A JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n  {sysin}\n/*\n"
    )
    (use,) = [u for u in jcl_api.idcams_command_uses(job.steps[0]) if u[1] == "X.Y"]
    assert use[3].endswith(jcl_api.IDCAMS_ON_FAILURE) is failure


def test_icetool_list_discard_write_outputs_are_writes(tmp_path: Path) -> None:
    root = _copy(tmp_path, "04-icetool-list-discard-write")
    report = _lineage(root)
    for dsn in ("PROD.T.RPT", "PROD.T.OCC", "PROD.T.DISC", "PROD.T.SUBD"):
        assert [u.job for u in report.datasets[dsn].writers] == ["A.jcl"], dsn
    assert [u.job for u in report.datasets["PROD.T.CNT"].writers] == ["C.jcl"]
    touches = _touches(root)
    assert ("PROD.T.RPT", "A", "S1", "write") in touches


def test_final_outputs_ignore_the_writing_jobs_own_uses(tmp_path: Path) -> None:
    root = _copy(tmp_path, "05-final-outputs-own-reads")
    report = _lineage(root)
    assert set(report.final_outputs) == {"PROD.DAILY.RPT", "PROD.SUMMARY"}
    assert "PROD.OLD.STUFF" not in report.external_inputs


def test_typrun_scan_job_runs_nothing(tmp_path: Path) -> None:
    root = _copy(tmp_path, "06-typrun-scan")
    report = _lineage(root)
    assert report.dependencies == []
    assert not [t for t in _touches(root) if t[1] == "B"]


def test_same_job_name_in_two_files_stays_two_jobs(tmp_path: Path) -> None:
    root = _copy(tmp_path, "07-same-job-name-dataset-users")
    tools = CobolTools(Workspace(root, ProjectConfig()))
    found = tools.dataset_users("PROD.J1.OUT")["answer"]["jobs_by_effect"]
    assert found["change_it"]["count"] == 1
    assert list(found["change_it"]["jobs"]) == ["PAYJOB (J1.jcl)"]
    assert found["only_read_it"] == {"count": 1, "jobs": ["PAYJOB (J2.jcl)"]}


def test_datasets_label_disp_deletes(capsys: pytest.CaptureFixture[str]) -> None:
    lu_main(["jcl", "analyze", str(FIXTURES / "08-small" / "DELIDIOM.jcl"), "datasets"])
    out = capsys.readouterr().out
    assert "EXTEND+DELETE" in out
    assert "OPEN_EXCLUSIVE+DELETE" in out


def test_utilities_note_export_and_import(capsys: pytest.CaptureFixture[str]) -> None:
    lu_main(["jcl", "analyze", str(FIXTURES / "08-small" / "EXPIMP.jcl"), "utilities"])
    out = capsys.readouterr().out
    assert "IDCAMS EXPORT PROD.K1 -> PROD.PORTABLE" in out
    assert "IDCAMS IMPORT PROD.PORT2 -> PROD.K9" in out


def test_cluster_data_component_has_a_producer(tmp_path: Path) -> None:
    root = tmp_path / "v"
    root.mkdir()
    for name in ("VSAMDEF.jcl", "VSAMREAD.jcl"):
        shutil.copy(FIXTURES / "08-small" / name, root / name)
    report = _lineage(root)
    assert [u.job for u in report.datasets["PROD.KSDS.DATA"].writers] == ["VSAMDEF.jcl"]


def test_bundled_proc_dataset_named_by_an_exec_symbol_is_kept(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: LIB='PROD.DB2.LOAD' on the EXEC names the shop's
    # own STEPLIB; only the template's own default is made up
    root = _copy(tmp_path, "09-builtin-proc-exec-symbol")
    report = _lineage(root)
    assert "PROD.DB2.LOAD" in report.datasets
    assert not [k for k in report.datasets if k.startswith("DSN000.")]


def test_a_deck_preamble_proc_reads_scanned_include_members() -> None:
    # CodeRabbit on PR 154: the preamble PROC's INCLUDE reached job A only
    from lucille.scan.jcl import extract_job

    deck = (
        "//PP PROC\n//W1 EXEC PGM=IEFBR14\n// INCLUDE MEMBER=DDS\n// PEND\n"
        "//JA JOB 1\n//S1 EXEC PP\n//JB JOB 1\n//S1 EXEC PP\n"
    )
    members = {"DDS": "//IN DD DSN=PROD.INC.IN,DISP=SHR\n"}
    out = extract_job(deck, "jcl/DECK.jcl", "DECK", {}, members=members)
    jobs = {c.source_name for c in out.connections if c.target_name == "PROD.INC.IN"}
    assert jobs == {"JA", "JB"}
    assert "inc:DDS" in out.reads


def test_a_template_temporary_the_job_reads_is_still_created() -> None:
    # CodeRabbit on PR 154: hiding IGYWCL's own DDs from validation made the
    # job's LKED.SYSLIN override read a &&LOADSET "never created"
    from lucille.jcl.api import validate_jcl

    text = "//J JOB 1\n//C1 EXEC IGYWCL\n//LKED.SYSLIN DD DSN=&&LOADSET,DISP=(OLD,DELETE)\n"
    found = [str(e) for e in validate_jcl(text, level="semantic")]
    assert not [e for e in found if "LOADSET" in e]


def test_idcams_nested_if_keeps_the_outer_else() -> None:
    # CodeRabbit on PR 154: an inner IF overwrote the outer IF's ELSE state
    from lucille.jcl.api import idcams_command_uses, parse_jcl

    text = (
        "//J JOB 1\n//S EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  IF LASTCC > 0 THEN DO\n    IF LASTCC = 0 THEN LISTCAT\n  END\n"
        "  ELSE DELETE X.Y\n/*\n"
    )
    step = parse_jcl(text).steps[0]
    uses = idcams_command_uses(step)
    assert [c for _, d, _, c in uses if d == "X.Y"] == ["DELETE"]


def test_two_exports_in_a_row_give_two_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: the second EXPORT's cluster (a delete role)
    # overwrote the first's instead of closing its note
    jcl = tmp_path / "EXP2.jcl"
    jcl.write_text(
        "//A JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        "//P1 DD DSN=PROD.PORT1,DISP=(NEW,CATLG)\n"
        "//P2 DD DSN=PROD.PORT2,DISP=(NEW,CATLG)\n//SYSIN DD *\n"
        "  EXPORT PROD.K1 OUTFILE(P1)\n  EXPORT PROD.K2 OUTFILE(P2)\n/*\n"
    )
    lu_main(["jcl", "analyze", str(jcl), "utilities"])
    out = capsys.readouterr().out
    assert "IDCAMS EXPORT PROD.K1 -> PROD.PORT1" in out
    assert "IDCAMS EXPORT PROD.K2 -> PROD.PORT2" in out


def test_a_set_symbol_a_bundled_proc_default_shadows_is_not_the_shops(
    tmp_path: Path,
) -> None:
    # CodeRabbit on PR 154: the PROC's own LIB default wins over SET LIB=,
    # so the made-up template dataset stays out
    root = _copy(tmp_path, "09-builtin-proc-exec-symbol")
    job = root / "U.jcl"
    job.write_text(
        job.read_text()
        .replace("//U1 EXEC", "// SET LIB='PROD.SET.LOAD'\n//U1 EXEC")
        .replace(",LIB='PROD.DB2.LOAD'", "")
    )
    report = _lineage(root)
    assert "PROD.SET.LOAD" not in report.datasets
    assert not [k for k in report.datasets if k.startswith("DSN000.")]
