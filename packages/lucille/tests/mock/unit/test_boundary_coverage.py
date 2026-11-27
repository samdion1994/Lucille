"""`run --boundary-coverage`: which of the program's boundaries the suite
reached, and which of those a VERIFY pins. Marker codegen, parsing and
measurement; the compiled run is in tests/integration/test_boundary_coverage.py."""

import json

from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.report.boundary_coverage import (
    format_boundary_coverage_console,
    format_boundary_coverage_json,
    measure,
)
from lucille.mock.report.results import parse_stdout
from lucille.mock.splicer.naming import (
    SITE_MARKER,
    SITE_PHASE_MARKER,
    TallyRegistry,
    site_marker_lines,
)
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BCOV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE   PIC X VALUE "A".
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "A"
               CALL "ALPHA"
           ELSE
               CALL "BETA"
           END-IF
           CALL "AUDIT".
       OTHER-PARA.
           CALL "GAMMA".
"""


def _surface():
    result = parse(SOURCE, recovery=FAIL_FAST)
    return analyze(result.ast)


def _line_of(surface, key):
    return next(site.line for site in surface.boundary_sites if key in site.keys)


CUT = """\
TESTSUITE "s"
TESTCASE "alpha path"
    MOCK CALL "ALPHA"
    END-MOCK
    MOCK CALL "BETA"
    END-MOCK
    MOCK CALL "AUDIT"
    END-MOCK
    MOVE "A" TO WS-MODE
    PERFORM MAIN-PARA
    VERIFY "ALPHA" WAS CALLED ONCE
TESTCASE "beta path"
    MOCK CALL "ALPHA"
    END-MOCK
    MOCK CALL "BETA"
    END-MOCK
    MOCK CALL "AUDIT"
    END-MOCK
    MOVE "B" TO WS-MODE
    PERFORM MAIN-PARA
    VERIFY "AUDIT" WAS CALLED AFTER "BETA"
"""


def _stdout(hits_by_case):
    lines = ["__LUCILLE__ TESTSUITE: s"]
    for index, (name, hits) in enumerate(hits_by_case, start=1):
        case_id = f"{index:03d}"
        lines.append(f"__LUCILLE__ CASE {case_id} START: {name}")
        lines.extend(f"{SITE_MARKER}{line}" for line in hits)
        lines.append(f"__LUCILLE__ CASE {case_id} END")
    return "\n".join(lines) + "\n"


def test_the_marker_prints_once_per_case():
    registry = TallyRegistry(parse_cut(CUT))
    lines = site_marker_lines(42, registry)
    assert lines == [
        "           IF UT-SITE-42-SEEN NOT = UT-CURRENT-CASE",
        "               MOVE UT-CURRENT-CASE TO UT-SITE-42-SEEN",
        f'               DISPLAY "{SITE_MARKER}42"',
        "           END-IF",
    ]
    assert registry.site_seen_fields() == ["UT-SITE-42-SEEN"]


def test_site_markers_are_attributed_to_the_open_case_only():
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: s\n"
        f"{SITE_MARKER}9\n"  # suite phase: no case
        "__LUCILLE__ CASE 001 START: a\n"
        f"{SITE_MARKER}9\n{SITE_MARKER}13\n"
        "__LUCILLE__ CASE 001 END\n"
    )
    assert [r.site_hits for r in result.results] == [[9, 13]]


def test_reached_and_verified_sites():
    surface = _surface()
    alpha, beta, audit, gamma = (
        _line_of(surface, key) for key in ("ALPHA", "BETA", "AUDIT", "GAMMA")
    )
    result = parse_stdout(
        _stdout([("alpha path", [alpha, audit]), ("beta path", [beta, audit])])
    )
    coverage = measure(surface, parse_cut(CUT), result)
    by_key = {site.keys[0]: site for site in coverage.sites}
    assert coverage.total == 4
    assert coverage.reached == 3
    assert not by_key["GAMMA"].reached
    assert by_key["AUDIT"].cases == ["alpha path", "beta path"]
    # ALPHA: VERIFYed by count. BETA and AUDIT: both sides of an ordering
    # VERIFY in the case that reached them. GAMMA: never reached.
    assert by_key["ALPHA"].verified
    assert by_key["BETA"].verified
    assert by_key["AUDIT"].verified
    assert coverage.verified == 3
    assert round(coverage.percent, 1) == 75.0
    assert gamma not in {line for r in result.results for line in r.site_hits}


def test_a_reached_site_no_verify_reads_is_unverified():
    surface = _surface()
    alpha, audit = _line_of(surface, "ALPHA"), _line_of(surface, "AUDIT")
    result = parse_stdout(_stdout([("alpha path", [alpha, audit])]))
    suite = parse_cut(CUT.split('TESTCASE "beta path"')[0])
    coverage = measure(surface, suite, result)
    by_key = {site.keys[0]: site for site in coverage.sites}
    assert by_key["ALPHA"].verified
    assert by_key["AUDIT"].reached and not by_key["AUDIT"].verified
    console = format_boundary_coverage_console(coverage)
    assert console.startswith(
        "Boundary coverage: 2/4 boundaries reached (50.0%), 1 pinned by a VERIFY"
    )
    assert "not reached by any case:" in console
    assert 'CALL "GAMMA"  (OTHER-PARA)' in console
    assert "reached, but no VERIFY says how often or in what order:" in console
    assert 'CALL "AUDIT"  (MAIN-PARA)' in console


def test_json_document():
    surface = _surface()
    audit = _line_of(surface, "AUDIT")
    coverage = measure(
        surface,
        parse_cut(CUT),
        parse_stdout(_stdout([("alpha path", [audit])])),
        lookup=lambda line: (None, line + 100),
    )
    document = json.loads(
        format_boundary_coverage_json(coverage, "s.cut", "BCOV.cbl", cases_run=1)
    )
    assert document["version"] == 1
    assert document["summary"] == {
        "boundaries": 4,
        "reached": 1,
        "verified": 0,
        "percent": 25.0,
        "unmockable": 0,
    }
    assert document["byCategory"] == {
        "CALL": {"boundaries": 4, "reached": 1, "verified": 0}
    }
    audit_site = next(s for s in document["sites"] if s["keys"] == ["AUDIT"])
    assert audit_site["line"] == audit + 100
    assert audit_site["normalizedLine"] == audit
    assert audit_site["cases"] == ["alpha path"]
    assert audit_site["paragraph"] == "MAIN-PARA"


def test_a_program_without_boundaries_is_fully_covered():
    surface = analyze(
        parse(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. NONE.\n"
            "       PROCEDURE DIVISION.\n       MAIN-PARA.\n           CONTINUE.\n",
            recovery=FAIL_FAST,
        ).ast
    )
    coverage = measure(surface, parse_cut(CUT), parse_stdout(""))
    assert coverage.total == 0
    assert coverage.percent == 100.0


def test_a_site_only_a_hook_reached_is_reached_but_not_verified():
    surface = _surface()
    alpha, audit = _line_of(surface, "ALPHA"), _line_of(surface, "AUDIT")
    result = parse_stdout(
        "__LUCILLE__ CASE 001 START: alpha path\n"
        f"{SITE_PHASE_MARKER}HOOK\n{SITE_MARKER}{alpha}\n"
        f"{SITE_PHASE_MARKER}OWN\n{SITE_MARKER}{audit}\n"
        f"{SITE_PHASE_MARKER}HOOK\n{SITE_MARKER}{audit}\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ CASE 002 START: beta path\n"
        f"{SITE_MARKER}{alpha}\n"
        "__LUCILLE__ CASE 002 END\n"
    )
    first, second = result.results
    assert first.site_hits == [alpha, audit, audit]
    assert first.own_site_hits == [audit]
    # A case starts in its own phase again.
    assert second.own_site_hits == [alpha]
    suite = parse_cut(CUT.split('TESTCASE "beta path"')[0])
    by_key = {s.keys[0]: s for s in measure(surface, suite, result).sites}
    # ALPHA's VERIFY is in case 1, which reached it only from BEFORE-EACH;
    # case 2 reached it itself but has no case of its own in this suite.
    assert by_key["ALPHA"].reached and not by_key["ALPHA"].verified


def test_two_sites_on_one_line_both_count():
    surface = analyze(
        parse(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. TWO.\n"
            "       PROCEDURE DIVISION.\n       MAIN-PARA.\n"
            '           CALL "A". CALL "B".\n',
            recovery=FAIL_FAST,
        ).ast
    )
    coverage = measure(surface, parse_cut(CUT), parse_stdout(""))
    assert sorted(site.keys[0] for site in coverage.sites) == ["A", "B"]


def test_the_driver_marks_hook_phases_only_in_a_marked_build():
    from lucille.mock.splicer.driver import build_driver

    suite = parse_cut(
        'TESTSUITE "s"\nBEFORE-EACH\n    PERFORM OTHER-PARA\nEND-BEFORE\n'
        "AFTER-EACH\n    PERFORM OTHER-PARA\nEND-AFTER\n" + CUT.split("\n", 1)[1]
    )
    plain = build_driver(suite, [], TallyRegistry(suite)).procedure_lines
    assert not any(SITE_PHASE_MARKER in line for line in plain)
    registry = TallyRegistry(suite)
    site_marker_lines(9, registry)
    procedure = build_driver(suite, [], registry).procedure_lines
    phases = [line.strip() for line in procedure if SITE_PHASE_MARKER in line]
    assert phases[:3] == [
        f'DISPLAY "{SITE_PHASE_MARKER}HOOK"',
        f'DISPLAY "{SITE_PHASE_MARKER}OWN"',
        f'DISPLAY "{SITE_PHASE_MARKER}HOOK"',
    ]
    assert "           MOVE SPACES TO UT-SITE-9-SEEN" in procedure
