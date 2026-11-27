"""lucille pl1's shared flags: output, config, discovery, jobs, recovery."""

import json
import os
import sys
from pathlib import Path

import pytest

from lucille.pl1 import api
from lucille.pl1.plugins.options import ErrorRecoveryMode

PROGRAM = "{name}: PROC OPTIONS(MAIN);\n  CALL SUB{name};\nEND {name};\n"


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "prog.pli"
    path.write_text(PROGRAM.format(name="P"), encoding="utf-8")
    return path


@pytest.fixture
def no_project(tmp_path, monkeypatch):
    """Run from a directory with no config file above it that names pl1."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _out(capsys):
    return json.loads(capsys.readouterr().out)


class TestOutput:
    @pytest.mark.parametrize("verb", ["parse", "deps"])
    @pytest.mark.parametrize("flag", [["--format", "json"], ["--json"], []])
    def test_json(self, source, verb, flag, capsys):
        assert api.main([verb, str(source), *flag]) == 0
        assert _out(capsys)["program_name"] == "P"

    def test_format_before_the_verb(self, source, capsys):
        assert api.main(["--json", "deps", str(source)]) == 0
        assert _out(capsys)["program_name"] == "P"

    def test_other_formats_are_rejected(self, source, capsys):
        assert api.main(["parse", str(source), "--format", "text"]) == 2
        assert "invalid choice" in capsys.readouterr().err

    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_output_file(self, source, tmp_path, verb, capsys):
        out = tmp_path / "out" / "x.json"
        assert api.main([verb, str(source), "-o", str(out)]) == 0
        assert capsys.readouterr().out == ""
        assert json.loads(out.read_text(encoding="utf-8"))["program_name"] == "P"

    def test_output_before_the_verb(self, source, tmp_path, capsys):
        out = tmp_path / "x.json"
        assert api.main(["--output", str(out), "deps", str(source)]) == 0
        assert json.loads(out.read_text(encoding="utf-8"))["program_name"] == "P"

    def test_batch_cannot_write(self, source, tmp_path, capsys):
        assert api.main(["batch", str(tmp_path), "-o", str(tmp_path)]) == 2
        assert "lucille pl1 batch: error: cannot write" in capsys.readouterr().err

    def test_negative_indent_is_rejected(self, source, capsys):
        assert api.main(["parse", str(source), "--indent", "-1"]) == 2
        assert "must be at least 0" in capsys.readouterr().err

    def test_tokenize_takes_no_output_flags(self, source, capsys):
        assert api.main(["tokenize", str(source), "--json"]) == 2
        assert "unrecognized arguments" in capsys.readouterr().err


class TestMessages:
    @pytest.mark.parametrize("verb", ["parse", "deps", "tokenize"])
    def test_missing_file(self, tmp_path, verb, capsys):
        missing = tmp_path / "none.pli"
        assert api.main([verb, str(missing)]) == 2
        assert capsys.readouterr().err == (
            f"lucille pl1 {verb}: error: file not found: {missing}\n"
        )

    def test_missing_directory(self, tmp_path, capsys):
        missing = tmp_path / "none"
        assert api.main(["batch", str(missing)]) == 2
        assert capsys.readouterr().err == (
            f"lucille pl1 batch: error: directory not found: {missing}\n"
        )

    def test_parse_dir_names_the_verb_typed(self, tmp_path, capsys, monkeypatch):
        from lucille.pl1.cli import parse as cli

        monkeypatch.setattr(cli, "_parse_member", lambda *a: "denied")
        (tmp_path / "a.pli").write_text("x", encoding="utf-8")
        assert api.main(["parse", str(tmp_path)]) == 2
        assert "lucille pl1 parse: error: cannot read a.pli: denied" in (
            capsys.readouterr().err
        )


class TestDiscovery:
    @pytest.fixture
    def tree(self, tmp_path):
        root = tmp_path / "src"
        (root / "sub").mkdir(parents=True)
        for name in ("a.pli", "b.pl1", "c.txt", "sub/d.pli", "sub/e.inc"):
            stem = name.rsplit("/", 1)[-1].split(".")[0].upper()
            (root / name).write_text(PROGRAM.format(name=stem), encoding="utf-8")
        return root

    def _names(self, capsys):
        return [p["file_name"] for p in _out(capsys)]

    def test_default_extensions(self, tree, no_project, capsys):
        assert api.main(["batch", str(tree)]) == 0
        assert self._names(capsys) == ["a.pli", "b.pl1", "sub/d.pli"]

    def test_extensions(self, tree, no_project, capsys):
        assert api.main(["batch", str(tree), "--extensions", "PLI"]) == 0
        assert self._names(capsys) == ["a.pli", "sub/d.pli"]

    def test_glob_adds_files(self, tree, no_project, capsys):
        assert api.main(["batch", str(tree), "--glob", "*.inc"]) == 0
        assert self._names(capsys) == ["a.pli", "b.pl1", "sub/d.pli", "sub/e.inc"]

    def test_exclude(self, tree, no_project, capsys):
        assert api.main(["parse", str(tree), "--exclude", "sub/*"]) == 0
        assert self._names(capsys) == ["a.pli", "b.pl1"]

    def test_jobs_gives_the_same_output(self, tree, no_project, capsys):
        assert api.main(["batch", str(tree), "--indent", "0"]) == 0
        serial = capsys.readouterr().out
        assert api.main(["batch", str(tree), "--indent", "0", "-j", "2"]) == 0
        assert capsys.readouterr().out == serial

    def test_jobs_must_be_positive(self, tree, capsys):
        assert api.main(["batch", str(tree), "--jobs", "0"]) == 2
        assert "must be at least 1" in capsys.readouterr().err


class TestConfig:
    @pytest.fixture
    def seen(self, monkeypatch):
        """The settings each PL1Parser is built with."""
        from lucille.pl1.cli import parse as cli

        calls: list[dict] = []
        real = cli.PL1Parser

        def spy(**kwargs):
            calls.append(kwargs)
            return real(**kwargs)

        monkeypatch.setattr(cli, "PL1Parser", spy)
        return calls

    def _config(self, directory, body):
        (directory / "lucille.toml").write_text(body, encoding="utf-8")

    def test_defaults(self, source, no_project, seen, capsys):
        assert api.main(["deps", str(source)]) == 0
        assert seen[0]["error_recovery"] is ErrorRecoveryMode.COLLECT_ALL
        assert seen[0]["margins"] == "auto"

    def test_config_table(self, source, no_project, seen, capsys):
        self._config(
            no_project, '[pl1]\nerror_recovery = "fail-fast"\nmargins = "2,72"\n'
        )
        assert api.main(["deps", str(source)]) == 0
        assert seen[0]["error_recovery"] is ErrorRecoveryMode.FAIL_FAST
        assert seen[0]["margins"] == (2, 72)

    def test_command_line_wins(self, source, no_project, seen, capsys):
        self._config(
            no_project, '[pl1]\nerror_recovery = "fail-fast"\nmargins = "2,72"\n'
        )
        argv = [
            "deps",
            str(source),
            "--error-recovery",
            "collect-all",
            "--margins",
            "none",
        ]
        assert api.main(argv) == 0
        assert seen[0]["error_recovery"] is ErrorRecoveryMode.COLLECT_ALL
        assert seen[0]["margins"] is None

    def test_no_config(self, source, no_project, seen, capsys):
        self._config(no_project, '[pl1]\nmargins = "none"\n')
        assert api.main(["deps", str(source), "--no-config"]) == 0
        assert seen[0]["margins"] == "auto"

    def test_config_file(self, source, tmp_path, no_project, seen, capsys):
        other = tmp_path / "elsewhere.toml"
        other.write_text('[pl1]\nmargins = "none"\n', encoding="utf-8")
        assert api.main(["--config", str(other), "deps", str(source)]) == 0
        assert seen[0]["margins"] is None

    def test_pyproject_table(self, source, no_project, seen, capsys):
        (no_project / "pyproject.toml").write_text(
            '[tool.lucille.pl1]\nmargins = "none"\n', encoding="utf-8"
        )
        assert api.main(["deps", str(source)]) == 0
        assert seen[0]["margins"] is None

    def test_config_and_no_config_cannot_be_combined(self, source, capsys):
        assert api.main(["deps", str(source), "--config", "x", "--no-config"]) == 2
        assert "not allowed with argument" in capsys.readouterr().err

    def test_extensions_from_config(self, tmp_path, no_project, capsys):
        root = tmp_path / "src"
        root.mkdir()
        (root / "a.pli").write_text(PROGRAM.format(name="A"), encoding="utf-8")
        (root / "b.xyz").write_text(PROGRAM.format(name="B"), encoding="utf-8")
        self._config(no_project, '[pl1]\nextensions = ["xyz"]\n')
        assert api.main(["batch", str(root)]) == 0
        assert [p["file_name"] for p in _out(capsys)] == ["b.xyz"]
        self._config(no_project, '[pl1]\nextensions = "pli, .XYZ"\n')
        assert api.main(["batch", str(root)]) == 0
        assert [p["file_name"] for p in _out(capsys)] == ["a.pli", "b.xyz"]

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ('[pl1]\nmargin = "none"\n', "unknown [pl1] key(s): margin"),
            ("[pl1]\nmargins = 72\n", "[pl1] margins must be a string"),
            ('[pl1]\nmargins = "72"\n', "[pl1] margins: expected auto, none or L,R"),
            ('[pl1]\nerror_recovery = "maybe"\n', "[pl1] error_recovery must be"),
            ("[pl1]\nextensions = 3\n", "[pl1] extensions must be"),
            ("pl1 = 1\n", "[pl1] must be a table"),
            ("[pl1\n", "not valid TOML"),
        ],
    )
    def test_bad_config(self, source, tmp_path, no_project, body, message, capsys):
        self._config(no_project, body)
        argv = (
            ["batch", str(tmp_path)] if "extensions" in body else ["deps", str(source)]
        )
        assert api.main(argv) == 2
        err = capsys.readouterr().err
        assert err.startswith(f"lucille pl1 {argv[0]}: error: ")
        assert message in err

    def test_missing_config_file(self, source, tmp_path, capsys):
        assert (
            api.main(["deps", str(source), "--config", str(tmp_path / "no.toml")]) == 2
        )
        assert capsys.readouterr().err.startswith("lucille pl1 deps: error: ")

    def test_bad_margins_flag(self, source, capsys):
        assert api.main(["deps", str(source), "--margins", "9,2"]) == 2
        assert "need 1 <= L <= R" in capsys.readouterr().err


# -- #149: tokenize on an unreadable file is a usage error, not a traceback ----


def _deny_reading(monkeypatch, path):
    """Make opening *path* fail as a file without read permission does."""
    import builtins

    real = builtins.open

    def fake_open(file, *args, **kwargs):
        if Path(file) == Path(path):
            raise PermissionError(13, "Permission denied", str(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)


class TestUnreadableFile:
    def test_tokenize_unreadable_file_exits_two(self, source, monkeypatch, capsys):
        _deny_reading(monkeypatch, source)
        assert api.main(["tokenize", str(source)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith(
            f"lucille pl1 tokenize: error: cannot read {source}: "
        )
        assert "Permission denied" in captured.err

    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_parse_and_deps_give_the_reason_issue_495(
        self, source, tmp_path, monkeypatch, capsys, verb
    ):
        """#495: an unreadable file is "cannot read <file>: <reason>", as
        tokenize says, not "failed to parse", and nothing goes to stdout."""
        other = tmp_path / "other.pli"
        other.write_text(PROGRAM.format(name="Q"), encoding="utf-8")
        _deny_reading(monkeypatch, source)
        assert api.main([verb, str(source), str(other)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == (
            f"lucille pl1 {verb}: error: cannot read {source}: "
            f"[Errno 13] Permission denied: {str(source)!r}\n"
        )

    @pytest.mark.skipif(
        sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
        reason="chmod 000 does not block reading on Windows or as root",
    )
    def test_tokenize_chmod_000_file(self, source, capsys):
        source.chmod(0)
        try:
            assert api.main(["tokenize", str(source)]) == 2
        finally:
            source.chmod(0o644)
        assert "cannot read" in capsys.readouterr().err
