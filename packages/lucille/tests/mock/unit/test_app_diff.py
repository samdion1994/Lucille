"""`lu mock app diff` helpers and the hook's decision to stay silent; the
end-to-end runs are in tests/integration/test_app_diff.py."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from lucille.mock.jobstream.app_diff import (
    AppDiff,
    asks_about_datasets,
    changed_sources,
    dataset_base_name,
    differing_datasets,
    format_app_diff,
    job_members,
    order_from_text,
    report_gaps,
    restored_datasets,
)

JOBS = {"LOADA", "LOADB", "POST", "REPORT"}


def test_order_is_the_longest_list_of_jobs_the_question_names():
    text = (
        "Its nightly batch runs these jobs in this order: LOADA, LOADB, POST, "
        "LOADA, REPORT. In src/X.cbl, POST, REPORT and LOADB were changed."
    )
    assert order_from_text(text, JOBS) == ["LOADA", "LOADB", "POST", "LOADA", "REPORT"]


def test_a_list_with_a_name_that_is_no_job_is_not_an_order():
    assert order_from_text("run LOADA, LOADB, NIGHTLY, POST", JOBS) == []
    assert order_from_text("run LOADA, POST", JOBS) == []  # two names: too short
    assert order_from_text("run loada, loadb, post", JOBS) == []  # prose case


def test_and_or_then_may_join_the_last_names():
    assert order_from_text("LOADA, LOADB, then POST", JOBS) == [
        "LOADA",
        "LOADB",
        "POST",
    ]


def test_gdg_generations_are_named_by_their_base():
    assert dataset_base_name("PROD.DALYREJS(+1)") == "PROD.DALYREJS"
    assert dataset_base_name("PROD.KS") == "PROD.KS"


def test_differing_datasets_and_gaps_come_from_the_compare_report():
    report = {
        "jobs": [
            {
                "name": "POST",
                "datasets": [
                    {"name": "PROD.KS", "status": "matches"},
                    {"name": "PROD.REJ(+1)", "status": "differs", "detail": "x" * 300},
                ],
                "steps": [{"name": "S1", "program": "IDCAMS", "status": "ran"}],
            },
            {
                "name": "REPORT",
                "datasets": [{"name": "PROD.RPT", "status": "missing"}],
                "steps": [
                    {"name": "S2", "program": "RPT", "status": "gap", "detail": "why"}
                ],
            },
        ]
    }
    names, details = differing_datasets(report)
    assert names == ["PROD.REJ", "PROD.RPT"]
    assert details["PROD.REJ"].startswith("differs in job POST: xxx")
    assert len(details["PROD.REJ"]) < 140
    assert report_gaps(report) == ["job REPORT step S2 RPT: gap -- why"]


def _job(name: str, **statuses: str) -> dict:
    return {
        "name": name,
        "datasets": [
            {"name": n.replace("_", "."), "status": s} for n, s in statuses.items()
        ],
    }


def test_the_last_job_that_writes_a_dataset_decides():
    """CardDemo's cycdebit: POSTTRAN leaves the account file different and
    INTCALC writes it back as it was, so the run does not change it."""
    report = {
        "jobs": [
            _job("POSTTRAN", PROD_ACCT="differs", PROD_TRAN="differs"),
            _job("INTCALC", PROD_ACCT="matches", PROD_SYSTRAN="matches"),
        ]
    }
    names, details = differing_datasets(report)
    assert names == ["PROD.TRAN"]
    assert "PROD.ACCT" not in details
    assert restored_datasets(report) == {
        "PROD.ACCT": "differs after job POSTTRAN, the same after job INTCALC"
    }


def test_a_dataset_a_later_job_changes_again_still_differs():
    report = {
        "jobs": [
            _job("A", PROD_KS="differs"),
            _job("B", PROD_KS="matches"),
            _job("C", PROD_KS="missing"),
        ]
    }
    names, details = differing_datasets(report)
    assert names == ["PROD.KS"]
    assert details["PROD.KS"] == "missing in job C"
    assert restored_datasets(report) == {}


def test_a_gdg_generation_that_differs_is_not_undone_by_a_later_one():
    """Each (+1) is a dataset of its own: the second job's generation
    matching says nothing about the first job's."""
    report = {
        "jobs": [
            {"name": "BKP", "datasets": [{"name": "PROD.BK(+1)", "status": "differs"}]},
            {
                "name": "BKP.2",
                "datasets": [{"name": "PROD.BK(+1)", "status": "matches"}],
            },
        ]
    }
    names, details = differing_datasets(report)
    assert names == ["PROD.BK"]
    assert details["PROD.BK"] == "differs in job BKP"
    assert restored_datasets(report) == {}


def test_the_text_names_restored_datasets_apart_from_the_answer():
    diff = AppDiff(root=Path("."), base="HEAD", changed_files=["src/A.cbl"])
    diff.order = ["POSTTRAN", "INTCALC"]
    diff.restored = {
        "PROD.ACCT": "differs after job POSTTRAN, the same after job INTCALC"
    }
    text = format_app_diff(diff)
    assert "No catalogued dataset comes out different." in text
    assert "Not in that list" in text
    assert (
        "  PROD.ACCT (differs after job POSTTRAN, the same after job INTCALC)" in text
    )
    assert diff.to_dict()["restored"] == diff.restored


def test_question_and_change_filters():
    assert asks_about_datasets("which datasets come out different?")
    assert asks_about_datasets("Which DSNs change")
    assert not asks_about_datasets("what does this paragraph do?")
    assert changed_sources(["src/A.cbl", "README.md", "jcl/J.JCL", "c/X.cpy"]) == [
        "src/A.cbl",
        "jcl/J.JCL",
        "c/X.cpy",
    ]


def test_job_members_are_the_files_with_a_job_card(tmp_path: Path):
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "post.jcl").write_text("//POST JOB (1),'X'\n//S1 EXEC PGM=A\n")
    (tmp_path / "jcl" / "PROC1.prc").write_text("//PROC1 PROC\n//S EXEC PGM=B\n")
    (tmp_path / "notes.txt").write_text("// JOB nothing\n")
    assert job_members(tmp_path) == {"POST"}


def _hook(monkeypatch, capsys, event: dict) -> str:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert main(["app", "diff", "--hook"]) == 0
    return capsys.readouterr().out


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl" / "POST.jcl").write_text("//POST JOB (1),'X'\n//S1 EXEC PGM=A\n")
    (tmp_path / "src" / "A.cbl").write_text("       IDENTIFICATION DIVISION.\n")
    for argv in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", *argv], cwd=tmp_path, check=True)
    return tmp_path


def test_hook_is_silent_when_nothing_changed(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    prompt = "Which datasets come out different?"
    assert _hook(monkeypatch, capsys, {"prompt": prompt, "cwd": str(root)}) == ""


def test_hook_is_silent_for_a_question_about_no_dataset(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    (root / "src" / "A.cbl").write_text("       IDENTIFICATION DIVISION.\n*> x\n")
    prompt = "What does paragraph 1000-MAIN do?"
    assert _hook(monkeypatch, capsys, {"prompt": prompt, "cwd": str(root)}) == ""


def test_hook_is_silent_outside_git_and_when_turned_off(tmp_path, monkeypatch, capsys):
    prompt = "Which datasets come out different?"
    assert _hook(monkeypatch, capsys, {"prompt": prompt, "cwd": str(tmp_path)}) == ""
    (tmp_path / "r").mkdir()
    root = _repo(tmp_path / "r")
    (root / "src" / "A.cbl").write_text("changed\n")
    monkeypatch.setenv("LUCILLE_MOCK_APP_DIFF_HOOK", "off")
    assert _hook(monkeypatch, capsys, {"prompt": prompt, "cwd": str(root)}) == ""


def _git_in(cwd: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        cwd=cwd,
        check=True,
    )


def test_restore_base_removes_a_file_the_change_added(tmp_path: Path):
    """#91: a staged rename .cob -> .cbl left the edited .cbl in base/."""
    from lucille.mock.jobstream.app_diff import restore_base

    work = tmp_path / "work"
    work.mkdir()
    (work / "PROG.cob").write_text("old\n")
    _git_in(work, "init", "-q")
    _git_in(work, "add", ".")
    _git_in(work, "commit", "-qm", "base")
    _git_in(work, "mv", "PROG.cob", "PROG.cbl")
    (work / "PROG.cbl").write_text("new\n")
    (work / "app.toml").write_text("[app]\n")
    (work / "inputs").mkdir()
    (work / "inputs" / "IN.DAT").write_text("x\n")
    _git_in(work, "add", "-A")  # app.toml and the inputs are staged too
    (work / "UNTRACKED.txt").write_text("u\n")

    base = tmp_path / "base"
    shutil.copytree(work, base, symlinks=True)
    assert restore_base(base, "HEAD", [base / "app.toml", base / "inputs"]) is None
    assert not (base / "PROG.cbl").exists()
    assert (base / "PROG.cob").read_text() == "old\n"
    assert (base / "app.toml").read_text() == "[app]\n"
    assert (base / "inputs" / "IN.DAT").read_text() == "x\n"
    assert (base / "UNTRACKED.txt").exists()
    # The work tree itself is untouched.
    assert (work / "PROG.cbl").read_text() == "new\n"


def test_restore_base_keeps_inputs_added_to_a_tracked_folder(tmp_path: Path):
    from lucille.mock.jobstream.app_diff import restore_base

    work = tmp_path / "work"
    (work / "inputs").mkdir(parents=True)
    (work / "inputs" / "OLD.DAT").write_text("old\n")
    _git_in(work, "init", "-q")
    _git_in(work, "add", ".")
    _git_in(work, "commit", "-qm", "base")
    (work / "inputs" / "NEW.DAT").write_text("new\n")
    _git_in(work, "add", "-A")
    base = tmp_path / "base"
    shutil.copytree(work, base, symlinks=True)
    assert restore_base(base, "HEAD", [base / "inputs"]) is None
    assert (base / "inputs" / "NEW.DAT").read_text() == "new\n"
    assert (base / "inputs" / "OLD.DAT").read_text() == "old\n"


def test_restore_base_leaves_a_worktrees_real_index_alone(tmp_path: Path):
    """In a `git worktree` checkout the copied .git file points at the
    user's gitdir: the base checkout must not unstage their files."""
    from lucille.mock.jobstream.app_diff import restore_base

    main_repo = tmp_path / "main"
    main_repo.mkdir()
    (main_repo / "A.cbl").write_text("a\n")
    _git_in(main_repo, "init", "-q")
    _git_in(main_repo, "add", ".")
    _git_in(main_repo, "commit", "-qm", "base")
    work = tmp_path / "wt"
    _git_in(main_repo, "worktree", "add", "-q", "--detach", str(work))
    (work / "NEW.cbl").write_text("n\n")
    _git_in(work, "add", "NEW.cbl")
    base = tmp_path / "base"
    shutil.copytree(work, base, symlinks=True)
    assert restore_base(base, "HEAD", []) is None
    assert not (base / "NEW.cbl").exists()
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=work,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert staged == ["NEW.cbl"]


def test_restore_base_reports_a_bad_revision(tmp_path: Path):
    from lucille.mock.jobstream.app_diff import restore_base

    root = _repo(tmp_path)
    problem = restore_base(root, "no-such-rev", [])
    assert problem is not None and problem.startswith("git checkout no-such-rev failed")


def test_app_diff_base_run_does_not_see_an_added_program(tmp_path, monkeypatch):
    """#91 end to end, up to the base run: the program the change adds is not
    in the tree the base is recorded from, while app.toml and inputs are."""
    import lucille.mock.jobstream.app as app_module
    from lucille.mock.jobstream.app_diff import app_diff

    (tmp_path / "repo").mkdir()
    (tmp_path / "scratch").mkdir()
    root = _repo(tmp_path / "repo")
    (root / "app.toml").write_text(
        '[app]\njcl = ["jcl"]\nsrc = ["src"]\ninputs = "inputs"\n'
        '[[job]]\nname = "POST"\njcl = "jcl/POST.jcl"\n'
    )
    (root / "inputs").mkdir()
    (root / "inputs" / "IN.DAT").write_text("x\n")
    (root / "src" / "NEW.cbl").write_text("       IDENTIFICATION DIVISION.\n")
    _git_in(root, "add", "-A")

    seen: dict[str, bool] = {}

    class Stop(Exception):
        pass

    def fake_run(app, **kwargs):
        seen["new_program"] = (app.root / "src" / "NEW.cbl").exists()
        seen["old_program"] = (app.root / "src" / "A.cbl").exists()
        seen["inputs"] = (app.root / "inputs" / "IN.DAT").exists()
        raise Stop

    monkeypatch.setattr(app_module, "run_application", fake_run)
    with pytest.raises(Stop):
        app_diff(root, work_dir=tmp_path / "scratch")
    assert seen == {"new_program": False, "old_program": True, "inputs": True}


def test_hook_out_of_time_names_the_command_to_run(tmp_path, monkeypatch, capsys):
    """A run that outlasts the budget: the hook says so, with the command,
    instead of holding the prompt (the timer thread ends the process; here
    it is called directly)."""
    import os

    from lucille.core import hook_budget
    from lucille.mock.cli.commands import app as app_command

    root = _repo(tmp_path)
    (root / "jcl" / "LOAD.jcl").write_text("//LOAD JOB (1),'X'\n//S1 EXEC PGM=A\n")
    (root / "jcl" / "RPT.jcl").write_text("//RPT JOB (1),'X'\n//S1 EXEC PGM=A\n")
    (root / "src" / "A.cbl").write_text("       IDENTIFICATION DIVISION.\n*> x\n")
    started: list[Path] = []

    def slow_app_diff(*_args, **kwargs):
        # The scratch folder is the hook's own: the cleanup removes it.
        assert kwargs["work_dir"].is_dir()
        started.append(kwargs["work_dir"])
        raise RuntimeError("still running")

    expired: list[str] = []
    real_start = hook_budget.HookBudget.start

    def start(self, on_expire):
        monkeypatch.setattr(os, "_exit", lambda code: expired.append(f"exit {code}"))
        self._expire(on_expire)
        self._done = False
        real_start(self, lambda: None)

    monkeypatch.setattr(hook_budget.HookBudget, "start", start)
    monkeypatch.setattr("lucille.mock.jobstream.app_diff.app_diff", slow_app_diff)
    monkeypatch.setenv("LUCILLE_HOOK_BUDGET", "7")
    prompt = "The batch runs LOAD, POST, RPT. Which datasets come out different?"
    out = _hook(monkeypatch, capsys, {"prompt": prompt, "cwd": str(root)})
    text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert text.startswith("lu mock app diff: not finished after 7 s")
    assert "`lu mock app diff --order LOAD,POST,RPT`" in text
    assert expired == ["exit 0"]
    assert app_command._out_of_time(120, []).count("`lu mock app diff`") == 1


def test_hook_preamble_says_which_jobs_ran():
    from lucille.mock.cli.commands.app import HOOK_PREAMBLE

    assert "every job the uncommitted change can reach" in HOOK_PREAMBLE
    assert "already completed the full-checkout check" in HOOK_PREAMBLE
    assert "must NOT be reported as changed" in HOOK_PREAMBLE
    for cmd in ("change-scope", "copybook-impact", "reach", "mock app diff"):
        assert cmd in HOOK_PREAMBLE


def test_hook_preamble_withholds_rerun_ban_on_gaps_and_warns_on_generated_inputs():
    from lucille.mock.cli.commands.app import (
        HOOK_GENERATED_INPUTS_PREAMBLE,
        HOOK_PREAMBLE,
        _hook_preamble,
    )

    assert _hook_preamble("lu mock app diff: ok\nSteps that did not run:\n  x") == ""
    assert _hook_preamble("lu mock app diff: ..., so no job was run.") == ""
    gen_preamble = _hook_preamble(
        "lu mock app diff: ok\nGenerated placeholder input data (no input file existed): A.IN"
    )
    assert gen_preamble == HOOK_GENERATED_INPUTS_PREAMBLE
    assert "own input data" not in gen_preamble
    assert (
        _hook_preamble("lu mock app diff: No catalogued dataset comes out different.")
        == HOOK_PREAMBLE
    )


def test_copytree_linked_copies_configured_subtrees(tmp_path: Path):
    from lucille.mock.jobstream.app_diff import _copytree_linked

    src = tmp_path / "src"
    fixtures = src / "fixtures"
    fixtures.mkdir(parents=True)
    acct = fixtures / "ACCT.IN"
    acct.write_text("1234\n")
    dst = tmp_path / "dst"
    _copytree_linked(src, dst, copy_subtrees=(fixtures,))
    copied = dst / "fixtures" / "ACCT.IN"
    assert copied.read_text() == "1234\n"
    assert acct.stat().st_ino != copied.stat().st_ino
