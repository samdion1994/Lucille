"""
Tests for performance optimization additions:

- detect_file_type_from_content() with same inputs as detect_file_type()
- &VAR.SUFFIX and &VAR..SUFFIX symbol substitution cases
- validate_jcl_identifier("1INVALID") must return False
"""

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.continuation_handler import (
    ContinuationContext,
    ContinuationLineHandler,
)
from lucille.jcl.explosion import SymbolScope, substitute_symbols
from lucille.jcl.jcl_file_type import (
    FileType,
    detect_file_type,
    detect_file_type_from_content,
)
from lucille.jcl.validators import validate_jcl_identifier

# ---------------------------------------------------------------------------
# detect_file_type_from_content() tests
# ---------------------------------------------------------------------------


class TestDetectFileTypeFromContent:
    """detect_file_type_from_content() mirrors detect_file_type() for string content."""

    def test_jcl_with_job_card(self):
        content = "//MYJOB JOB CLASS=A\n//STEP1 EXEC PGM=IEFBR14\n"
        assert detect_file_type_from_content(content) == FileType.JCL

    def test_proc_with_proc_statement(self):
        content = "//MYPROC PROC DSN=DEFAULT.DATA\n//STEP1 EXEC PGM=IEFBR14\n"
        assert detect_file_type_from_content(content) == FileType.PROC

    def test_proc_with_exec_only(self):
        content = "//STEP1 EXEC PGM=IEFBR14\n//SYSPRINT DD SYSOUT=*\n"
        assert detect_file_type_from_content(content) == FileType.PROC

    def test_empty_content_is_unknown(self):
        assert detect_file_type_from_content("") == FileType.UNKNOWN

    def test_comments_only_is_unknown(self):
        content = "//* This is a comment\n//* Another comment\n"
        assert detect_file_type_from_content(content) == FileType.UNKNOWN

    def test_preamble_before_job_still_jcl(self):
        content = (
            "//         SET VAR=VAL\n//MYJOB JOB CLASS=A\n//STEP1 EXEC PGM=IEFBR14\n"
        )
        assert detect_file_type_from_content(content) == FileType.JCL

    def test_matches_detect_file_type_for_jcl(self):
        """detect_file_type_from_content should agree with detect_file_type on plain strings."""
        content = "//MYJOB JOB CLASS=A\n//STEP1 EXEC PGM=IEFBR14\n"
        assert detect_file_type_from_content(content) == detect_file_type(content)

    def test_matches_detect_file_type_for_proc(self):
        content = "//MYPROC PROC\n//STEP1 EXEC PGM=IEFBR14\n"
        assert detect_file_type_from_content(content) == detect_file_type(content)

    def test_matches_detect_file_type_for_unknown(self):
        content = "//* just a comment\n"
        assert detect_file_type_from_content(content) == detect_file_type(content)


# ---------------------------------------------------------------------------
# Symbol substitution: &VAR.SUFFIX and &VAR..SUFFIX
# ---------------------------------------------------------------------------


class TestSymbolSubstitutionPeriodConcatenation:
    """Tests for trailing-period concatenation in substitute_symbols()."""

    def _scope(self, **kwargs) -> SymbolScope:
        return SymbolScope(set_symbols={k.upper(): v for k, v in kwargs.items()})

    def test_var_dot_suffix_period_consumed(self):
        """&VAR.SUFFIX -> VALUESUFFIX (single period consumed as concatenation op)."""
        scope = self._scope(VAR="VALUE")
        result = substitute_symbols("&VAR.SUFFIX", scope)
        assert result == "VALUESUFFIX"

    def test_var_double_dot_suffix_one_period_remains(self):
        """&VAR..SUFFIX -> VALUE.SUFFIX (one period consumed, second period kept)."""
        scope = self._scope(VAR="VALUE")
        result = substitute_symbols("&VAR..SUFFIX", scope)
        assert result == "VALUE.SUFFIX"

    def test_var_dot_in_dsn(self):
        """Typical DSN pattern: &HLQ..DATA -> HLQ.DATA."""
        scope = self._scope(HLQ="MY.HLQ")
        result = substitute_symbols("&HLQ..DATA", scope)
        assert result == "MY.HLQ.DATA"

    def test_var_dot_qualifier(self):
        """&DSN.QUAL -> DSVAL.QUAL only one period consumed."""
        scope = self._scope(DSN="DSVAL")
        result = substitute_symbols("&DSN.QUAL", scope)
        assert result == "DSVALQUAL"

    def test_escaped_ampersand_not_substituted(self):
        """&& should become a single & and NOT be treated as a symbol reference."""
        scope = self._scope(AMP="SHOULD_NOT_APPEAR")
        result = substitute_symbols("&&AMP", scope)
        assert result == "&AMP"

    def test_undefined_symbol_allow_undefined(self):
        """Undefined symbol with allow_undefined=True should be left as-is."""
        scope = SymbolScope()
        result = substitute_symbols("&UNDEF.SUFFIX", scope, allow_undefined=True)
        assert result == "&UNDEF.SUFFIX"

    def test_undefined_symbol_not_strict(self):
        """Undefined symbol with strict=False (default) should substitute empty string."""
        scope = SymbolScope()
        result = substitute_symbols("PREFIX&UNDEF.SUFFIX", scope, strict=False)
        assert result == "PREFIXSUFFIX"

    def test_multiple_symbols_in_string(self):
        """Multiple symbol substitutions in one string."""
        scope = self._scope(A="HELLO", B="WORLD")
        result = substitute_symbols("&A. &B.", scope)
        assert result == "HELLO WORLD"


# ---------------------------------------------------------------------------
# validate_jcl_identifier edge cases
# ---------------------------------------------------------------------------


class TestValidateJclIdentifierEdgeCases:
    """Ensure edge cases of validate_jcl_identifier work correctly."""

    def test_starts_with_digit_is_invalid(self):
        """Identifier starting with a digit must be rejected."""
        assert validate_jcl_identifier("1INVALID") is False

    def test_starts_with_digit_only_invalid(self):
        assert validate_jcl_identifier("123") is False

    def test_empty_is_invalid(self):
        assert validate_jcl_identifier("") is False

    def test_too_long_is_invalid(self):
        assert validate_jcl_identifier("TOOLONGNAME") is False

    def test_exactly_8_chars_valid(self):
        assert validate_jcl_identifier("ABCDEFGH") is True

    def test_starts_with_at_sign_valid(self):
        assert validate_jcl_identifier("@VALID") is True

    def test_starts_with_hash_valid(self):
        assert validate_jcl_identifier("#VALID") is True

    def test_starts_with_dollar_valid(self):
        assert validate_jcl_identifier("$VALID") is True

    def test_alphanumeric_valid(self):
        assert validate_jcl_identifier("STEP1") is True

    def test_all_special_chars_valid(self):
        assert validate_jcl_identifier("@#$") is True

    def test_hyphen_in_identifier_is_invalid(self):
        """JCL identifiers do NOT allow hyphens."""
        assert validate_jcl_identifier("STEP-1") is False

    def test_space_in_identifier_is_invalid(self):
        assert validate_jcl_identifier("STEP 1") is False


@pytest.mark.unit
class TestContinuationContextCaching:
    """Fix 2: Context caching must produce identical merged output."""

    def test_multi_continuation_with_nested_parens(self):
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//DD1      DD   DSN=MY.DATASET,\n"
            "//              DISP=(NEW,CATLG,DELETE),\n"
            "//              SPACE=(CYL,(10,5),RLSE),\n"
            "//              DCB=(RECFM=FB,\n"
            "//              LRECL=80,\n"
            "//              BLKSIZE=27920)\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.parameters["DSN"] == "MY.DATASET"
        assert dd.parameters["DISP"] == ["NEW", "CATLG", "DELETE"]
        dcb = dd.parameters["DCB"]
        assert isinstance(dcb, list)
        assert any("BLKSIZE" in item for item in dcb)

    def test_analyze_line_context_accepts_starting_ctx(self):
        """_analyze_line_context must accept and use a starting_ctx parameter."""
        handler = ContinuationLineHandler()
        # Simulate mid-quote state: starting inside a quote
        starting = ContinuationContext(in_quotes=True, paren_depth=0)
        ctx = handler._analyze_line_context("VALUE'", starting_ctx=starting)
        # Starting in-quotes, then hits a quote -> toggles back to not-in-quotes
        assert ctx.in_quotes is False

    def test_is_continuation_line_accepts_ctx(self):
        """is_continuation_line must accept ctx kwarg and use it."""
        handler = ContinuationLineHandler()
        # Unclosed paren context: should treat indented line as continuation
        open_ctx = ContinuationContext(in_quotes=False, paren_depth=1)
        result = handler.is_continuation_line(
            "//              LRECL=80,",
            previous_line="//DD1      DD   DCB=(RECFM=FB,",
            ctx=open_ctx,
        )
        assert result is True


@pytest.mark.unit
class TestParameterIndexSlicing:
    """Fix 3: Index-slice approach must produce identical parameter dicts."""

    def test_many_keyword_params_parsed_correctly(self):
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//DD1      DD   DSN=MY.DS,\n"
            "//              DISP=(NEW,CATLG,DELETE),\n"
            "//              SPACE=(CYL,(10,5),RLSE),\n"
            "//              DCB=(RECFM=FB,LRECL=80,BLKSIZE=27920),\n"
            "//              UNIT=SYSDA,LABEL=(1,SL),RETPD=30\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.parameters["DSN"] == "MY.DS"
        assert dd.parameters["UNIT"] == "SYSDA"
        assert dd.parameters["RETPD"] == "30"
        assert dd.parameters["DISP"] == ["NEW", "CATLG", "DELETE"]

    def test_quoted_value_with_embedded_comma(self):
        """Quoted values containing commas must not be split."""
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//DD1      DD   DSN=MY.DS,LABEL='A,B',UNIT=SYSDA\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.parameters["LABEL"] == "A,B"
        assert dd.parameters["UNIT"] == "SYSDA"

    def test_escaped_quotes_in_value(self):
        """Escaped '' inside quotes must collapse to a single quote."""
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//DD1      DD   DSN=MY.DS,LABEL='IT''S OK',UNIT=SYSDA\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.parameters["LABEL"] == "IT'S OK"
