"""PL/I parser options and statistics.

``MemoryConfiguration``, ``SerializationConfig`` and ``ParseStatistics`` are
the shared front-end classes of :mod:`zlens.core.frontend` (#69), re-exported
here. The errors live in :mod:`zlens.pl1.plugins.errors`.
"""

from zlens.core.frontend import (
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)
from zlens.core.recovery import ErrorRecoveryMode

__all__ = [
    "ErrorRecoveryMode",
    "MemoryConfiguration",
    "SerializationConfig",
    "ParseStatistics",
]
