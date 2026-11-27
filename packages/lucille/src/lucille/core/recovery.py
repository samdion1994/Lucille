"""What a parser does after an error."""

from __future__ import annotations

from enum import Enum

__all__ = ["ErrorRecoveryMode"]


class ErrorRecoveryMode(Enum):
    """Stop at the first error, or record every error and keep parsing."""

    FAIL_FAST = "fail_fast"
    COLLECT_ALL = "collect_all"
