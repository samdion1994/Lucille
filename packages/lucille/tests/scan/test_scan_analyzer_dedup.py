"""``extract_program`` builds each analyzer once per program unit.

The extraction runs the value tracker, flow graph, cross-reference,
dead-code and unused-variable reports for its rules, measures, lint and
stored facts; each used to be rebuilt per consumer (the facts pass built
its own ``ProgramContext``, the graph absorption ran the tracker afresh,
and lint, measures and redundancy each ran the unused-variable analyzer).
The extraction now carries one root ``ProgramContext`` through all of
them, so every report is built once per unit.
"""

from __future__ import annotations

from unittest import mock

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.analysis.value_tracker import DynamicCallAnalyzer
from lucille.cobol.analysis.xref import XrefAnalyzer
from lucille.scan import cobol as scan_cobol

SINGLE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEDUP1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TARGET PIC X(8) VALUE 'UTIL'.
       01 WS-UNUSED PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL WS-TARGET
           PERFORM SUB-PARA
           GOBACK.
       SUB-PARA.
           DISPLAY WS-TARGET.
       DEAD-PARA.
           DISPLAY 'NEVER'.
"""

#: A second, stacked program: two units in one file.
TWO_UNITS = (
    SINGLE
    + """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEDUP2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-INNER PIC 9(4) VALUE 1.
       PROCEDURE DIVISION.
       INNER-MAIN.
           DISPLAY WS-INNER.
           GOBACK.
"""
)

_ANALYZERS = (
    ("flow", ProgramFlowAnalyzer),
    ("xref", XrefAnalyzer),
    ("dynamic_calls", DynamicCallAnalyzer),
    ("dead_code", DeadCodeAnalyzer),
    ("unused_variables", UnusedVariableAnalyzer),
)


def _count_extract(text: str, rel: str, stem: str) -> dict[str, int]:
    counts: dict[str, int] = {}

    def wrap(cls, name):
        real = cls.analyze

        def counted(self, *args, **kwargs):
            counts[name] = counts.get(name, 0) + 1
            return real(self, *args, **kwargs)

        return mock.patch.object(cls, "analyze", counted)

    patches = [wrap(cls, name) for name, cls in _ANALYZERS]
    with patches[0], patches[1], patches[2], patches[3], patches[4]:
        out = scan_cobol.extract_program(text, rel, stem)
    assert out.status == "ok", out.error
    assert out.facts is not None
    return counts


def test_one_unit_builds_each_analyzer_once():
    counts = _count_extract(SINGLE, "DEDUP1.CBL", "DEDUP1")
    assert counts == {
        "flow": 1,
        "xref": 1,
        "dynamic_calls": 1,
        "dead_code": 1,
        "unused_variables": 1,
    }


def test_two_units_build_each_analyzer_once_per_unit():
    counts = _count_extract(TWO_UNITS, "DEDUP1.CBL", "DEDUP1")
    assert counts["flow"] == 2
    assert counts["dynamic_calls"] == 2
    assert counts["dead_code"] == 2
    assert counts["unused_variables"] == 2
    # One per unit, plus one fold: the outer unit's cross-reference
    # re-runs the contained unit's to pick up references to its GLOBAL
    # items (xref #504), which the per-unit contexts do not share.
    assert counts["xref"] == 3
