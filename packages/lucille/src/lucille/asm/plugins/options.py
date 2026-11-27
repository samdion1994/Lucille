"""HLASM parser options and statistics.

``MemoryConfiguration`` and ``SerializationConfig`` are the shared front-end
classes of :mod:`lucille.core.frontend` (#69); ``ParseStatistics`` extends the
shared one with the macro counters. No asm entry point takes a
``MemoryConfiguration``: for asm the class, ``max_error_count`` included, is
advisory only. The error is in :mod:`lucille.asm.plugins.errors` and the parse
result in :mod:`lucille.asm.plugins.result`.
"""

from dataclasses import dataclass
from typing import Any

from lucille.core.frontend import MemoryConfiguration, SerializationConfig
from lucille.core.frontend import ParseStatistics as _BaseParseStatistics
from lucille.core.recovery import ErrorRecoveryMode


@dataclass
class ParseStatistics(_BaseParseStatistics):
    """The shared statistics plus the macro counters."""

    #: Macro calls expanded (source or library definitions).
    macros_expanded: int = 0
    #: Statements macro calls and COPY members added to the source.
    statements_generated: int = 0

    def to_dict(self) -> dict[str, Any]:
        """The shared fields and the macro counters, without
        ``memory_peak_mb`` (never measured; asm's output never had it)."""
        data = super().to_dict()
        data.pop("memory_peak_mb", None)
        return data


__all__ = [
    "ErrorRecoveryMode",
    "MemoryConfiguration",
    "SerializationConfig",
    "ParseStatistics",
]
