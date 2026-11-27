"""Tests for the CLI interface and lexer warning paths."""

import json
import warnings
from pathlib import Path

import pytest

from lucille.pl1.cli import main
from lucille.pl1.lexer import Lexer

SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples/pl1"


# -- CLI: parse subcommand --


class TestCliParse:
    def test_parse_single_file(self, capsys):
        rc = main(["parse", str(SAMPLES_DIR / "sample1.pl1")])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["program_name"] == "ORDER_PROC"

    def test_parse_multiple_files(self, capsys):
        rc = main(
            [
                "parse",
                str(SAMPLES_DIR / "sample1.pl1"),
                str(SAMPLES_DIR / "sample2.pl1"),
            ]
        )
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert isinstance(data, list)
        assert len(data) == 2

    def test_parse_file_not_found(self, capsys):
        rc = main(["parse", "/nonexistent/file.pl1"])
        assert rc == 2
        assert "not found" in capsys.readouterr().err

    def test_parse_no_raw(self, capsys):
        rc = main(["--no-raw", "parse", str(SAMPLES_DIR / "sample1.pl1")])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        for call in data["calls"]:
            assert call["raw_statement"] == ""

    def test_parse_custom_indent(self, capsys):
        rc = main(["--indent", "4", "parse", str(SAMPLES_DIR / "sample1.pl1")])
        assert rc == 0
        out = capsys.readouterr().out
        assert "\n    " in out


# -- CLI: deps subcommand --


class TestCliDeps:
    def test_deps_single_file(self, capsys):
        rc = main(["deps", str(SAMPLES_DIR / "sample1.pl1")])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "dependencies" in data
        assert data["program_name"] == "ORDER_PROC"

    def test_deps_calls_only(self, capsys):
        rc = main(["deps", "--calls-only", str(SAMPLES_DIR / "sample1.pl1")])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "call_targets" in data
        assert "dependencies" not in data

    def test_deps_multiple_files(self, capsys):
        rc = main(
            ["deps", str(SAMPLES_DIR / "sample1.pl1"), str(SAMPLES_DIR / "sample2.pl1")]
        )
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert isinstance(data, list)
        assert len(data) == 2

    def test_deps_file_not_found(self, capsys):
        rc = main(["deps", "/nonexistent/file.pl1"])
        assert rc == 2


# -- CLI: batch subcommand --


class TestCliBatch:
    def test_batch_stdout(self, capsys):
        rc = main(["batch", str(SAMPLES_DIR)])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert isinstance(data, list)
        assert len(data) >= 3

    def test_batch_output_file(self, capsys, tmp_path):
        out_file = tmp_path / "result.json"
        rc = main(["batch", str(SAMPLES_DIR), "-o", str(out_file)])
        assert rc == 0
        data = json.loads(out_file.read_text())
        assert isinstance(data, list)
        assert len(data) >= 3
        assert "program(s)" in capsys.readouterr().err

    def test_batch_dir_not_found(self, capsys):
        rc = main(["batch", "/nonexistent/directory"])
        assert rc == 2
        assert "not found" in capsys.readouterr().err

    def test_batch_custom_extensions(self, capsys, tmp_path):
        test_file = tmp_path / "test.xxx"
        test_file.write_text("MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;")
        rc = main(["batch", str(tmp_path), "--extensions", ".xxx"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1
        assert data[0]["program_name"] == "MAIN"


# -- Lexer: unterminated string/comment warnings --


class TestUnterminatedWarnings:
    def test_unterminated_string_warns(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            Lexer("'unterminated string").tokenize()
            assert len(w) == 1
            assert "Unterminated string" in str(w[0].message)

    def test_unterminated_block_comment_warns(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            Lexer("/* unterminated comment").tokenize()
            assert len(w) == 1
            assert "Unterminated block comment" in str(w[0].message)

    def test_unterminated_string_still_produces_token(self):
        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            tokens = Lexer("CALL 'PROG").tokenize()
            types = [t.type.name for t in tokens]
            assert "CALL" in types
            assert "STRING_LITERAL" in types

    def test_terminated_string_no_warning(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            Lexer("'hello'").tokenize()
            assert len(w) == 0

    def test_terminated_comment_no_warning(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            Lexer("/* ok */").tokenize()
            assert len(w) == 0


# -- #39: tokenize honours margins; --margins flag --------------------------


@pytest.fixture
def numbered(tmp_path):
    lines = [" MAINP: PROC OPTIONS(MAIN);", "   CALL SUBA;", " END MAINP;"]
    path = tmp_path / "num.pli"
    path.write_text(
        "\n".join(
            line.ljust(72) + f"{(n + 1) * 100:08d}" for n, line in enumerate(lines)
        )
    )
    return path


def test_tokenize_applies_margins_issue_39(numbered, capsys):
    assert main(["tokenize", str(numbered)]) == 0
    assert "00000100" not in capsys.readouterr().out


def test_tokenize_margins_none_shows_sequence_issue_39(numbered, capsys):
    assert main(["--margins", "none", "tokenize", str(numbered)]) == 0
    assert "00000100" in capsys.readouterr().out


def test_margins_flag_explicit_issue_39(numbered, capsys):
    assert main(["--margins", "2,72", "deps", str(numbered)]) == 0
    assert json.loads(capsys.readouterr().out)["dependencies"] == ["SUBA"]


@pytest.mark.parametrize("bad", ["x", "5", "9,3", "0,72"])
def test_margins_flag_rejects_bad_values_issue_39(bad, numbered):
    with pytest.raises(SystemExit):
        main(["--margins", bad, "deps", str(numbered)])


def test_tokenize_blanks_panvalet_include_issue_57(tmp_path, capsys):
    src = tmp_path / "t.pli"
    src.write_text(" P: PROC OPTIONS(MAIN);\n -INC REALMEM\n   CALL A;\n END P;\n")
    assert main(["tokenize", str(src)]) == 0
    out = capsys.readouterr().out
    assert "REALMEM" not in out
    assert "UNKNOWN" not in out
    assert "'A'" in out


# -- #445: what reading a file warned is on stderr and exits 1 --

EBCDIC_RECORDS = [
    " MAIN: PROC OPTIONS(MAIN);",
    "   CALL SUBA;",
    "   CALL SUBB;",
    " END MAIN;",
]


@pytest.fixture
def unframed_ebcdic(tmp_path):
    """Four 79-column cp037 records with no separators: 316 bytes, not a
    multiple of 80, so no record length can be inferred."""
    path = tmp_path / "ebc.pli"
    path.write_bytes("".join(r.ljust(79) for r in EBCDIC_RECORDS).encode("cp037"))
    return path


class TestSourceDecodeWarnings:
    @pytest.mark.parametrize("verb", ["parse", "deps", "tokenize"])
    def test_an_unframed_ebcdic_member_warns_and_exits_one(
        self, unframed_ebcdic, verb, capsys
    ):
        assert main([verb, str(unframed_ebcdic)]) == 1
        err = capsys.readouterr().err
        # #485: the message names the file, so no "<file>: " prefix repeats it.
        assert err.startswith(
            f"lucille pl1 {verb}: warning: '{unframed_ebcdic}' has no record separators"
        )
        assert err.count(str(unframed_ebcdic)) == 1
        assert err.count("\n") == 1

    def test_parse_errors_lists_the_warning(self, unframed_ebcdic, capsys):
        assert main(["parse", "--errors", str(unframed_ebcdic)]) == 1
        (message,) = json.loads(capsys.readouterr().out)["warnings"]
        assert "316 characters" in message

    @pytest.mark.parametrize("jobs", ["1", "2"])
    def test_batch(self, unframed_ebcdic, tmp_path, jobs, capsys):
        (tmp_path / "clean.pli").write_text("C: PROC; CALL X; END C;\n")
        assert main(["batch", str(tmp_path), "-j", jobs]) == 1
        captured = capsys.readouterr()
        assert len(json.loads(captured.out)) == 2
        assert captured.err.startswith(
            f"lucille pl1 batch: warning: '{unframed_ebcdic}' has no record"
        )
        assert "ebc.pli: '" not in captured.err
        assert captured.err.count("\n") == 1
