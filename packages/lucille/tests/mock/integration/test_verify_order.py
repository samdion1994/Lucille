"""`VERIFY <a> WAS CALLED BEFORE|AFTER <b>` against a compiled program:
the right order passes, the wrong one fails with each side's position."""

import json
import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures"
PROGRAM = FIXTURES / "verify_order.cbl"

_WRONG_ORDER = """\
TESTSUITE "call order"

TESTCASE "the wrong order fails"
    MOCK OPEN IN-FILE
    END-MOCK
    MOCK READ IN-FILE
    END-MOCK
    MOCK CLOSE IN-FILE
    END-MOCK
    MOCK CALL "AUDIT"
    END-MOCK
    MOCK CALL "COMMIT"
    END-MOCK
    MOVE "BAD " TO WS-MODE
    PERFORM MAIN-PARA
    VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE
    VERIFY "COMMIT" WAS CALLED AFTER CALL "AUDIT"
    VERIFY CALL "AUDIT" WAS CALLED BEFORE CLOSE IN-FILE
    VERIFY CLOSE IN-FILE WAS CALLED AFTER OPEN IN-FILE
"""


@requires_docker
def test_the_right_order_passes():
    assert main(["run", str(PROGRAM), "--cut", str(FIXTURES / "verify_order.cut")]) == 0


@requires_docker
def test_the_wrong_order_fails_with_both_positions(tmp_path):
    cut = tmp_path / "verify_order.cut"
    cut.write_text(_WRONG_ORDER, encoding="utf-8")
    report = tmp_path / "run.json"
    assert (
        main(["run", str(PROGRAM), "--cut", str(cut), "--json-report", str(report)])
        == 1
    )
    case = json.loads(report.read_text())["cases"][0]
    failures = {f["line"]: f for f in case["failures"]}
    # Calls in the wrong branch: READ 1, OPEN 2, COMMIT 3, CLOSE 4, AUDIT 5.
    assert failures[16]["expected"] == "BEFORE READ IN-FILE"
    assert failures[16]["actual"] == (
        "first OPEN IN-FILE at call 2, first READ IN-FILE at call 1 (0 = never called)"
    )
    assert failures[17]["actual"].startswith(
        "last CALL COMMIT at call 3, last CALL AUDIT at call 5"
    )
    assert failures[18]["actual"].startswith(
        "first CALL AUDIT at call 5, first CLOSE IN-FILE at call 4"
    )
    # CLOSE (4) did come after OPEN (2): that check passes.
    assert sorted(failures) == [16, 17, 18]


@requires_docker
def test_a_real_program_s_calls_take_their_place_in_the_order(tmp_path):
    """The SELECT runs inside PAYCALC, a USE REAL CALL program: its call
    order fields are shared with it like its tally, or it does not compile."""
    paymod = Path(__file__).parents[3] / "examples/mock" / "paymod"
    for name in ("PAYMAIN.cbl", "PAYCALC.cbl", "PAYMAIN.cut"):
        shutil.copy(paymod / name, tmp_path / name)
    cut = tmp_path / "PAYMAIN.cut"
    text = cut.read_text(encoding="utf-8")
    anchor = '    VERIFY SQL "SELECT HOURLY_RATE" WAS CALLED 2 TIMES\n'
    assert anchor in text
    cut.write_text(
        text.replace(
            anchor,
            anchor
            + '    VERIFY OPEN EMP-FILE WAS CALLED BEFORE SQL "SELECT HOURLY_RATE"\n'
            + '    VERIFY CLOSE EMP-FILE WAS CALLED AFTER SQL "SELECT HOURLY_RATE"\n',
        ),
        encoding="utf-8",
    )
    assert main(["run", "--cut", str(cut)]) == 0
