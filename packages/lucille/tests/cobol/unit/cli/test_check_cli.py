"""``lu cobol check edits``: what a change reaches, the baseline diff, the
hook mode and the output formats; and ``lu cobol analyze unused``."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli.commands.check import (
    Layout,
    changes_since,
    discover_layout,
    plan_check,
)
from lucille.cobol.cli.parse import main

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

CUSTREC = """       01  CUST-REC.
           05  CUST-ID     PIC 9(6).
           05  CUST-NAME   PIC X(30).
"""

PROG1 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       01  WS-A PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO CUST-ID
           CALL 'SUBPGM' USING WS-A
           PERFORM DONE-PARA
           STOP RUN.
       DONE-PARA.
           DISPLAY 'DONE'.
"""

PROG2 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTIN.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-LINE PIC X(80).
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           MOVE 'A' TO CUST-NAME
           MOVE 1 TO OLD-BROKEN
           STOP RUN.
"""

SUBPGM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A PIC X(10).
       PROCEDURE DIVISION USING LK-A.
       SUB-MAIN.
           GOBACK.
"""

UNUSEDREC = """       01  OLD-REC PIC X(10).
"""

JOB = """//JOB1     JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=PROG2
//CUSTIN   DD DSN=PROD.CUST,DISP=SHR
//STEP2    EXEC NIGHTLY
"""

PROC = """//NIGHTLY  PROC
//S1       EXEC PGM=PROG1
//         PEND
"""


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


@pytest.fixture
def estate(tmp_path: Path) -> Path:
    for folder in ("cpy", "src", "jcl", "proc"):
        (tmp_path / folder).mkdir()
    (tmp_path / "cpy" / "CUSTREC.cpy").write_text(CUSTREC)
    (tmp_path / "cpy" / "UNUSEDREC.cpy").write_text(UNUSEDREC)
    (tmp_path / "src" / "PROG1.cbl").write_text(PROG1)
    (tmp_path / "src" / "PROG2.cbl").write_text(PROG2)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "jcl" / "JOB1.jcl").write_text(JOB)
    (tmp_path / "proc" / "NIGHTLY.prc").write_text(PROC)
    (tmp_path / "notes.txt").write_text("not source\n")
    return tmp_path


@pytest.fixture
def repo(estate: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(estate, "init", "-q", "-b", "main")
    _git(estate, "add", "-A")
    _git(estate, "commit", "-qm", "base")
    monkeypatch.chdir(estate)
    return estate


def _exit_code(*argv: str, stdin: str | None = None) -> int:
    with patch("sys.argv", ["lu cobol", *argv]):
        with patch("sys.stdin", io.StringIO(stdin or "")):
            try:
                main()
            except SystemExit as exc:
                return int(exc.code or 0)
    return 0


# -- layout and planning ------------------------------------------------------


def test_discovery_finds_every_folder(estate: Path) -> None:
    layout = discover_layout(str(estate))
    assert layout.copybook_dirs == [str(estate / "cpy")]
    assert layout.callee_dirs == [str(estate / "src")]
    assert layout.proc_dirs == [str(estate / "jcl"), str(estate / "proc")]
    assert [Path(p).name for p in layout.programs] == [
        "PROG1.cbl",
        "PROG2.cbl",
        "SUBPGM.cbl",
    ]
    assert layout.discovered == ["copybook path", "callee path", "procedure path"]
    assert layout.kind_of(str(estate / "notes.txt")) is None
    assert layout.kind_of(str(estate / "proc" / "NIGHTLY.prc")) == "proc"
    assert layout.kind_of(str(estate / "jcl" / "JOB1.jcl")) == "jcl"
    assert layout.kind_of(str(estate / "cpy" / "CUSTREC.cpy")) == "copybook"


def test_configured_procedure_folder_holds_procedures(estate: Path) -> None:
    (estate / "proc" / "OTHER.jcl").write_text(PROC)
    layout = discover_layout(
        str(estate),
        copybook_paths=[str(estate / "cpy")],
        callee_paths=[str(estate / "src")],
        proc_paths=[str(estate / "proc")],
    )
    assert layout.discovered == []
    assert str(estate / "proc" / "OTHER.jcl") in layout.procs
    assert str(estate / "proc" / "OTHER.jcl") not in layout.jcl


def test_plan_follows_copybooks_callers_jobs_and_procs(estate: Path) -> None:
    layout = discover_layout(str(estate))
    plan = plan_check(layout, [str(estate / "cpy" / "CUSTREC.cpy")])
    assert [Path(p).name for p in plan.programs] == ["PROG1.cbl", "PROG2.cbl"]
    assert plan.reasons[str(estate / "src" / "PROG1.cbl")] == "COPYs CUSTREC"

    plan = plan_check(layout, [str(estate / "src" / "SUBPGM.cbl")])
    assert plan.reasons[str(estate / "src" / "PROG1.cbl")] == "names SUBPGM"
    assert plan.reasons[str(estate / "src" / "SUBPGM.cbl")] == "changed"

    plan = plan_check(layout, [str(estate / "src" / "PROG1.cbl")])
    assert plan.reasons[str(estate / "proc" / "NIGHTLY.prc")] == "runs PROG1"

    plan = plan_check(layout, [str(estate / "proc" / "NIGHTLY.prc")])
    assert plan.reasons[str(estate / "jcl" / "JOB1.jcl")] == "invokes NIGHTLY"

    plan = plan_check(layout, [str(estate / "notes.txt")])
    assert plan.programs == [] and plan.jcl == []


def test_kind_of_unknown_layout() -> None:
    layout = Layout(root="/r", proc_dirs=["/r/proc"])
    assert layout.kind_of("/r/proc/MEMBER") == "proc"
    assert layout.kind_of("/r/x/A.cbl") == "program"


# -- the subcommand -----------------------------------------------------------


@needs_git
def test_no_change_is_quiet(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _exit_code("check", "--format", "text") == 0
    assert capsys.readouterr().out.startswith("nothing to check")


@needs_git
def test_copybook_edit_breaks_a_program_nobody_opened(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "cpy" / "CUSTREC.cpy").write_text(CUSTREC.replace("CUST-NAME", "CUST-NM"))
    assert _exit_code("check", "--format", "text") == 1
    out = capsys.readouterr().out
    # PROG2's old OLD-BROKEN is left out: HEAD already had it.
    assert "src/PROG2.cbl:16: error [undefined-name] CUST-NAME" in out
    assert "OLD-BROKEN" not in out
    assert "1 older finding(s) left out" in out
    assert "checked src/PROG2.cbl: COPYs CUSTREC" in out


@needs_git
def test_all_reports_old_findings_too(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _exit_code("check", "src/PROG2.cbl", "--all", "--format", "json") == 1
    data = json.loads(capsys.readouterr().out)
    assert [f["symbol"] for f in data["findings"]] == ["OLD-BROKEN"]
    assert "baseline" not in data


@needs_git
def test_a_clean_edit_passes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "src" / "PROG1.cbl").write_text(PROG1.replace("'DONE'", "'FINISHED'"))
    assert _exit_code("check", "--format", "json", "--compact") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["findings"] == []
    assert data["baseline"] == "HEAD"
    assert {p["file"] for p in data["checked"]["programs"]} == {"src/PROG1.cbl"}
    assert {p["file"] for p in data["checked"]["jcl"]} == {"proc/NIGHTLY.prc"}


@needs_git
def test_renamed_program_breaks_the_job(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "mv", "src/PROG2.cbl", "src/PROG3.cbl")
    path = repo / "src" / "PROG3.cbl"
    path.write_text(path.read_text().replace("PROGRAM-ID. PROG2", "PROGRAM-ID. PROG3"))
    assert _exit_code("check", "--format", "text") == 1
    out = capsys.readouterr().out
    assert "jcl/JOB1.jcl:2: warning [unknown-program]" in out
    # The moved file's old finding stays old.
    assert "OLD-BROKEN" not in out


@needs_git
def test_deleting_a_suffix_less_program_in_a_copybook_folder_checks_callers(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: a deleted cpy/T1 was taken as a copybook, so the
    # program calling it was never checked
    (repo / "cpy" / "T1").write_text(SUBPGM.replace("SUBPGM", "T1"))
    (repo / "src" / "CALLT1.cbl").write_text(
        PROG1.replace("PROG1", "CALLT1").replace("'SUBPGM'", "'T1'")
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "t1")
    (repo / "cpy" / "T1").unlink()
    _exit_code("check", "--format", "json")
    data = json.loads(capsys.readouterr().out)
    checked = {p["file"] for p in data["checked"]["programs"]}
    assert "src/CALLT1.cbl" in checked
    # the call it broke is new: the baseline still found T1 in cpy/
    assert any(
        f["file"] == "src/CALLT1.cbl" and "T1" in json.dumps(f)
        for f in data["findings"]
    ), data


@needs_git
def test_a_deleted_copybook_with_a_commented_program_id_stays_a_copybook(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: `* PROGRAM-ID. EXAMPLE.` in a deleted cpy/CPYA
    # made it a program, so the program COPYing it was not checked
    (repo / "cpy" / "CPYA").write_text(
        "      * PROGRAM-ID. EXAMPLE.\n       01  CPYA-REC PIC X(4).\n"
    )
    (repo / "src" / "USECPYA.cbl").write_text(
        PROG1.replace("PROG1", "USECPYA").replace("COPY CUSTREC.", "COPY CPYA.")
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "cpya")
    (repo / "cpy" / "CPYA").unlink()
    _exit_code("check", "--format", "json")
    data = json.loads(capsys.readouterr().out)
    checked = {p["file"] for p in data["checked"]["programs"]}
    assert "src/USECPYA.cbl" in checked


@needs_git
def test_new_select_needs_a_dd(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = repo / "src" / "PROG2.cbl"
    path.write_text(PROG2.replace("ASSIGN TO CUSTIN", "ASSIGN TO CUSTIN2"))
    assert _exit_code("check", "--format", "github") == 1
    out = capsys.readouterr().out
    assert "::error file=jcl/JOB1.jcl,line=2,title=check/missing-dd::" in out


@needs_git
def test_since_a_branch(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(repo, "checkout", "-qb", "feature")
    (repo / "cpy" / "CUSTREC.cpy").unlink()
    _git(repo, "commit", "-qam", "drop the copybook")
    assert (
        _exit_code("check", "--since", "main", "--fail-on", "error", "--format", "text")
        == 1
    )
    out = capsys.readouterr().out
    assert "error [missing-copybook] COPY CUSTREC" in out
    assert "new since main" in out


@needs_git
def test_baseline_none_and_fail_on_never(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _exit_code(
            "check",
            "src/PROG2.cbl",
            "--baseline",
            "none",
            "--fail-on",
            "never",
            "--json",
        )
        == 0
    )
    assert "OLD-BROKEN" in capsys.readouterr().out


@needs_git
def test_unknown_ref_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _exit_code("check", "--since", "no-such-ref") == 2
    assert "cannot find where HEAD left" in capsys.readouterr().err


def test_outside_git_needs_files(
    estate: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(estate)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(estate.parent))
    assert _exit_code("check") == 2
    assert "not inside a git work tree" in capsys.readouterr().err
    assert (
        _exit_code("check", "src/PROG2.cbl", "-o", "out.txt", "--format", "text") == 1
    )
    assert "OLD-BROKEN" in (estate / "out.txt").read_text()


# -- hook mode ----------------------------------------------------------------


def _event(path: Path, cwd: Path) -> str:
    return json.dumps(
        {"tool_name": "Edit", "tool_input": {"file_path": str(path)}, "cwd": str(cwd)}
    )


@needs_git
def test_hook_blocks_on_new_breakage(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / "src" / "PROG1.cbl"
    target.write_text(PROG1.replace("       DONE-PARA.\n", "       END-PARA.\n"))
    assert _exit_code("check", "--hook", stdin=_event(target, repo)) == 2
    err = capsys.readouterr().err
    assert err.startswith("lu cobol check edits: this edit broke 1 reference(s)")
    assert "src/PROG1.cbl:11: error [undefined-name] DONE-PARA" in err


@needs_git
def test_hook_names_the_program_a_copybook_reached(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / "cpy" / "CUSTREC.cpy"
    target.write_text(CUSTREC.replace("CUST-ID ", "CUST-NO "))
    assert _exit_code("check", "--hook", stdin=_event(target, repo)) == 2
    assert "(src/PROG1.cbl COPYs CUSTREC)" in capsys.readouterr().err


@needs_git
def test_hook_is_silent_otherwise(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _exit_code("check", "--hook", stdin=_event(repo / "notes.txt", repo)) == 0
    assert (
        _exit_code("check", "--hook", stdin=_event(repo / "src" / "PROG1.cbl", repo))
        == 0
    )
    assert _exit_code("check", "--hook", stdin="not json") == 0
    assert _exit_code("check", "--hook", stdin="[1]") == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


# -- changes_since --------------------------------------------------------------


@needs_git
def test_changes_since_lists_renames_deletions_and_untracked(repo: Path) -> None:
    _git(repo, "mv", "src/PROG1.cbl", "src/PROGA.cbl")
    (repo / "jcl" / "JOB1.jcl").unlink()
    (repo / "src" / "NEW.cbl").write_text(SUBPGM)
    changed, deleted, renamed = changes_since("HEAD", str(repo))
    assert "src/PROGA.cbl" in changed and "src/NEW.cbl" in changed
    assert set(deleted) == {"src/PROG1.cbl", "jcl/JOB1.jcl"}
    assert renamed == {"src/PROG1.cbl": "src/PROGA.cbl"}


# -- unused -------------------------------------------------------------------


def test_unused_copybooks_and_programs(
    estate: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (estate / "src" / "PROG2.cbl").write_text(
        PROG2.replace("MOVE 1 TO OLD-BROKEN\n", "")
    )
    monkeypatch.chdir(estate)
    code = _exit_code(
        "unused", "src", "--copybook-path", "cpy", "--jcl", "jcl", "--proc-path", "proc"
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert [c["member"] for c in data["unused_copybooks"]] == ["UNUSEDREC"]
    # PROG2 runs in JOB1, PROG1 in the NIGHTLY procedure, SUBPGM is called.
    assert data["uncalled_programs"] == []
    assert {e["program_id"] for e in data["jcl_entry_points"]} == {"PROG1", "PROG2"}
    assert data["summary"]["jcl_files"] == 1


def test_unused_without_jcl_says_so(
    estate: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (estate / "src" / "PROG2.cbl").write_text(
        PROG2.replace("MOVE 1 TO OLD-BROKEN\n", "")
    )
    monkeypatch.chdir(estate)
    assert _exit_code("unused", "src", "--format", "text") == 0
    out = capsys.readouterr().out
    assert "2 of 3 program(s) have no caller among these files:" in out
    assert "no JCL given" in out
    assert "no copybook path given" in out


@pytest.mark.parametrize("flag", ["--since", "--baseline"])
def test_an_option_like_revision_is_a_usage_error(
    estate: Path, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # #25: git would read "--output=FILE" as an option and write the file.
    assert _exit_code("check", f"{flag}=--output=pwned.txt") == 2
    assert "not a git revision" in capsys.readouterr().err
    assert not (estate / "pwned.txt").exists()


def test_merge_base_and_tree_listing_refuse_an_option(estate: Path) -> None:
    from lucille.cobol.cli.commands.check import CheckError, merge_base, tree_listing

    for call in (merge_base, tree_listing):
        with pytest.raises(CheckError, match="not a git revision"):
            call("--output=x", str(estate))


@needs_git
def test_hook_rerun_line_quotes_a_path_with_a_space(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bug hunt 2026-12-09 (mcp #10): the Rerun line is a command to paste."""
    folder = repo / "new dir"
    folder.mkdir()
    target = folder / "PROG1.cbl"
    target.write_text(PROG1.replace("       DONE-PARA.\n", "       END-PARA.\n"))
    assert _exit_code("check", "--hook", stdin=_event(target, repo)) == 2
    err = capsys.readouterr().err
    assert "Rerun: lu cobol check edits 'new dir/PROG1.cbl'" in err


def test_a_form_feed_does_not_split_a_comment_record() -> None:
    # CodeRabbit on PR 154: splitlines() split `* note<FF> PROGRAM-ID. X.`
    from lucille.cobol.cli.commands.check import program_ids

    assert program_ids("      * note\f PROGRAM-ID. EXAMPLE.\n") == set()
    assert program_ids("       PROGRAM-ID. REAL.\n") == {"REAL"}


def test_a_literal_declares_no_program_id() -> None:
    # CodeRabbit on PR 154: `VALUE 'PROGRAM-ID. EXAMPLE'` made a copybook a
    # program
    from lucille.cobol.cli.commands.check import program_ids

    assert program_ids("       05 X PIC X(30) VALUE 'PROGRAM-ID. EXAMPLE'.\n") == set()
    assert program_ids('       05 X PIC X(30) VALUE "PROGRAM-ID. EXAMPLE".\n') == set()
    assert program_ids("       PROGRAM-ID. 'REAL'.\n") == {"REAL"}


@needs_git
def test_a_deleted_copybook_with_a_program_id_literal_stays_a_copybook(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "cpy" / "CPYB").write_text(
        "       01  CPYB-REC.\n"
        "           05 CPYB-X PIC X(30) VALUE 'PROGRAM-ID. EXAMPLE'.\n"
    )
    (repo / "src" / "USECPYB.cbl").write_text(
        PROG1.replace("PROG1", "USECPYB").replace("COPY CUSTREC.", "COPY CPYB.")
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "cpyb")
    (repo / "cpy" / "CPYB").unlink()
    _exit_code("check", "--format", "json")
    data = json.loads(capsys.readouterr().out)
    checked = {p["file"] for p in data["checked"]["programs"]}
    assert "src/USECPYB.cbl" in checked


def test_a_job_beside_discovered_copybooks_stays_a_job(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: a .jcl in a folder a copybook was found in was
    # filed as a copybook, so an edit to it was never checked
    folder = tmp_path / "mixed"
    folder.mkdir()
    (folder / "CUSTREC").write_text("       01  CUST-REC PIC X(4).\n")
    (folder / "JOB1.jcl").write_text("//JOB1 JOB 1\n//S1 EXEC PGM=PROG1\n")
    layout = discover_layout(str(tmp_path))
    assert layout.copybook_dirs == [str(folder)]
    assert layout.kind_of(str(folder / "JOB1.jcl")) == "jcl"
    plan = plan_check(layout, [str(folder / "JOB1.jcl")])
    assert plan.jcl == [str(folder / "JOB1.jcl")]


def _drop_program_id(repo: Path) -> Path:
    (repo / "src" / "T1").write_text(SUBPGM.replace("SUBPGM", "T1"))
    (repo / "src" / "CALLT1.cbl").write_text(
        PROG1.replace("PROG1", "CALLT1").replace("'SUBPGM'", "'T1'")
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "t1")
    target = repo / "src" / "T1"
    target.write_text("      * no longer a program\n")
    return target


@needs_git
def test_an_edit_that_drops_a_suffix_less_program_id_checks_callers(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: src/T1 edited out of its PROGRAM-ID was filed as
    # nothing, so the program calling T1 was never checked
    _drop_program_id(repo)
    _exit_code("check", "--format", "json")
    data = json.loads(capsys.readouterr().out)
    checked = {p["file"] for p in data["checked"]["programs"]}
    assert "src/CALLT1.cbl" in checked


@needs_git
def test_the_hook_sees_a_suffix_less_program_lose_its_program_id(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # the hook used to stay silent: nothing filed the edited src/T1
    target = _drop_program_id(repo)
    assert _exit_code("check", "--hook", stdin=_event(target, repo)) == 2
    assert "src/T1" in capsys.readouterr().err
