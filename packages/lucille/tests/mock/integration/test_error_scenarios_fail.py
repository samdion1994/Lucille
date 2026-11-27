"""A generated "error status" case takes the error branch it is named for.

lucille cobol names such a scenario after the failure (`error status: CALL
PRICER ON EXCEPTION`) but gives the failing status only to a statement that
has a status field. A CALL and a file without FILE STATUS have none, so the
case used to come out as the happy path's and took NOT ON EXCEPTION / NOT
INVALID KEY instead (generate.normalize `_with_error_outcomes`)."""

import re
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

PROGRAM = Path(__file__).parent / "fixtures" / "error_scenarios.cbl"

# The branch each case's program clauses must take: (WS-RESULT, WS-CALL-RESULT).
BRANCHES = {
    "happy path": ('"FOUND"', '"CALLED"'),
    "error status: READ CUST-FILE INVALID KEY": ('"NOTFOUND"', '"CALLED"'),
    "error status: CALL PRICER ON EXCEPTION": ('"FOUND"', '"NOPGM"'),
}


def _with_branch_checks(cut: str) -> str:
    out: list[str] = []
    case = None
    for line in cut.splitlines():
        out.append(line)
        if m := re.match(r'^TESTCASE "(.*)"', line):
            case = m.group(1)
        if line.startswith("    PERFORM ") and case in BRANCHES:
            result, call_result = BRANCHES[case]
            out.append(f"    EXPECT WS-RESULT TO BE {result}")
            out.append(f"    EXPECT WS-CALL-RESULT TO BE {call_result}")
    return "\n".join(out) + "\n"


@requires_docker
def test_each_generated_error_case_takes_its_error_branch(tmp_path):
    cut = tmp_path / "ERRSCEN.cut"
    program = tmp_path / "ERRSCEN.cbl"
    program.write_text(PROGRAM.read_text())
    assert main(["generate", str(program), "--scenarios", "all", "-o", str(cut)]) == 0
    text = cut.read_text()
    assert set(BRANCHES) <= set(re.findall(r'^TESTCASE "(.*)"', text, re.M))
    cut.write_text(_with_branch_checks(text))
    assert main(["run", str(program), "--cut", str(cut)]) == 0
