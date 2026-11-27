"""Every ``ParserConfig`` field has an effect (issue #67).

The fields used to be stored and never read: ``ParserConfig(strict_mode=True)``
parsed invalid jobs silently, ``validation_level`` and ``dialect`` did nothing, and
``validate_jcl(level=ValidationLevel.SEMANTIC)`` degraded to basic validation.
These tests assert the behaviour, not just the storage.
"""

from __future__ import annotations

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.errors import (
    JCLValidationError,
)
from lucille.jcl.jes_statements import Jes3ControlStatement, JobParmStatement
from lucille.jcl.plugins import ParserConfig, ValidationLevel

pytestmark = pytest.mark.unit

_INVALID = """//J JOB (A)
//S1 EXEC PGM=X
//DD1 DD DSN=&&T,DISP=(NEW,PASS)
//S1 EXEC PGM=Y
//DD1 DD DSN=&&T,DISP=(NEW,PASS)
"""

_VALID = "//J JOB (A)\n//S1 EXEC PGM=X\n"

# A duplicate DD name is a WARNING from job.validate(): structure level only.
_DUP_DD = (
    "//J JOB (A)\n//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=SHR\n//D DD DSN=A.C,DISP=SHR\n"
)


def _messages(errors):
    return [e.message for e in errors]


class TestStrictMode:
    def test_config_strict_mode_rejects_invalid_job(self):
        with pytest.raises(JCLValidationError, match="created in multiple steps"):
            parse_jcl(_INVALID, config=ParserConfig(strict_mode=True))

    def test_keyword_still_enables_strict_with_a_lenient_config(self):
        with pytest.raises(JCLValidationError):
            parse_jcl(_INVALID, strict_mode=True, config=ParserConfig())

    def test_default_config_is_lenient(self):
        assert parse_jcl(_INVALID, config=ParserConfig()).name == "J"


class TestValidationLevel:
    @pytest.mark.parametrize(
        "level",
        [ValidationLevel.STRUCTURE, "structure", "STRUCTURE", ValidationLevel.SEMANTIC],
    )
    def test_enum_and_string_levels_agree(self, level):
        assert "Duplicate DD name in step S1: D" in _messages(
            validate_jcl(_DUP_DD, level=level)
        )

    def test_config_level_used_when_level_omitted(self):
        config = ParserConfig(validation_level=ValidationLevel.STRUCTURE)
        assert _messages(validate_jcl(_DUP_DD, config=config))
        assert validate_jcl(_DUP_DD) == []

    def test_explicit_level_overrides_config(self):
        config = ParserConfig(validation_level=ValidationLevel.STRUCTURE)
        assert validate_jcl(_DUP_DD, level="basic", config=config) == []

    def test_config_accepts_string_level(self):
        config = ParserConfig(validation_level="semantic")  # type: ignore[arg-type]
        assert config.validation_level is ValidationLevel.SEMANTIC

    def test_syntax_only_is_basic(self):
        assert validate_jcl(_DUP_DD, level="syntax_only") == []

    def test_unknown_level_raises(self):
        with pytest.raises(ValueError, match="Unknown validation level"):
            validate_jcl(_VALID, level="strict")
        with pytest.raises(ValueError, match="Unknown validation level"):
            ParserConfig(validation_level="strict")  # type: ignore[arg-type]


class TestDialect:
    _SOURCE = "//*MAIN CLASS=A\n//J JOB (A)\n/*JOBPARM LINES=5\n//S1 EXEC PGM=X\n"

    def _typed(self, job, cls):
        return [s for s in job.jes_typed_statements if isinstance(s, cls)]

    def test_standard_recognises_jes2_and_jes3(self):
        job = parse_jcl(self._SOURCE, config=ParserConfig())
        assert self._typed(job, JobParmStatement)
        assert self._typed(job, Jes3ControlStatement)

    def test_jes2_reads_slash_slash_star_as_a_comment(self):
        job = parse_jcl(self._SOURCE, config=ParserConfig(dialect="jes2"))
        assert self._typed(job, JobParmStatement)
        assert not self._typed(job, Jes3ControlStatement)
        assert "//*MAIN CLASS=A" not in job.jes_statements

    def test_jes3_does_not_interpret_jes2_statements(self):
        job = parse_jcl(self._SOURCE, config=ParserConfig(dialect="jes3"))
        assert self._typed(job, Jes3ControlStatement)
        assert not self._typed(job, JobParmStatement)
        # The text is kept, and the reason it was not interpreted is reported.
        assert "/*JOBPARM LINES=5" in job.jes_statements
        assert any("/*JOBPARM" in w and "jes3" in w for w in job.warnings)

    def test_dialect_is_case_insensitive(self):
        assert ParserConfig(dialect=" JES3 ").dialect == "jes3"

    def test_unknown_dialect_raises(self):
        with pytest.raises(ValueError, match="Unknown JCL dialect"):
            ParserConfig(dialect="custom")
