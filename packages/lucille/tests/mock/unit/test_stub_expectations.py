"""Unit tests for the `*> STUB EXPECT` raw-text scanner backing
`lu mock run --record-expectations`. See
design/mock/2026-08-04-record-expectations-design.md."""

from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.stub_expectations import scan_stub_expectations


def _scan(text: str):
    suite = parse_cut(text)
    return scan_stub_expectations(text, suite), suite


ONE_CASE = """\
TESTSUITE "S"

TESTCASE "calc"
    MOCK CALL "DISCOUNT"
        MOVE 5 TO RETURN-CODE
    END-MOCK
    PERFORM CALC-TOTALS
    EXPECT WS-DISCOUNT-CODE TO BE 5
    *> STUB EXPECT WS-NET-TOTAL -- computed in CALC-TOTALS
"""


def test_stub_inside_an_ordinary_case_is_recorded():
    result, _ = _scan(ONE_CASE)
    assert len(result.stubs) == 1
    stub = result.stubs[0]
    assert stub.data_name == "WS-NET-TOTAL"
    assert stub.note == "computed in CALC-TOTALS"
    assert stub.case_index == 1
    assert result.skipped == []


def test_stub_line_number_is_the_comment_s_own_line():
    result, _ = _scan(ONE_CASE)
    stub = result.stubs[0]
    assert (
        ONE_CASE.splitlines()[stub.line - 1]
        .strip()
        .startswith("*> STUB EXPECT WS-NET-TOTAL")
    )


def test_stub_with_no_note_has_none_note():
    text = ONE_CASE.replace(
        "*> STUB EXPECT WS-NET-TOTAL -- computed in CALC-TOTALS",
        "*> STUB EXPECT WS-NET-TOTAL",
    )
    result, _ = _scan(text)
    assert result.stubs[0].note is None


def test_subscripted_stub_name_parses():
    text = ONE_CASE.replace(
        "*> STUB EXPECT WS-NET-TOTAL -- computed in CALC-TOTALS",
        "*> STUB EXPECT WS-TABLE(1, 1) -- computed in CALC-TOTALS",
    )
    result, _ = _scan(text)
    assert result.stubs[0].data_name == "WS-TABLE(1, 1)"


def test_stub_before_any_testcase_is_skipped():
    text = """\
TESTSUITE "S"

*> STUB EXPECT WS-EARLY -- no case yet
TESTCASE "calc"
    PERFORM CALC-TOTALS
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert len(result.skipped) == 1
    assert result.skipped[0].data_name == "WS-EARLY"
    assert "not inside any TESTCASE" in result.skipped[0].reason


def test_stub_inside_provider_templated_case_is_skipped():
    text = """\
TESTSUITE "S"

PROVIDER RATES
    HEADER PCT
    ROW 0.10
    ROW 0.20

TESTCASE "calc" USING PROVIDER RATES
    MOVE {PCT} TO WS-DISCOUNT-PCT
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-NET-TOTAL -- computed in CALC-TOTALS
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert len(result.skipped) == 1
    assert result.skipped[0].data_name == "WS-NET-TOTAL"
    assert "PROVIDER" in result.skipped[0].reason
    assert "unsupported in v1" in result.skipped[0].reason


def test_stub_shaped_comment_inside_a_mock_body_is_ignored_entirely():
    """A mock body's contents are opaque free-form COBOL to the real .cut
    parser (dsl.md) -- a stub-shaped line inside one is inert COBOL-comment
    text, not a directive. It must not appear in stubs OR skipped: treating
    it as a real (if unattributable) stub risks the rewrite step later
    corrupting a MOCK body with an injected EXPECT line."""
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    MOCK CALL "DISCOUNT"
        *> STUB EXPECT WS-DECOY -- not a real directive
        MOVE 5 TO RETURN-CODE
    END-MOCK
    PERFORM CALC-TOTALS
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert result.skipped == []


def test_two_stubs_in_the_same_case_share_its_case_index():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-NET-TOTAL -- one
    *> STUB EXPECT WS-TAX-TOTAL -- two
"""
    result, _ = _scan(text)
    assert [s.data_name for s in result.stubs] == ["WS-NET-TOTAL", "WS-TAX-TOTAL"]
    assert result.stubs[0].case_index == 1
    assert result.stubs[1].case_index == 1


def test_second_testcase_gets_the_second_case_index():
    text = """\
TESTSUITE "S"

TESTCASE "first"
    PERFORM FIRST-PARA
    *> STUB EXPECT WS-A -- in first

TESTCASE "second"
    PERFORM SECOND-PARA
    *> STUB EXPECT WS-B -- in second
"""
    result, _ = _scan(text)
    by_name = {s.data_name: s.case_index for s in result.stubs}
    assert by_name == {"WS-A": 1, "WS-B": 2}


def test_stub_case_sensitivity_matches_dsl_convention():
    """Every other DSL keyword is case-sensitive uppercase; a lowercase
    "stub expect" must not be mistaken for the directive."""
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> stub expect WS-NET-TOTAL -- not a real directive in this casing
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert result.skipped == []


def test_case_excluded_by_filtering_is_skipped_not_misattributed():
    """Simulates checks.filter_suite_cases removing an unselected case from
    suite.test_cases before the scanner runs (the same object build_driver
    will iterate) -- the excluded case's stub must be reported skipped, not
    silently attributed to whichever case now sits at its old index."""
    text = """\
TESTSUITE "S"

TESTCASE "first"
    PERFORM FIRST-PARA
    *> STUB EXPECT WS-A -- in first

TESTCASE "second"
    PERFORM SECOND-PARA
    *> STUB EXPECT WS-B -- in second
"""
    suite = parse_cut(text)
    # Keep only "second" -- as --case "second" would.
    suite.test_cases = [c for c in suite.test_cases if c.name == "second"]

    result = scan_stub_expectations(text, suite)

    by_name = {s.data_name: s.case_index for s in result.stubs}
    assert by_name == {"WS-B": 1}  # "second" is now index 1 in the filtered list
    skipped_names = {s.data_name: s.reason for s in result.skipped}
    assert "WS-A" in skipped_names
    assert "not run this time" in skipped_names["WS-A"]


def test_stub_inside_provider_block_is_skipped_not_credited_to_previous_case():
    """A PROVIDER block closes the preceding TESTCASE (the parser resets
    case state when one opens), so a stub comment inside the PROVIDER's
    HEADER/ROW lines belongs to no case. It used to be attributed to the
    nearest preceding TESTCASE header, and --record-expectations would
    write an EXPECT into a case the author never put it in."""
    text = """\
TESTSUITE "S"

TESTCASE "plain"
    PERFORM MAIN-PARA

PROVIDER AMOUNTS
    *> STUB EXPECT WS-TOTAL -- about the provider rows
    HEADER AMT
    ROW 1

TESTCASE "templated {AMT}" USING PROVIDER AMOUNTS
    PERFORM MAIN-PARA
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert len(result.skipped) == 1
    assert result.skipped[0].data_name == "WS-TOTAL"
    assert "PROVIDER block" in result.skipped[0].reason


def test_stub_above_the_perform_is_skipped_not_recorded_there():
    """A RECORD value is the post-PERFORM state, and the rewrite replaces
    the stub line in place. A stub above the PERFORM was recorded and
    rewritten as an EXPECT above the PERFORM -- which the parser refuses
    (issue #150), so the rewritten .cut no longer ran at all."""
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    MOVE 20 TO WS-QTY
    *> STUB EXPECT WS-NET-TOTAL -- above the PERFORM
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-DISCOUNT-CODE -- below it
"""
    result, _ = _scan(text)
    assert [s.data_name for s in result.stubs] == ["WS-DISCOUNT-CODE"]
    assert len(result.skipped) == 1
    skipped = result.skipped[0]
    assert (skipped.line, skipped.data_name) == (5, "WS-NET-TOTAL")
    assert "above the PERFORM" in skipped.reason


def test_stub_in_a_case_with_no_perform_is_skipped():
    """No PERFORM means no record point, and an EXPECT there would not
    parse either."""
    text = """\
TESTSUITE "S"

TESTCASE "setup only"
    MOVE 20 TO WS-QTY
    *> STUB EXPECT WS-NET-TOTAL
"""
    result, _ = _scan(text)
    assert result.stubs == []
    assert len(result.skipped) == 1
    assert "above the PERFORM" in result.skipped[0].reason


# Regression: executed bug hunt of 2026-10-05 (issues #139-#150); the executed
# counterparts are the test_<issue>_... tests under tests/mock/integration/.


def test_144_dotted_stub_is_not_recorded() -> None:
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.dsl.stub_expectations import scan_stub_expectations

    text = (
        'TESTSUITE "Q"\nTESTCASE "c"\nPERFORM MAIN-PARA\n'
        "*> STUB EXPECT A-REC.QTY -- x\n"
    )
    result = scan_stub_expectations(text, parse_cut(text))
    assert not result.stubs
    assert result.skipped[0].data_name == "A-REC.QTY"


# Regression: bug hunt round 10 (DSL / report / analysis).


# --- stub scanner classifies TESTCASE headers by the parser's grammar -----


def test_stub_in_case_named_using_provider_is_recorded():
    text = (
        'TESTSUITE "s"\n'
        'TESTCASE "reads USING PROVIDER data"\n'
        "PERFORM P\n"
        "*> STUB EXPECT WS-X\n"
    )
    scan = scan_stub_expectations(text, parse_cut(text))
    assert [(s.data_name, s.case_index) for s in scan.stubs] == [("WS-X", 1)]
    assert scan.skipped == []


def test_stub_in_provider_case_with_extra_spaces_is_skipped_as_provider():
    text = (
        'TESTSUITE "s"\nPROVIDER P1\nHEADER A\nROW 1\n'
        'TESTCASE "c"  USING  PROVIDER P1\n'
        "PERFORM P\n"
        "*> STUB EXPECT WS-X\n"
    )
    scan = scan_stub_expectations(text, parse_cut(text))
    assert scan.stubs == []
    assert "PROVIDER-templated" in scan.skipped[0].reason


COUNT_CASE = """\
TESTSUITE "S"

TESTCASE "screen"
    MOCK CICS "SEND MAP"
    END-MOCK
    MOCK CICS "RETURN"
    END-MOCK
    *> VERIFY CICS "RETURN" WAS CALLED <count not exact above the PERFORM>
    PERFORM MAIN-PARA
    *> VERIFY CICS "SEND MAP" WAS CALLED <count not exact by construction -- x>
    *> VERIFY CICS  "RETURN"  WAS CALLED <count not exact ahead of the run>
    VERIFY CICS "RETURN" WAS CALLED 1 TIMES
"""


def test_count_comments_below_the_perform_are_found_in_order():
    result, _ = _scan(COUNT_CASE)
    assert [(c.line, c.directive, c.case_index) for c in result.counts] == [
        (10, 'CICS "SEND MAP"', 1),
        (11, 'CICS "RETURN"', 1),
    ]
    assert result.stubs == []
    assert result.skipped == []


def test_count_comment_of_a_case_not_run_is_left_alone():
    text = COUNT_CASE + '\nTESTCASE "other"\n    PERFORM MAIN-PARA\n'
    suite = parse_cut(text)
    del suite.test_cases[0]
    assert scan_stub_expectations(text, suite).counts == []


def test_count_comment_above_a_later_perform_stays_a_comment():
    text = (
        'TESTSUITE "S"\n\nTESTCASE "two calls"\n'
        '    MOCK CICS "RETURN"\n    END-MOCK\n'
        "    PERFORM MAIN-PARA\n"
        '    *> VERIFY CICS "RETURN" WAS CALLED <count not exact -- first>\n'
        "    PERFORM MAIN-PARA\n"
        '    *> VERIFY CICS "RETURN" WAS CALLED <count not exact -- last>\n'
    )
    result, _ = _scan(text)
    assert [count.line for count in result.counts] == [9]
