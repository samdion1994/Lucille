"""Every analyzer report says what it could not check, in one shape.

The rule the analyzers follow is "exact by construction, or absent". Its
other half: what an analyzer could not check is *said*, so a quiet report is
never mistaken for a clean one. Every report's ``to_dict()`` carries a
``"caveats"`` key, a list of sentences (see ``src/lucille/cobol/analysis/caveats.py``).

This contract pins three things:

* every analyzer's report has the key, as a list of strings, and it is
  empty for a program with no blind spot;
* the blind spots the program itself causes reach every analyzer they
  affect: a COPY that was not expanded reaches all of them, a procedure name
  with no paragraph reaches every flow reader, and a dynamic CALL no
  analysis resolved reaches every analyzer that reports on called programs;
* every CLI command that prints an analyzer report as JSON prints the key
  at the top level (``tests/contracts/test_cli_report_caveats.py``).

A new analyzer joins ``test_analyzer_protocol.py``'s lists, and through them
this test: it fails until the new report has the key.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path

import pytest

from lucille.cobol.analysis.caveats import (
    call_caveats,
    flow_caveats,
    input_caveats,
    merge_caveats,
    with_caveats,
)
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from tests.cobol._builders import FAIL_FAST, parse


def _protocol_module():
    """``test_analyzer_protocol.py``, which lists every analyzer."""
    path = Path(__file__).with_name("test_analyzer_protocol.py")
    spec = importlib.util.spec_from_file_location("_analyzer_protocol", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PROTOCOL = _protocol_module()
CONFORMING: dict[str, str] = _PROTOCOL.CONFORMING
CLEAN_SOURCE: str = _PROTOCOL.SOURCE

pytestmark = pytest.mark.contract

#: A COPY with no copybook path, a PERFORM of a paragraph that does not
#: exist, and a CALL through a variable nothing ever sets.
GAPS_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GAPS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          COPY MISSING.
       01 WS-A PIC 9(4) VALUE 0.
       01 WS-P PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-P
           PERFORM NOWHERE
           CALL WS-P
           IF WS-A > 10
               DISPLAY WS-A
           END-IF
           STOP RUN.
"""

#: Analyzers whose answer is built on control flow: a procedure name with no
#: paragraph behind it is a hole in their answer.
FLOW_SENSITIVE = {
    "ComplexityAnalyzer",
    "DeadCodeAnalyzer",
    "ProgramFlowAnalyzer",
    "RecursionRiskAnalyzer",
    "RedundancyAnalyzer",
    "TechnicalDebtAnalyzer",
}

#: Analyzers that report on called programs: a dynamic CALL nothing resolved
#: is a program they cannot name.
CALL_SENSITIVE = {
    "IOLogger",
    "LanguageEnvironmentAnalyzer",
    "LinkageChecker",
    "ProgramFlowAnalyzer",
    "RecursionRiskAnalyzer",
    "TechnicalDebtAnalyzer",
}


#: Analyzers whose report keeps a caveat even on the clean sample, and why.
CLEAN_CAVEATS = {
    "BusinessRuleExtractor": "rule kinds are heuristics, said on every report",
    "ProgramSignatureExtractor": "the sample declares no USING: no interface",
}


def _report(module: str, name: str, ast):
    cls = getattr(importlib.import_module(f"lucille.cobol.analysis.{module}"), name)
    return cls().analyze(ast).to_dict()


def _caveats(data: dict) -> list[str]:
    assert "caveats" in data, "report has no 'caveats' key"
    caveats = data["caveats"]
    assert isinstance(caveats, list)
    assert all(isinstance(c, str) and c for c in caveats)
    json.dumps(caveats)
    return caveats


@pytest.fixture(scope="module")
def clean_ast():
    result = parse(CLEAN_SOURCE, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


@pytest.fixture(scope="module")
def gaps_ast():
    result = parse(GAPS_SOURCE, recovery=FAIL_FAST)
    assert result.ast is not None and result.ast.omitted_copy_lines
    return result.ast


def test_family_lists_name_conforming_analyzers():
    names = set(CONFORMING.values())
    assert FLOW_SENSITIVE <= names
    assert CALL_SENSITIVE <= names


@pytest.mark.parametrize("module,name", sorted(CONFORMING.items()))
def test_clean_program_has_empty_caveats(module, name, clean_ast):
    caveats = _caveats(_report(module, name, clean_ast))
    if name in CLEAN_CAVEATS:
        assert len(caveats) == 1, caveats
    else:
        assert caveats == []


@pytest.mark.parametrize("module,name", sorted(CONFORMING.items()))
def test_unexpanded_copy_reaches_every_report(module, name, gaps_ast):
    caveats = _caveats(_report(module, name, gaps_ast))
    assert any("COPY" in c and "not expanded" in c for c in caveats), caveats


@pytest.mark.parametrize(
    "module,name", sorted((m, c) for m, c in CONFORMING.items() if c in FLOW_SENSITIVE)
)
def test_undefined_procedure_reaches_flow_readers(module, name, gaps_ast):
    caveats = _caveats(_report(module, name, gaps_ast))
    assert any("NOWHERE" in c for c in caveats), caveats


@pytest.mark.parametrize(
    "module,name", sorted((m, c) for m, c in CONFORMING.items() if c in CALL_SENSITIVE)
)
def test_unresolved_dynamic_call_reaches_call_readers(module, name, gaps_ast):
    caveats = _caveats(_report(module, name, gaps_ast))
    assert any("WS-P" in c for c in caveats), caveats


# -- the analyzers outside the shared analyze(ast) shape ---------------------


def test_ims_segment_report_has_caveats(gaps_ast):
    from lucille.cobol.analysis.ims_segment_analyzer import IMSSegmentAnalyzer

    report = IMSSegmentAnalyzer().report(gaps_ast)
    caveats = _caveats(report.to_dict())
    assert any("not expanded" in c for c in caveats)


def test_boundary_inventory_has_caveats(gaps_ast):
    from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
    from lucille.cobol.layout.program import ProgramLayoutIndex

    report = BoundaryInventoryAnalyzer().analyze(
        gaps_ast, ProgramLayoutIndex.build(gaps_ast)
    )
    caveats = _caveats(report.to_dict())
    assert any("not expanded" in c for c in caveats)


def test_program_diff_has_caveats(clean_ast, gaps_ast):
    from lucille.cobol.analysis.ast_diff import ProgramDiffer

    _caveats(ProgramDiffer().diff(clean_ast, gaps_ast).to_dict())


# -- the shared helpers ------------------------------------------------------


def test_helpers_are_quiet_on_a_clean_program(clean_ast):
    assert input_caveats(clean_ast) == []
    assert call_caveats(clean_ast) == []
    assert flow_caveats(ProgramFlowAnalyzer().analyze(clean_ast)) == []


def test_helpers_name_each_gap(gaps_ast):
    (copy,) = input_caveats(gaps_ast)
    assert "line 6" in copy
    (call,) = call_caveats(gaps_ast)
    assert "WS-P (line 13)" in call and "not resolved" in call
    (flow,) = flow_caveats(ProgramFlowAnalyzer().analyze(gaps_ast))
    assert "NOWHERE (line 12)" in flow


def test_helpers_accept_nothing():
    assert input_caveats(None) == []
    assert call_caveats(None) == []
    assert flow_caveats(None) == []


def test_merge_keeps_order_and_drops_repeats():
    assert merge_caveats(["a", "b"], None, ["b", "c"], []) == ["a", "b", "c"]


def test_with_caveats_adds_the_key():
    assert with_caveats({}) == {"caveats": []}
    assert with_caveats({"caveats": ["a"]}, ["b", "a"]) == {"caveats": ["a", "b"]}


def test_perform_forever_is_not_a_missing_procedure():
    from lucille.cobol.analysis.caveats import missing_procedure_caveats

    assert missing_procedure_caveats({"FOREVER": [3]}) == []
    assert missing_procedure_caveats({"forever": []}) == []
    assert missing_procedure_caveats({"NOWHERE": [3]})
