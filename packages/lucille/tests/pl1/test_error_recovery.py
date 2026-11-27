"""Error recovery: COLLECT_ALL keeps a partial AST, FAIL_FAST stops.

The walker is a tolerant scanner that does not raise on malformed PL/I, so
these tests make a statement fail by patching a statement parser.
"""

import json
import warnings

import pytest

import lucille.pl1.parser as parser_module
from lucille.pl1 import ErrorRecoveryMode, PL1Parser, parse_files, parse_pl1
from lucille.pl1.cli import main
from lucille.pl1.lexer import Lexer
from lucille.pl1.parsers.statements.call_parser import CallStatementParser
from lucille.pl1.plugins.options import MemoryConfiguration

SOURCE = """MAIN: PROC OPTIONS(MAIN);
  CALL A;
  CALL BAD1;
  CALL C;
END MAIN;
"""


@pytest.fixture
def failing_calls(monkeypatch):
    """CALL BAD... raises inside the CALL statement parser."""
    real = CallStatementParser.parse_from_tokens

    def flaky(self, tokens, pos, source, ctx_stack):
        if tokens[pos + 1].value.upper().startswith("BAD"):
            raise RuntimeError("boom")
        return real(self, tokens, pos, source, ctx_stack)

    monkeypatch.setattr(CallStatementParser, "parse_from_tokens", flaky)


def collect_all() -> PL1Parser:
    return PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)


def targets(result) -> list[str]:
    return [c.target for c in result.ast.calls]


class TestFailFast:
    def test_default_mode_is_fail_fast(self):
        assert PL1Parser().error_recovery is ErrorRecoveryMode.FAIL_FAST

    def test_failure_ends_the_parse_without_an_ast(self, failing_calls):
        result = PL1Parser().parse(SOURCE)
        assert result.ast is None
        assert not result.success
        assert len(result.errors) == 1
        error = result.errors[0]
        assert error.message == "Parser error: boom"
        assert (error.line_number, error.column) == (1, 1)
        assert result.statistics.error_count == 1

    def test_resolution_pass_failure_ends_the_parse(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("alias boom")

        monkeypatch.setattr(PL1Parser, "_resolve_aliases", boom)
        result = PL1Parser().parse(SOURCE)
        assert result.ast is None
        assert result.errors[0].message == "Parser error: alias boom"

    def test_clean_source_is_unaffected(self):
        for mode in ErrorRecoveryMode:
            result = PL1Parser(error_recovery=mode).parse(SOURCE)
            assert result.success
            assert targets(result) == ["A", "BAD1", "C"]


class TestCollectAll:
    def test_failed_statement_is_skipped_and_the_rest_kept(self, failing_calls):
        result = collect_all().parse(SOURCE)
        assert result.ast is not None
        assert not result.success
        assert targets(result) == ["A", "C"]
        assert result.ast.program_name == "MAIN"
        assert len(result.errors) == 1
        error = result.errors[0]
        assert error.message == "Parser error: boom; statement skipped"
        assert (error.line_number, error.column) == (3, 3)
        assert result.statistics.error_count == 1
        assert result.statistics.tokens_processed > 0

    def test_every_failed_statement_is_recorded(self, failing_calls):
        src = "CALL BAD1;\nCALL A;\nCALL BAD2;\nCALL B;\n"
        result = collect_all().parse(src)
        assert targets(result) == ["A", "B"]
        assert [e.line_number for e in result.errors] == [1, 3]

    def test_per_call_override(self, failing_calls):
        parser = PL1Parser()
        result = parser.parse(SOURCE, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
        assert targets(result) == ["A", "C"]
        # The override lasts one parse; the next parse uses the parser's mode.
        assert parser.error_recovery is ErrorRecoveryMode.FAIL_FAST
        assert parser.parse(SOURCE).ast is None

    def test_a_string_names_the_mode(self, failing_calls):
        parser = PL1Parser(error_recovery="collect-all")
        assert parser.error_recovery is ErrorRecoveryMode.COLLECT_ALL
        assert targets(parser.parse(SOURCE)) == ["A", "C"]
        with pytest.raises(ValueError):
            PL1Parser(error_recovery="sometimes")

    def test_parse_pl1_passes_the_mode(self, failing_calls):
        result = parse_pl1(SOURCE, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
        assert targets(result) == ["A", "C"]

    def test_skipped_statement_still_closes_its_if(self, failing_calls):
        # The ';' of the skipped CALL ends the single-statement IF, so the
        # next CALL is not nested in it.
        src = "IF X THEN CALL BAD1;\nCALL C;\n"
        result = collect_all().parse(src)
        (call,) = result.ast.calls
        assert call.target == "C"
        assert call.nesting == []

    def test_a_failure_after_the_header_keeps_the_next_statement(self, monkeypatch):
        # The PROC branch moves past the header before _declare_params runs;
        # recovery resumes from the header, so CALL X is not swallowed.
        import lucille.pl1.parser as parser_module

        real = parser_module._declare_params
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:  # Q's header
                raise RuntimeError("boom")
            return real(*args, **kwargs)

        monkeypatch.setattr(parser_module, "_declare_params", flaky)
        src = (
            "P: PROC;\n  Q: PROC(A);\n    CALL X;\n  END Q;\n"
            "  CALL Y;\nEND P;\nCALL Z;\n"
        )
        result = collect_all().parse(src)
        assert sorted(targets(result)) == ["X", "Y", "Z"]
        assert len(result.errors) == 1

    def test_a_failure_at_the_last_token_keeps_the_ast(self, monkeypatch):
        import lucille.pl1.parser as parser_module

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(parser_module, "_declare_params", boom)
        result = collect_all().parse("CALL A;\nP: PROC(X);")
        assert result.ast is not None
        assert targets(result) == ["A"]

    def test_a_failed_do_header_keeps_the_enclosing_nesting(self, monkeypatch):
        # The failing DO pushes nothing, but its END is still walked: a
        # stand-in frame takes that END, so the outer DO still encloses
        # CALL R.
        import lucille.pl1.parser as parser_module

        real = parser_module.collect_condition

        def flaky(tokens, pos, stop):
            if tokens[pos].value.upper() == "BADCOND":
                raise RuntimeError("boom")
            return real(tokens, pos, stop)

        monkeypatch.setattr(parser_module, "collect_condition", flaky)
        src = (
            "DO I = 1 TO 2;\n  DO BADCOND;\n    CALL Q;\n  END;\n"
            "  CALL R;\nEND;\nCALL S;\n"
        )
        result = collect_all().parse(src)
        by_target = {c.target: c for c in result.ast.calls}
        assert [n.type for n in by_target["R"].nesting] == ["DO"]
        assert by_target["S"].nesting == []

    def test_a_failed_pass_restores_the_calls(self, monkeypatch):
        import lucille.pl1.parser as parser_module

        def half(program, aliases, scopes):
            program.calls[0].target = "CHANGED"
            raise RuntimeError("boom")

        monkeypatch.setattr(
            parser_module.PL1Parser, "_resolve_aliases", staticmethod(half)
        )
        result = collect_all().parse("CALL A;\nCALL B;\n")
        assert targets(result) == ["A", "B"]
        assert "alias resolution" in str(result.errors[0])

    def test_skipped_statement_inside_a_do_group(self, failing_calls):
        src = "DO I = 1 TO 2;\n  CALL BAD1;\n  CALL C;\nEND;\nCALL D;\n"
        result = collect_all().parse(src)
        by_target = {c.target: c for c in result.ast.calls}
        assert [n.type for n in by_target["C"].nesting] == ["DO"]
        assert by_target["D"].nesting == []

    def test_failure_in_the_last_statement_without_a_semicolon(self, failing_calls):
        result = collect_all().parse("CALL A;\nCALL BAD1")
        assert targets(result) == ["A"]
        assert result.errors[0].line_number == 2

    def test_failure_on_a_semicolon_resumes_after_it(self, monkeypatch):
        calls = {"n": 0}
        real = PL1Parser._peek_next_meaningful

        def flaky(tokens, pos):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("peek boom")
            return real(tokens, pos)

        monkeypatch.setattr(PL1Parser, "_peek_next_meaningful", staticmethod(flaky))
        result = collect_all().parse("IF X THEN CALL A;\nCALL B;\n")
        assert [c.target for c in result.ast.calls] == ["A", "B"]
        assert result.errors[0].message == "Parser error: peek boom; statement skipped"
        assert result.errors[0].line_number == 1

    def test_error_limit_applies(self, failing_calls):
        src = "".join(f"CALL BAD{n};\n" for n in range(5)) + "CALL OK;\n"
        parser = PL1Parser(
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            memory_config=MemoryConfiguration(max_error_count=2),
        )
        result = parser.parse(src)
        assert targets(result) == ["OK"]
        assert len(result.errors) == 3
        assert "Error limit reached (2)" in result.errors[-1].message

    def test_state_resets_between_parses(self, failing_calls):
        parser = collect_all()
        first = parser.parse(SOURCE)
        second = parser.parse("CALL A;")
        assert len(first.errors) == 1
        assert second.success
        assert second.errors == []

    def test_parse_files_defaults_to_collect_all(self, failing_calls, tmp_path):
        path = tmp_path / "prog.pli"
        path.write_text(SOURCE)
        (batch,) = parse_files([path], workers=1)
        assert batch.result is not None
        assert targets(batch.result) == ["A", "C"]
        assert len(batch.result.errors) == 1


INTERNAL_SOURCE = """MAIN: PROC OPTIONS(MAIN);
  DCL G GENERIC (G1 WHEN (FIXED));
  DCL EV ENTRY VARIABLE INIT(T1);
  DCL R ENTRY EXTERNAL('REAL');
  CALL G(1);
  CALL EV;
  CALL R;
  CALL SUB;
  X = F(1);
SUB: PROC; END SUB;
END MAIN;
"""


class TestResolutionPasses:
    @pytest.mark.parametrize(
        ("method", "name"),
        [
            ("_expand_generics", "generic expansion"),
            ("_function_references", "function references"),
            ("_classify_calls", "call classification"),
            ("_resolve_aliases", "alias resolution"),
            ("_entry_variable_candidates", "entry variable candidates"),
        ],
    )
    def test_failed_pass_is_recorded_and_the_ast_kept(self, monkeypatch, method, name):
        def boom(*args, **kwargs):
            raise RuntimeError("pass boom")

        monkeypatch.setattr(PL1Parser, method, boom)
        result = collect_all().parse(INTERNAL_SOURCE)
        assert result.ast is not None
        assert result.ast.program_name == "MAIN"
        assert [e.message for e in result.errors] == [
            f"Parser error in {name}: pass boom; pass skipped"
        ]
        assert "R" in targets(result) or "REAL" in targets(result)

    def test_internal_call_filter_failure_keeps_the_calls(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("scope boom")

        monkeypatch.setattr(parser_module, "_visible_decl_entry", boom)
        result = collect_all().parse(INTERNAL_SOURCE)
        messages = [e.message for e in result.errors]
        assert "Parser error in internal call filter: scope boom; pass skipped" in (
            messages
        )
        # Unfiltered: the internal SUB call is still there.
        assert "SUB" in targets(result)

    def test_passes_run_normally(self):
        result = collect_all().parse(INTERNAL_SOURCE)
        assert result.success
        found = targets(result)
        assert "G1" in found
        assert "T1" in found
        assert "REAL" in found
        assert "SUB" not in found


def _lexer_warnings(caught: list[warnings.WarningMessage]) -> list[str]:
    """The UserWarnings the lexer would issue. Other categories are dropped:
    a ResourceWarning from another test's object can be collected (and
    reported) while the block runs."""
    return [str(w.message) for w in caught if w.category is UserWarning]


class TestLexerProblems:
    @pytest.mark.parametrize("mode", list(ErrorRecoveryMode))
    def test_reported_as_result_warnings(self, mode):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = PL1Parser(error_recovery=mode).parse("CALL A;\nX = 'open")
        assert _lexer_warnings(caught) == []
        assert result.success
        assert result.warnings == ["Unterminated string literal starting at line 2"]
        assert result.has_warnings
        assert result.statistics.warning_count == 1

    def test_comment_problem_reported(self):
        result = PL1Parser().parse("CALL A; /* open")
        assert result.warnings == ["Unterminated block comment starting at line 1"]

    def test_warnings_reset_between_parses(self):
        parser = PL1Parser()
        parser.parse("X = 'open")
        assert parser.parse("CALL A;").warnings == []

    def test_lexer_records_problems(self):
        lexer = Lexer("'a\n/* b", warn=False)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            lexer.tokenize()
        assert _lexer_warnings(caught) == []
        assert lexer.has_errors()
        problems = lexer.get_errors()
        assert [p.message for p in problems] == [
            "Unterminated string literal starting at line 1",
        ]
        assert (problems[0].line, problems[0].column) == (1, 1)

    def test_lexer_still_warns_by_default(self):
        lexer = Lexer("/* open")
        with pytest.warns(UserWarning, match="Unterminated block comment"):
            lexer.tokenize()
        assert lexer.get_errors()[0].message.startswith("Unterminated block")


class TestKeywordLabelledEntry:
    """``KEYWORD: ENTRY`` used to loop forever (PL/I has no reserved words)."""

    def test_keyword_label_is_an_entry_point(self):
        result = PL1Parser().parse("OPTIONS: ENTRY(A);\nCALL Q;\n")
        assert result.success
        (entry,) = result.ast.entry_points
        assert entry.name == "OPTIONS"
        assert entry.parameters == ["A"]
        assert targets(result) == ["Q"]

    def test_keyword_label_without_parameters(self):
        result = PL1Parser().parse("RETURNS : ENTRY")
        assert [e.name for e in result.ast.entry_points] == ["RETURNS"]


def _write(tmp_path, text: str = SOURCE):
    path = tmp_path / "prog.pli"
    path.write_text(text)
    return str(path)


class TestCli:
    def test_parse_collect_all_outputs_partial_ast(
        self, failing_calls, tmp_path, capsys
    ):
        path = _write(tmp_path)
        rc = main(["--error-recovery", "collect-all", "parse", path, "--errors"])
        assert rc == 1  # a partial AST
        out, err = capsys.readouterr()
        data = json.loads(out)
        assert data["call_targets"] == ["A", "C"]
        assert data["errors"] == [
            "line 3, column 3: Parser error: boom; statement skipped"
        ]
        assert f"lucille pl1 parse: error: {path}: line 3, column 3" in err

    def test_collect_all_is_the_default(self, failing_calls, tmp_path, capsys):
        rc = main(["parse", _write(tmp_path)])
        assert rc == 1
        assert json.loads(capsys.readouterr().out)["call_targets"] == ["A", "C"]

    def test_parse_fail_fast(self, failing_calls, tmp_path, capsys):
        path = _write(tmp_path)
        rc = main(["parse", path, "--errors", "--error-recovery", "fail-fast"])
        assert rc == 2
        out, err = capsys.readouterr()
        data = json.loads(out)
        assert "calls" not in data
        assert data["errors"] == ["line 1, column 1: Parser error: boom"]
        assert err == f"lucille pl1 parse: error: failed to parse: {path}\n"

    def test_deps_collect_all(self, failing_calls, tmp_path, capsys):
        path = _write(tmp_path)
        rc = main(["--error-recovery", "collect-all", "deps", path])
        assert rc == 1
        out, err = capsys.readouterr()
        assert set(json.loads(out)["dependencies"]) >= {"A", "C"}
        assert "statement skipped" in err

    def test_deps_fail_fast(self, failing_calls, tmp_path, capsys):
        rc = main(["--error-recovery", "fail-fast", "deps", _write(tmp_path)])
        assert rc == 2
        assert "failed to parse" in capsys.readouterr().err

    def test_batch_collect_all(self, failing_calls, tmp_path, capsys):
        _write(tmp_path)
        rc = main(["--error-recovery", "collect-all", "batch", str(tmp_path)])
        assert rc == 1
        out, err = capsys.readouterr()
        (program,) = json.loads(out)
        assert program["call_targets"] == ["A", "C"]
        assert "lucille pl1 batch: error: prog.pli: line 3" in err

    def test_batch_fail_fast(self, failing_calls, tmp_path, capsys):
        _write(tmp_path)
        rc = main(["batch", str(tmp_path), "--error-recovery=fail-fast"])
        assert rc == 2
        assert "failed to parse prog.pli" in capsys.readouterr().err

    def test_lexer_warning_on_stderr_and_in_errors_output(self, tmp_path, capsys):
        path = _write(tmp_path, "CALL A;\nX = 'open\n")
        rc = main(["parse", path, "--errors"])
        assert rc == 0
        out, err = capsys.readouterr()
        data = json.loads(out)
        assert data["warnings"] == ["Unterminated string literal starting at line 2"]
        assert "errors" not in data
        assert f"lucille pl1 parse: warning: {path}: Unterminated string literal" in err

    def test_help_describes_the_modes(self, capsys):
        with pytest.raises(SystemExit):
            main(["--help"])
        assert "record every error and keep parsing (default: collect-all)" in " ".join(
            capsys.readouterr().out.split()
        )
