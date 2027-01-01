"""The GitHub Actions under ``actions/`` and the pre-commit hooks at the
repository root install ``packages/lucille`` from their own checkout and run
``lucille``; the paths they name must exist."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
ACTIONS = sorted((REPO / "actions").glob("*/action.yml"))


def test_both_actions_are_there() -> None:
    assert [a.parent.name for a in ACTIONS] == [
        "cobol-lint",
        "jcl-lint",
        "pr-impact",
    ]


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.parent.name)
def test_action_installs_this_checkout_and_runs_lucille(action: Path) -> None:
    text = action.read_text(encoding="utf-8")
    assert "$GITHUB_ACTION_PATH/../../packages/lucille" in text or (
        "$LUCILLE_ACTION_PATH/../../packages/lucille" in text
    )
    for rel in re.findall(r"\$\w+_PATH/\.\./\.\./([\w./-]+)", text):
        assert (REPO / rel).exists(), rel
    for old in (
        "cobol-parser",
        "jcl-parser",
        "cobol.yml",
        "jcl-lint-venv/bin/jcl-lint",
    ):
        assert old not in text, old


def test_pre_commit_hooks_install_the_distribution() -> None:
    text = (REPO / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    assert (REPO / "packages/lucille/pyproject.toml").is_file()
    for entry in re.findall(r"^  entry: (.+)$", text, re.MULTILINE):
        assert entry.startswith("lu "), entry


def test_workspace_root_is_an_installable_empty_distribution() -> None:
    """#111: pre-commit runs `pip install .` in the hook repository's root
    before the hooks' additional_dependencies, so the uv workspace root must
    build: a build system and no packages of its own (setuptools discovery
    refuses the flat layout of ai/, actions/, packages/)."""
    import tomllib

    root = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert root["build-system"]["build-backend"] == "setuptools.build_meta"
    assert root["tool"]["setuptools"]["packages"] == []
    assert root["tool"]["uv"]["package"] is False


def test_workspace_root_builds_a_wheel(tmp_path: Path) -> None:
    """#111: the root pyproject builds next to the flat-layout folders that
    broke setuptools discovery (built offline, so skipped without
    setuptools)."""
    pytest.importorskip("setuptools")
    shutil.copy(REPO / "pyproject.toml", tmp_path / "pyproject.toml")
    for folder in ("ai", "actions", "packages"):
        (tmp_path / folder / "x").mkdir(parents=True)
        (tmp_path / folder / "x" / "__init__.py").write_text("", encoding="utf-8")
    out = tmp_path / "dist"
    script = (
        "import sys; from setuptools import build_meta as b; "
        "print(b.build_wheel(sys.argv[1]))"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert [w.name for w in out.glob("*.whl")] == [
        "lucille_workspace-0-py3-none-any.whl"
    ]


def _bash() -> str | None:
    """A bash that runs a script given by its Windows path: on Windows, Git
    for Windows' own (next to git.exe), never the WSL launcher that
    ``shutil.which("bash")`` finds first there, which cannot reach the
    Windows-side stubs, paths and PATH these tests hand it."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if git is None:
        return None
    bash = Path(git).resolve().parents[1] / "bin" / "bash.exe"
    return str(bash) if bash.is_file() else None


BASH = _bash()
NEEDS_BASH = pytest.mark.skipif(
    BASH is None, reason="needs bash (on Windows, Git for Windows' bash)"
)


@NEEDS_BASH
def test_cobol_lint_action_passes_globs_unexpanded(tmp_path: Path) -> None:
    """#77: a `paths` glob reaches `--glob` as typed, not expanded by bash."""
    (tmp_path / "src" / "sub").mkdir(parents=True)
    (tmp_path / "src" / "A.cbl").write_text("", encoding="utf-8")
    (tmp_path / "src" / "sub" / "B.cbl").write_text("", encoding="utf-8")
    stub = tmp_path / "bin"
    stub.mkdir()
    log = tmp_path / "argv.txt"
    python3 = stub / "python3"
    python3.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{log.as_posix()}"\n', encoding="utf-8"
    )
    python3.chmod(0o755)
    env = {
        "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}",
        "IN_PATHS": "src/**/*.cbl, src/A.cbl",
        "IN_SCOPE": "all",
        "IN_SUMMARY": "false",
    }
    script = REPO / "packages/lucille/scripts/cobol/github-action/lint.sh"
    subprocess.run([BASH, str(script)], cwd=tmp_path, env=env, check=True)
    argv = log.read_text(encoding="utf-8").splitlines()
    assert "--glob" in argv
    assert argv[argv.index("--glob") + 1] == "src/**/*.cbl"
    assert "src/A.cbl" in argv and "src/sub/B.cbl" not in argv


def _requires_python() -> tuple[int, int]:
    import tomllib

    meta = tomllib.loads(
        (REPO / "packages/lucille/pyproject.toml").read_text(encoding="utf-8")
    )
    found = re.fullmatch(r">=\s*(\d+)\.(\d+)", meta["project"]["requires-python"])
    assert found, meta["project"]["requires-python"]
    return int(found.group(1)), int(found.group(2))


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.parent.name)
def test_action_sets_up_a_python_lucille_supports(action: Path) -> None:
    """#152: a runner's own python3 may be older than lucille needs (3.10 on
    ubuntu-22.04), so each action runs actions/setup-python, from a
    `python-version` input whose default lucille supports, before it installs
    lucille; an empty input keeps the runner's python3."""
    text = action.read_text(encoding="utf-8")
    block = re.search(
        r"^  python-version:\n(?:    .*\n)*?    default: \"(\d+)\.(\d+)\"$",
        text,
        re.MULTILINE,
    )
    assert block, "no python-version input with a quoted default"
    assert (int(block.group(1)), int(block.group(2))) >= _requires_python()
    setup = re.search(
        r"- if: inputs\.python-version != ''\n\s+uses: actions/setup-python@[0-9a-f]{40} # v\d+[\d.]*\n"
        r"\s+with:\n\s+python-version: \$\{\{ inputs\.python-version \}\}",
        text,
    )
    assert setup, "no actions/setup-python step driven by the input"
    install = text.index("name: Install lucille")
    assert setup.start() < install


def _install_step(text: str) -> str:
    start = text.index("name: Install lucille")
    end = text.find("\n    - ", start)
    return text[start : end if end != -1 else len(text)]


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.parent.name)
def test_action_installs_lucille_into_its_own_venv(action: Path) -> None:
    """#214: with `python-version: ''` the runner's python3 is used. The
    action says so when it is too old, and installs lucille into a venv
    under $RUNNER_TEMP, never into that interpreter (PEP 668 refuses it,
    and it would leak into the job's later steps)."""
    step = _install_step(action.read_text(encoding="utf-8"))
    assert "sys.version_info < (3, 11)" in step
    assert "::error::" in step
    assert re.search(r'python3 -m venv "\$RUNNER_TEMP/[\w-]+-venv"', step)
    assert "python3 -m pip" not in step


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.parent.name)
def test_action_finds_the_venv_python_on_every_runner_os(action: Path) -> None:
    """#395: a venv keeps its executables in bin/ on Linux and macOS but in
    Scripts\\ on Windows, so an action resolves the venv's python once, with
    a Scripts/python.exe fallback, and runs pip and lucille through it."""
    text = action.read_text(encoding="utf-8")
    assert not re.search(r"venv\"?/bin/(?!python\")", text)
    for found in re.finditer(r'(\w+)="([^"]*)/bin/python"\n', text):
        name, venv = found.groups()
        fallback = f'[ -x "${name}" ] || {name}="{venv}/Scripts/python.exe"'
        assert text[found.end() :].lstrip().startswith(fallback), found.group(0)
    step = _install_step(text)
    assert re.search(r'"\$\w+" -m pip install', step)
    assert "-m lucille" in text


@NEEDS_BASH
def test_cobol_lint_action_runs_the_venv_python(tmp_path: Path) -> None:
    """#214: lint.sh runs lucille, and the SARIF re-run, with the python the
    install step names in LUCILLE_PYTHON, not whatever python3 is on PATH."""
    stub = tmp_path / "bin"
    stub.mkdir()
    venv_log, path_log = tmp_path / "venv.txt", tmp_path / "path.txt"
    for name, log in (("venv-python", venv_log), ("python3", path_log)):
        script = stub / name
        script.write_text(
            f'#!/bin/sh\necho "$1" >> "{log.as_posix()}"\n', encoding="utf-8"
        )
        script.chmod(0o755)
    (tmp_path / "A.cbl").write_text("", encoding="utf-8")
    env = {
        "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}",
        "LUCILLE_PYTHON": str(stub / "venv-python"),
        "IN_PATHS": "A.cbl",
        "IN_SCOPE": "all",
        "IN_SUMMARY": "false",
        "IN_SARIF": "out.sarif",
    }
    script = REPO / "packages/lucille/scripts/cobol/github-action/lint.sh"
    subprocess.run([BASH, str(script)], cwd=tmp_path, env=env, check=True)
    assert venv_log.read_text(encoding="utf-8").split() == ["-m", "-"]
    assert not path_log.exists()
