"""COLLECT_ALL error recovery: per-statement recovery with a partial AST."""

from __future__ import annotations

import pytest

from lucille.asm import lexer as lexer_module
from lucille.asm.analysis.dependency_extractor import DependencyExtractor
from lucille.asm.lexer import HlasmLexer
from lucille.asm.macros.expander import MacroExpander, SourceStatement
from lucille.asm.macros.library import DictMacroLibrary, MacroLibrary
from lucille.asm.parser import HlasmParser, parse_hlasm
from lucille.asm.plugins.options import ErrorRecoveryMode

COLLECT = ErrorRecoveryMode.COLLECT_ALL

SOURCE = (
    "PGM      CSECT\n"
    "         CALL  FIRST\n"
    "         FLAKY X\n"
    "         CALL  SECOND\n"
    "         LINK  EP=THIRD\n"
    "         END   PGM\n"
)


class FlakyLibrary(MacroLibrary):
    """A library whose ``FLAKY`` member cannot be read."""

    def __init__(self, members: dict[str, str] | None = None) -> None:
        self._inner = DictMacroLibrary(members or {})

    def load(self, name: str) -> str | None:
        if name.upper() == "FLAKY":
            raise OSError("member FLAKY unreadable")
        return self._inner.load(name)


def _targets(result) -> list[str]:
    return [d.target for d in result.ast.dependencies]


def _opcodes(result) -> list[str]:
    return [c.opcode.upper() for c in result.ast.children]


class TestFailFastUnchanged:
    def test_default_mode_is_fail_fast(self):
        result = parse_hlasm(SOURCE, macro_library=FlakyLibrary())
        assert result.success is False
        assert result.ast is None
        assert len(result.errors) == 1
        assert "member FLAKY unreadable" in str(result.errors[0])
        assert result.statistics.error_count == 1

    @pytest.mark.parametrize(
        "target",
        [
            "lexer",
            "build",
            "extract",
            "symbol",
        ],
    )
    def test_injected_failures_still_abort(self, monkeypatch, target):
        _inject(monkeypatch, target)
        result = HlasmParser().parse(SOURCE_WITH_DC)
        assert result.success is False
        assert result.ast is None
        assert len(result.errors) == 1


class TestCleanSourceUnaffected:
    def test_collect_all_matches_fail_fast_on_clean_source(self):
        lib = DictMacroLibrary({"GETIT": " MACRO\n GETIT\n CALL INNER\n MEND\n"})
        src = SOURCE.replace("FLAKY X", "GETIT")
        fast = parse_hlasm(src, macro_library=lib)
        collected = parse_hlasm(src, macro_library=lib, recovery_mode=COLLECT)
        assert fast.success and collected.success
        assert collected.errors == []
        assert collected.statistics.error_count == 0
        assert _targets(collected) == _targets(fast)
        assert _opcodes(collected) == _opcodes(fast)


class TestMacroExpansionRecovery:
    def test_failing_call_kept_unexpanded(self):
        result = parse_hlasm(
            SOURCE, macro_library=FlakyLibrary(), recovery_mode=COLLECT
        )
        assert result.success is False
        assert result.ast is not None
        assert _targets(result) == ["FIRST", "SECOND", "THIRD"]
        assert "FLAKY" in _opcodes(result)
        [err] = result.errors
        assert err.line == 3
        assert err.message.startswith("Macro expansion error: member FLAKY unreadable")
        assert err.message.endswith("statement kept unexpanded")
        assert result.statistics.error_count == 1

    def test_each_failing_call_recorded(self):
        src = SOURCE.replace("CALL  SECOND", "FLAKY Y")
        result = parse_hlasm(src, macro_library=FlakyLibrary(), recovery_mode=COLLECT)
        assert [e.line for e in result.errors] == [3, 4]
        assert _targets(result) == ["FIRST", "THIRD"]

    def test_failure_inside_macro_keeps_the_rest_of_its_expansion(self):
        lib = FlakyLibrary(
            {"OUTER": " MACRO\n OUTER\n CALL BEFORE\n FLAKY\n CALL AFTER\n MEND\n"}
        )
        src = SOURCE.replace("FLAKY X", "OUTER")
        result = parse_hlasm(src, macro_library=lib, recovery_mode=COLLECT)
        assert _targets(result) == [
            "FIRST",
            "OUTER",
            "BEFORE",
            "AFTER",
            "SECOND",
            "THIRD",
        ]
        [err] = result.errors
        assert err.line == 3  # attributed to the open-code call

    def test_failing_copy_member_kept_as_written(self):
        src = SOURCE.replace("FLAKY X", "COPY  FLAKY")
        result = parse_hlasm(src, macro_library=FlakyLibrary(), recovery_mode=COLLECT)
        assert _opcodes(result).count("COPY") == 1
        assert "FLAKY" in _targets(result)  # the COPY dependency is still reported
        assert [e.line for e in result.errors] == [3]

    def test_half_generated_statements_rolled_back(self, monkeypatch):
        lib = DictMacroLibrary({"GEN": " MACRO\n GEN\n CALL GENERATED\n MEND\n"})
        original = MacroExpander._invoke

        def invoke_then_fail(self, *args, **kwargs):
            original(self, *args, **kwargs)
            raise RuntimeError("late failure")

        monkeypatch.setattr(MacroExpander, "_invoke", invoke_then_fail)
        src = SOURCE.replace("FLAKY X", "GEN")
        result = parse_hlasm(src, macro_library=lib, recovery_mode=COLLECT)
        assert "GENERATED" not in _targets(result)
        assert _opcodes(result).count("GEN") == 1
        assert "GEN" not in {inv.name for inv in result.ast.macro_invocations}
        assert [e.line for e in result.errors] == [3]

    def test_failing_definition_stays_a_template(self, monkeypatch):
        def fail(*args, **kwargs):
            raise RuntimeError("bad definition")

        monkeypatch.setattr(MacroExpander, "_define", fail)
        src = (
            "         MACRO\n"
            "         INLINE\n"
            "         CALL  INSIDE\n"
            "         MEND\n"
            "PGM      CSECT\n"
            "         CALL  OUTSIDE\n"
            "         END   PGM\n"
        )
        result = parse_hlasm(src, recovery_mode=COLLECT)
        assert _targets(result) == ["OUTSIDE"]
        template = [c for c in result.ast.children if c.location.line <= 4]
        assert len(template) == 4
        assert all(c.in_macro_definition for c in template)
        assert [e.line for e in result.errors] == [1]

    def test_expander_propagates_without_on_error(self):
        expander = MacroExpander(FlakyLibrary(), lambda text: [])
        with pytest.raises(OSError):
            expander.expand([SourceStatement(1, None, "FLAKY", "", "")])

    def test_expander_reports_to_on_error(self):
        seen: list[tuple[str, int]] = []
        expander = MacroExpander(
            FlakyLibrary(),
            lambda text: [],
            on_error=lambda exc, line: seen.append((str(exc), line)),
        )
        result = expander.expand([SourceStatement(7, None, "FLAKY", "", "")])
        assert seen == [("member FLAKY unreadable", 7)]
        assert [s.stmt.opcode for s in result.statements] == ["FLAKY"]


SOURCE_WITH_DC = (
    "PGM      CSECT\n"
    "         CALL  FIRST\n"
    "         CALL  BROKEN\n"
    "         LINK  EPLOC=NAME\n"
    "NAME     DC    CL8'TARGET'\n"
    "         CALL  LAST\n"
    "         END   PGM\n"
)


def _inject(monkeypatch, target: str) -> None:
    """Make one stage fail on one statement of SOURCE_WITH_DC."""
    if target == "lexer":
        original = lexer_module._parse_line

        def parse_line(text, line_num, continuations):
            if line_num == 3:
                raise ValueError("bad record")
            return original(text, line_num, continuations)

        monkeypatch.setattr(lexer_module, "_parse_line", parse_line)
    elif target == "build":
        original_build = HlasmParser._build_statement

        def build(item):
            if item.stmt.line == 3:
                raise ValueError("bad statement")
            return original_build(item)

        monkeypatch.setattr(HlasmParser, "_build_statement", staticmethod(build))
    elif target == "extract":
        original_check = DependencyExtractor._check_node

        def check(self, node, table):
            if node.location.line == 3:
                raise ValueError("bad operands")
            return original_check(self, node, table)

        monkeypatch.setattr(DependencyExtractor, "_check_node", check)
    elif target == "symbol":

        def char_constant(operands):
            raise ValueError("bad constant")

        monkeypatch.setattr(
            DependencyExtractor, "_extract_char_constant", staticmethod(char_constant)
        )


class TestStageRecovery:
    @pytest.mark.parametrize(
        ("target", "prefix", "line"),
        [
            ("lexer", "Tokenizer error: bad record", 3),
            ("build", "Parser error: bad statement", 3),
            ("extract", "Dependency extraction error: bad operands", 3),
        ],
    )
    def test_failing_statement_skipped(self, monkeypatch, target, prefix, line):
        _inject(monkeypatch, target)
        result = HlasmParser(COLLECT).parse(SOURCE_WITH_DC)
        assert result.success is False
        assert result.ast is not None
        assert result.ast.program_name == "PGM"
        assert _targets(result) == ["FIRST", "TARGET", "LAST"]
        [err] = result.errors
        assert err.message.startswith(prefix)
        assert err.message.endswith("statement skipped")
        assert err.line == line
        assert result.statistics.error_count == 1

    def test_lexer_failure_drops_the_statement(self, monkeypatch):
        _inject(monkeypatch, "lexer")
        result = HlasmParser(COLLECT).parse(SOURCE_WITH_DC)
        assert all(c.location.line != 3 for c in result.ast.children)

    def test_failing_dc_constant_ignored(self, monkeypatch):
        _inject(monkeypatch, "symbol")
        result = HlasmParser(COLLECT).parse(SOURCE_WITH_DC)
        # Without the DC, EPLOC=NAME names no program.
        assert _targets(result) == ["FIRST", "BROKEN", "LAST"]
        [err] = result.errors
        assert err.line == 5
        assert err.message.startswith("Dependency extraction error: bad constant")

    def test_errors_from_several_stages_collected_in_order(self, monkeypatch):
        _inject(monkeypatch, "lexer")
        _inject(monkeypatch, "extract")
        src = SOURCE_WITH_DC.replace("CALL  LAST", "FLAKY")
        result = HlasmParser(COLLECT, FlakyLibrary()).parse(src)
        assert [(e.line, e.message.split(":")[0]) for e in result.errors] == [
            (3, "Tokenizer error"),
            (6, "Macro expansion error"),
        ]
        assert result.statistics.error_count == 2


class TestLexerOnError:
    def test_default_propagates(self, monkeypatch):
        _inject(monkeypatch, "lexer")
        with pytest.raises(ValueError, match="bad record"):
            HlasmLexer().tokenize(SOURCE_WITH_DC)

    def test_on_error_skips_the_statement_and_lists_it(self, monkeypatch):
        _inject(monkeypatch, "lexer")
        lexer = HlasmLexer()
        seen: list[int] = []
        tokens = lexer.tokenize(SOURCE_WITH_DC, lambda exc, line: seen.append(line))
        assert seen == [3]
        assert lexer.errors == ["line 3: bad record"]
        assert {t.line for t in tokens} == {1, 2, 4, 5, 6, 7}

    def test_continuation_records_skipped_with_their_statement(self, monkeypatch):
        _inject(monkeypatch, "lexer")
        src = (
            "PGM      CSECT\n"
            "         CALL  FIRST\n"
            + "         CALL  BROKEN,".ljust(71)
            + "X\n"
            + "               (A,B)\n"
            "         CALL  LAST\n"
        )
        result = HlasmParser(COLLECT).parse(src)
        assert _targets(result) == ["FIRST", "LAST"]
        assert [e.line for e in result.errors] == [3]
