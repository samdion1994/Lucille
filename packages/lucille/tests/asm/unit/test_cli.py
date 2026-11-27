"""lucille.asm.api.main: the asm command line (parse, deps, lint, analyze)."""

import json
import os
import sys
from pathlib import Path

import pytest

from lucille.asm import api

SOURCE = (
    "MYPGM    CSECT\n"
    "         CALL  SUBPGM\n"
    "         LINK  EP=OTHER\n"
    "         COPY  MYCOPY\n"
    "         END\n"
)


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "MYPGM.asm"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def _out(capsys):
    return json.loads(capsys.readouterr().out)


class TestParse:
    def test_one_file_is_an_object(self, program, capsys):
        assert api.main(["parse", str(program)]) == 0
        data = _out(capsys)
        assert data["success"] is True
        assert data["ast"]["program_name"] == "MYPGM"

    def test_two_files_are_a_list(self, program, capsys):
        assert api.main(["parse", str(program), str(program)]) == 0
        assert len(_out(capsys)) == 2

    def test_indent_zero_is_one_line(self, program, capsys):
        assert api.main(["parse", str(program), "--indent", "0"]) == 0
        assert capsys.readouterr().out.count("\n") == 1

    @pytest.mark.parametrize("flag", [["--format", "json"], ["--json"]])
    def test_format_json(self, program, flag, capsys):
        assert api.main(["parse", str(program), *flag]) == 0
        assert _out(capsys)["success"] is True

    def test_format_and_json_cannot_be_combined(self, program, capsys):
        assert api.main(["parse", str(program), "--json", "--format", "json"]) == 2
        assert "not allowed with argument" in capsys.readouterr().err

    def test_other_formats_are_rejected(self, program, capsys):
        assert api.main(["parse", str(program), "--format", "text"]) == 2
        assert "invalid choice" in capsys.readouterr().err

    def test_output_file(self, program, tmp_path, capsys):
        out = tmp_path / "sub" / "out.json"
        assert api.main(["deps", str(program), "-o", str(out)]) == 0
        assert capsys.readouterr().out == ""
        assert json.loads(out.read_text(encoding="utf-8"))["program_name"] == "MYPGM"

    def test_unwritable_output(self, program, tmp_path, capsys):
        assert api.main(["parse", str(program), "-o", str(tmp_path)]) == 2
        assert capsys.readouterr().err.startswith(
            "lucille asm parse: error: cannot write"
        )

    def test_negative_indent_is_rejected(self, program, capsys):
        assert api.main(["parse", str(program), "--indent", "-1"]) == 2
        assert "must be at least 0" in capsys.readouterr().err

    def test_missing_file(self, tmp_path, capsys):
        missing = tmp_path / "none.asm"
        assert api.main(["parse", str(missing)]) == 2
        assert capsys.readouterr().err == (
            f"lucille asm parse: error: file not found: {missing}\n"
        )

    def test_failed_parse_exits_two(self, program, monkeypatch, capsys):
        from lucille.asm import cli
        from lucille.asm.plugins.errors import ParseError
        from lucille.asm.plugins.result import ParseResult

        def failing(source, filename=None, macro_paths=None, recovery_mode=None):
            return ParseResult(errors=[ParseError("boom")])

        monkeypatch.setattr(cli, "parse_hlasm", failing)
        assert api.main(["parse", str(program)]) == 2
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err.startswith(f"lucille asm parse: error: {program}: ")
        assert "boom" in out.err


@pytest.fixture
def failing_call(monkeypatch):
    """The CALL statement (line 2) fails to build."""
    from lucille.asm.parser import HlasmParser

    original = HlasmParser._build_statement

    def build(item):
        if item.stmt.line == 2:
            raise ValueError("bad statement")
        return original(item)

    monkeypatch.setattr(HlasmParser, "_build_statement", staticmethod(build))


class TestErrorRecovery:
    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_collect_all_is_the_default(self, program, failing_call, verb, capsys):
        assert api.main([verb, str(program)]) == 1
        out = capsys.readouterr()
        data = json.loads(out.out)
        deps = data["dependencies"] if verb == "deps" else data["ast"]["dependencies"]
        targets = {d["target"] for d in deps}
        assert "SUBPGM" not in targets
        assert {"OTHER", "MYCOPY"} <= targets
        assert out.err.startswith(f"lucille asm {verb}: error: {program}: ")
        assert "Parser error: bad statement; statement skipped" in out.err

    def test_fail_fast(self, program, failing_call, capsys):
        argv = ["deps", str(program), "--error-recovery", "fail-fast"]
        assert api.main(argv) == 2
        out = capsys.readouterr()
        assert out.out == ""
        assert "bad statement" in out.err

    def test_clean_source_exits_zero_in_both_modes(self, program, capsys):
        for mode in ("fail-fast", "collect-all"):
            assert api.main(["deps", str(program), "--error-recovery", mode]) == 0
        assert capsys.readouterr().err == ""

    def test_bad_mode(self, program, capsys):
        assert api.main(["deps", str(program), "--error-recovery", "maybe"]) == 2
        assert "invalid choice" in capsys.readouterr().err


class TestDeps:
    def test_dependencies(self, program, capsys):
        assert api.main(["deps", str(program)]) == 0
        data = _out(capsys)
        assert data["file"] == str(program)
        assert data["program_name"] == "MYPGM"
        targets = {d["target"] for d in data["dependencies"]}
        assert {"SUBPGM", "OTHER", "MYCOPY"} <= targets

    def test_macro_path_is_used(self, tmp_path, capsys):
        maclib = tmp_path / "maclib"
        maclib.mkdir()
        (maclib / "MYMAC.mac").write_text(
            "         MACRO\n         MYMAC\n         CALL  FROMMAC\n         MEND\n",
            encoding="utf-8",
        )
        src = tmp_path / "P.asm"
        src.write_text(
            "P        CSECT\n         MYMAC\n         END\n", encoding="utf-8"
        )
        assert api.main(["deps", str(src), "--macro-path", str(maclib)]) == 0
        targets = {d["target"] for d in _out(capsys)["dependencies"]}
        assert "FROMMAC" in targets

    def test_missing_macro_path_warns(self, program, tmp_path, capsys):
        typo = tmp_path / "mca"
        assert api.main(["deps", str(program), "--macro-path", str(typo)]) == 1
        out = capsys.readouterr()
        assert json.loads(out.out)["program_name"] == "MYPGM"
        # The library warning comes first; the program's COPY MYCOPY then
        # warns as a member not found.
        assert out.err == (
            f"lucille asm deps: warning: --macro-path {typo} "
            "is not an existing directory\n"
            f"lucille asm deps: warning: {program}: "
            "COPY MYCOPY at line 4 not expanded: member not found in the library\n"
        )

    def test_macro_path_that_is_a_file_warns_once_per_entry(
        self, program, tmp_path, capsys
    ):
        good = tmp_path / "maclib"
        good.mkdir()
        argv = ["parse", str(program), str(program)]
        argv += ["--macro-path", str(good), "--macro-path", str(program)]
        assert api.main(argv) == 1
        err = capsys.readouterr().err
        message = (
            f"lucille asm parse: warning: --macro-path {program} "
            "is not an existing directory\n"
        )
        # Once per entry; the program, given twice, warns of its COPY twice.
        missing = (
            f"lucille asm parse: warning: {program}: "
            "COPY MYCOPY at line 4 not expanded: member not found in the library\n"
        )
        assert err == message + missing * 2

    def test_missing_env_maclib_entry_warns(
        self, program, tmp_path, monkeypatch, capsys
    ):
        good = tmp_path / "maclib"
        good.mkdir()
        typo = tmp_path / "nope"
        monkeypatch.setenv("HLASM_MACLIB_PATH", os.pathsep.join([str(good), str(typo)]))
        assert api.main(["deps", str(program)]) == 1
        assert capsys.readouterr().err == (
            f"lucille asm deps: warning: $HLASM_MACLIB_PATH entry {typo} "
            "is not an existing directory\n"
            f"lucille asm deps: warning: {program}: "
            "COPY MYCOPY at line 4 not expanded: member not found in the library\n"
        )

    def test_env_maclib_ignored_with_macro_path(
        self, program, tmp_path, monkeypatch, capsys
    ):
        good = tmp_path / "maclib"
        good.mkdir()
        (good / "MYCOPY.cpy").write_text("         DC    F'1'\n", encoding="utf-8")
        monkeypatch.setenv("HLASM_MACLIB_PATH", str(tmp_path / "nope"))
        assert api.main(["deps", str(program), "--macro-path", str(good)]) == 0
        assert capsys.readouterr().err == ""

    def test_copy_member_missing_from_the_library_warns(self, tmp_path, capsys):
        maclib = tmp_path / "maclib"
        maclib.mkdir()
        (maclib / "REGS.cpy").write_text("         CALL  PROGZ\n", encoding="utf-8")
        src = tmp_path / "t.asm"
        src.write_text(
            "T        CSECT\n         COPY  REGS\n         COPY  MISSING\n         END\n",
            encoding="utf-8",
        )
        assert api.main(["deps", str(src), "--macro-path", str(maclib)]) == 1
        out = capsys.readouterr()
        message = "COPY MISSING at line 3 not expanded: member not found in the library"
        data = json.loads(out.out)
        assert {"PROGZ", "MISSING"} <= {d["target"] for d in data["dependencies"]}
        assert data["warnings"] == [message]
        assert out.err == f"lucille asm deps: warning: {src}: {message}\n"


class TestNotSupported:
    @pytest.mark.parametrize("verb", ["lint", "analyze"])
    @pytest.mark.parametrize("extra", [[], ["x.asm"], ["--help"], ["--anything"]])
    def test_exit_two(self, verb, extra, capsys):
        assert api.main([verb, *extra], prog="lucille asm") == 2
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == f"lucille asm {verb}: error: not yet supported for HLASM\n"


class TestUsage:
    def test_help_returns_zero(self, capsys):
        assert api.main(["--help"]) == 0
        assert capsys.readouterr().out.startswith("usage: lucille asm ")

    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_verb_help(self, verb, capsys):
        assert api.main([verb, "--help"]) == 0
        out = capsys.readouterr().out
        assert out.startswith(f"usage: lucille asm {verb} ")
        for flag in (
            "--macro-path",
            "--format",
            "--json",
            "--output",
            "--error-recovery",
        ):
            assert flag in out

    def test_no_verb_is_a_usage_error(self, capsys):
        assert api.main([]) == 2
        assert "usage: lucille asm" in capsys.readouterr().err

    def test_unknown_verb(self, capsys):
        assert api.main(["nope"]) == 2
        capsys.readouterr()

    def test_command_help(self):
        assert list(api.command_help()) == ["parse", "deps", "lint", "analyze"]


# -- #156: parse warnings reach stderr, the deps output and the exit code ------

UNEXPANDED = (
    "         MACRO\n"
    "         BAD   &P\n"
    "         AIF   (&UNDEF EQ 1).X\n"
    "         CALL  HIDDEN\n"
    ".X       ANOP\n"
    "         MEND\n"
    "         BAD   1\n"
    "         CALL  VISIBLE\n"
    "         END\n"
    "         CALL  AFTER\n"
)
_AIF_REASON = "AIF condition: undefined variable symbol &UNDEF"
_NOT_EXPANDED = f"Macro BAD at line 7 not expanded: {_AIF_REASON}"


@pytest.fixture
def unexpanded(tmp_path):
    path = tmp_path / "t.asm"
    path.write_text(UNEXPANDED, encoding="utf-8")
    return path


class TestWarnings:
    def test_deps_reports_an_unexpanded_macro(self, unexpanded, capsys):
        assert api.main(["deps", str(unexpanded)]) == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert [d["target"] for d in data["dependencies"]] == ["VISIBLE"]
        assert data["warnings"] == [
            _NOT_EXPANDED,
            "1 statement(s) after END were ignored",
        ]
        assert captured.err == (
            f"lucille asm deps: warning: {unexpanded}: {_NOT_EXPANDED}\n"
            f"lucille asm deps: warning: {unexpanded}: "
            "1 statement(s) after END were ignored\n"
        )

    def test_parse_prints_warnings_to_stderr(self, unexpanded, capsys):
        assert api.main(["parse", str(unexpanded)]) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out)["warnings"][0] == _NOT_EXPANDED
        assert f"lucille asm parse: warning: {unexpanded}: {_NOT_EXPANDED}" in (
            captured.err
        )

    def test_clean_file_has_empty_warnings_and_exits_zero(self, program, capsys):
        assert api.main(["deps", str(program)]) == 0
        captured = capsys.readouterr()
        assert json.loads(captured.out)["warnings"] == []
        assert captured.err == ""

    def test_one_file_with_warnings_makes_the_run_exit_one(
        self, program, unexpanded, capsys
    ):
        assert api.main(["deps", str(program), str(unexpanded)]) == 1
        data = json.loads(capsys.readouterr().out)
        assert [entry["warnings"] != [] for entry in data] == [False, True]


# -- #149: an unreadable file is a usage error, not a traceback ----------------


def _deny_reading(monkeypatch, name):
    import builtins

    real = builtins.open

    def fake_open(file, *args, **kwargs):
        if Path(file).name == name:
            raise PermissionError(13, "Permission denied", str(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)


class TestUnreadableFile:
    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_unreadable_file_exits_two_with_a_message(
        self, program, tmp_path, monkeypatch, verb, capsys
    ):
        bad = tmp_path / "bad.asm"
        bad.write_text(SOURCE, encoding="utf-8")
        _deny_reading(monkeypatch, "bad.asm")
        assert api.main([verb, str(program), str(bad)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith(
            f"lucille asm {verb}: error: cannot read {bad}: "
        )
        assert "Permission denied" in captured.err
        assert "Traceback" not in captured.err

    @pytest.mark.skipif(
        sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
        reason="chmod 000 does not block reading on Windows or as root",
    )
    def test_chmod_000_file(self, tmp_path, capsys):
        bad = tmp_path / "bad.asm"
        bad.write_text(SOURCE, encoding="utf-8")
        bad.chmod(0)
        try:
            assert api.main(["deps", str(bad)]) == 2
        finally:
            bad.chmod(0o644)
        assert "cannot read" in capsys.readouterr().err


# -- #445: a source decode warning reaches stderr, deps and the exit code -----


def _unframed_ebcdic(path):
    """Four 79-column cp037 records with no separators: an FB 80 member whose
    records lost a trailing blank, 316 bytes, not a multiple of 80."""
    records = ["PGM      CSECT", "         CALL  SUBA", "         CALL  SUBB"]
    records.append("         END")
    path.write_bytes("".join(r.ljust(79) for r in records).encode("cp037"))
    return path


class TestSourceDecodeWarnings:
    @pytest.mark.parametrize("verb", ["parse", "deps"])
    def test_an_unframed_ebcdic_member_warns_and_exits_one(
        self, tmp_path, verb, capsys
    ):
        path = _unframed_ebcdic(tmp_path / "ebc.asm")
        assert api.main([verb, str(path)]) == 1
        captured = capsys.readouterr()
        (message,) = json.loads(captured.out)["warnings"]
        assert message.startswith(f"'{path}' has no record separators")
        assert "316 characters" in message
        # #485: the message names the file, so no "<file>: " prefix repeats it.
        assert captured.err == f"lucille asm {verb}: warning: {message}\n"
