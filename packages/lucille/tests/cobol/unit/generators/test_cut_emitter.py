"""Tests for emitting runnable .cut suites from FixtureBundle (`--emit-test`)."""

from __future__ import annotations

from pathlib import Path

from lucille.cli import main as lu_main
from lucille.cobol.generators.data.cut_emitter import emit_cut_suite
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.options import DataGeneratorOptions

SAMPLE_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INVUPDT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INV-FILE ASSIGN TO INVIN
               FILE STATUS IS WS-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  INV-FILE.
       01  INV-REC.
           05  INV-ID          PIC 9(4).
           05  INV-AMT         PIC 9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-STATUS           PIC XX VALUE SPACES.
       01  WS-EOF              PIC X VALUE 'N'.
       01  WS-TOTAL            PIC 9(7)V99 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT INV-FILE
           READ INV-FILE
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           PERFORM UNTIL WS-EOF = 'Y'
               IF INV-AMT > 100
                   ADD INV-AMT TO WS-TOTAL
               END-IF
               READ INV-FILE
                   AT END MOVE 'Y' TO WS-EOF
               END-READ
           END-PERFORM
           CLOSE INV-FILE
           STOP RUN.
"""


def test_emit_cut_suite_produces_valid_cut_sections(tmp_path: Path) -> None:
    src = tmp_path / "INVUPDT.cbl"
    src.write_text(SAMPLE_PGM, encoding="utf-8")
    gen = ProgramFixtureGenerator(DataGeneratorOptions(rows=2))
    ast, index, report = gen.analyze_from_file(str(src))
    bundle = gen.generate_with_scenarios(ast, index, report, mode="branches", seed=7)

    cut_text = emit_cut_suite(bundle, program_path=str(src))
    assert 'TESTSUITE "INVUPDT"' in cut_text
    assert "TESTCASE " in cut_text
    assert "MOCK OPEN INV-FILE" in cut_text
    assert "MOCK READ INV-FILE" in cut_text
    assert "MOCK CLOSE INV-FILE" in cut_text
    assert "PERFORM MAIN-PARA" in cut_text


def test_cli_gen_fixtures_emit_test_and_format_cut(tmp_path: Path) -> None:
    src = tmp_path / "INVUPDT.cbl"
    src.write_text(SAMPLE_PGM, encoding="utf-8")
    out1 = tmp_path / "suite1.cut"
    out2 = tmp_path / "suite2.cut"

    rc1 = lu_main(
        [
            "cobol",
            "generate",
            "fixtures",
            str(src),
            "--seed",
            "7",
            "--rows",
            "2",
            "--emit-test",
            "-o",
            str(out1),
        ]
    )
    assert rc1 == 0
    rc2 = lu_main(
        [
            "cobol",
            "generate",
            "fixtures",
            str(src),
            "--seed",
            "7",
            "--rows",
            "2",
            "--format",
            "cut",
            "-o",
            str(out2),
        ]
    )
    assert rc2 == 0
    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")
    assert 'TESTSUITE "INVUPDT"' in out1.read_text(encoding="utf-8")


def test_emit_cut_suite_covers_call_sql_cics_accept_and_expectations() -> None:
    from lucille.cobol.analysis.boundary_inventory import BoundaryRef
    from lucille.cobol.generators.data.bundle import (
        BoundaryFixture,
        Expectation,
        FixtureBundle,
        Scenario,
    )
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def _fspec(
        name: str,
        cat: FieldCategory = FieldCategory.ALPHANUMERIC,
        subscripts: tuple[int, ...] = (),
        is_filler: bool = False,
    ) -> FieldSpec:
        return FieldSpec(
            name=name,
            path=("REC", name),
            column=name,
            level=5,
            picture="X(10)" if cat is FieldCategory.ALPHANUMERIC else "9(5)",
            usage="DISPLAY",
            category=cat,
            size=10,
            integer_digits=0 if cat is FieldCategory.ALPHANUMERIC else 5,
            decimal_digits=0,
            is_signed=False,
            subscripts=subscripts,
            is_filler=is_filler,
        )

    entry = BoundaryFixture(
        ref=BoundaryRef(category="ENTRY", key="MULTI", paragraph="MAIN-PARA", line=1),
        direction="IN",
        layout=[_fspec("WS-FLAG")],
        sequence=[{"WS-FLAG": "Y"}],
    )
    fixtures = [
        BoundaryFixture(
            ref=BoundaryRef(
                category="CALL", key="CALLEE1", paragraph="MAIN-PARA", line=10
            ),
            direction="OUT",
            layout=[
                _fspec("FILLER", is_filler=True),
                _fspec("WS-ARG", subscripts=(1,)),
            ],
            sequence=[{"WS-ARG": "O'BRIEN"}],
            status={"RETURN-CODE": "0"},
        ),
        BoundaryFixture(
            ref=BoundaryRef(
                category="SQL", key="SELECT CUST", paragraph="MAIN-PARA", line=20
            ),
            direction="IN",
            layout=[
                _fspec("WS-NAME"),
                _fspec("WS-AMT", cat=FieldCategory.NUMERIC),
            ],
            sequence=[{"WS-NAME": "ALICE", "WS-AMT": "100"}],
        ),
        BoundaryFixture(
            ref=BoundaryRef(
                category="CICS", key="READ", paragraph="MAIN-PARA", line=30
            ),
            direction="IN",
            layout=[_fspec("WS-CODE")],
            sequence=[],
            terminal={"EIBRESP": "13"},
        ),
        BoundaryFixture(
            ref=BoundaryRef(
                category="ACCEPT", key="CONSOLE", paragraph="MAIN-PARA", line=40
            ),
            direction="IN",
            layout=[_fspec("WS-IN")],
            sequence=[{"WS-IN": "YES"}],
        ),
    ]
    bundle = FixtureBundle(
        program_name="MULTI",
        seed=7,
        scenarios=[
            Scenario(
                name="happy path",
                intent="happy",
                entry="MAIN-PARA",
                fixtures=fixtures,
                entry_parameters=entry,
                expectations=[
                    Expectation(kind="field_equals", ref="WS-CODE", value="OK"),
                    Expectation(kind="call_count", ref="CALL:CALLEE1", value=1),
                    Expectation(kind="call_count", ref="CALL:UNDECLARED", value=0),
                    Expectation(kind="stub", ref="WS-TOTAL", note="computed in CALC"),
                ],
            )
        ],
    )
    cut = emit_cut_suite(bundle, program_path="MULTI.cbl")
    assert 'MOCK CALL "CALLEE1"' in cut
    assert 'MOVE "O\'BRIEN" TO WS-ARG(1)' in cut
    assert "MOVE 0 TO RETURN-CODE" in cut
    assert 'MOCK SQL "SELECT CUST" ROWS' in cut
    assert '( WS-NAME = "ALICE", WS-AMT = 100 )' in cut
    assert 'MOCK CICS "READ"' in cut
    assert "MOVE 13 TO EIBRESP" in cut
    assert "MOCK ACCEPT CONSOLE" in cut
    assert 'MOVE "Y" TO WS-FLAG' in cut
    assert 'EXPECT WS-CODE TO BE "OK"' in cut
    assert 'VERIFY CALL "CALLEE1" WAS CALLED 1 TIMES' in cut
    assert "*> STUB EXPECT WS-TOTAL -- computed in CALC" in cut


def test_emit_cut_suite_program_dyncall_case_status_qual_and_occurs(
    tmp_path: Path,
) -> None:
    import os

    from lucille.cobol.analysis.boundary_inventory import BoundaryRef
    from lucille.cobol.generators.data.bundle import (
        BoundaryFixture,
        Expectation,
        FixtureBundle,
        Scenario,
    )
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def _fspec(
        name: str,
        parent: str = "REC",
        subscripts: tuple[int, ...] = (),
        cat: FieldCategory = FieldCategory.ALPHANUMERIC,
    ) -> FieldSpec:
        return FieldSpec(
            name=name,
            path=(parent, name),
            column=f"{parent}_{name}",
            level=5,
            picture="X(6)" if cat is FieldCategory.ALPHANUMERIC else "9(4)",
            usage="DISPLAY",
            category=cat,
            size=6,
            integer_digits=0 if cat is FieldCategory.ALPHANUMERIC else 4,
            decimal_digits=0,
            is_signed=False,
            subscripts=subscripts,
        )

    fixtures = [
        BoundaryFixture(
            ref=BoundaryRef(category="READ", key="INFILE", paragraph="MAIN", line=10),
            direction="IN",
            layout=[
                _fspec(
                    "AMT", parent="REC-A", subscripts=(1,), cat=FieldCategory.NUMERIC
                )
            ],
            sequence=[{"REC-A_AMT": "42"}],
            terminal=None,
        ),
        BoundaryFixture(
            ref=BoundaryRef(category="SQL", key="SELECT X", paragraph="MAIN", line=20),
            direction="IN",
            layout=[_fspec("AMT", parent="REC-B", cat=FieldCategory.NUMERIC)],
            sequence=[{"REC-B_AMT": "99"}],
            status={"SQLCODE": "-1"},
        ),
        BoundaryFixture(
            ref=BoundaryRef(category="CALL", key="taxCalc", paragraph="MAIN", line=30),
            direction="OUT",
            layout=[_fspec("RETURN-CODE", parent="CALL@30", cat=FieldCategory.NUMERIC)],
            sequence=[{"CALL@30_RETURN-CODE": "0"}],
        ),
        BoundaryFixture(
            ref=BoundaryRef(
                category="DYNCALL", key="WS-PGM", paragraph="MAIN", line=40
            ),
            direction="OUT",
            layout=[_fspec("RETURN-CODE", parent="CALL@40", cat=FieldCategory.NUMERIC)],
            sequence=[{"CALL@40_RETURN-CODE": "4"}],
        ),
    ]
    bundle = FixtureBundle(
        program_name="EDGE",
        seed=1,
        scenarios=[
            Scenario(
                name="edge case",
                intent="happy",
                entry="MAIN",
                fixtures=fixtures,
                expectations=[
                    Expectation(kind="call_count", ref="CALL:taxCalc", value=1),
                    Expectation(kind="call_count", ref="DYNCALL:WS-PGM", value=1),
                    Expectation(kind="call_count", ref="WRITE:OUTREC", value=1),
                ],
            )
        ],
    )
    cut = emit_cut_suite(bundle, program_path="EDGE.cbl")
    assert 'PROGRAM "EDGE.cbl"' in cut
    assert "MOCK READ INFILE ROWS" in cut
    assert "( AMT OF REC-A(1) = 42 )" in cut
    assert "( AMT OF REC-B = 99, SQLCODE = -1 )" in cut
    assert 'MOCK CALL "taxCalc"' in cut
    assert "MOVE 0 TO RETURN-CODE\n" in cut
    assert "RETURN-CODE OF CALL@" not in cut
    assert 'VERIFY CALL "taxCalc" WAS CALLED 1 TIMES' in cut
    assert "MOCK CALL WS-PGM" in cut
    assert "VERIFY CALL WS-PGM WAS CALLED 1 TIMES" in cut
    assert "MOCK WRITE OUTREC" in cut
    assert "VERIFY WRITE OUTREC WAS CALLED 1 TIMES" in cut

    src_file = tmp_path / "src" / "EDGE.cbl"
    src_file.parent.mkdir()
    src_file.write_text("", encoding="utf-8")
    out_cut = tmp_path / "tests" / "EDGE.cut"
    abs_cut = emit_cut_suite(
        bundle, program_path=str(src_file), output_path=str(out_cut)
    )
    assert f'PROGRAM "{src_file}"' in abs_cut

    old_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        rel_cut = emit_cut_suite(
            bundle, program_path="src/EDGE.cbl", output_path="tests/EDGE.cut"
        )
    finally:
        os.chdir(old_cwd)
    assert 'PROGRAM "../src/EDGE.cbl"' in rel_cut


def test_emit_cut_suite_field_equals_and_file_status_quoting() -> None:
    from lucille.cobol.analysis.boundary_inventory import BoundaryRef
    from lucille.cobol.generators.data.bundle import (
        BoundaryFixture,
        Expectation,
        FixtureBundle,
        Scenario,
    )
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def _fspec(
        name: str,
        parent: str,
        cat: FieldCategory,
    ) -> FieldSpec:
        return FieldSpec(
            name=name,
            path=(parent, name),
            column=f"{parent}_{name}",
            level=5,
            picture="X(4)" if cat is FieldCategory.ALPHANUMERIC else "9(4)",
            usage="DISPLAY",
            category=cat,
            size=4,
            integer_digits=0 if cat is FieldCategory.ALPHANUMERIC else 4,
            decimal_digits=0,
            is_signed=False,
        )

    code_spec = _fspec("WS-CODE", "WS-REC", FieldCategory.ALPHANUMERIC)
    num_spec = _fspec("WS-NUM", "WS-REC", FieldCategory.NUMERIC)
    dup_a = _fspec("WS-DUP", "REC-A", FieldCategory.ALPHANUMERIC)
    dup_b = _fspec("WS-DUP", "REC-B", FieldCategory.ALPHANUMERIC)

    bundle = FixtureBundle(
        program_name="QUOTETEST",
        seed=1,
        layouts={"WS-REC": [code_spec, num_spec], "REC-A": [dup_a], "REC-B": [dup_b]},
        scenarios=[
            Scenario(
                name="s1",
                intent="check quoting",
                entry="MAIN",
                fixtures=[
                    BoundaryFixture(
                        ref=BoundaryRef(
                            category="READ", key="INFILE", paragraph="MAIN", line=10
                        ),
                        direction="IN",
                        layout=[code_spec],
                        sequence=[{"WS-REC_WS-CODE": "0042"}],
                        status={"WS-STATUS": "23"},
                        terminal={"WS-STATUS": "10"},
                    )
                ],
                expectations=[
                    Expectation(kind="field_equals", ref="WS-REC.WS-CODE", value="007"),
                    Expectation(kind="field_equals", ref="WS-REC.WS-NUM", value="42"),
                    Expectation(kind="field_equals", ref="REC-A.WS-DUP", value="OK"),
                ],
            )
        ],
    )
    cut = emit_cut_suite(bundle, program_path="QUOTETEST.cbl")
    assert 'WS-CODE = "0042"' in cut
    assert 'WS-STATUS = "23"' in cut
    assert 'TERMINAL ( WS-STATUS = "10" )' in cut
    assert 'EXPECT WS-CODE TO BE "007"' in cut
    assert "EXPECT WS-NUM TO BE 42" in cut
    assert "*> STUB EXPECT REC-A.WS-DUP -- ambiguous name" in cut
    assert "WS-REC.WS-CODE" not in cut


_OUTPUT_ONLY_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD
               FILE STATUS IS WS-OUT-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC.
           05  OUT-ID       PIC 9(5).
           05  OUT-ZIP      PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-OUT-STATUS    PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUT-FILE.
           MOVE 42 TO OUT-ID.
           MOVE '01234' TO OUT-ZIP.
           WRITE OUT-REC.
           CLOSE OUT-FILE.
           GOBACK.
"""

_OUTPUT_TWICE_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD
               FILE STATUS IS WS-OUT-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC.
           05  OUT-ID       PIC 9(5).
           05  OUT-ZIP      PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-COPY.
           05  OUT-ID       PIC 9(5).
       01  WS-OUT-STATUS    PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUT-FILE.
           MOVE 42 TO OUT-ID OF OUT-REC.
           MOVE '01234' TO OUT-ZIP.
           WRITE OUT-REC.
           CLOSE OUT-FILE.
           GOBACK.
"""

_READ_LOOP_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD
               FILE STATUS IS WS-IN-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ID        PIC 9(5).
           05  IN-AMT       PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-IN-STATUS     PIC XX.
       01  WS-EOF           PIC X VALUE 'N'.
       01  WS-TOTAL         PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE.
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END PERFORM PROCESS-REC
               END-READ
           END-PERFORM.
           CLOSE IN-FILE.
           GOBACK.
       PROCESS-REC.
           ADD IN-AMT TO WS-TOTAL.
"""


def _cut_for(tmp_path: Path, name: str, source: str, mode: str) -> str:
    src = tmp_path / name
    src.write_text(source, encoding="utf-8")
    gen = ProgramFixtureGenerator(DataGeneratorOptions(rows=2))
    ast, index, report = gen.analyze_from_file(str(src))
    bundle = gen.generate_with_scenarios(ast, index, report, mode=mode, seed=7)
    return emit_cut_suite(bundle, program_path=str(src))


def test_cut_suite_checks_the_fields_of_a_written_record(tmp_path: Path) -> None:
    """The record of a WRITE is in no boundary layout; its known values are
    still EXPECT lines, not comments (issue 96)."""
    for mode in ("happy", "all"):
        cut_text = _cut_for(tmp_path, "OUTP.cbl", _OUTPUT_ONLY_PGM, mode)
        assert "    EXPECT OUT-ID TO BE 42\n" in cut_text
        assert '    EXPECT OUT-ZIP TO BE "01234"\n' in cut_text
        assert "unresolved qualified name" not in cut_text


def test_cut_suite_does_not_check_a_name_declared_twice(tmp_path: Path) -> None:
    cut_text = _cut_for(tmp_path, "OUTP.cbl", _OUTPUT_TWICE_PGM, "happy")
    assert "EXPECT OUT-ID TO BE" not in cut_text
    assert "*> STUB EXPECT OUT-REC.OUT-ID" in cut_text
    assert '    EXPECT OUT-ZIP TO BE "01234"\n' in cut_text


def test_cut_suite_empty_input_case_mocks_end_of_file(tmp_path: Path) -> None:
    """A READ fixture with no rows moves its end-of-file status, not the
    status of a read that returns a row (issue 97)."""
    cut_text = _cut_for(tmp_path, "PAY.cbl", _READ_LOOP_PGM, "all")
    case = cut_text.split('TESTCASE "empty input"', 1)[1].split("TESTCASE", 1)[0]
    read_mock = case.split("MOCK READ IN-FILE", 1)[1].split("END-MOCK", 1)[0]
    assert read_mock.strip() == 'MOVE "10" TO WS-IN-STATUS'


def test_cut_suite_keeps_a_pinned_failure_status_with_no_rows() -> None:
    """End of file stands in only for the ordinary status: a READ a
    scenario pinned to status 30 still fails with 30."""
    from lucille.cobol.analysis.boundary_inventory import BoundaryRef
    from lucille.cobol.generators.data.bundle import BoundaryFixture
    from lucille.cobol.generators.data.cut_emitter import _render_mock

    def read(status: str) -> list[str]:
        fixture = BoundaryFixture(
            ref=BoundaryRef(category="READ", key="IN-FILE", paragraph=None, line=None),
            direction="IN",
            layout=[],
            sequence=[],
            status={"WS-IN-STATUS": status},
            terminal={"WS-IN-STATUS": "10"},
        )
        return _render_mock(fixture, set())

    assert '        MOVE "30" TO WS-IN-STATUS' in read("30")
    assert '        MOVE "10" TO WS-IN-STATUS' in read("00")
