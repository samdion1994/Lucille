"""Helpers shared by the codebase graph tests."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

MAIN_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY LEVEL1.
       COPY CUSTOMER.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL "SUBPGM".
           CALL "REPORTER".
           STOP RUN.
"""


SUB_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY LEVEL2.
       PROCEDURE DIVISION.
       SUB-LOGIC.
           CALL "MAINPGM".
           GOBACK.
"""


DYNAMIC_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CIRCULARA.
       01 WS-FROM-INPUT   PIC X(8).
       01 WS-TARGET       PIC X(8) VALUE "SUBPGM".
       01 WS-BLIND        PIC X(8).
       PROCEDURE DIVISION.
       DYN-LOGIC.
           MOVE WS-FROM-INPUT TO WS-TARGET.
           MOVE WS-FROM-INPUT TO WS-BLIND.
           CALL WS-TARGET.
           CALL WS-BLIND.
           STOP RUN.
"""


SELF_CALLING_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPER.
       PROCEDURE DIVISION.
       LOOP-LOGIC.
           CALL "LOOPER".
           GOBACK.
"""


COPYBOOK_MEMBERS = (
    "LEVEL1.cpy",
    "LEVEL2.cpy",
    "LEVEL3.cpy",
    "CUSTOMER.cpy",
    "CIRCULARA.cpy",
    "CIRCULARB.cpy",
)


def _edge(edges, caller, callee):
    return [e for e in edges if e.caller == caller and e.callee == callee]


# Regression tests for #521: a ``CALL 'X'`` to an alternate ``ENTRY 'X'``
# of another program was drawn as a call to an external program X, and the
# program that declares the ENTRY read as never called -- in codebase-graph,
# MCP ``callers_of`` and ``codebase_overview``.

CALLEE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLEE.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A  PIC X(5).
       PROCEDURE DIVISION USING LK-A.
       MAIN-PARA.
           MOVE 'HELLO' TO LK-A
           GOBACK.
       ALT-PARA.
           ENTRY 'CALLALT' USING LK-A.
           MOVE 'ALTER' TO LK-A
           GOBACK.
"""


OUTER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
           CALL 'INNER'
           CALL 'SIBLING'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER IS COMMON.
       PROCEDURE DIVISION.
           CALL 'DEEP'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEEP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM DEEP.
       END PROGRAM INNER.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIBLING.
       PROCEDURE DIVISION.
           CALL 'INNER'
           GOBACK.
       END PROGRAM SIBLING.
       END PROGRAM OUTER.
"""
