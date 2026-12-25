"""COBOL parser options and statistics.

``MemoryConfiguration``, ``SerializationConfig`` and ``ParseStatistics`` are
the shared front-end classes of :mod:`lucille.core.frontend` (#69), re-exported
here. The lexer errors live in
:mod:`lucille.cobol.plugins.errors`.
"""

from enum import Enum

from lucille.core.frontend import (
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)
from lucille.core.recovery import ErrorRecoveryMode as ErrorRecoveryMode


class DialectType(Enum):
    """Supported COBOL dialect types with IBM Enterprise priority."""

    IBM_ENTERPRISE = "ibm_enterprise"  # Primary dialect (priority)
    ANSI_COBOL = "ansi_cobol"
    MICRO_FOCUS = "micro_focus"
    GNU_COBOL = "gnu_cobol"


__all__ = [
    "ErrorRecoveryMode",
    "DialectType",
    "MemoryConfiguration",
    "SerializationConfig",
    "ParseStatistics",
]
