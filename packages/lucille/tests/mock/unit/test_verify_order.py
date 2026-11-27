"""`VERIFY <a> WAS CALLED BEFORE|AFTER <b>`: ordering assertions across
mocks. BEFORE compares first calls, AFTER compares last calls; either side
never called fails. Parse, refusal and codegen; the runs themselves are in
tests/integration/test_verify_order.py."""

import pytest

from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import ORDER_SEQUENCE, TallyRegistry

_MOCKS = (
    "    MOCK OPEN IN-FILE\n    END-MOCK\n"
    "    MOCK READ IN-FILE\n    END-MOCK\n"
    '    MOCK CALL "AUDIT"\n    END-MOCK\n'
)


def _cut(*verify_lines: str) -> str:
    body = "".join(f"    {line}\n" for line in verify_lines)
    return f'TESTSUITE "s"\nTESTCASE "c"\n{_MOCKS}    PERFORM MAIN\n{body}'


def _verification(line: str):
    return parse_cut(_cut(line)).test_cases[0].verifications[0]


def test_bare_keys_on_both_sides():
    v = _verification("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE")
    assert (v.category, v.key) == (MockCategory.OPEN, "IN-FILE")
    assert v.order == "BEFORE"
    assert (v.other_category, v.other_key) == (MockCategory.READ, "IN-FILE")
    assert v.keys() == [(MockCategory.OPEN, "IN-FILE"), (MockCategory.READ, "IN-FILE")]


@pytest.mark.parametrize(
    "line",
    [
        'VERIFY "AUDIT" WAS CALLED AFTER READ IN-FILE',
        'VERIFY CALL "AUDIT" WAS CALLED AFTER READ IN-FILE',
    ],
)
def test_quoted_own_key(line):
    v = _verification(line)
    assert (v.category, v.key) == (MockCategory.CALL, "AUDIT")
    assert v.order == "AFTER"
    assert v.expectation == "AFTER READ IN-FILE"


@pytest.mark.parametrize("other", ['"AUDIT"', 'CALL "AUDIT"'])
def test_quoted_other_key_is_a_static_call(other):
    v = _verification(f"VERIFY OPEN IN-FILE WAS CALLED BEFORE {other}")
    assert (v.other_category, v.other_key) == (MockCategory.CALL, "AUDIT")
    # The FAIL line names keys without quotes; the expectation follows it.
    assert v.expectation == "BEFORE CALL AUDIT"


def test_read_access_form_on_the_other_side():
    v = _verification("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE NEXT")
    assert v.other_key == "IN-FILE NEXT"


def test_count_verify_is_not_an_order():
    v = _verification("VERIFY OPEN IN-FILE WAS CALLED ONCE")
    assert not v.is_order
    assert v.keys() == [(MockCategory.OPEN, "IN-FILE")]


@pytest.mark.parametrize(
    "line",
    [
        "VERIFY OPEN IN-FILE WAS CALLED BEFORE",
        "VERIFY OPEN IN-FILE WAS CALLED BEFORE IN-FILE",
        "VERIFY OPEN IN-FILE WAS CALLED AFTER READ",
        "VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE TWICE",
    ],
)
def test_malformed_ordering_is_a_parse_error_at_its_line(line):
    with pytest.raises(CutParseError, match="line 10: unrecognized VERIFY ordering"):
        parse_cut(_cut(line))


def test_ordering_a_mock_against_itself_is_refused():
    with pytest.raises(CutParseError, match="against itself"):
        parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE OPEN IN-FILE"))


def test_the_other_side_must_be_mocked_too():
    from lucille.mock.analysis.refusal import check_test_case
    from tests.mock.unit.test_refusal_v2 import _surface_and_ast

    surface, ast = _surface_and_ast()
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n'
        "    MOCK ACCEPT WS-CHOICE\n    END-MOCK\n"
        "    PERFORM ASK-USER\n"
        "    VERIFY ACCEPT WS-CHOICE WAS CALLED BEFORE READ IN-FILE\n"
    )
    reasons = check_test_case(surface, ast, suite.test_cases[0])
    assert [r.code for r in reasons] == ["VERIFY_WITHOUT_MOCK"]
    assert "'IN-FILE'" in reasons[0].message


def _driver(suite: MockTestSuite):
    registry = TallyRegistry(suite)
    return registry, build_driver(suite, [], registry)


def test_order_fields_exist_only_for_keys_an_ordering_verify_reads():
    suite = parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE"))
    registry, artifact = _driver(suite)
    storage = "\n".join(artifact.working_storage_lines)
    assert ORDER_SEQUENCE in storage
    assert registry.first_name(MockCategory.OPEN, "IN-FILE") in storage
    assert registry.last_name(MockCategory.READ, "IN-FILE") in storage
    assert not registry.ordered(MockCategory.CALL, "AUDIT")
    assert "AUDIT-FIRST" not in storage


def test_a_suite_without_ordering_verifies_splices_unchanged():
    suite = parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED ONCE"))
    registry, artifact = _driver(suite)
    text = "\n".join(artifact.working_storage_lines + artifact.procedure_lines)
    assert ORDER_SEQUENCE not in text
    assert registry.count_lines(MockCategory.OPEN, "IN-FILE") == [
        f"ADD 1 TO {registry.name(MockCategory.OPEN, 'IN-FILE')}"
    ]


def test_a_counted_call_records_its_first_and_last_position():
    suite = parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE"))
    registry = TallyRegistry(suite)
    first = registry.first_name(MockCategory.OPEN, "IN-FILE")
    last = registry.last_name(MockCategory.OPEN, "IN-FILE")
    assert registry.count_lines(MockCategory.OPEN, "IN-FILE")[1:] == [
        f"ADD 1 TO {ORDER_SEQUENCE}",
        f"MOVE {ORDER_SEQUENCE} TO {last}",
        f"IF {first} = 0",
        f"    MOVE {ORDER_SEQUENCE} TO {first}",
        "END-IF",
    ]


@pytest.mark.parametrize(
    ("order", "side", "relation"), [("BEFORE", "FIRST", "<"), ("AFTER", "LAST", ">")]
)
def test_the_check_compares_first_or_last_positions(order, side, relation):
    suite = parse_cut(_cut(f"VERIFY OPEN IN-FILE WAS CALLED {order} READ IN-FILE"))
    registry, artifact = _driver(suite)
    procedure = "\n".join(artifact.procedure_lines)
    mine = registry.name(MockCategory.OPEN, "IN-FILE").removesuffix("-TALLY")
    theirs = registry.name(MockCategory.READ, "IN-FILE").removesuffix("-TALLY")
    assert f"IF {mine}-{side} = 0 OR {theirs}-{side} = 0" in procedure
    assert f"OR NOT {mine}-{side} {relation} {theirs}-{side}" in procedure
    assert (
        f"FAIL: VERIFY OPEN IN-FILE WAS CALLED {order} READ IN-FILE, got" in procedure
    )


def test_each_case_restarts_the_call_order():
    suite = parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE"))
    registry, artifact = _driver(suite)
    procedure = artifact.procedure_lines
    start = procedure.index("       UT-TESTCASE-001.")
    perform = next(i for i, line in enumerate(procedure) if "PERFORM MAIN" in line)
    restart = procedure[start:perform]
    first = registry.first_name(MockCategory.OPEN, "IN-FILE")
    assert f"           MOVE 0 TO {ORDER_SEQUENCE}" in restart
    assert f"           MOVE 0 TO {first}" in restart


def test_a_before_each_perform_does_not_count_toward_the_order():
    suite = parse_cut(
        'TESTSUITE "s"\nBEFORE-EACH\n    PERFORM PRIME\nEND-BEFORE\n'
        + _cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE").split("\n", 1)[1]
    )
    registry, artifact = _driver(suite)
    procedure = artifact.procedure_lines
    prime = next(i for i, line in enumerate(procedure) if "PERFORM PRIME" in line)
    main = next(i for i, line in enumerate(procedure) if "PERFORM MAIN" in line)
    assert f"           MOVE 0 TO {ORDER_SEQUENCE}" in procedure[prime:main]


def test_codegen_rejects_an_unmocked_other_side():
    case = MockTestCase(
        name="c",
        mocks=[MockDirective(MockCategory.OPEN, "IN-FILE")],
        perform_target="MAIN",
    )
    suite = MockTestSuite(name="s", test_cases=[case])
    case.verifications = (
        parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE"))
        .test_cases[0]
        .verifications
    )
    with pytest.raises(ValueError, match="READ 'IN-FILE'"):
        build_driver(suite, [], TallyRegistry(suite))


def test_real_programs_share_the_order_fields():
    from lucille.mock.splicer.real_programs import shared_names

    suite = parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE"))
    registry = TallyRegistry(suite)
    names = shared_names(registry)
    assert ORDER_SEQUENCE in names
    assert registry.first_name(MockCategory.READ, "IN-FILE") in names
    assert registry.last_name(MockCategory.OPEN, "IN-FILE") in names
    plain = shared_names(
        TallyRegistry(parse_cut(_cut("VERIFY OPEN IN-FILE WAS CALLED ONCE")))
    )
    assert ORDER_SEQUENCE not in plain


def test_the_order_word_is_case_insensitive_like_a_count():
    v = _verification("VERIFY OPEN IN-FILE WAS CALLED before READ IN-FILE")
    assert v.order == "BEFORE"
    assert v.expectation == "BEFORE READ IN-FILE"


def test_a_failed_order_points_at_its_own_line_not_the_count_verify():
    from lucille.mock.report.json_report import _attribute_failure

    case = parse_cut(
        _cut(
            "VERIFY OPEN IN-FILE WAS CALLED ONCE",
            "VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE",
        )
    ).test_cases[0]
    failure = _attribute_failure(
        "VERIFY OPEN IN-FILE WAS CALLED BEFORE READ IN-FILE, got first OPEN "
        "IN-FILE at call 2, first READ IN-FILE at call 1 (0 = never called)",
        case,
    )
    assert failure.line == 11
    assert failure.expected == "BEFORE READ IN-FILE"


_PROBED = (
    'TESTSUITE "s"\n'
    "BEFORE-EACH\n    PERFORM PRIME\nEND-BEFORE\n"
    'TESTCASE "one"\n    PERFORM MAIN-PARA\n'
    "    VERIFY PARAGRAPH PATH-A WAS PERFORMED BEFORE PARAGRAPH PATH-B\n"
    'TESTCASE "two"\n    PERFORM MAIN-PARA\n'
    "    VERIFY PARAGRAPH PATH-A WAS PERFORMED BEFORE PARAGRAPH PATH-B\n"
)


def test_probed_sides_restart_their_call_order_every_case():
    # Bug hunt 2026-11-14 21:00: an unmocked (probed) paragraph's FIRST /
    # LAST positions and the order sequence carried over from case one.
    suite = parse_cut(_PROBED)
    registry, artifact = _driver(suite)
    procedure = artifact.procedure_lines
    starts = [
        procedure.index("       UT-TESTCASE-001."),
        procedure.index("       UT-TESTCASE-002."),
    ]
    for side in ("PATH-A", "PATH-B"):
        key = (MockCategory.PARAGRAPH, side)
        assert registry.ordered(*key)
        first = registry.first_name(*key)
        last = registry.last_name(*key)
        for start in starts:
            prime = next(
                i
                for i in range(start, len(procedure))
                if "PERFORM PRIME" in procedure[i]
            )
            main = next(
                i
                for i in range(prime, len(procedure))
                if "PERFORM MAIN-PARA" in procedure[i]
            )
            for window in (procedure[start:prime], procedure[prime:main]):
                assert f"           MOVE 0 TO {ORDER_SEQUENCE}" in window
                assert f"           MOVE 0 TO {first}" in window
                assert f"           MOVE 0 TO {last}" in window
