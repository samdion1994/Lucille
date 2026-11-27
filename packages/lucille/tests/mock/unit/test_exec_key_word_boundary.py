"""Issue #48: lucille mock's EXEC scaffold keys compare on name boundaries.

``_unique_prefix`` judged a candidate prefix against the other sites with
``str.startswith``, so ``SELECT A`` "collided" with ``SELECT AB ...`` and the
key grew a word. The splicer only matches a key that ends on a name boundary
(``_exec_prefix_matches``), so that collision was never real. lucille cobol's
``BoundaryInventoryAnalyzer`` derives the same keys, and the two must stay
equal: ``generate --with-data`` joins the bundle to the scaffold on them.
"""

from __future__ import annotations

from lucille.cobol.api import BoundaryInventoryAnalyzer, ProgramLayoutIndex
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.dsl.generator.keys import _unique_prefix
from lucille.mock.model import MockCategory
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLWB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B PIC X(5).
       01 WS-C PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC.
           EXEC SQL SELECT AB INTO :WS-B FROM T END-EXEC.
           EXEC SQL SELECT A2 INTO :WS-C FROM T END-EXEC.
           STOP RUN.
"""


def _ast():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="sqlwb.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def test_scaffold_keys_end_on_the_first_unique_name() -> None:
    surface = analyze(_ast())
    sites = [s for s in surface.boundary_sites if s.category is MockCategory.SQL]
    assert sorted(_unique_prefix(s, surface) for s in sites) == [
        "SELECT A",
        "SELECT A2",
        "SELECT AB",
    ]


def test_scaffold_and_bundle_keys_agree() -> None:
    ast = _ast()
    surface = analyze(ast)
    mock_keys = {
        _unique_prefix(s, surface)
        for s in surface.boundary_sites
        if s.category is MockCategory.SQL
    }
    report = BoundaryInventoryAnalyzer().analyze(ast, ProgramLayoutIndex.build(ast))
    bundle_keys = {b.ref.key for b in report.boundaries if b.ref.category == "SQL"}
    assert mock_keys == bundle_keys
