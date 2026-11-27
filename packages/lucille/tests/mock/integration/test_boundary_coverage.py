"""`run --boundary-coverage` against a compiled program: every boundary a
case reached is counted once, the rest are listed, and the gate fails a run
under its threshold. The run's own verdict is unchanged."""

import json
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures"
PROGRAM = FIXTURES / "verify_order.cbl"
CUT = FIXTURES / "verify_order.cut"


@requires_docker
def test_reached_boundaries_are_counted_once_per_site(tmp_path, capsys):
    report = tmp_path / "boundaries.json"
    assert (
        main(
            ["run", str(PROGRAM), "--cut", str(CUT), "--boundary-coverage", str(report)]
        )
        == 0
    )
    document = json.loads(report.read_text())
    # The good branch's OPEN, two READs, CALL AUDIT, CLOSE and CALL COMMIT
    # ran; the five statements of the other branch did not.
    assert document["summary"] == {
        "boundaries": 11,
        "reached": 6,
        "verified": 6,
        "percent": 54.55,
        "unmockable": 0,
    }
    reached = sorted(site["line"] for site in document["sites"] if site["reached"])
    assert reached == [20, 21, 22, 23, 24, 25]
    assert all(
        site["cases"] == ["the good order passes BEFORE and AFTER"]
        for site in document["sites"]
        if site["reached"]
    )
    out = capsys.readouterr().out
    assert (
        "Boundary coverage: 6/11 boundaries reached (54.5%), 6 pinned by a VERIFY"
        in out
    )
    assert "line 27  READ IN-FILE  (MAIN-PARA)" in out


@requires_docker
def test_the_gate_fails_a_run_under_its_threshold(capsys):
    args = ["run", str(PROGRAM), "--cut", str(CUT), "--boundary-coverage-fail-under"]
    assert main([*args, "50"]) == 0
    assert main([*args, "60"]) == 1
    assert "boundary coverage 54.5% is under --boundary-coverage-fail-under 60%" in (
        capsys.readouterr().out
    )


_HOOKED = """\
TESTSUITE "hooked"

BEFORE-EACH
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
    PERFORM MAIN-PARA
END-BEFORE

TESTCASE "the case runs the other branch"
    MOVE "BAD " TO WS-MODE
    PERFORM MAIN-PARA
    VERIFY "COMMIT" WAS CALLED ONCE
"""


@requires_docker
def test_a_site_only_before_each_reached_is_not_pinned(tmp_path):
    cut = tmp_path / "hooked.cut"
    cut.write_text(_HOOKED, encoding="utf-8")
    report = tmp_path / "boundaries.json"
    assert (
        main(
            ["run", str(PROGRAM), "--cut", str(cut), "--boundary-coverage", str(report)]
        )
        == 0
    )
    sites = {site["line"]: site for site in json.loads(report.read_text())["sites"]}
    # BEFORE-EACH ran the good branch (lines 20-25), the case the other
    # (27-31): every site is reached, but the VERIFY pins only the COMMIT
    # the case itself called (29), not the one BEFORE-EACH called (25).
    assert all(site["reached"] for site in sites.values())
    assert [line for line, site in sorted(sites.items()) if site["verified"]] == [29]
