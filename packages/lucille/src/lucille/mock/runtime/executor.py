"""Execution result type and exit-code conventions for running compiled
COBOL test binaries.

Compiled binaries execute through ``runtime/native_toolchain.py`` (the default
host backend via ``runtime/_proc.py``), ``runtime/docker_toolchain.py`` (the
hardened container backend via ``docker exec ... timeout N <binary>``), or
``runtime/broker.py`` (live stdin/stdout IPC for either backend).
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from dataclasses import dataclass

# Conventional exit codes so ExecutionResult.exit_code stays a plain int and
# every consumer (report/results.py's parse_stdout, cli/commands/run.py's _cmd_run)
# keeps working unmodified. 124 matches both the `timeout` shell command and
# the container-side `timeout` wrapper the Docker toolchain uses.
TIMEOUT_EXIT_CODE = 124
NOT_FOUND_EXIT_CODE = 127

#: The most of a run's execution trace (`COB_TRACE_FILE`) lu mock reads.
#: A traced loop writes tens of MB a second until the timeout stops it (1.4
#: GB in 30 s); a whole NIST program's suite stays far below (IX106A: 36
#: MB). The Docker backend moves at most this much (plus one byte, so a cut
#: shows) out of the container, and the host reads no more than this.
TRACE_BYTE_CAP = 128 * 1024 * 1024

#: The clock every test binary runs on: GnuCOBOL answers FUNCTION
#: CURRENT-DATE, ACCEPT ... FROM DATE / DAY / TIME / DAY-OF-WEEK with it
#: (`COB_CURRENT_DATE`). With the wall clock, a program that DISPLAYs or
#: writes the date gave a different result on every run, so a recorded
#: expectation or behaviour baseline failed the next run although nothing
#: changed. LUCILLE_MOCK_CURRENT_DATE picks another instant ("real" keeps the
#: wall clock); a COB_CURRENT_DATE already in the environment is kept.
DEFAULT_CURRENT_DATE = "2026/01/15 10:30:00.00"
CURRENT_DATE_ENV = "LUCILLE_MOCK_CURRENT_DATE"


def fixed_clock_env() -> dict[str, str]:
    """`{"COB_CURRENT_DATE": ...}` for a test binary's environment, or `{}`
    when the user keeps the wall clock or set COB_CURRENT_DATE already."""
    if os.environ.get("COB_CURRENT_DATE"):
        return {}
    value = os.environ.get(CURRENT_DATE_ENV, "").strip() or DEFAULT_CURRENT_DATE
    if value.lower() == "real":
        return {}
    return {"COB_CURRENT_DATE": value}


def fixed_now(given: str | None = None, *, hour: int = 0) -> _dt.datetime:
    """The instant the emulated CICS and DB2 answer with: *given*, else the
    same clock the test binaries run on (a COB_CURRENT_DATE the user set,
    else LUCILLE_MOCK_CURRENT_DATE, else DEFAULT_CURRENT_DATE), so EXEC
    CICS ASKTIME or SQL CURRENT DATE and FUNCTION CURRENT-DATE agree.
    "real" is the wall clock; a date with no time is at *hour*."""
    raw = (
        given
        or os.environ.get("COB_CURRENT_DATE")
        or os.environ.get(CURRENT_DATE_ENV)
        or DEFAULT_CURRENT_DATE
    ).strip()
    if raw.lower() == "real":
        return _dt.datetime.now().replace(microsecond=0)
    moment = _parse_instant(raw, hour)
    return moment or _parse_instant(DEFAULT_CURRENT_DATE, hour) or _dt.datetime.now()


def _parse_instant(raw: str, hour: int) -> _dt.datetime | None:
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) < 8:
        return None
    try:
        return _dt.datetime(
            int(digits[:4]),
            int(digits[4:6]),
            int(digits[6:8]),
            int(digits[8:10]) if len(digits) >= 10 else hour,
            int(digits[10:12]) if len(digits) >= 12 else 0,
            int(digits[12:14]) if len(digits) >= 14 else 0,
        )
    except ValueError:
        return None


def binary_run_env() -> dict[str, str]:
    """The environment every test binary runs with: the fixed clock
    (`fixed_clock_env`), and GnuCOBOL's debugging switch off
    (`COB_SET_DEBUG`, IBM's object-time DEBUG option) unless the user set
    it: a USE FOR DEBUGGING procedure then never runs, as in a production
    run, whatever the shell running the tests has set (2026-11-03).

    User-set `COB_CURRENT_DATE` and `COB_SET_DEBUG` are included explicitly
    so toolchains that do not inherit the host environment (Docker) receive
    them too."""
    env = fixed_clock_env()
    if "COB_CURRENT_DATE" not in env:
        user_date = os.environ.get("COB_CURRENT_DATE")
        if user_date:
            env["COB_CURRENT_DATE"] = user_date
    env["COB_SET_DEBUG"] = os.environ.get("COB_SET_DEBUG") or "N"
    return env


@dataclass
class ExecutionResult:
    exit_code: int
    stdout: str
    stderr: str


def _coerce_output(value: str | bytes | None) -> str:
    """subprocess.TimeoutExpired's .stdout/.stderr can be None or bytes.
    Normalize to str so ExecutionResult's fields stay str as documented and
    report/results.py's parse_stdout never receives None."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value
