"""Parser configuration: :class:`ParserConfig` and :class:`ValidationLevel`.

The module keeps its old name; the plugin registry that used to live here was
removed because nothing registered a plugin.
"""

from dataclasses import dataclass
from enum import Enum

from ..errors import ValidationError  # noqa: F401 — re-exported


class ValidationLevel(Enum):
    """Validation level for parser configuration.

    ``SEMANTIC`` reports what ``STRUCTURE`` reports: its only extra was the
    validation plugins, and the plugin registry was removed.  It is kept so
    existing callers and configs still validate.
    """

    BASIC = "basic"
    STRUCTURE = "structure"
    SEMANTIC = "semantic"


#: Dialects :class:`ParserConfig` accepts.  ``standard`` recognises both JES2
#: (``/*JOBPARM``) and JES3 (``//*MAIN``) control statements; ``jes2`` treats
#: ``//*`` records as the plain comments they are under JES2; ``jes3`` does not
#: interpret ``/*`` JES2 control statements (they are reported in
#: ``job.warnings`` instead).
SUPPORTED_DIALECTS: tuple[str, ...] = ("standard", "jes2", "jes3")


def normalize_validation_level(level: "ValidationLevel | str") -> ValidationLevel:
    """Return *level* as a :class:`ValidationLevel`.

    Accepts a member or its string value (case-insensitive).  ``"syntax_only"``
    is an alias of ``"basic"``.

    Raises:
        ValueError: *level* names no validation level.
    """
    if isinstance(level, ValidationLevel):
        return level
    value = str(level).strip().lower()
    if value == "syntax_only":
        value = ValidationLevel.BASIC.value
    try:
        return ValidationLevel(value)
    except ValueError:
        allowed = ", ".join(repr(m.value) for m in ValidationLevel)
        raise ValueError(
            f"Unknown validation level {level!r}; expected one of {allowed}"
        ) from None


@dataclass
class ParserConfig:
    """
    Configuration for JCL parser behavior.

    Controls parsing strictness, the dialect and validation levels.

    * ``strict_mode`` -- same as ``parse_jcl(strict_mode=True)``; either one
      turns strict parsing on.
    * ``dialect`` -- one of :data:`SUPPORTED_DIALECTS` (case-insensitive).
    * ``validation_level`` -- the level ``validate_jcl`` uses when it is not
      given ``level=``.  A string value (``"semantic"``) is accepted.
    """

    strict_mode: bool = False
    dialect: str = "standard"
    validation_level: ValidationLevel = ValidationLevel.BASIC
    #: When True, ``parse_jcl`` runs :func:`~lucille.jcl.sql_detector.detect_sql_in_job`
    #: after the parse completes and stashes the results on ``Job.sql_detections``
    #: keyed by step name.  Disabled by default to keep parse time predictable.
    detect_sql: bool = False

    def __post_init__(self) -> None:
        dialect = str(self.dialect).strip().lower()
        if dialect not in SUPPORTED_DIALECTS:
            raise ValueError(
                f"Unknown JCL dialect {self.dialect!r}; expected one of "
                + ", ".join(repr(d) for d in SUPPORTED_DIALECTS)
            )
        self.dialect = dialect
        self.validation_level = normalize_validation_level(self.validation_level)


# Export public API
__all__ = [
    "SUPPORTED_DIALECTS",
    "ParserConfig",
    "ValidationLevel",
    "normalize_validation_level",
]
