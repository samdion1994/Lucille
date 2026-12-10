"""The function code and segments of a DL/I call written in PL/I or HLASM.

``CALL PLITDLI(count, function, pcb, io-area, ssa...)``: PL/I passes the
parameter count first, so the function code is the second argument and the
SSAs follow the PCB and the I/O area. HLASM's ``CALL ASMTDLI,(function,pcb,
io,ssa...)`` (and CBLTDLI / CEETDLI) has no count unless the first argument
is not a function code. Each argument arrives as its value (a literal's
text, or the initial value of the variable it names) or None when unknown.
"""

from __future__ import annotations

import re

from lucille.scan.model import USES_IMS_SEGMENT, Connection

FUNCTION_CODES = frozenset(
    {
        "GU", "GHU", "GN", "GHN", "GNP", "GHNP", "ISRT", "REPL", "DLET",
        "CHKP", "XRST", "ROLB", "ROLL", "ROLS", "SETS", "SETU", "SYNC",
        "PCB", "TERM", "CHNG", "PURG", "CMD", "GCMD", "INIT", "INQY", "LOG",
        "STAT", "AUTH", "APSB", "DPSB", "GSCD", "ICMD", "RCMD", "SNAP",
    }
)  # fmt: skip
_CATEGORIES = {
    "GU": "read",
    "GHU": "read",
    "GN": "read",
    "GHN": "read",
    "GNP": "read",
    "GHNP": "read",
    "ISRT": "write",
    "REPL": "update",
    "DLET": "delete",
}
_SEGMENT = re.compile(r"^([A-Z@#$][A-Z0-9@#$]{0,7})(?=[\s(*]|$)")
_QUALIFIED = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}\s*[(*]")
#: Routines whose first argument is always the parameter count.
_COUNTED = frozenset({"PLITDLI", "AIBTDLI"})


def function_code(value: str | None) -> str | None:
    code = (value or "").strip().upper()
    return code if code in FUNCTION_CODES else None


def read_call(routine: str, values: list[str | None]) -> tuple[str | None, list[str]]:
    """``(function code, segment names)`` of one DL/I call's arguments."""
    first = (
        1
        if routine in _COUNTED or not function_code(values[:1][0] if values else None)
        else 0
    )
    code = function_code(values[first]) if len(values) > first else None
    segments: list[str] = []
    # Count, function, PCB and I/O area come before the SSAs. With the
    # function code unknown that order is not certain, so a literal before
    # the SSA positions counts only when it is qualified like an SSA
    # (``SEG (KEY = 1)``, ``SEG *D``): an I/O area's INIT is no SSA.
    # a count is certain only for a counted routine; otherwise an unknown
    # first argument may be the function itself (`CALL ASMTDLI,(FC,...)`)
    start = first + 3 if code or routine in _COUNTED else 3
    for index, value in enumerate(values[first:], first):
        text = (value or "").strip().upper()
        match = _SEGMENT.match(text)
        if (
            match is None
            or match.group(1) in segments
            or function_code(match.group(1))
            or (index < start and (code or not _QUALIFIED.match(text)))
        ):
            continue
        segments.append(match.group(1))
    return code, segments


def segment_rows(
    source: str, routine: str, values: list[str | None], line: int | None
) -> list[Connection]:
    """A ``uses_ims_segment`` row per segment the call names."""
    code, segments = read_call(routine, values)
    detail = {
        "via_routine": routine,
        "dli_function_code": code,
        "dli_function_category": _CATEGORIES.get(
            code or "", None if not code else "unknown"
        ),
    }
    return [
        Connection(
            source,
            "program",
            USES_IMS_SEGMENT,
            name,
            "ims_segment",
            0.8,
            line,
            dict(detail),
        )
        for name in segments
    ]
