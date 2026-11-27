"""The exit codes every ``lucille`` command uses.

0: ran to completion with nothing at or above the gate. 1: findings (a gate
reached, a difference, a failed test). 2: a usage, setup or parse error.
"""

from __future__ import annotations

from collections.abc import Iterable

from .severity import Severity

__all__ = ["FAIL_ON_CHOICES", "FINDINGS", "NEVER", "OK", "USAGE", "exit_for"]

OK = 0
FINDINGS = 1
USAGE = 2

#: The ``--fail-on`` value that never fails on findings.
NEVER = "never"

#: The values ``--fail-on`` accepts.
FAIL_ON_CHOICES: tuple[str, ...] = ("error", "warning", "info", NEVER)


def exit_for(severities: Iterable[Severity | str], fail_on: Severity | str) -> int:
    """:data:`FINDINGS` when any of *severities* reaches *fail_on*, else
    :data:`OK`; ``fail_on="never"`` (any case) is always :data:`OK`."""
    if isinstance(fail_on, str) and fail_on.lower() == NEVER:
        return OK
    threshold = Severity.parse(fail_on, "fail_on")
    for severity in severities:
        if Severity.parse(severity, "finding severity").at_least(threshold):
            return FINDINGS
    return OK
