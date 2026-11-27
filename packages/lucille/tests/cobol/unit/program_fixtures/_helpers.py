"""Sample paths and helpers shared by the ProgramFixtureGenerator tests."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

# Resolved relative to this file rather than the process cwd, so the tests
# also work when pytest runs from a directory that isn't the repo root.
_SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "samples"


FILE_OPERATIONS = str(_SAMPLES_DIR / "file_operations.cbl")


SUBPROGRAM_DEMO = str(_SAMPLES_DIR / "subprogram_demo.cbl")


_SCENARIO_MODE_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCENMODE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  F1-QTY          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ F1
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           IF F1-QTY > 100
               DISPLAY 'HIGH'
           END-IF.
"""


def _scenario_mode_bundle(mode: str, seed: int = 1):
    result = parse(_SCENARIO_MODE_HEADER, recovery=FAIL_FAST, filename="scenmode.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode=mode, seed=seed
    )


def _bundle_for(source: str, *, mode: str = "branches", rows: int = 3):
    from lucille.cobol.layout.options import DataGeneratorOptions

    result = parse(source, recovery=FAIL_FAST, filename="counts.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator(
        DataGeneratorOptions(rows=rows)
    ).generate_with_scenarios(result.ast, index, report, mode=mode, seed=1)
