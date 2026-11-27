"""
Plugins module - Enhanced features and configuration support.

This module provides parser configuration (``MemoryConfiguration``, the
recorded-error cap), serialization configuration, error recovery modes, and plugin architecture.
"""

from .errors import (
    LexerError,
    MemoryLimitExceededError,
    ParseError,
    UnterminatedStringError,
)
from .options import (
    DialectType,
    ErrorRecoveryMode,
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)

__all__ = [
    "ErrorRecoveryMode",
    "DialectType",
    "MemoryConfiguration",
    "SerializationConfig",
    "ParseError",
    "LexerError",
    "UnterminatedStringError",
    "MemoryLimitExceededError",
    "ParseStatistics",
]
