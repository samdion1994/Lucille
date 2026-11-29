"""Which jobs a change can reach (`lucille.mock.jobstream.app_reach`), and
`lu mock app diff` running only those; no compiler needed."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import lucille.mock.jobstream.app as app_module
from lucille.mock.jobstream.app import AppJob, map_application
from lucille.mock.jobstream.app_diff import (
    AppDiff,
    _share_generated_inputs,
    app_diff,
    format_app_diff,
)
from lucille.mock.jobstream.app_reach import (
    dataset_closure,
    directly_reached,
    reached_jobs,
    reached_members,
    sharing_jobs,
)


def _program(name: str, copy: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT I ASSIGN TO INFILE.\n"
        "           SELECT O ASSIGN TO OUTFILE.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD I.\n"
        "       01 I-REC PIC X(8).\n"
        "       FD O.\n"
        "       01 O-REC PIC X(8).\n"
        + (f"       WORKING-STORAGE SECTION.\n       COPY {copy}.\n" if copy else "")
        + "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT I OUTPUT O\n"
        "           READ I\n"
        "           WRITE O-REC FROM I-REC\n"
        "           CLOSE I O\n"
        "           GOBACK.\n"
    )


def _job(name: str, program: str, reads: str, writes: str) -> str:
    return (
        f"//{name} JOB (1),'X'\n"
        f"//S1 EXEC PGM={program}\n"
        f"//INFILE DD DSN={reads},DISP=SHR\n"
        f"//OUTFILE DD DSN={writes},DISP=(NEW,CATLG,DELETE)\n"
    )


def _git(cwd: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        cwd=cwd,
        check=True,
    )


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """LOADA -> POSTA -> RPTA hand each other datasets; OTHER stands alone.
    POSTA's program PB copies RECB."""
    root = tmp_path / "shop"
    for folder in ("jcl", "src", "copy"):
        (root / folder).mkdir(parents=True)
    (root / "jcl" / "LOADA.jcl").write_text(_job("LOADA", "PA", "EXT.A", "PROD.A"))
    (root / "jcl" / "POSTA.jcl").write_text(_job("POSTA", "PB", "PROD.A", "PROD.B"))
    (root / "jcl" / "RPTA.jcl").write_text(_job("RPTA", "PC", "PROD.B", "PROD.RPT"))
    (root / "jcl" / "OTHER.jcl").write_text(_job("OTHER", "PX", "EXT.X", "PROD.X"))
    (root / "src" / "PA.cbl").write_text(_program("PA"))
    (root / "src" / "PB.cbl").write_text(_program("PB", copy="RECB"))
    (root / "src" / "PC.cbl").write_text(_program("PC"))
    (root / "src" / "PX.cbl").write_text(_program("PX"))
    (root / "src" / "ORPHAN.cbl").write_text(_program("ORPHAN"))
    (root / "copy" / "RECB.cpy").write_text("       01 WS-B PIC X.\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    return root


def _reached(root: Path, *changed: str) -> list[str] | None:
    reach = reached_jobs(map_application(root), [root / name for name in changed])
    return None if reach is None else sorted(reach.jobs)


def test_a_changed_program_reaches_its_job_the_jobs_after_and_before(shop: Path):
    # POSTA runs PB; RPTA reads what POSTA writes; LOADA feeds POSTA.
    assert _reached(shop, "src/PB.cbl") == ["LOADA", "POSTA", "RPTA"]
    assert _reached(shop, "src/PX.cbl") == ["OTHER"]


def test_a_changed_copybook_reaches_the_jobs_of_the_programs_copying_it(shop: Path):
    assert _reached(shop, "copy/RECB.cpy") == ["LOADA", "POSTA", "RPTA"]


def test_a_changed_job_reaches_itself_and_what_reads_its_datasets(shop: Path):
    assert _reached(shop, "jcl/RPTA.jcl") == ["LOADA", "POSTA", "RPTA"]
    assert _reached(shop, "jcl/LOADA.jcl") == ["LOADA", "POSTA", "RPTA"]


def test_a_change_no_job_names_reaches_none(shop: Path):
    assert _reached(shop, "src/ORPHAN.cbl") == []
    assert _reached(shop, "README.md") == []
    # A file the change deleted is known by its name alone.
    assert _reached(shop, "src/GONE.cbl") == []


def test_a_change_to_the_run_itself_reaches_every_job(shop: Path):
    (shop / "app" / "inputs").mkdir(parents=True)
    assert _reached(shop, "app.toml") is None
    assert _reached(shop, "app/inputs/EXT.A") is None


def test_names_match_whole_words_only(tmp_path: Path):
    a, b, c = (tmp_path / n for n in ("A.cbl", "B.cbl", "C.cbl"))
    texts = {
        a: "CALL 'PAY'",
        b: "CALL 'PAY-ROLL' COPY PAYX.",
        c: "CALL 'A'.",  # names A, which names PAY
    }
    changed = tmp_path / "PAY.cbl"
    assert reached_members(texts, [changed]) == {a, c}


def test_a_program_is_known_by_its_program_id_too(tmp_path: Path):
    source = tmp_path / "payroll01.cbl"
    job = tmp_path / "J.jcl"
    texts = {source: "PROGRAM-ID. PAYCALC.", job: "//S EXEC PGM=PAYCALC"}
    assert reached_members(texts, [source]) == {source, job}


def test_dataset_closure_takes_every_writer_of_a_shared_dataset():
    jobs = [
        AppJob("A", Path("A"), writes=["D"]),
        AppJob("B", Path("B"), writes=["D"]),  # writes D too: its last writer
        AppJob("C", Path("C"), reads=["D"], writes=["E"], after=["A", "B"]),
        AppJob("UP", Path("UP"), writes=["IN"]),
        AppJob("X", Path("X"), reads=["IN"], writes=["LIB(M)"], after=["UP"]),
        AppJob("Y", Path("Y"), reads=["LIB"], after=["X"]),
        AppJob("Z", Path("Z"), reads=["IN"], writes=["Q"], after=["UP"]),
    ]
    assert dataset_closure(jobs, {"A"}) == {"A", "B", "C"}
    # Down to the reader of the whole library, up to the job feeding X;
    # Z only shares an input nobody reached writes.
    assert dataset_closure(jobs, {"X"}) == {"X", "Y", "UP"}


def test_only_jobs_maps_the_named_members(shop: Path):
    app = map_application(shop, only_jobs=[shop / "jcl" / "POSTA.jcl"])
    assert [job.name for job in app.jobs] == ["POSTA"]
    assert [program.name for program in app.programs] == ["PB"]
    # What LOADA writes is, for this map, a dataset from outside.
    assert [entry.dataset for entry in app.inputs] == ["PROD.A"]


def _stub_runs(monkeypatch) -> list[list[str]]:
    """Stand in for the compile-and-run: record which jobs each run maps."""
    runs: list[list[str]] = []

    def fake_run(app, **kwargs):
        only = kwargs.get("only")
        runs.append([j.name for j in app.jobs if only is None or j.name in only])
        return {"jobs": []}

    monkeypatch.setattr(app_module, "run_application", fake_run)
    return runs


def test_app_diff_runs_only_the_reached_jobs(shop: Path, tmp_path, monkeypatch):
    runs = _stub_runs(monkeypatch)
    (shop / "src" / "PB.cbl").write_text(_program("PB", copy="RECB") + "      *> x\n")
    diff = app_diff(shop, work_dir=tmp_path)
    assert diff.problem is None
    assert runs == [["LOADA", "POSTA", "RPTA"]] * 2  # the base, then the change
    assert diff.order == ["LOADA", "POSTA", "RPTA"] and diff.jobs_total == 4
    text = format_app_diff(diff)
    assert text.startswith("lu mock app diff: No catalogued dataset comes out")
    assert "Ran 3 of 4 jobs at HEAD and with the change to src/PB.cbl" in text
    assert diff.to_dict()["jobs_total"] == 4


def test_app_diff_all_jobs_runs_every_job(shop: Path, tmp_path, monkeypatch):
    runs = _stub_runs(monkeypatch)
    (shop / "src" / "PB.cbl").write_text(_program("PB", copy="RECB") + "      *> x\n")
    diff = app_diff(shop, work_dir=tmp_path, all_jobs=True)
    assert sorted(runs[0]) == ["LOADA", "OTHER", "POSTA", "RPTA"]
    assert "Ran the module at HEAD" in format_app_diff(diff)


def test_app_diff_keeps_the_given_order_among_the_reached_jobs(
    shop: Path, tmp_path, monkeypatch
):
    _stub_runs(monkeypatch)
    (shop / "src" / "PB.cbl").write_text(_program("PB", copy="RECB") + "      *> x\n")
    order = ["OTHER", "RPTA", "LOADA", "POSTA", "RPTA"]
    diff = app_diff(shop, work_dir=tmp_path, order=order)
    assert diff.order == ["RPTA", "LOADA", "POSTA", "RPTA"]


def test_app_diff_runs_nothing_for_a_change_no_job_reaches(
    shop: Path, tmp_path, monkeypatch
):
    runs = _stub_runs(monkeypatch)
    (shop / "src" / "ORPHAN.cbl").write_text(_program("ORPHAN") + "      *> x\n")
    diff = app_diff(shop, work_dir=tmp_path)
    assert runs == [] and diff.unreached and diff.problem is None
    text = format_app_diff(diff)
    assert "No catalogued dataset comes out different" in text
    assert "none of the 4 jobs" in text and "--all-jobs" in text


def test_app_diff_with_an_app_toml_runs_only_the_reached_jobs(
    shop: Path, tmp_path, monkeypatch
):
    from lucille.mock.jobstream.app import write_app_toml

    write_app_toml(map_application(shop), shop / "app.toml")
    _git(shop, "add", ".")
    _git(shop, "commit", "-qm", "mapped")
    runs = _stub_runs(monkeypatch)
    (shop / "src" / "PX.cbl").write_text(_program("PX") + "      *> x\n")
    diff = app_diff(shop, work_dir=tmp_path)
    assert runs == [["OTHER"], ["OTHER"]]
    assert diff.order == ["OTHER"] and diff.jobs_total == 4


def test_the_answer_comes_first_and_a_hook_cuts_the_lists_after_it():
    diff = AppDiff(root=Path("."), base="HEAD", changed_files=["src/A.cbl"])
    diff.order = ["J1"]
    diff.differs = ["PROD.OUT"]
    diff.details = {"PROD.OUT": "differs in job J1"}
    diff.gaps = [f"in both runs: job J{n} step S: gap" for n in range(40)]
    lines = format_app_diff(diff).splitlines()
    assert lines[0] == "lu mock app diff: 1 catalogued dataset comes out different:"
    assert lines[1] == "  PROD.OUT (differs in job J1)"
    assert len(lines) == 44
    short = format_app_diff(diff, list_lines=5).splitlines()
    assert short[:2] == lines[:2]
    assert short[-1] == "  ... and 35 more (lu mock app diff lists them)"


def test_both_runs_read_the_inputs_the_recording_generated(tmp_path: Path):
    from lucille.mock.jobstream.app import AppMap

    base = AppMap(root=tmp_path / "base", name="base")
    new = AppMap(root=tmp_path / "new", name="new")
    made = base.resolve(base.inputs_dir)
    made.mkdir(parents=True)
    (made / "EXT.GEN").write_text("generated\n")
    (made / "EXT.KEPT").write_text("from the base\n")
    wanted = new.resolve(new.inputs_dir)
    wanted.mkdir(parents=True)
    (wanted / "EXT.KEPT").write_text("as the change has it\n")
    _share_generated_inputs(base, new)
    assert (wanted / "EXT.GEN").read_text() == "generated\n"
    assert (wanted / "EXT.KEPT").read_text() == "as the change has it\n"


def test_a_light_map_parses_no_program(shop: Path, monkeypatch):
    import lucille.mock.jobstream.datasets as datasets_module

    def never(*_args, **_kwargs):
        raise AssertionError("a light map parsed a program")

    monkeypatch.setattr(datasets_module, "dd_open_modes", never)
    monkeypatch.setattr(app_module, "_db2_tables", never)
    light = map_application(shop, light=True)
    assert sorted(job.name for job in light.jobs) == ["LOADA", "OTHER", "POSTA", "RPTA"]
    assert light.programs == [] and light.inputs == []
    by_name = {job.name: job for job in light.jobs}
    # Roles by DISP alone: enough to see which jobs share a dataset.
    assert by_name["POSTA"].reads == ["PROD.A"] and by_name["POSTA"].writes == [
        "PROD.B"
    ]
    assert directly_reached(light, [shop / "src" / "PB.cbl"]) == {"POSTA"}


def test_sharing_jobs_is_wider_than_the_closure_whatever_the_roles():
    jobs = [
        AppJob("A", Path("A"), reads=["REF"], writes=["D"]),
        AppJob("B", Path("B"), reads=["D"], writes=["E"]),
        AppJob("C", Path("C"), reads=["REF"], writes=["F"]),  # shares an input only
        AppJob("X", Path("X"), reads=["OWN"], writes=["G"]),
    ]
    assert dataset_closure(jobs, {"A"}) == {"A", "B"}
    assert sharing_jobs(jobs, {"A"}) == {"A", "B", "C"}
    assert sharing_jobs(jobs, {"X"}) == {"X"} and sharing_jobs(jobs, set()) == set()


def test_app_diff_parses_only_the_programs_of_jobs_near_the_change(
    shop: Path, tmp_path, monkeypatch
):
    """The point of the light map: OTHER's program is never parsed for a
    change to PB."""
    import lucille.mock.jobstream.datasets as datasets_module

    _stub_runs(monkeypatch)
    parsed: list[str] = []
    real = datasets_module.dd_open_modes

    def counting(source, copybooks):
        parsed.append(Path(source).stem)
        return real(source, copybooks)

    monkeypatch.setattr(datasets_module, "dd_open_modes", counting)
    (shop / "src" / "PB.cbl").write_text(_program("PB", copy="RECB") + "      *> x\n")
    diff = app_diff(shop, work_dir=tmp_path)
    assert diff.order == ["LOADA", "POSTA", "RPTA"] and diff.jobs_total == 4
    assert "PX" not in parsed and {"PA", "PB", "PC"} <= set(parsed)


def test_app_diff_refuses_an_order_naming_no_job(shop: Path, tmp_path, monkeypatch):
    _stub_runs(monkeypatch)
    (shop / "src" / "PB.cbl").write_text(_program("PB", copy="RECB") + "      *> x\n")
    with pytest.raises(ValueError, match="--order names jobs that are not here: NOPE"):
        app_diff(shop, work_dir=tmp_path, order=["POSTA", "NOPE"])
