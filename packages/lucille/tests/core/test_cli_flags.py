"""lucille.core.cli_flags: the shared flag builders."""

from __future__ import annotations

import argparse

import pytest

from lucille.core import cli_flags as flags
from lucille.core.recovery import ErrorRecoveryMode
from lucille.core.severity import Severity


def _parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog="lucille x verb")


def _usage(parser: argparse.ArgumentParser, argv: list[str], capsys) -> str:
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(argv)
    assert exc.value.code == 2
    return capsys.readouterr().err


class TestOutput:
    def test_defaults_and_values(self) -> None:
        p = _parser()
        flags.add_output(p, ("json", "text", "sarif"), "text")
        ns = p.parse_args([])
        assert (ns.format, ns.output, ns.indent) == ("text", None, 2)
        ns = p.parse_args(["--format", "sarif", "-o", "r.sarif", "--indent", "0"])
        assert (ns.format, ns.output, ns.indent) == ("sarif", "r.sarif", 0)
        assert p.parse_args(["--json"]).format == "json"

    def test_json_and_format_conflict(self, capsys) -> None:
        p = _parser()
        flags.add_output(p)
        err = _usage(p, ["--json", "--format", "text"], capsys)
        assert "not allowed with" in err

    @pytest.mark.parametrize("default", ["json", "text"])
    def test_conflict_with_the_default_value(self, default: str, capsys) -> None:
        # argparse before Python 3.12.7 / 3.13.1 missed the conflict when the
        # value given was the very (interned) object used as the default.
        p = _parser()
        flags.add_output(p, ("json", "text"), default)
        for argv in (["--json", "--format", default], ["--format", default, "--json"]):
            assert "not allowed with" in _usage(p, argv, capsys)

    def test_default_lands_as_a_plain_str(self) -> None:
        # The stored default is the private str subclass (that is the fix);
        # what reaches the namespace must be a plain str on every path.
        p = _parser()
        action = flags.add_output(p, ("json", "text"), "text")
        assert type(action.default) is not str
        for argv in ([], ["--format", "text"], ["--json"]):
            assert type(p.parse_args(argv).format) is str
        root = _parser()
        sub = root.add_subparsers(dest="cmd").add_parser("verb")
        flags.add_output(sub, ("json", "text"), "text")
        for argv in (["verb"], ["verb", "--format", "text"], ["verb", "--json"]):
            assert type(root.parse_args(argv).format) is str

    def test_wrapped_default_behaves_like_the_plain_str(self) -> None:
        import json

        p = _parser()
        flags.add_output(p, ("json", "text"), "text")
        default = p.get_default("format")
        assert default == "text" and hash(default) == hash("text")
        assert (str(default), repr(default), f"{default}") == ("text", "'text'", "text")
        assert json.dumps(default) == '"text"'

    @pytest.mark.parametrize("default", ["json", "text"])
    def test_conflict_survives_set_defaults(self, default: str, capsys) -> None:
        # A later set_defaults() replaces action.default; the setter re-wraps it.
        p = _parser()
        flags.add_output(p, ("json", "text"), "text")
        p.set_defaults(format=default)
        assert p.parse_args([]).format == default
        for argv in (["--json", "--format", default], ["--format", default, "--json"]):
            assert "not allowed with" in _usage(p, argv, capsys)

    def test_suppress_and_non_str_defaults_are_left_alone(self) -> None:
        p = _parser()
        action = flags.add_output(p)
        action.default = argparse.SUPPRESS
        assert action.default is argparse.SUPPRESS
        sentinel = object()
        action.default = sentinel
        assert action.default is sentinel
        assert vars(p.parse_args([])).get("format") is sentinel


class TestExclusiveOption:
    def test_default_value_conflicts(self, capsys) -> None:
        p = _parser()
        group = p.add_mutually_exclusive_group()
        flags.add_exclusive_option(group, "--mode", choices=["a", "b"], default="a")
        group.add_argument("--legacy", action="store_true")
        ns = p.parse_args([])
        assert ns.mode == "a" and type(ns.mode) is str
        for argv in (["--legacy", "--mode", "a"], ["--mode", "a", "--legacy"]):
            assert "not allowed with" in _usage(p, argv, capsys)

    def test_the_const_flag_first_still_yields_a_plain_str(self, capsys) -> None:
        # argparse seeds the namespace from the first action of a dest; here
        # that is --json (store_const), so its default must convert too.
        p = _parser()
        group = p.add_mutually_exclusive_group()
        group.add_argument(
            "--json", dest="format", action=flags._ExclusiveStoreConst, const="json"
        )
        flags.add_exclusive_option(group, "--format", choices=["json", "text"])
        p.set_defaults(format="text")
        ns = p.parse_args([])
        assert ns.format == "text" and type(ns.format) is str
        assert type(p.get_default("format")) is not str  # the wrapped subclass
        assert p.get_default("format") == "text"
        assert p.parse_args(["--json"]).format == "json"
        assert "not allowed with" in _usage(p, ["--json", "--format", "text"], capsys)

    def test_bad_values(self, capsys) -> None:
        p = _parser()
        flags.add_output(p)
        assert "invalid choice" in _usage(p, ["--format", "xml"], capsys)
        assert "at least 0" in _usage(p, ["--indent", "-1"], capsys)
        assert "whole number" in _usage(p, ["--indent", "x"], capsys)

    def test_without_json_output_or_indent(self, capsys) -> None:
        p = _parser()
        flags.add_output(p, ("csv", "text"), "csv", output=False, indent=False)
        ns = p.parse_args([])
        assert vars(ns) == {"format": "csv"}
        _usage(p, ["--json"], capsys)

    def test_default_must_be_a_format(self) -> None:
        with pytest.raises(ValueError, match="not one of"):
            flags.add_output(_parser(), ("text",), "json")

    def test_no_clobber_refuses_an_existing_output(self, tmp_path, capsys) -> None:
        # #53: opt-in; without it -o still overwrites.
        existing = tmp_path / "out.json"
        existing.write_text("keep")
        missing = str(tmp_path / "new.json")
        p = _parser()
        flags.add_output(p)
        assert p.parse_args([]).no_clobber is False
        assert p.parse_args(["-o", str(existing)]).output == str(existing)
        for argv in (
            ["-o", str(existing), "--no-clobber"],
            ["--no-clobber", "--output", str(existing)],
        ):
            err = _usage(p, argv, capsys)
            assert "already exists" in err and "--no-clobber" in err
        ns = p.parse_args(["--no-clobber", "-o", missing])
        assert (ns.output, ns.no_clobber) == (missing, True)
        assert p.parse_args(["--no-clobber"]).output is None
        assert existing.read_text() == "keep"

    def test_add_output_file_alone(self, tmp_path, capsys) -> None:
        existing = tmp_path / "out.txt"
        existing.write_text("keep")
        p = _parser()
        flags.add_output_file(p, ("--output", "-o"), help="write it there")
        assert vars(p.parse_args([])) == {"output": None, "no_clobber": False}
        assert "already exists" in _usage(
            p, ["--no-clobber", "-o", str(existing)], capsys
        )
        assert "--no-clobber" in p.format_help()


class TestFailOn:
    def test_default_is_warning(self) -> None:
        p = _parser()
        flags.add_fail_on(p)
        assert p.parse_args([]).fail_on == "warning"
        assert p.parse_args(["--fail-on", "NEVER"]).fail_on == "never"

    def test_language_default_and_bad_value(self, capsys) -> None:
        p = _parser()
        flags.add_fail_on(p, "error")
        assert p.parse_args([]).fail_on == "error"
        assert "invalid choice: 'fatal'" in _usage(p, ["--fail-on", "fatal"], capsys)


class TestRuleSelection:
    def test_comma_separated_and_repeatable(self) -> None:
        p = _parser()
        flags.add_rule_selection(p)
        ns = p.parse_args(["--select", "A, B", "--select", "C", "--ignore", "D,"])
        assert ns.select == ["A", "B", "C"]
        assert ns.ignore == ["D"]
        assert ns.min_severity is Severity.INFO
        assert p.parse_args([]).select is None

    def test_min_severity(self, capsys) -> None:
        p = _parser()
        flags.add_rule_selection(p, min_severity=None)
        assert p.parse_args([]).min_severity is None
        ns = p.parse_args(["--min-severity", "Warning"])
        assert ns.min_severity is Severity.WARNING
        assert "expected 'info'" in _usage(p, ["--min-severity", "x"], capsys)

    def test_deprecated_ignore_alias(self, capsys) -> None:
        p = _parser()
        flags.add_rule_selection(p, ignore_aliases=["--disable"])
        with pytest.warns(DeprecationWarning, match="--disable is deprecated"):
            ns = p.parse_args(["--disable", "R1", "--ignore", "R2"])
        assert ns.ignore == ["R1", "R2"]
        err = capsys.readouterr().err
        assert err.startswith("lucille x verb: warning: --disable is deprecated")
        assert "use --ignore" in err
        assert "--disable" not in p.format_help()


class TestConfig:
    def test_config_and_no_config(self, capsys) -> None:
        p = _parser()
        flags.add_config(p)
        assert vars(p.parse_args([])) == {"config": None, "no_config": False}
        assert p.parse_args(["--config", "z.toml"]).config == "z.toml"
        assert p.parse_args(["--no-config"]).no_config
        _usage(p, ["--config", "z.toml", "--no-config"], capsys)
        assert "lucille.toml" in p.format_help()


class TestSearchPathAndDiscovery:
    def test_search_path_appends(self) -> None:
        p = _parser()
        flags.add_search_path(p, "--copybook-path", what="copybooks")
        flags.add_search_path(p, "--proc-path", what="PROCs", dest="procs")
        ns = p.parse_args(["--copybook-path", "a", "--copybook-path", "b"])
        assert ns.copybook_path == ["a", "b"] and ns.procs == []
        assert p.parse_args(["--proc-path", "LIB"]).procs == ["LIB"]
        # the default list is not shared between parses
        assert p.parse_args([]).copybook_path == []

    def test_discovery(self) -> None:
        p = _parser()
        flags.add_discovery(p)
        ns = p.parse_args([])
        assert (ns.glob, ns.exclude, ns.extensions) == ([], [], None)
        ns = p.parse_args(
            [
                "--glob",
                "J*",
                "--glob",
                "P*",
                "--exclude",
                "gen/*",
                "--extensions",
                "pli,.INC",
            ]
        )
        assert ns.glob == ["J*", "P*"] and ns.exclude == ["gen/*"]
        assert ns.extensions == [".pli", ".inc"]


class TestJobs:
    def test_jobs_and_workers_alias(self, capsys) -> None:
        p = _parser()
        flags.add_jobs(p, aliases=["--workers"])
        assert p.parse_args([]).jobs == 1
        assert p.parse_args(["-j", "4"]).jobs == 4
        with pytest.warns(DeprecationWarning):
            assert p.parse_args(["--workers", "3"]).jobs == 3
        assert "use -j" in capsys.readouterr().err
        assert "at least 1" in _usage(p, ["--jobs", "0"], capsys)
        # a bad value is rejected before the alias runs, so no warning
        assert "at least 1" in _usage(p, ["--workers", "0"], capsys)


class TestErrorRecovery:
    def test_default_collect_all(self, capsys) -> None:
        p = _parser()
        flags.add_error_recovery(p)
        assert p.parse_args([]).error_recovery is ErrorRecoveryMode.COLLECT_ALL
        ns = p.parse_args(["--error-recovery", "fail-fast"])
        assert ns.error_recovery is ErrorRecoveryMode.FAIL_FAST
        assert "invalid choice" in _usage(p, ["--error-recovery", "skip"], capsys)

    def test_language_default(self) -> None:
        p = _parser()
        flags.add_error_recovery(p, "fail_fast")
        assert p.parse_args([]).error_recovery is ErrorRecoveryMode.FAIL_FAST


class TestProfileAndVerbosity:
    def test_profile(self) -> None:
        p = _parser()
        flags.add_profile(p)
        ns = p.parse_args([])
        assert (ns.profile, ns.profile_top_n, ns.profile_output) == (False, 20, None)
        ns = p.parse_args(
            ["--profile", "--profile-top-n", "5", "--profile-output", "a.prof"]
        )
        assert (ns.profile, ns.profile_top_n, ns.profile_output) == (True, 5, "a.prof")

    def test_verbosity(self, capsys) -> None:
        p = _parser()
        flags.add_verbosity(p)
        assert vars(p.parse_args([])) == {"quiet": False, "verbose": False}
        assert p.parse_args(["-q"]).quiet and p.parse_args(["-v"]).verbose
        _usage(p, ["-q", "-v"], capsys)


class TestDeprecatedAlias:
    def test_store_true_alias(self, capsys) -> None:
        p = _parser()
        quiet = flags.add_verbosity(p)
        flags.add_deprecated_alias(p, "--silent", quiet)
        with pytest.warns(DeprecationWarning):
            assert p.parse_args(["--silent"]).quiet is True
        assert p.parse_args([]).quiet is False

    def test_choices_alias(self, capsys) -> None:
        p = _parser()
        fmt = flags.add_output(p, ("json", "text"), "text")
        flags.add_deprecated_alias(p, "--output-format", fmt)
        with pytest.warns(DeprecationWarning):
            assert p.parse_args(["--output-format", "json"]).format == "json"
        _usage(p, ["--output-format", "xml"], capsys)

    def test_warning_is_an_error_under_W_error(self) -> None:
        p = _parser()
        jobs = flags.add_jobs(p)
        flags.add_deprecated_alias(p, "--workers", jobs)
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            with pytest.raises(DeprecationWarning):
                p.parse_args(["--workers", "2"])


def test_helpers() -> None:
    assert flags.comma_list(" a ,, b,") == ["a", "b"]
    assert flags.extension_list("CBL, .cob") == [".cbl", ".cob"]


def test_usage_error(capsys) -> None:
    assert flags.usage_error("lucille jcl lint", "file not found: X") == 2
    assert capsys.readouterr().err == "lucille jcl lint: error: file not found: X\n"


def test_git_revision_refuses_an_option_like_value() -> None:
    # #25: "--since=--output=FILE" must not reach git as an option.
    assert flags.git_revision("origin/main") == "origin/main"
    assert flags.git_revision("HEAD~2") == "HEAD~2"
    with pytest.raises(argparse.ArgumentTypeError, match="not a git revision"):
        flags.git_revision("--output=/tmp/x")
    assert flags.is_option_like("-x") and not flags.is_option_like("HEAD")


def test_a_removed_alias_is_a_usage_error_naming_its_replacement(
    capsys: pytest.CaptureFixture[str],
) -> None:

    from lucille.core.cli_flags import add_removed_alias

    parser = argparse.ArgumentParser(prog="p")
    parser.add_argument("--json-report")
    add_removed_alias(parser, "--json", "--json-report FILE", takes_value=True)
    add_removed_alias(parser, "--sarif", "--format sarif")
    assert parser.parse_args(["--json-report", "r"]).json_report == "r"
    assert "--json" not in parser.format_help().replace("--json-report", "")
    for argv, new in (
        (["--json", "r"], "--json-report FILE"),
        (["--sarif"], "--format sarif"),
    ):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(argv)
        assert exc.value.code == 2
        assert f"{argv[0]} was removed; use {new}" in capsys.readouterr().err
