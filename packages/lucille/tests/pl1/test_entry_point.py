"""lucille.pl1.api.main: the pl1 command line as one call, flags anywhere."""

import json

import pytest

from lucille.pl1 import api

PROGRAM = "P: PROC OPTIONS(MAIN);\n  CALL {name};\nEND P;\n"


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "p.pli"
    path.write_text(PROGRAM.format(name="SUB1"), encoding="utf-8")
    return path


def _out(capsys):
    return json.loads(capsys.readouterr().out)


class TestMain:
    def test_parse_returns_zero(self, source, capsys):
        assert api.main(["parse", str(source)]) == 0
        assert _out(capsys)["program_name"] == "P"

    def test_help_returns_zero_with_prog(self, capsys):
        assert api.main(["parse", "--help"], prog="lucille pl1") == 0
        assert capsys.readouterr().out.startswith("usage: lucille pl1 parse ")

    def test_usage_error_returns_two(self, capsys):
        assert api.main(["parse"]) == 2
        assert "usage: lucille pl1 parse" in capsys.readouterr().err

    def test_unknown_verb_returns_two(self, capsys):
        assert api.main(["nope"]) == 2
        capsys.readouterr()

    def test_missing_file_returns_two(self, tmp_path, capsys):
        assert api.main(["deps", str(tmp_path / "none.pli")]) == 2
        assert "file not found" in capsys.readouterr().err

    def test_command_help_lists_the_verbs(self):
        assert set(api.command_help()) == {"parse", "deps"}
        assert all(api.command_help().values())


class TestProgName:
    @pytest.mark.parametrize("verb", ["parse", "deps", "tokenize", "batch"])
    def test_verb_in_prog_is_not_repeated(self, verb, capsys):
        assert api.main([verb, "--help"], prog=f"lucille pl1 {verb}") == 0
        usage = capsys.readouterr().out.splitlines()[0]
        assert usage.startswith(f"usage: lucille pl1 {verb} ")
        assert f"{verb} {verb}" not in usage

    def test_other_prog_kept(self, capsys):
        assert api.main(["--help"], prog="pl1-tool") == 0
        assert capsys.readouterr().out.startswith("usage: pl1-tool ")


class TestFlagsAfterSubcommand:
    def test_indent_and_no_raw(self, source, capsys):
        assert api.main(["parse", str(source), "--indent", "4", "--no-raw"]) == 0
        out = capsys.readouterr().out
        assert "\n    " in out
        assert all(c["raw_statement"] == "" for c in json.loads(out)["calls"])

    def test_equals_form(self, source, capsys):
        assert api.main(["deps", str(source), "--indent=0"]) == 0
        assert capsys.readouterr().out.count("\n") == 1

    def test_after_wins_over_before(self, source, capsys):
        assert api.main(["--indent", "0", "deps", str(source), "--indent", "4"]) == 0
        assert "\n    " in capsys.readouterr().out

    def test_before_kept_when_not_repeated(self, source, capsys):
        assert api.main(["--indent", "0", "--no-raw", "parse", str(source)]) == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        assert all(c["raw_statement"] == "" for c in json.loads(out)["calls"])

    def test_margins_after(self, tmp_path, capsys):
        path = tmp_path / "m.pli"
        path.write_text(" " + PROGRAM.format(name="SUB1"), encoding="utf-8")
        assert api.main(["tokenize", str(path), "--margins", "2,72"]) == 0
        assert "'P'" in capsys.readouterr().out

    def test_bad_margins_after_is_a_usage_error(self, source, capsys):
        assert api.main(["parse", str(source), "--margins", "9"]) == 2
        assert "--margins" in capsys.readouterr().err

    def test_error_recovery_after(self, source, monkeypatch, capsys):
        seen = {}
        from lucille.pl1.cli import parse as cli

        real = cli.PL1Parser

        def spy(**kwargs):
            seen.update(kwargs)
            return real(**kwargs)

        monkeypatch.setattr(cli, "PL1Parser", spy)
        assert api.main(["deps", str(source), "--error-recovery", "collect-all"]) == 0
        assert seen["error_recovery"] is api.ErrorRecoveryMode.COLLECT_ALL
        capsys.readouterr()


class TestParseDirectory:
    def test_parse_dir_is_batch(self, tmp_path, capsys):
        (tmp_path / "a.pli").write_text(PROGRAM.format(name="A"), encoding="utf-8")
        (tmp_path / "b.pl1").write_text(PROGRAM.format(name="B"), encoding="utf-8")
        assert api.main(["parse", str(tmp_path)]) == 0
        assert [p["file_name"] for p in _out(capsys)] == ["a.pli", "b.pl1"]

    def test_parse_dir_with_batch_flags(self, tmp_path, capsys):
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.xxx").write_text(PROGRAM.format(name="A"), encoding="utf-8")
        out = tmp_path / "out.json"
        argv = [
            "--indent",
            "0",
            "parse",
            str(src),
            "--extensions",
            "xxx",
            "-o",
            str(out),
        ]
        assert api.main(argv) == 0
        assert json.loads(out.read_text(encoding="utf-8"))[0]["file_name"] == "a.xxx"
        assert "Wrote 1 program(s)" in capsys.readouterr().err

    def test_value_of_a_flag_is_not_taken_for_the_directory(
        self, tmp_path, source, capsys
    ):
        # "-o DIR" names the output, not a directory to scan.
        assert api.main(["parse", str(source), "-o", str(tmp_path)]) == 2
        assert "lucille pl1 parse: error: cannot write" in capsys.readouterr().err

    def test_deps_of_a_directory_is_not_batch(self, tmp_path, capsys):
        assert api.main(["deps", str(tmp_path)]) == 2
        assert "file not found" in capsys.readouterr().err
