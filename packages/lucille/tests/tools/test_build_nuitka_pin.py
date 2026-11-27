"""#433: the binary's compiler comes from uv.lock, not whatever Nuitka is
newest on PyPI the day the build runs. #484: so does zstandard, which
``nuitka --onefile`` compresses the payload with before Python 3.14."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[2]
ROOT = PACKAGE.parents[1]


def _build_group() -> list[str]:
    groups = tomllib.loads((PACKAGE / "pyproject.toml").read_text("utf-8"))[
        "dependency-groups"
    ]
    return list(groups["build"])


def _pinned_version() -> str:
    (entry,) = [d for d in _build_group() if d.lower().startswith("nuitka")]
    match = re.fullmatch(r"nuitka==([\w.]+)", entry, re.IGNORECASE)
    assert match, f"Nuitka must be pinned exactly, not {entry!r}"
    return match.group(1)


def _locked() -> dict[str, dict]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    return {p["name"]: p for p in lock["package"]}


def test_nuitka_is_pinned_and_locked() -> None:
    assert _locked()["nuitka"]["version"] == _pinned_version()


def test_zstandard_is_pinned_and_locked_below_python_3_14_issue_484() -> None:
    # Not through `nuitka[onefile]`: Nuitka's sdist fills that extra from the
    # Python building its metadata, so a lock made with 3.14 records no
    # zstandard and the 3.11 binary build stores the payload uncompressed.
    (entry,) = [d for d in _build_group() if d.lower().startswith("zstandard")]
    match = re.fullmatch(
        r"zstandard==([\w.]+)\s*;\s*python_version\s*<\s*['\"]3\.14['\"]", entry
    )
    assert match, f"zstandard must be pinned exactly below 3.14, not {entry!r}"
    locked = _locked()
    assert locked["zstandard"]["version"] == match.group(1)
    build = locked["lucille"]["dev-dependencies"]["build"]
    assert {"name": "zstandard", "marker": "python_full_version < '3.14'"} in build


def test_the_binary_workflow_installs_the_locked_nuitka() -> None:
    workflow = (ROOT / ".github" / "workflows" / "binary.yml").read_text("utf-8")
    assert "uv sync --all-packages --locked --group build" in workflow
    assert not re.search(r"pip install\b.*\bnuitka", workflow, re.IGNORECASE)


def test_the_build_script_names_the_build_group() -> None:
    script = (PACKAGE / "scripts" / "build_executable.sh").read_text("utf-8")
    assert "uv sync --all-packages --locked --group build" in script
