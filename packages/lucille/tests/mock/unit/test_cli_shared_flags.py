"""The flags `lu mock` shares with the other languages (lucille.core.cli_flags):
--format/--json, --config/--no-config, --copybook-path, -j/--jobs, -v, and
report's --json-report with its deprecated --json spelling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.mock.cli.main import build_parser, run_command_line
from lucille.mock.project.config import (
    config_argv,
    load_config,
    resolve_copybook_paths,
    selected_config,
)

JSON_COMMANDS = [
    ["suites"],
    ["affected"],
    ["generate", "P.cbl"],
    ["run"],
    ["lint"],
    ["improve", "P.cut"],
    ["collect"],
    ["explain"],
    ["doctor"],
    ["app", "diff"],
    ["skills", "mode"],
]


@pytest.mark.parametrize("command", JSON_COMMANDS, ids=" ".join)
def test_format_json_and_json_are_the_same(command: list[str]) -> None:
    parser = build_parser()
    plain = parser.parse_args(command)
    assert (plain.format, plain.json) == ("text", False)
    for spelling in (["--json"], ["--format", "json"], ["--format=json"]):
        args = parser.parse_args([*command, *spelling])
        assert (args.format, args.json) == ("json", True)


def test_format_and_json_cannot_be_combined(capsys: pytest.CaptureFixture[str]):
    assert run_command_line(["suites", "--format", "text", "--json"]) == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_report_json_alias_was_removed(capsys: pytest.CaptureFixture[str]) -> None:
    """The deprecated ``report --json`` alias was removed in 2.0.0: it is a
    usage error naming ``--json-report``, never an abbreviation of it."""
    parser = build_parser()
    assert parser.parse_args(["report", "--json-report", "r.json"]).json_report == (
        "r.json"
    )
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["report", "--json", "r.json"])
    assert exc.value.code == 2
    assert "--json was removed; use --json-report FILE" in capsys.readouterr().err
    help_text = parser._subparsers._group_actions[0].choices["report"].format_help()  # type: ignore[union-attr]
    assert "--json " not in help_text


def test_copybook_path_defaults_to_an_empty_list() -> None:
    parser = build_parser()
    assert parser.parse_args(["run"]).copybook_path == []
    assert parser.parse_args(
        ["run", "--copybook-path", "a", "--copybook-path", "b"]
    ).copybook_path == ["a", "b"]


def test_empty_copybook_path_falls_back_to_the_config(tmp_path: Path) -> None:
    (tmp_path / "lucille.toml").write_text(
        '[mock]\ncopybook_path = ["cpy"]\n', encoding="utf-8"
    )
    config = load_config(tmp_path)
    assert resolve_copybook_paths([], config) == [str(tmp_path / "cpy")]
    assert resolve_copybook_paths(["x"], config) == ["x"]


def test_jobs_and_verbose_short_forms() -> None:
    parser = build_parser()
    assert parser.parse_args(["mutate", "-j", "3"]).jobs == 3
    assert parser.parse_args(["run", "-v"]).verbose is True
    with pytest.raises(SystemExit):
        parser.parse_args(["mutate", "--jobs", "0"])


def test_every_command_takes_config_and_no_config() -> None:
    parser = build_parser()
    for command in (["run"], ["clean"], ["app", "run", "app.toml"], ["skills", "mode"]):
        assert parser.parse_args([*command, "--config", "z.toml"]).config == "z.toml"
        assert parser.parse_args([*command, "--no-config"]).no_config is True
    with pytest.raises(SystemExit):
        parser.parse_args(["run", "--config", "z.toml", "--no-config"])


def _mode_json(capsys: pytest.CaptureFixture[str], *argv: str) -> dict:
    assert run_command_line(["skills", "mode", "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_config_names_the_file_and_no_config_reads_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "lucille.toml").write_text('[mock]\nai_mode = "hands-on"\n', "utf-8")
    other = tmp_path / "other.toml"
    other.write_text('[mock]\nai_mode = "hands-off"\n', encoding="utf-8")
    monkeypatch.chdir(project)

    assert _mode_json(capsys)["mode"] == "hands-on"
    named = _mode_json(capsys, "--config", str(other))
    assert (named["mode"], Path(named["source"])) == ("hands-off", other)
    none = _mode_json(capsys, "--no-config")
    assert (none["mode"], none["source"]) == ("guided", None)


def test_a_missing_config_file_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "nope.toml"
    assert run_command_line(["suites", "--config", str(missing)]) == 2
    assert "--config: no such file" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "expected_key"),
    [
        (["improve", "PROG.cut", "--json"], "code"),
        (["lint", "PROG.cbl", "--json"], "problems"),
        (["collect", "--json"], "error"),
        (["suites", "--json"], "code"),
    ],
)
def test_missing_config_with_json_emits_structured_json_and_exits_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    expected_key: str,
) -> None:
    """Wave-3 regression: --config <missing> + --json emits JSON on stdout and exits 2."""
    missing = tmp_path / "does-not-exist.toml"
    assert run_command_line([*argv, "--config", str(missing)]) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert expected_key in payload
    if "ok" in payload:
        assert payload["ok"] is False
    if "exitCode" in payload:
        assert payload["exitCode"] == 2


def test_the_choice_is_passed_on_to_child_commands(tmp_path: Path) -> None:
    assert config_argv() == []
    with selected_config(tmp_path / "z.toml"):
        assert config_argv() == ["--config", str(tmp_path / "z.toml")]
        with selected_config(None):  # an inner command line naming nothing
            assert config_argv() == ["--config", str(tmp_path / "z.toml")]
    with selected_config(None, disabled=True):
        assert config_argv() == ["--no-config"]
        assert load_config(tmp_path).source is None
    assert config_argv() == []


@pytest.mark.parametrize(
    "argv",
    [
        ["affected", "--since=--output=pwned.txt", "--list"],
        ["app", "diff", "--base=--output=pwned.txt"],
    ],
)
def test_an_option_like_revision_is_a_usage_error(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # #25: git would read it as an option and write the file.
    monkeypatch.chdir(tmp_path)
    assert run_command_line(argv) == 2
    assert "not a git revision" in capsys.readouterr().err
    assert not (tmp_path / "pwned.txt").exists()


def test_library_helpers_refuse_an_option_like_revision(tmp_path: Path) -> None:
    from lucille.mock.jobstream.app_diff import (
        change_fingerprint,
        changed_tracked_files,
    )
    from lucille.mock.project.affected import git_changed_files

    assert git_changed_files(tmp_path, "--output=x") is None
    assert changed_tracked_files(tmp_path, "--output=x") is None
    assert change_fingerprint(tmp_path, "--output=x", []) is None
