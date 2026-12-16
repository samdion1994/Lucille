"""The command line is an external contract; this test pins it.

Plugin hooks, ``.pre-commit-hooks.yaml``, ``actions/`` and the VS Code
extensions call ``lucille`` by command path and flag. ``golden_commands.tsv``
records every command path the controller routes (each group, the verbs its
``api.command_help()`` lists, its hidden verbs and the top-level commands; the actions a group
parses itself, such as ``mock app <action>``, are not listed, and the ones
called from outside are pinned through ``EXTERNAL`` below), the exit code of
``--help`` and the program name its usage line prints. It is a plain list,
not derived from the languages' verb tables, so rewriting the controller cannot
drop or rename a command unnoticed.

A command may be added deliberately; then regenerate the file with
``python tests/cli/test_command_golden.py --write`` and review the diff,
and give it an end-to-end run in ``tests/cli/test_e2e_commands.py``.
Never remove or rename a line without a deprecated alias.
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
from pathlib import Path

import pytest

from lucille.cli import main

GOLDEN = Path(__file__).with_name("golden_commands.tsv")

#: Commands and flags called from outside the Python code (by file), whose
#: ``--help`` must keep listing every flag.
EXTERNAL: dict[str, list[str]] = {
    # .pre-commit-hooks.yaml
    "cobol lint": ["--format", "--fail-on", "--changed-since"],
    # .pre-commit-hooks.yaml; ai/plugins/cobol/hooks/check-edit.sh
    "cobol check edits": ["--fail-on", "--hook"],
    # .pre-commit-hooks.yaml; actions/jcl-lint/action.yml
    "jcl lint": ["--glob", "--fail-on", "--config", "--format", "--output"],
    # ai/plugins/cobol-testing/hooks/hooks.json
    "mock affected": ["--hook"],
    "mock app diff": ["--hook"],
    # ai/plugins/cobol/hooks/ask-prompt.sh
    "ask": ["--hook"],
}

#: ``python -m lucille.cobol lint`` in scripts/cobol/github-action/lint.sh.
COBOL_ACTION_FLAGS = [
    "--format",
    "--glob",
    "--rule",
    "--disable",
    "--severity",
    "--copybook-path",
    "--callee-path",
    "--fail-on",
    "--min-severity",
    "--baseline",
    "--no-config",
    "--config",
    "--new-code-since",
    "--scope",
    "--summary-file",
    "--output",
]


def _help(path: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([*path.split(), "--help"])
    return code, out.getvalue()


def _usage_prog(text: str) -> str:
    """``usage: lu cobol parse`` from the usage line, without the flags."""
    for line in text.splitlines():
        if line.startswith("usage:"):
            words = []
            for word in line.split():
                if word.startswith(("[", "<", "{", "-")) or word.isupper():
                    break
                words.append(word)
            return " ".join(words)
    return ""


def _read_golden() -> list[tuple[str, int, str]]:
    rows: list[tuple[str, int, str]] = []
    if not GOLDEN.is_file():
        return rows
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            path, code, usage = line.split("\t")
            rows.append((path, int(code), usage))
    return rows


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


@pytest.mark.parametrize(
    ("path", "code", "usage"), _read_golden(), ids=lambda v: str(v)
)
def test_command_help(path: str, code: int, usage: str) -> None:
    got_code, out = _help(path)
    assert (got_code, _usage_prog(out)) == (code, usage)


@pytest.mark.parametrize("path", sorted(EXTERNAL))
def test_external_callers_flags_exist(path: str) -> None:
    code, out = _help(path)
    assert code == 0
    missing = [flag for flag in EXTERNAL[path] if flag not in out]
    assert not missing, f"lu {path} lost flags its callers pass: {missing}"


def test_cobol_module_entry_point_used_by_the_lint_action() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "lucille.cobol", "lint", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    missing = [flag for flag in COBOL_ACTION_FLAGS if flag not in proc.stdout]
    assert not missing, missing


def test_golden_file_covers_every_group() -> None:
    paths = {path for path, _, _ in _read_golden()}
    assert {"cobol", "jcl", "pl1", "asm", "mock"} <= paths
    assert set(EXTERNAL) - {"mock app diff"} <= paths


def _write() -> None:  # pragma: no cover - maintenance entry point
    import lucille.cli as controller

    # Keep every recorded path (hidden verbs included), then add new ones.
    paths = [path for path, _, _ in _read_golden()]
    for group in controller.GROUPS:
        verbs = list(controller.command_help(group))
        if group == "mock":
            from lucille.mock import api as mock_api

            # `lu mock --help` names these without describing them.
            verbs += mock_api.more_commands()
        for path in (group, *(f"{group} {w}" for w in verbs)):
            if path not in paths:
                paths.append(path)
    paths += [path for path in controller.TOP if path not in paths]
    lines = [
        "# lucille command paths: --help exit code, usage program name.",
        "# Regenerate only to add a command: tests/cli/test_command_golden.py",
    ]
    for path in paths:
        code, out = _help(path)
        lines.append(f"{path}\t{code}\t{_usage_prog(out)}")
    GOLDEN.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"{GOLDEN.name}: {len(paths)} commands")


if __name__ == "__main__":  # pragma: no cover
    if sys.argv[1:] != ["--write"]:
        sys.exit("usage: python tests/cli/test_command_golden.py --write")
    _write()
