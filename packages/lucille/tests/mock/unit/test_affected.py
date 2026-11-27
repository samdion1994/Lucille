"""`lucille mock affected`'s Docker-free half: which suites depend on a
changed file, hook events, git changes and the HEAD baseline tree."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from lucille.mock.project.affected import (
    affected_suites,
    baseline_tree,
    git_changed_files,
    hook_event_files,
    is_watched,
    real_program_paths,
    suite_dependencies,
)
from lucille.mock.project.discovery import project_layout

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY {copybook}.
       PROCEDURE DIVISION.
           MOVE 1 TO WS-A.
           GOBACK.
"""
COPYBOOK = "       01 WS-A PIC 9.\n"
SUITE = 'TESTSUITE "{name}"\nTESTCASE "one"\n    EXPECT WS-A TO BE 1\n'


def _project(root: Path) -> Path:
    (root / "copybooks").mkdir(parents=True)
    (root / "copybooks" / "SHARED.cpy").write_text(COPYBOOK)
    (root / "copybooks" / "ONLYB.cpy").write_text("       01 WS-B PIC 9.\n")
    (root / "PROGA.cbl").write_text(PROGRAM.format(name="PROGA", copybook="SHARED"))
    (root / "PROGB.cbl").write_text(
        PROGRAM.format(name="PROGB", copybook="SHARED").replace(
            "       COPY SHARED.\n", "       COPY SHARED.\n       COPY ONLYB.\n"
        )
    )
    (root / "PROGC.cbl").write_text(PROGRAM.format(name="PROGC", copybook="SHARED"))
    (root / "PROGA.cut").write_text(SUITE.format(name="A"))
    (root / "PROGB.cut").write_text(SUITE.format(name="B"))
    return root


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _names(found) -> list[str]:
    return [d.cut.name for d in found.suites]


def test_watched_extensions():
    assert is_watched("A.cbl") and is_watched("x/B.CPY") and is_watched("S.cut")
    assert not is_watched("README.md") and not is_watched("job.jcl")


def test_dependencies_hold_cut_program_and_copybooks(tmp_path):
    root = _project(tmp_path)
    deps = suite_dependencies(root / "PROGB.cut", root / "PROGB.cbl", [])
    names = sorted(p.name for p in deps.files)
    assert names == ["ONLYB.cpy", "PROGB.cbl", "PROGB.cut", "SHARED.cpy"]


def test_shared_copybook_affects_every_suite_that_copies_it(tmp_path):
    root = _project(tmp_path)
    layout = project_layout(start_dir=root)
    found = affected_suites([root / "copybooks" / "SHARED.cpy"], layout)
    assert _names(found) == ["PROGA.cut", "PROGB.cut"]
    found = affected_suites([root / "copybooks" / "ONLYB.cpy"], layout)
    assert _names(found) == ["PROGB.cut"]


def test_program_without_suite_is_reported_uncovered(tmp_path):
    root = _project(tmp_path)
    layout = project_layout(start_dir=root)
    found = affected_suites([root / "PROGC.cbl"], layout)
    assert found.suites == []
    assert [p.name for p in found.uncovered_programs] == ["PROGC.cbl"]
    # a copybook nobody tests is not a "program without a suite"
    (root / "copybooks" / "LONELY.cpy").write_text(COPYBOOK)
    found = affected_suites([root / "copybooks" / "LONELY.cpy"], layout)
    assert found.suites == [] and found.uncovered_programs == []


def test_use_real_call_program_is_a_dependency(tmp_path):
    root = _project(tmp_path)
    (root / "PROGA.cut").write_text(
        'TESTSUITE "A"\nTESTCASE "one"\n    USE REAL CALL "PROGC" FROM "PROGC.cbl"\n'
        "    EXPECT WS-A TO BE 1\n"
    )
    assert real_program_paths(root / "PROGA.cut") == [(root / "PROGC.cbl").resolve()]
    layout = project_layout(start_dir=root)
    found = affected_suites([root / "PROGC.cbl"], layout)
    assert _names(found) == ["PROGA.cut"]
    assert found.uncovered_programs == []


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"tool_input": {"file_path": "/abs/P.cbl"}}, ["/abs/P.cbl"]),
        ({"tool_input": {"file_path": "P.cbl"}, "cwd": "/w"}, ["/w/P.cbl"]),
        ({"tool_input": {"command": "ls"}}, []),
        ([], []),
    ],
)
def test_hook_event_files(event, expected):
    assert [p.as_posix() for p in hook_event_files(json.dumps(event))] == expected


def test_hook_event_files_tolerates_garbage():
    assert hook_event_files("not json") == []
    assert hook_event_files("") == []


def test_git_changed_files_and_baseline_tree(tmp_path):
    root = _project(tmp_path / "repo")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    assert git_changed_files(root) == []

    (root / "copybooks" / "SHARED.cpy").write_text("       01 WS-A PIC 99.\n")
    (root / "NEW.cut").write_text(SUITE.format(name="N"))
    (root / "notes.txt").write_text("x")
    changed = sorted(p.name for p in git_changed_files(root))
    assert changed == ["NEW.cut", "SHARED.cpy"]

    layout = project_layout(start_dir=root)
    deps = suite_dependencies(root / "PROGA.cut", root / "PROGA.cbl", [])
    dest = tmp_path / "base"
    cut, program = baseline_tree(deps, layout, dest)
    assert cut == dest / "PROGA.cut" and program == dest / "PROGA.cbl"
    # the baseline holds HEAD's copybook, not the edited one
    assert (dest / "copybooks" / "SHARED.cpy").read_text() == COPYBOOK


def test_git_changed_files_outside_git(tmp_path):
    assert git_changed_files(tmp_path) is None


def test_baseline_tree_outside_git(tmp_path):
    root = _project(tmp_path)
    deps = suite_dependencies(root / "PROGA.cut", root / "PROGA.cbl", [])
    assert baseline_tree(deps, project_layout(start_dir=root), tmp_path / "b") is None


def test_cli_list_json(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    assert main(["affected", "copybooks/SHARED.cpy", "--list", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [s["cut"] for s in doc["suites"]] == ["PROGA.cut", "PROGB.cut"]


def test_cli_max_suites_limits_the_list(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    main(["affected", "copybooks/SHARED.cpy", "--list", "--json", "--max-suites", "1"])
    doc = json.loads(capsys.readouterr().out)
    assert [s["cut"] for s in doc["suites"]] == ["PROGA.cut"]
    assert doc["notRun"] == ["PROGB.cut"]


def test_cli_hook_ignores_other_files(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    event = json.dumps({"tool_input": {"file_path": str(root / "README.md")}})
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(event))
    assert main(["affected", "--hook"]) == 0
    assert capsys.readouterr().out == ""


def test_cli_hook_uncovered_program_gets_a_hint(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    event = json.dumps({"tool_input": {"file_path": str(root / "PROGC.cbl")}})
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(event))
    assert main(["affected", "--hook"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "lucille mock init" in out["hookSpecificOutput"]["additionalContext"]


def test_cli_outside_git_without_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["affected"]) == 1
    assert "not a git work tree" in capsys.readouterr().err


def test_cli_hook_never_blocks_on_its_own_crash(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.chdir(root)

    def boom(*_a, **_k):
        raise RuntimeError("bug")

    monkeypatch.setattr("lucille.mock.project.affected.affected_suites", boom)
    event = json.dumps({"tool_input": {"file_path": str(root / "PROGA.cbl")}})
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(event))
    assert main(["affected", "--hook"]) == 1
    assert "RuntimeError: bug" in capsys.readouterr().err


def test_plugin_hooks_file_runs_affected():
    from lucille.mock.project.skills import PLUGIN_HOOKS_ROOT

    hooks = json.loads((PLUGIN_HOOKS_ROOT / "hooks.json").read_text())
    (entry,) = hooks["hooks"]["PostToolUse"]
    assert "Edit" in entry["matcher"] and "Bash" in entry["matcher"]
    assert "lucille mock affected --hook" in entry["hooks"][0]["command"]


def test_hook_event_is_shell():
    from lucille.mock.project.affected import hook_event_is_shell

    assert hook_event_is_shell(json.dumps({"tool_name": "Bash", "tool_input": {}}))
    assert hook_event_is_shell(json.dumps({"tool_input": {"command": "sed -i x"}}))
    assert not hook_event_is_shell(json.dumps({"tool_input": {"file_path": "A.cbl"}}))
    assert not hook_event_is_shell("garbage")


def test_shell_hook_runs_once_per_set_of_changes(tmp_path, monkeypatch):
    import io

    from lucille.mock.cli.commands.affected import _hook_changed_files

    root = _project(tmp_path / "repo")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    bash = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})

    def hook(event: str) -> list[str]:
        monkeypatch.setattr("sys.stdin", io.StringIO(event))
        return sorted(p.name for p in _hook_changed_files(root))

    assert hook(bash) == []  # nothing changed
    (root / "copybooks" / "SHARED.cpy").write_text("       01 WS-A PIC 99.\n")
    assert hook(bash) == ["SHARED.cpy"]
    assert hook(bash) == []  # same changes: not run again
    (root / "PROGA.cbl").write_text((root / "PROGA.cbl").read_text() + "      *\n")
    assert hook(bash) == ["PROGA.cbl", "SHARED.cpy"]
    edit = json.dumps({"tool_input": {"file_path": str(root / "PROGA.cbl")}})
    assert hook(edit) == []  # an edit event for changes already checked
    (root / "PROGA.cbl").write_text((root / "PROGA.cbl").read_text() + "      *\n")
    assert hook(edit) == ["PROGA.cbl"]  # an edit runs its own file's suites


def test_shell_hook_outside_git_does_nothing(tmp_path, monkeypatch):
    import io

    from lucille.mock.cli.commands.affected import _hook_changed_files

    root = _project(tmp_path)
    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {}}))
    )
    assert _hook_changed_files(root) == []


def test_deleted_or_renamed_copybook_affects_its_suites(tmp_path):
    """#507: a copybook removed (or renamed) breaks every suite that COPYs it."""
    root = _project(tmp_path / "repo")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    (root / "copybooks" / "ONLYB.cpy").unlink()
    changed = git_changed_files(root)
    assert [p.name for p in changed] == ["ONLYB.cpy"]
    layout = project_layout(start_dir=root)
    assert _names(affected_suites(changed, layout)) == ["PROGB.cut"]
    _git(root, "checkout", "-q", "--", ".")
    _git(root, "mv", "copybooks/SHARED.cpy", "copybooks/SHARED2.cpy")
    changed = git_changed_files(root)
    assert sorted(p.name for p in changed) == ["SHARED.cpy", "SHARED2.cpy"]
    assert _names(affected_suites(changed, layout)) == ["PROGA.cut", "PROGB.cut"]


def _committed_project(tmp_path: Path) -> Path:
    root = _project(tmp_path / "repo")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    (root / "copybooks" / "SHARED.cpy").write_text("       01 WS-A PIC X.\n")
    return root


def test_rebase_paths_moves_paths_under_the_root(tmp_path, monkeypatch):
    from lucille.mock.project.affected import rebase_paths

    root = tmp_path / "repo"
    (root / "cpy").mkdir(parents=True)
    (root / "sub").mkdir()
    dest = tmp_path / "base"
    # A relative path is the suite's, which runs in the root, wherever the
    # command was started from.
    monkeypatch.chdir(root / "sub")
    assert rebase_paths([str(root / "cpy"), "cpy"], root, dest) == [
        str(dest / "cpy"),
        str(dest / "cpy"),
    ]
    # A shared library outside the root is kept: the change cannot touch it.
    outside = (tmp_path / "elsewhere").resolve()
    assert rebase_paths([str(outside)], root, dest) == [str(outside)]
    assert rebase_paths([], root, dest) == []


def test_baseline_run_reads_heads_copybook_through_an_absolute_path(
    tmp_path, monkeypatch
):
    """#82: an absolute --copybook-path into the work tree made the "HEAD"
    run compile the edited copybook, hiding the regression."""
    from lucille.cobol.api import expand_copybooks
    from lucille.mock.cli.commands import affected as command
    from lucille.mock.project.discovery import effective_copybook_paths

    root = _committed_project(tmp_path)
    explicit = [str(root / "copybooks")]
    deps = suite_dependencies(root / "PROGA.cut", root / "PROGA.cbl", explicit)
    calls = []

    def fake_run(cut, program, cwd, timeout, paths, config=None):
        calls.append((program, paths, config))
        return command.SuiteRun(cut=cut, program=program)

    monkeypatch.setattr(command, "_run_suite", fake_run)
    args = type("Args", (), {"timeout": 5})()
    dest = tmp_path / "base"
    dest.mkdir()
    layout = project_layout(start_dir=root)
    assert command._baseline_run(deps, layout, dest, args, explicit) is not None
    program, paths, _config = calls[0]
    assert paths == [str(dest / "copybooks")]
    search = effective_copybook_paths(program, paths)
    included = expand_copybooks(
        program.read_text(), copybook_paths=search
    ).included_copybooks
    assert [Path(p).resolve() for p in included] == [
        (dest / "copybooks" / "SHARED.cpy").resolve()
    ]
    assert (dest / "copybooks" / "SHARED.cpy").read_text() == COPYBOOK


def test_baseline_run_keeps_a_copybook_path_outside_the_root(tmp_path, monkeypatch):
    from lucille.mock.cli.commands import affected as command

    root = _committed_project(tmp_path)
    outside = (tmp_path / "shared").resolve()
    outside.mkdir()
    deps = suite_dependencies(root / "PROGA.cut", root / "PROGA.cbl", [])
    calls = []

    def fake_run(cut, program, cwd, timeout, paths, config=None):
        calls.append(paths)
        return command.SuiteRun(cut=cut, program=program)

    monkeypatch.setattr(command, "_run_suite", fake_run)
    args = type("Args", (), {"timeout": 5})()
    layout = project_layout(start_dir=root)
    dest = tmp_path / "base"
    dest.mkdir()
    paths = [str(outside), str(root / "copybooks")]
    assert command._baseline_run(deps, layout, dest, args, paths) is not None
    assert calls == [[str(outside), str(dest / "copybooks")]]


def test_baseline_gets_the_configs_copybook_paths(tmp_path, monkeypatch, capsys):
    """#82 through the config: its absolute copybook_path into the work tree
    reaches the baseline child moved into the copy."""
    from lucille.mock.cli.commands import affected as command

    root = _committed_project(tmp_path)
    (root / "lucille.toml").write_text(
        f'[mock]\ncopybook_path = ["{(root / "copybooks").as_posix()}"]\n'
    )
    calls = []

    def fake_run(cut, program, cwd, timeout, paths, config=None):
        calls.append((cwd, paths))
        run = command.SuiteRun(cut=cut, program=program)
        run.ran = True
        run.failures = {"one": ["boom"]}
        return run

    monkeypatch.setattr(command, "_run_suite", fake_run)
    monkeypatch.setattr(command, "_toolchain_problem", lambda: None)
    monkeypatch.chdir(root)
    main(["affected", "--json"])
    capsys.readouterr()
    baselines = [paths for cwd, paths in calls if Path(cwd).resolve() != root.resolve()]
    assert baselines, calls
    for paths in baselines:
        assert paths and all(str(root) not in p for p in paths), paths


def test_baseline_config_moves_an_absolute_config_into_the_copy(tmp_path, monkeypatch):
    from lucille.mock.cli.commands import affected as command

    root = _committed_project(tmp_path)
    (root / "conf").mkdir()
    config = root / "conf" / "lucille.toml"
    config.write_text('[mock]\ncopybook_path = ["../copybooks"]\n')
    dest = tmp_path / "base"
    monkeypatch.setattr(
        "lucille.mock.project.config.config_argv", lambda: ["--config", str(config)]
    )
    words = command._baseline_config(root, dest)
    assert words == ["--config", str(dest / "conf" / "lucille.toml")]
    assert (dest / "conf" / "lucille.toml").read_text() == config.read_text()

    other = tmp_path / "other.toml"
    monkeypatch.setattr(
        "lucille.mock.project.config.config_argv", lambda: ["--config", str(other)]
    )
    assert command._baseline_config(root, dest) == ["--config", str(other)]
    monkeypatch.setattr("lucille.mock.project.config.config_argv", lambda: [])
    assert command._baseline_config(root, dest) == []


def test_baseline_run_builds_the_since_ref_tree(tmp_path, monkeypatch):
    """#148: with --since REF the baseline is REF's files, not HEAD's, so a
    case a committed change broke is new, not "already failing"."""
    from argparse import Namespace

    from lucille.mock.cli.commands import affected as command

    root = _project(tmp_path / "repo")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "branch", "base")
    (root / "copybooks" / "SHARED.cpy").write_text("       01 WS-A PIC 99.\n")
    _git(root, "commit", "-qam", "change")

    changed = git_changed_files(root, "base")
    assert sorted(p.name for p in changed) == ["SHARED.cpy"]
    layout = project_layout(start_dir=root)
    deps = suite_dependencies(root / "PROGA.cut", root / "PROGA.cbl", [])
    seen = []

    def fake_run(cut, program, cwd, timeout, paths, config=None):
        seen.append((Path(cwd) / "copybooks" / "SHARED.cpy").read_text())
        return command.SuiteRun(cut=cut, program=program)

    monkeypatch.setattr(command, "_run_suite", fake_run)
    dest = tmp_path / "base"
    dest.mkdir()
    args = Namespace(timeout=5, since="base")
    assert command._baseline_run(deps, layout, dest, args, []) is not None
    assert seen == [COPYBOOK]


# -- #197: the baseline follows the revision's COPYs, not the work tree's -----

_PROG_197 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY OLDREC.
       COPY KEEP.
       PROCEDURE DIVISION.
           GOBACK.
"""


def _project_197(root: Path) -> Path:
    (root / "copy").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "PROG.cbl").write_text(_PROG_197)
    (root / "copy" / "OLDREC.cpy").write_text("       01 OLD-X PIC X.\n")
    (root / "copy" / "KEEP.cpy").write_text("       01 KEEP-X PIC X.\n")
    (root / "tests" / "PROG.cut").write_text('TESTSUITE "s"\nTESTCASE "c"\n')
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


def _baseline_197(root: Path, dest: Path):
    from lucille.mock.project.discovery import ProjectLayout

    deps = suite_dependencies(
        root / "tests" / "PROG.cut", root / "PROG.cbl", [str(root / "copy")]
    )
    layout = ProjectLayout(root=root, tests_dir=root / "tests", source_root=root)
    return baseline_tree(deps, layout, dest)


def test_baseline_keeps_a_copybook_the_edit_stopped_copying(tmp_path):
    root = _project_197(tmp_path / "proj")
    (root / "PROG.cbl").write_text(_PROG_197.replace("       COPY OLDREC.\n", ""))
    dest = tmp_path / "base"
    assert _baseline_197(root, dest) is not None
    assert "COPY OLDREC." in (dest / "PROG.cbl").read_text()
    assert (dest / "copy" / "OLDREC.cpy").read_text() == "       01 OLD-X PIC X.\n"
    assert (dest / "copy" / "KEEP.cpy").is_file()


def test_baseline_keeps_a_renamed_copybook(tmp_path):
    root = _project_197(tmp_path / "proj")
    (root / "copy" / "OLDREC.cpy").rename(root / "copy" / "NEWREC.cpy")
    (root / "PROG.cbl").write_text(_PROG_197.replace("OLDREC", "NEWREC"))
    dest = tmp_path / "base"
    assert _baseline_197(root, dest) is not None
    assert (dest / "copy" / "OLDREC.cpy").read_text() == "       01 OLD-X PIC X.\n"


def test_baseline_keeps_a_deleted_copybook(tmp_path):
    root = _project_197(tmp_path / "proj")
    (root / "copy" / "OLDREC.cpy").unlink()
    dest = tmp_path / "base"
    assert _baseline_197(root, dest) is not None
    assert (dest / "copy" / "OLDREC.cpy").read_text() == "       01 OLD-X PIC X.\n"


def test_baseline_keeps_a_nested_copybook_an_edited_copybook_dropped(tmp_path):
    root = _project_197(tmp_path / "proj")
    (root / "copy" / "KEEP.cpy").write_text(
        "       01 KEEP-X PIC X.\n       COPY INNER.\n"
    )
    (root / "copy" / "INNER.cpy").write_text("       01 INNER-X PIC X.\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "nested")
    (root / "copy" / "KEEP.cpy").write_text("       01 KEEP-X PIC X.\n")
    (root / "copy" / "INNER.cpy").unlink()
    dest = tmp_path / "base"
    assert _baseline_197(root, dest) is not None
    assert "COPY INNER." in (dest / "copy" / "KEEP.cpy").read_text()
    assert (dest / "copy" / "INNER.cpy").read_text() == "       01 INNER-X PIC X.\n"


def test_baseline_does_not_invent_a_copybook_the_revision_lacks(tmp_path):
    root = _project_197(tmp_path / "proj")
    (root / "PROG.cbl").write_text(
        _PROG_197.replace(
            "       COPY KEEP.\n", "       COPY KEEP.\n       COPY GHOST.\n"
        )
    )
    _git(root, "commit", "-qam", "ghost")
    dest = tmp_path / "base"
    assert _baseline_197(root, dest) is not None
    assert sorted(p.name for p in (dest / "copy").iterdir()) == [
        "KEEP.cpy",
        "OLDREC.cpy",
    ]
