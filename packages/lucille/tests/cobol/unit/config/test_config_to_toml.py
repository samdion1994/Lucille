"""#102: config_to_toml writes a lucille.toml that loads back to the same
settings from any directory, so the MCP server can hand its effective
config to the CLI it runs in a child process."""

from __future__ import annotations

import os
from dataclasses import fields, replace
from pathlib import Path

import pytest

from lucille.cobol.config.project import (
    LintDefaults,
    ProjectConfig,
    config_to_toml,
    load_project_config,
)

pytestmark = pytest.mark.unit

RICH = """\
[cobol]
version = 1
[cobol.project]
copybook_path = ["cpy", "/abs/x"]
callee_path = "sub"
proc_path = ["proclib"]
source_format = "fixed"
debug_lines = true
dialect = "ibm-enterprise"
error_recovery = "fail-fast"
seed = 4
extensions = [".cbl"]
define = { DEBUG = "TRUE", FLAG = true, BARE = "" }
abend_programs = ["ABEND1"]
[cobol.data]
charset = "ebcdic"
endian = "big"
record_format = "fixed"
record_separator = "newline"
rows = 3
[cobol.lint]
rules = ["dead-code"]
disable = ["recursion-check"]
severity = { recursion-check = "info" }
exclude = ["gen/*.cbl"]
baseline = "lint-baseline.json"
scope = { default = "new", call-check = "all" }
min_severity = "warning"
fail_on = "never"
[cobol.limits]
timeout_seconds = 2.5
max_file_bytes = 1000
[cobol.analyzer]
foo = 1
"""


def _absolute(config: ProjectConfig) -> ProjectConfig:
    def paths(values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(os.path.abspath(v) for v in values)

    lint: LintDefaults = replace(
        config.lint,
        exclude=paths(config.lint.exclude),
        baseline=os.path.abspath(config.lint.baseline)
        if config.lint.baseline
        else None,
    )
    return replace(
        config,
        source=None,
        copybook_path=paths(config.copybook_path),
        callee_path=paths(config.callee_path),
        proc_path=paths(config.proc_path),
        lint=lint,
    )


@pytest.mark.parametrize("text", [RICH, "[cobol]\n", ""], ids=["rich", "bare", "none"])
def test_round_trip_from_another_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    monkeypatch.chdir(tmp_path)
    if text:
        (tmp_path / "a" / "lucille.toml").write_text(text)
        original = load_project_config(path=Path("a/lucille.toml"))
    else:
        original = ProjectConfig()
    (tmp_path / "b" / "lucille.toml").write_text(config_to_toml(original))
    loaded = load_project_config(path=Path("b/lucille.toml"))
    want, got = _absolute(original), _absolute(loaded)
    for name in (f.name for f in fields(ProjectConfig)):
        assert getattr(got, name) == getattr(want, name), name
