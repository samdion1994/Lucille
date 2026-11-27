"""PL/I parser options and statistics.

``MemoryConfiguration``, ``SerializationConfig`` and ``ParseStatistics`` are
the shared front-end classes of :mod:`lucille.core.frontend` (#69), re-exported
here. The errors live in :mod:`lucille.pl1.plugins.errors`.
"""

from lucille.core.frontend import (
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)
from lucille.core.recovery import ErrorRecoveryMode

__all__ = [
    "ErrorRecoveryMode",
    "MemoryConfiguration",
    "SerializationConfig",
    "ParseStatistics",
]
