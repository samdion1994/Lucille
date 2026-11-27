"""generate's `_with_error_outcomes`: an "error status" scenario's failure
reaches its mock body even where lucille cobol writes no failing status (a
CALL, a file without FILE STATUS, a WRITE it gives no fixture)."""

from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.cli.main import main
from lucille.mock.dsl.fixture_bundle import BoundaryFixture, FixtureBundle, Scenario
from lucille.mock.dsl.generator.normalize import _failing_code, _with_error_outcomes
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EO.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO "F" ORGANIZATION INDEXED ACCESS RANDOM
               RECORD KEY IS F-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD  F.
       01  F-REC.
           05  F-KEY  PIC 9(4).
       WORKING-STORAGE SECTION.
       01  X PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           WRITE F-REC INVALID KEY MOVE "D" TO X END-WRITE
           CALL "SUB" ON EXCEPTION MOVE "E" TO X END-CALL.
"""


def _fixture(category, key, status=None):
    return BoundaryFixture(
        category=category,
        key=key,
        paragraph="MAIN-PARA",
        line=1,
        direction="STATUS_ONLY",
        status=dict(status or {}),
    )


def _run(name, *fixtures):
    bundle = FixtureBundle(
        bundle_version=1,
        program_name="EO",
        seed=1,
        scenarios=[Scenario(name=name, fixtures=list(fixtures))],
    )
    surface = analyze(parse(PROGRAM, recovery=FAIL_FAST).ast)
    return _with_error_outcomes(bundle, surface).scenarios[0].fixtures


def test_failing_codes():
    assert _failing_code("CALL", "ON EXCEPTION") == "EX"
    assert _failing_code("CALL", "on overflow") == "EX"
    assert _failing_code("WRITE", "INVALID KEY") == "22"
    assert _failing_code("DELETE", "INVALID KEY") == "23"
    assert _failing_code("READ", "AT END") == "10"
    assert _failing_code("OPEN", "not found") is None


def test_a_call_without_a_status_field_raises_on_exception():
    (call,) = _run("error status: CALL SUB ON EXCEPTION", _fixture("CALL", "SUB"))
    assert call.status == {"UT-MOCK-STATUS": "EX"}


def test_the_numbered_variant_of_a_scenario_is_the_same_failure():
    (call,) = _run("error status: CALL SUB ON EXCEPTION-2", _fixture("CALL", "SUB"))
    assert call.status == {"UT-MOCK-STATUS": "EX"}


def test_a_file_status_field_gets_the_code_itself():
    (read,) = _run(
        "error status: READ F INVALID KEY", _fixture("READ", "F", {"F-STAT": "00"})
    )
    assert read.status == {"F-STAT": "23"}


def test_a_failure_cobol_parser_gave_one_site_is_left_alone():
    one = _fixture("READ", "F", {"F-STAT": "23"})
    other = _fixture("READ", "F", {"F-STAT": "00"})
    assert _run("error status: READ F INVALID KEY", one, other) == [one, other]


def test_a_write_without_a_fixture_gets_one_at_its_site():
    fixtures = _run("error status: WRITE F-REC INVALID KEY", _fixture("CALL", "SUB"))
    write = fixtures[-1]
    assert (write.category, write.key, write.direction) == (
        "WRITE",
        "F-REC",
        "STATUS_ONLY",
    )
    assert write.status == {"UT-MOCK-STATUS": "22"}
    assert write.paragraph == "MAIN-PARA"
    # The other boundary keeps answering success.
    assert fixtures[0].status == {}


def test_other_scenarios_are_untouched():
    call = _fixture("CALL", "SUB")
    assert _run("happy path", call) == [call]
    assert _run("error status: OPEN F not found", call) == [call]


SECBAT_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECBAT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-ID      PIC 9(4).
           05 IN-AMT     PIC 9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-FS         PIC XX VALUE '00'.
       01  WS-EOF        PIC X VALUE 'N'.
           88 END-OF-FILE VALUE 'Y'.
       01  WS-TOTAL      PIC 9(7)V99 VALUE 0.
       01  WS-COUNT      PIC 9(4) VALUE 0.
       01  WS-RC         PIC S9(4) COMP VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN SECTION.
       0000-START.
           PERFORM 1000-INIT
           PERFORM 2000-PROCESS UNTIL END-OF-FILE
           PERFORM 3000-TERM
           CONTINUE.
       1000-INIT.
           OPEN INPUT IN-FILE
           IF WS-FS NOT = '00'
               DISPLAY 'OPEN FAILED ' WS-FS
               MOVE 16 TO RETURN-CODE
               STOP RUN
           END-IF
           PERFORM 8000-READ.
       2000-PROCESS.
           ADD 1 TO WS-COUNT
           ADD IN-AMT TO WS-TOTAL
           IF IN-AMT > 50000
               CALL 'AUDITPGM' USING IN-REC WS-RC
               IF WS-RC NOT = 0
                   PERFORM 9000-ABEND
               END-IF
           END-IF
           PERFORM 8000-READ.
       3000-TERM.
           CLOSE IN-FILE
           DISPLAY 'COUNT ' WS-COUNT ' TOTAL ' WS-TOTAL.
       8000-READ.
           READ IN-FILE
               AT END SET END-OF-FILE TO TRUE
           END-READ.
       9000-ABEND.
           DISPLAY 'AUDIT FAILED ' WS-RC
           MOVE 12 TO RETURN-CODE
           CONTINUE.
"""


def _generate(tmp_path, name: str, cbl: str, *extra: str) -> tuple[int, str]:
    source = tmp_path / f"{name}.cbl"
    source.write_text(cbl)
    out = tmp_path / f"{name}.cut"
    code = main(["generate", str(source), "-o", str(out), *extra])
    return code, out.read_text() if out.exists() else ""


def _case(cut: str, title: str) -> str:
    start = cut.index(f'TESTCASE "{title}"')
    end = cut.find("TESTCASE ", start + 1)
    return cut[start : end if end != -1 else None]


# --- #372: the error-status case pins the OPEN once, not twice ------------


def test_372_error_status_case_counts_the_failing_open_once(tmp_path):
    code, cut = _generate(
        tmp_path, "SECBAT", SECBAT_CBL, "--scenarios", "all", "--seed", "1"
    )
    assert code == 0
    case = _case(cut, "error status: OPEN IN-FILE not found")
    assert "VERIFY OPEN IN-FILE WAS CALLED 1 TIMES" in case
    # What the STOP RUN skips has no exact count.
    assert "VERIFY READ IN-FILE WAS CALLED" not in case.replace("*> VERIFY", "")
    assert "VERIFY CLOSE IN-FILE WAS CALLED" not in case.replace("*> VERIFY", "")
