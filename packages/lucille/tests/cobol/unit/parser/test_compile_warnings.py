"""CobolParser: DECIMAL-POINT IS COMMA and conditional compilation warnings."""

from lucille.cobol import ErrorRecoveryMode
from tests.cobol._builders import parse

PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(3) VALUE 999.
       01 WS-B PIC 9(3) VALUE 1.
       01 WS-I PIC 9(2).
       01 WS-J PIC 9(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
       ERR-PARA.
           DISPLAY 'ERR'.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


class TestH4DecimalPointIsCommaWarns:
    """H4: the clause is honoured now (see
    test_decimal_point_is_comma.py), so no "not honored" warning."""

    def test_decimal_point_is_comma_no_longer_warns(self):
        result = parse(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EURO.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       CONFIGURATION SECTION.\n"
            "       SPECIAL-NAMES.\n"
            "           DECIMAL-POINT IS COMMA.\n"
            "       DATA DIVISION.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n",
            filename="probe.cbl",
        )
        assert not any("DECIMAL-POINT" in w for w in result.warnings)

    def test_no_warning_without_the_clause(self):
        result = _parse_proc("           DISPLAY 'HI'.")
        assert not any("DECIMAL-POINT" in w for w in result.warnings)


class TestH7ConditionalCompilationWarnings:
    """H7: >>IF/>>DEFINE degradations are reported via the warnings list."""

    def _preprocess(self, source, defines=None):
        from lucille.cobol.preprocess import preprocess_conditional_compilation

        warnings: list[str] = []
        out = preprocess_conditional_compilation(source, defines or {}, warnings)
        return out, warnings

    def test_undefined_symbol_comparison_warns_and_skips(self):
        """M10 update: `FOO > 3` is now a *supported* comparison; with FOO
        undefined it warns about the undefined symbol and evaluates FALSE
        (block skipped)."""
        out, warnings = self._preprocess(
            ">>IF FOO > 3\nDISPLAY 'HIDDEN'.\n>>END-IF\nDISPLAY 'KEPT'.\n"
        )
        assert "HIDDEN" not in out
        assert "KEPT" in out
        assert any("undefined symbol 'FOO'" in w for w in warnings)

    def test_unparseable_if_condition_warns_and_skips(self):
        out, warnings = self._preprocess(
            ">>IF FOO > > 3\nDISPLAY 'HIDDEN'.\n>>END-IF\nDISPLAY 'KEPT'.\n"
        )
        assert "HIDDEN" not in out
        assert "KEPT" in out
        assert any("unsupported >>IF condition" in w for w in warnings)

    def test_stray_else_and_end_if_warn(self):
        _, warnings = self._preprocess(">>ELSE\n>>END-IF\nDISPLAY 'X'.\n")
        assert any(">>ELSE without a matching >>IF" in w for w in warnings)
        assert any(">>END-IF without a matching >>IF" in w for w in warnings)

    def test_malformed_define_warns(self):
        _, warnings = self._preprocess(">>DEFINE\nDISPLAY 'X'.\n")
        assert any("malformed >>DEFINE" in w for w in warnings)

    def test_unclosed_if_warns(self):
        _, warnings = self._preprocess(
            ">>IF DEBUG IS DEFINED\nDISPLAY 'X'.\n", {"DEBUG": "TRUE"}
        )
        assert any("unclosed >>IF" in w for w in warnings)

    def test_unknown_directive_warns_and_is_blanked(self):
        """2026-09-15: an unknown ``>>`` directive is a compiler directive,
        never program text, so it is blanked out (line count kept) with a
        warning rather than passed to the lexer as a stray ``>>`` pair --
        which the parser then reported as unparsed content."""
        out, warnings = self._preprocess(">>CALLINTERFACE DYNAMIC\nDISPLAY 'X'.\n")
        assert ">>CALLINTERFACE DYNAMIC" not in out
        assert out == "\nDISPLAY 'X'."
        assert any("unknown compiler directive" in w for w in warnings)

    def test_evaluate_directive_is_now_supported(self):
        """M10 update: >>EVALUATE is now implemented as a real directive
        (it used to fall through the unknown-directive path). A well-formed
        block selects the matching >>WHEN branch silently; an unclosed
        >>EVALUATE at end of input warns."""
        out, warnings = self._preprocess(
            ">>EVALUATE TRUE\n>>WHEN 1 = 1\nDISPLAY 'PICKED'.\n>>END-EVALUATE\n"
        )
        assert ">>EVALUATE" not in out
        assert "PICKED" in out
        assert warnings == []

        _, warnings = self._preprocess(">>EVALUATE TRUE\nDISPLAY 'X'.\n")
        assert any("unclosed >>EVALUATE" in w for w in warnings)

    def test_supported_directives_stay_silent(self):
        out, warnings = self._preprocess(
            ">>DEFINE DEBUG\n>>IF DEBUG IS DEFINED\nDISPLAY 'D'.\n>>END-IF\n"
        )
        assert "DISPLAY 'D'." in out
        assert warnings == []
