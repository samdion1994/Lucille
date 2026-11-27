"""Issue #294: an address passed BY VALUE fills a BY REFERENCE slot.

``CALL 'SUBP' USING BY VALUE ADDRESS OF WS-B``, or ``BY VALUE WS-P`` with
``WS-P USAGE POINTER``, puts an address in the parameter list, which is
exactly what a callee's ``PROCEDURE DIVISION USING LK-B`` (BY REFERENCE)
expects. Neither checker may call that a passing-mode error. A plain data
item passed BY VALUE to the same parameter still is one.
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.call_interface import (
    KIND_PASSING_MODE,
    KIND_USAGE,
    CallInterfaceChecker,
)
from lucille.cobol.analysis.linkage_checker import LinkageChecker, LinkageViolationKind
from tests.cobol._builders import FAIL_FAST, parse

MAINP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-B PIC X(4).
       01 WS-P USAGE POINTER.
       PROCEDURE DIVISION.
           SET WS-P TO ADDRESS OF WS-B
           CALL 'SUBP' USING {using}
           GOBACK.
"""
SUBP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBP.
       DATA DIVISION.
       LINKAGE SECTION.
       01 LK-B PIC X(4).
       PROCEDURE DIVISION USING LK-B.
           DISPLAY LK-B
           GOBACK.
"""
ADDRESS_FORMS = [
    pytest.param("BY VALUE ADDRESS OF WS-B", id="address-of"),
    pytest.param("BY VALUE WS-P", id="pointer"),
]


def _interface(using: str):
    programs = [
        ("MAINP.cbl", parse(MAINP.format(using=using), recovery=FAIL_FAST).ast),
        ("SUBP.cbl", parse(SUBP, recovery=FAIL_FAST).ast),
    ]
    return CallInterfaceChecker().check_programs(programs)


@pytest.mark.parametrize("using", ADDRESS_FORMS)
def test_call_interface_accepts_an_address_by_value(using: str) -> None:
    report = _interface(using)
    kinds = [(f.kind, f.severity) for f in report.findings]
    assert (KIND_PASSING_MODE, "error") not in kinds, report.findings
    assert not any(k == KIND_USAGE for k, _ in kinds), report.findings


def test_call_interface_still_flags_a_data_item_by_value() -> None:
    report = _interface("BY VALUE WS-B")
    kinds = [(f.kind, f.severity) for f in report.findings]
    assert (KIND_PASSING_MODE, "error") in kinds


def _nested(using: str):
    source = (
        MAINP.format(using=using)
        + SUBP
        + "       END PROGRAM SUBP.\n       END PROGRAM MAINP.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None, result.errors
    return LinkageChecker().check(result.ast)


@pytest.mark.parametrize("using", ADDRESS_FORMS)
def test_linkage_checker_accepts_an_address_by_value(using: str) -> None:
    kinds = [v.kind for v in _nested(using).violations]
    assert LinkageViolationKind.PASSING_MODE_MISMATCH not in kinds


def test_linkage_checker_still_flags_a_data_item_by_value() -> None:
    kinds = [v.kind for v in _nested("BY VALUE WS-B").violations]
    assert LinkageViolationKind.PASSING_MODE_MISMATCH in kinds
