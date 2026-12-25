"""Unit tests for `report.record_rewrite`: matching a stub scan against a
recorded run, rendering values, and rewriting `.cut` text. See
design/mock/2026-08-04-record-expectations-design.md."""

from lucille.mock.analysis.assertion_labels import scan_assertion_labels
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.pictures import (
    address_fields,
    condition_names,
    field_pictures,
    numeric_scale,
    picture_for,
    render_expect_value,
)
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.report.record_rewrite import build_recording_report, rewrite_cut_text
from lucille.mock.report.results import TestResult as _TestResult
from lucille.mock.report.results import TestSuiteResult as _TestSuiteResult
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from tests.cobol._builders import FAIL_FAST, parse

CUT_TEXT = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-NET-TOTAL -- computed in CALC-TOTALS
"""


def _scan(text=CUT_TEXT):
    return scan_stub_expectations(text, parse_cut(text))


# --- render_expect_value -----------------------------------------------------


def test_renders_a_plain_integer_bare():
    assert render_expect_value("12345") == "12345"


def test_renders_a_negative_decimal_bare():
    assert render_expect_value("-3.50") == "-3.50"


def test_renders_alphanumeric_text_quoted_and_trimmed():
    assert render_expect_value("SMITH               ") == '"SMITH"'


def test_renders_embedded_quote_doubled():
    assert render_expect_value('OK"WEIRD') == '"OK""WEIRD"'


def test_leading_zeros_are_preserved_bare():
    # A COBOL numeric literal legally carries leading zeros; DISPLAY of a
    # PIC 9(5) field commonly renders them (e.g. "00090").
    assert render_expect_value("00090.00") == "00090.00"


def test_spaces_around_digits_are_not_bare_numeric():
    # Falls to the quoted path deliberately -- see the design doc's
    # numeric-edited PICTURE caveat. Only trailing whitespace is trimmed
    # (the safe, comparison-preserving direction for a padded alphanumeric
    # field); a leading space is left exactly as DISPLAY rendered it.
    assert render_expect_value("  42") == '"  42"'


# --- PICTURE-aware rendering (signed / implied-decimal numerics) -------------
# GnuCOBOL -std=mvs (lucille mock's only compile mode) DISPLAYs a signed
# USAGE DISPLAY item with a TRAILING separate sign and no decimal point
# (`005+`, `00350-`), and a signed COMP/COMP-3 item with a LEADING sign
# (`+00007`) -- verified in the lucille-cobc container. Rendered by text
# shape alone these became `"005+"` (never equal to the field) or, for an
# unsigned `9(3)V99`, the bare 100x-too-large `00350`: goldens that failed
# on the very next run.


def test_numeric_scale_reads_plain_numeric_pictures():
    assert numeric_scale("9(5)") == 0
    assert numeric_scale("S9(3)V99") == 2
    assert numeric_scale("s9v9(4)") == 4


def test_numeric_scale_is_none_for_non_plain_numeric_pictures():
    assert numeric_scale(None) is None
    assert numeric_scale("X(10)") is None
    assert numeric_scale("ZZZ9.99") is None
    assert numeric_scale("9(3)PP") is None


def test_signed_display_integer_trailing_sign_renders_bare():
    assert render_expect_value("005+", "S9(3)") == "005"
    assert render_expect_value("005-", "S9(3)") == "-005"


def test_implied_decimal_gets_its_point_back():
    assert render_expect_value("00350", "9(3)V99") == "003.50"
    assert render_expect_value("00350-", "S9(3)V99") == "-003.50"
    assert render_expect_value("5", "9V99") == "0.05"


def test_binary_and_packed_leading_sign_renders_bare():
    assert render_expect_value("+00007", "S9(4)") == "00007"
    assert render_expect_value("-01225", "S9(3)V99") == "-012.25"


def test_pretty_display_text_is_left_as_is_apart_from_the_sign():
    assert render_expect_value("+003.50", "S9(3)V99") == "003.50"


def test_non_numeric_bytes_in_a_numeric_field_fall_back_to_quoting():
    assert render_expect_value("ABC", "9(3)") == '"ABC"'


def test_an_all_spaces_value_renders_as_spaces_not_a_zero_length_literal():
    # `""` is a zero-length literal: GnuCOBOL only warns ("a SPACE will be
    # assumed"), IBM Enterprise COBOL rejects it outright.
    assert render_expect_value("   ", "9(3)") == "SPACES"
    assert render_expect_value("     ", "X(5)") == "SPACES"
    assert render_expect_value("     ") == "SPACES"
    assert render_expect_value("") == "SPACES"


def test_numeric_looking_text_in_an_alphanumeric_field_is_quoted():
    # `IF WS-X NOT = -3` / `NOT = 1.5` against a PIC X field holding `-3` /
    # `1.5` is TRUE under GnuCOBOL -std=mvs (verified in the lucille-cobc
    # container), so a bare golden failed on the very next run.
    assert render_expect_value("-3", "X(5)") == '"-3"'
    assert render_expect_value("1.5", "X(5)") == '"1.5"'
    assert render_expect_value("007", "XXX") == '"007"'
    assert render_expect_value("12", "A(2)") == '"12"'
    assert render_expect_value("12", "N(2)") == '"12"'
    # A numeric-edited or unknown PICTURE keeps the text-shape decision.
    assert render_expect_value("1.5", "Z9.9") == "1.5"
    assert render_expect_value("1.5") == "1.5"


def test_alphanumeric_picture_keeps_text_shape_rendering():
    assert render_expect_value("005+", "X(4)") == '"005+"'


def test_picture_for_strips_subscripts_but_not_reference_modification():
    pictures = {"WS-EL": "S9(3)"}
    assert picture_for("WS-EL(2)", pictures) == "S9(3)"
    assert picture_for("ws-el", pictures) == "S9(3)"
    assert picture_for("WS-EL(1:2)", pictures) is None
    assert picture_for("WS-OTHER", pictures) is None
    assert picture_for("WS-EL", None) is None


def test_field_pictures_covers_program_items_and_capture_targets():
    from lucille.mock.splicer.captures import CapturePlan

    program = parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-GRP.\n"
        "          05 WS-AMT PIC S9(3)V99.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        recovery=FAIL_FAST,
    ).ast
    plan = CapturePlan(
        target="UT-CAP-X-1",
        source_name="WS-AMT",
        declaration="01  UT-CAP-X-1  PIC S9(3)V99.",
        reset_line="MOVE ZERO TO UT-CAP-X-1",
    )
    pictures = field_pictures(program, [plan])
    assert pictures["WS-AMT"] == "S9(3)V99"
    assert pictures["UT-CAP-X-1"] == "S9(3)V99"
    # A group is alphanumeric text whatever it holds (issue #194).
    assert pictures["WS-GRP"] == "X(5)"


def test_field_pictures_covers_shared_and_literal_captures():
    """A capture shared by several CALL sites (MQOPEN's handle: WS-HIN at
    one, WS-HOUT at the other) and a literal's capture have no single
    source item: the PICTURE comes from the synthesized declaration, so a
    binary handle records bare (`0000000000`), not as `"+0000000000"`
    that the numeric field never equals."""
    from lucille.mock.splicer.captures import CapturePlan

    program = parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-HIN PIC S9(9) BINARY.\n"
        "       01 WS-HOUT PIC S9(9) BINARY.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        recovery=FAIL_FAST,
    ).ast
    shared = CapturePlan(
        target="UT-CAP-MQOPEN-4",
        source_name="WS-HIN, WS-HOUT",
        declaration="01  UT-CAP-MQOPEN-4  PIC S9(9) BINARY.",
        reset_line="MOVE ZERO TO UT-CAP-MQOPEN-4",
    )
    literal = CapturePlan(
        target="UT-CAP-X-2",
        source_name="+42",
        declaration="01  UT-CAP-X-2  PIC S9(2).",
        reset_line="MOVE ZERO TO UT-CAP-X-2",
    )
    pictures = field_pictures(program, [shared, literal])
    assert pictures["UT-CAP-MQOPEN-4"] == "S9(9)"
    assert pictures["UT-CAP-X-2"] == "S9(2)"
    assert render_expect_value("+0000000000", pictures["UT-CAP-MQOPEN-4"]) == (
        "0000000000"
    )


def test_rewrite_renders_a_signed_field_from_its_picture():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "14550-")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(CUT_TEXT, report, {"WS-NET-TOTAL": "S9(5)V99"})
    assert "EXPECT WS-NET-TOTAL TO BE -145.50" in rewritten


def test_trailing_control_bytes_are_kept_not_stripped_as_whitespace():
    # Issue #194: X'0C' ends a positive packed zero; str.rstrip() dropped it.
    assert render_expect_value("AB\x00\x0c   ") == 'X"4142000C"'
    assert render_expect_value("AB\t") == 'X"414209"'


def test_a_group_holding_numeric_looking_text_is_quoted():
    # Issue #194: a group has no PICTURE, so `1.5` rendered bare and failed.
    assert render_expect_value("1.5", "X(3)") == '"1.5"'


def test_a_p_scaled_field_is_skipped_not_recorded_as_its_bare_digits():
    # Issue #194: 12300 in a 9(3)PP DISPLAYs as 00123.
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "00123")]
            )
        ],
    )
    for picture in ("9(3)PP", "SVP9(2)"):
        report = build_recording_report(
            scan, suite_result, pictures={"WS-NET-TOTAL": picture}
        )
        assert report.recorded == []
        assert "P scaling" in report.skipped[0].reason


# --- build_recording_report --------------------------------------------------


def test_stub_with_a_matching_recorded_value_is_recorded():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001",
                case_name="calc",
                recorded=[("WS-NET-TOTAL", "145.50")],
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    assert len(report.recorded) == 1
    assert report.recorded[0].value == "145.50"
    assert report.recorded[0].stub.data_name == "WS-NET-TOTAL"
    assert report.skipped == []


def test_stub_whose_case_never_recorded_is_skipped_as_crashed():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[_TestResult(case_id="001", case_name="calc")],  # no recorded values
    )
    report = build_recording_report(scan, suite_result)
    assert report.recorded == []
    assert len(report.skipped) == 1
    assert report.skipped[0].data_name == "WS-NET-TOTAL"
    assert "crashed before reaching the record point" in report.skipped[0].reason


def test_same_field_stub_recorded_twice_in_one_case_keeps_both_values():
    """2026-08-12 audit Finding 10: build_recording_report collapsed a
    case's recorded (name, value) pairs with dict(), so two stubs for the
    SAME data-name in one TESTCASE (e.g. a counter captured before and
    after a step) both silently got the LAST recorded value -- the earlier
    golden was corrupted with no warning. Values must be consumed in
    emission order, which is stub line order (record_targets is built by
    appending stubs in scan order and the driver DISPLAYs in list order)."""
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-COUNT -- before the second step
    *> STUB EXPECT WS-COUNT -- after the second step
"""
    scan = _scan(text)
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001",
                case_name="calc",
                recorded=[("WS-COUNT", "1"), ("WS-COUNT", "2")],
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    assert [(r.stub.line, r.value) for r in report.recorded] == [(5, "1"), (6, "2")]
    assert report.skipped == []


def test_more_stubs_than_recorded_values_skips_only_the_unmatched_tail():
    """When the same-name queue runs dry (fewer recorded values than
    stubs), only the surplus stubs are skipped -- the matched head keeps
    its correct values."""
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-COUNT -- first
    *> STUB EXPECT WS-COUNT -- second, never recorded
"""
    scan = _scan(text)
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001",
                case_name="calc",
                recorded=[("WS-COUNT", "1")],
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    assert [(r.stub.line, r.value) for r in report.recorded] == [(5, "1")]
    assert len(report.skipped) == 1
    assert report.skipped[0].line == 6


def test_stub_with_only_an_orphan_record_is_skipped_with_the_real_reason():
    """2026-08-12 audit Finding 12 (half of it): when a stub's RECORD
    marker was parsed but could not be attributed to its case (an orphan
    record), the skip used to claim the case 'crashed before reaching the
    record point' -- the wrong diagnosis, with the right one sitting
    discarded in orphan_records. The orphan here carries the stub's OWN
    case id (the lost-START shape: the RECORD line parsed but no
    TestResult exists for its id), so the match must fire."""
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[],  # case 001's START never parsed
        orphan_records=[("001", "WS-NET-TOTAL", "145.50")],
    )
    report = build_recording_report(scan, suite_result)
    assert report.recorded == []
    assert len(report.skipped) == 1
    assert "unattributable" in report.skipped[0].reason
    assert "crashed" not in report.skipped[0].reason


def test_unrelated_orphan_record_does_not_hijack_a_crashed_case_diagnosis():
    """Copilot review on PR #68: the first cut of the orphan-record match
    keyed on data-name alone, so ANY orphan for that name -- even one
    whose case id has nothing to do with this stub's case -- flipped a
    legitimate 'crashed before reaching the record point' diagnosis to
    the orphan reason. The match must key on (case_id, data_name)."""
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        # Case 001 really did start and crash before its record point...
        results=[_TestResult(case_id="001", case_name="calc")],
        # ...while an unrelated orphan for the same field name exists.
        orphan_records=[("999", "WS-NET-TOTAL", "145.50")],
    )
    report = build_recording_report(scan, suite_result)
    assert report.recorded == []
    assert len(report.skipped) == 1
    assert "crashed before reaching the record point" in report.skipped[0].reason


def test_pre_existing_scan_skips_pass_through_unchanged():
    text = """\
TESTSUITE "S"

*> STUB EXPECT WS-EARLY -- before any case
TESTCASE "calc"
    PERFORM CALC-TOTALS
"""
    scan = _scan(text)
    suite_result = _TestSuiteResult(suite_name="S", results=[])
    report = build_recording_report(scan, suite_result)
    assert report.recorded == []
    assert len(report.skipped) == 1
    assert report.skipped[0].data_name == "WS-EARLY"
    assert "not inside any TESTCASE" in report.skipped[0].reason


# --- rewrite_cut_text ---------------------------------------------------------


def test_rewrite_replaces_the_stub_line_with_a_real_expect():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "145.50")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(CUT_TEXT, report)
    assert rewritten is not None
    lines = rewritten.splitlines()
    assert lines[4] == (
        "    *> CHARACTERIZATION: recorded by lu mock run --record-expectations"
    )
    assert lines[5] == "    EXPECT WS-NET-TOTAL TO BE 145.50"
    # Every other line is untouched.
    original_lines = CUT_TEXT.splitlines()
    for i in (0, 1, 2, 3):
        assert lines[i] == original_lines[i]


def test_rewrite_preserves_the_stub_s_own_indentation():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
        *> STUB EXPECT WS-NET-TOTAL -- extra-indented
"""
    scan = _scan(text)
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "5")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(text, report)
    assert rewritten.splitlines()[5] == "        EXPECT WS-NET-TOTAL TO BE 5"


def test_rewrite_quotes_alphanumeric_values():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "OK")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(CUT_TEXT, report)
    assert 'EXPECT WS-NET-TOTAL TO BE "OK"' in rewritten


def test_rewrite_returns_none_when_nothing_was_recorded():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S", results=[_TestResult(case_id="001", case_name="calc")]
    )
    report = build_recording_report(scan, suite_result)
    assert rewrite_cut_text(CUT_TEXT, report) is None


def test_rewrite_is_idempotent_on_a_second_pass():
    """The core "never overwrite a hand-edited EXPECT" guarantee: once a
    stub becomes a real EXPECT line, a second scan over the rewritten text
    finds zero remaining stubs, so a second recording pass changes
    nothing."""
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "145.50")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(CUT_TEXT, report)
    assert rewritten is not None

    second_suite = parse_cut(rewritten)
    second_scan = scan_stub_expectations(rewritten, second_suite)
    assert second_scan.stubs == []

    second_report = build_recording_report(second_scan, suite_result)
    assert rewrite_cut_text(rewritten, second_report) is None


def test_rewrite_preserves_trailing_newline_presence():
    no_trailing_newline = CUT_TEXT.rstrip("\n")
    scan = scan_stub_expectations(no_trailing_newline, parse_cut(no_trailing_newline))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "5")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(no_trailing_newline, report)
    assert rewritten is not None
    assert not rewritten.endswith("\n")


# --- CHARACTERIZATION labels -------------------------------------------------


def _record(text, recorded):
    scan = scan_stub_expectations(text, parse_cut(text))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[_TestResult(case_id="001", case_name="calc", recorded=recorded)],
    )
    return rewrite_cut_text(text, build_recording_report(scan, suite_result))


def test_rewrite_can_skip_the_label():
    scan = _scan()
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "5")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    rewritten = rewrite_cut_text(CUT_TEXT, report, label=False)
    assert "CHARACTERIZATION" not in rewritten
    assert rewritten.splitlines()[4] == "    EXPECT WS-NET-TOTAL TO BE 5"


def test_consecutive_recorded_lines_share_one_label():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-A -- first
    *> STUB EXPECT WS-B -- second
"""
    rewritten = _record(text, [("WS-A", "1"), ("WS-B", "2")])
    assert rewritten.count("CHARACTERIZATION") == 1
    labels = scan_assertion_labels(rewritten)
    assert [a.label for a in labels] == ["characterization", "characterization"]


def test_label_does_not_spread_onto_a_following_hand_written_intent_assertion():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> INTENT: BR-001 total is the sum
    *> STUB EXPECT WS-A -- recorded
    EXPECT WS-TOTAL TO BE 10
"""
    rewritten = _record(text, [("WS-A", "1")])
    labels = {a.text: a for a in scan_assertion_labels(rewritten)}
    assert labels["EXPECT WS-A TO BE 1"].label == "characterization"
    assert labels["EXPECT WS-TOTAL TO BE 10"].label == "intent"
    assert labels["EXPECT WS-TOTAL TO BE 10"].rule_ids == ["BR-001"]
    parse_cut(rewritten)  # still a valid .cut


def test_label_does_not_spread_onto_a_following_unlabelled_assertion():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM CALC-TOTALS
    *> STUB EXPECT WS-A -- recorded
    EXPECT WS-TOTAL TO BE 10
"""
    rewritten = _record(text, [("WS-A", "1")])
    labels = {a.text: a for a in scan_assertion_labels(rewritten)}
    assert labels["EXPECT WS-TOTAL TO BE 10"].label is None
    parse_cut(rewritten)


# --- POINTER-family / INDEX items -------------------------------------------
# DISPLAY of a pointer prints an address (`0x000055947aac91a0`), of an
# INDEX an implementation-defined number. Recorded, they became `EXPECT
# WS-PTR TO BE "0x..."`, which cobc refuses to compile (a pointer is not
# comparable with an alphanumeric literal) -- the next run failed to build.

_POINTER_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PTRPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PROC-PTR   USAGE PROCEDURE-POINTER.
       01 WS-DATA-PTR   USAGE POINTER.
       01 WS-IDX        USAGE INDEX.
       01 WS-RC         PIC S9(4) COMP VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           GOBACK.
"""


def test_address_fields_names_pointer_and_index_items():

    program = parse(_POINTER_PROGRAM, recovery=FAIL_FAST).ast
    assert address_fields(program) == {"WS-PROC-PTR", "WS-DATA-PTR", "WS-IDX"}


def test_stub_on_a_pointer_or_index_item_is_skipped_not_recorded():
    text = """\
TESTSUITE "S"

TESTCASE "calc"
    PERFORM 0000-MAIN
    *> STUB EXPECT WS-PROC-PTR
    *> STUB EXPECT WS-IDX
    *> STUB EXPECT WS-RC
"""
    scan = _scan(text)
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001",
                case_name="calc",
                recorded=[
                    ("WS-PROC-PTR", "0x0000000000000000"),
                    ("WS-IDX", "+000000000"),
                    ("WS-RC", "+00000"),
                ],
            )
        ],
    )
    report = build_recording_report(
        scan, suite_result, address_items={"WS-PROC-PTR", "WS-IDX"}
    )
    assert [r.stub.data_name for r in report.recorded] == ["WS-RC"]
    assert [s.data_name for s in report.skipped] == ["WS-PROC-PTR", "WS-IDX"]
    assert all("POINTER" in s.reason for s in report.skipped)


def test_rewrite_keeps_a_crlf_file_crlf_throughout():
    # Issue #199: the rewrite used to turn every CRLF into LF.
    text = CUT_TEXT.replace("\n", "\r\n")
    scan = _scan(text)
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="calc", recorded=[("WS-NET-TOTAL", "5")]
            )
        ],
    )
    rewritten = rewrite_cut_text(text, build_recording_report(scan, suite_result))
    assert rewritten is not None
    assert "\r\r" not in rewritten
    assert rewritten.count("\r\n") == rewritten.count("\n")
    assert rewritten.endswith("EXPECT WS-NET-TOTAL TO BE 5\r\n")


# Regression: executed bug hunt of 2026-10-05 (issues #139-#150); the executed
# counterparts are the test_<issue>_... tests under tests/mock/integration/.
from lucille.mock.report.results import parse_stdout


def test_146_a_value_decoded_with_replacement_chars_is_skipped_not_recorded() -> None:
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.dsl.stub_expectations import scan_stub_expectations
    from lucille.mock.report.record_rewrite import build_recording_report

    text = (
        'TESTSUITE "rec"\nTESTCASE "c"\nPERFORM MAIN-PARA\n'
        "*> STUB EXPECT WS-HIGH\n*> STUB EXPECT WS-NAME\n"
    )
    scan = scan_stub_expectations(text, parse_cut(text))
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: rec\n"
        "__LUCILLE__ CASE 001 START: c\n"
        "__LUCILLE__ RECORD 001 WS-HIGH: ��\n"
        "__LUCILLE__ RECORD 001 WS-NAME: SAM  \n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    report = build_recording_report(scan, result)
    assert [r.stub.data_name for r in report.recorded] == ["WS-NAME"]
    assert report.skipped[0].data_name == "WS-HIGH"
    assert "HIGH-VALUES" in report.skipped[0].reason


# Regression: bug hunt round 10 (DSL / report / analysis).


def test_golden_with_a_control_character_is_a_hex_literal_that_parses():
    rendered = render_expect_value("AB\x0cCD   ", "X(8)")
    assert rendered == 'X"41420C4344"'
    suite = parse_cut(
        f'TESTSUITE "s"\nTESTCASE "c"\nPERFORM P\nEXPECT WS-X TO BE {rendered}\n'
    )
    assert suite.test_cases[0].expectations[0].expected_value == rendered
    # Plain text is unchanged.
    assert render_expect_value("SMITH  ", "X(7)") == '"SMITH"'


# Issue #237: `run --record-expectations` on a stub naming a level-88
# condition-name emitted `DISPLAY F-YES` (the whole recording failed to
# compile), and on an INDEXED BY index-name wrote a quoted golden
# (`EXPECT WS-IDX TO BE "+000000003"`) that failed to compile next run.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NP2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG             PIC X VALUE "N".
           88 F-YES            VALUE "Y".
       01  WS-TBL.
           05 WS-ENT PIC X(3) OCCURS 5 TIMES INDEXED BY WS-IDX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE "Y" TO WS-FLAG
           SET WS-IDX TO 3
           GOBACK.
"""

CUT = """\
TESTSUITE "s"
TESTCASE "c"
    PERFORM MAIN-PARA
    *> STUB EXPECT F-YES
    *> STUB EXPECT WS-IDX
"""


def test_condition_names_lists_level_88_items() -> None:
    assert condition_names(
        parse(PROGRAM, recovery=FAIL_FAST, filename="np2.cbl").ast
    ) == {"F-YES"}


def test_driver_records_an_88_as_its_truth_value() -> None:
    suite = parse_cut(CUT)
    artifact = build_driver(
        suite,
        [],
        TallyRegistry(suite),
        record_targets={1: ["F-YES", "WS-IDX"]},
        condition_names={"F-YES"},
    )
    joined = "\n".join(artifact.procedure_lines)
    assert 'DISPLAY "__LUCILLE__ RECORD 001 F-YES: " F-YES' not in joined
    assert "IF F-YES" in joined
    assert 'DISPLAY "__LUCILLE__ RECORD 001 F-YES: TRUE"' in joined
    assert 'DISPLAY "__LUCILLE__ RECORD 001 F-YES: FALSE"' in joined
    assert 'DISPLAY "__LUCILLE__ RECORD 001 WS-IDX: " WS-IDX' in joined


def test_recorded_88_and_index_render_as_compilable_goldens() -> None:
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    suite_result = _TestSuiteResult(
        suite_name="s",
        results=[
            _TestResult(
                case_id="001",
                case_name="c",
                recorded=[("F-YES", "TRUE"), ("WS-IDX", "+000000003")],
            )
        ],
    )
    report = build_recording_report(
        scan, suite_result, condition_names={"F-YES"}, index_names={"WS-IDX"}
    )
    assert report.skipped == []
    rewritten = rewrite_cut_text(CUT, report)
    assert rewritten is not None
    assert "EXPECT F-YES TO BE TRUE" in rewritten
    assert "EXPECT WS-IDX TO BE 3" in rewritten
    assert '"+000000003"' not in rewritten


# Issue #384: `--record-expectations` recorded a CAPTURE target's initial
# value as "the argument passed" for a mocked CALL that never ran.

CUT_2 = """\
TESTSUITE "s"
TESTCASE "c"
    MOCK CALL "EOFHOOK"
        CAPTURE ARG 1 INTO UT-CAP-EOFHOOK-1
    END-MOCK
    MOCK CALL "RECHOOK"
        CAPTURE ARG 1 INTO UT-CAP-RECHOOK-1
    END-MOCK
    PERFORM MAIN-PARA
    *> STUB EXPECT UT-CAP-EOFHOOK-1
    *> STUB EXPECT UT-CAP-RECHOOK-1
    *> STUB EXPECT WS-CNT
"""


def test_driver_guards_a_capture_record_with_the_mock_tally_issue_384() -> None:
    suite = parse_cut(CUT_2)
    registry = TallyRegistry(suite)
    artifact = build_driver(
        suite,
        [],
        registry,
        record_targets={1: ["UT-CAP-EOFHOOK-1", "UT-CAP-RECHOOK-1", "WS-CNT"]},
    )
    joined = "\n".join(artifact.procedure_lines)
    from lucille.mock.model import MockCategory

    tally = registry.name(MockCategory.CALL, "EOFHOOK")
    base = registry.base_name(MockCategory.CALL, "EOFHOOK")
    assert f"IF {tally} = {base}" in joined
    assert '"__LUCILLE__ UNREACHED 001 UT-CAP-EOFHOOK-1"' in joined
    # A plain field is recorded unguarded.
    assert "UNREACHED 001 WS-CNT" not in joined


def test_unreached_capture_is_skipped_not_recorded_issue_384() -> None:
    suite = parse_cut(CUT_2)
    scan = scan_stub_expectations(CUT_2, suite)
    stdout = (
        "__LUCILLE__ TESTSUITE: s\n"
        "__LUCILLE__ CASE 001 START: c\n"
        "__LUCILLE__ UNREACHED 001 UT-CAP-EOFHOOK-1\n"
        "__LUCILLE__ RECORD 001 UT-CAP-RECHOOK-1: ABC\n"
        "__LUCILLE__ VALUE-END\n"
        "__LUCILLE__ RECORD 001 WS-CNT: 001\n"
        "__LUCILLE__ VALUE-END\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    report = build_recording_report(scan, parse_stdout(stdout))
    assert [r.stub.data_name for r in report.recorded] == [
        "UT-CAP-RECHOOK-1",
        "WS-CNT",
    ]
    (skipped,) = report.skipped
    assert skipped.data_name == "UT-CAP-EOFHOOK-1"
    assert "not reached in this case" in skipped.reason


def test_count_comments_become_verify_lines_with_the_counts_of_the_run():
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.dsl.stub_expectations import scan_stub_expectations
    from lucille.mock.model import MockCategory
    from lucille.mock.report.record_rewrite import (
        RecordingReport,
        count_targets,
        recorded_counts,
        rewrite_cut_text,
    )
    from lucille.mock.report.results import parse_stdout

    text = (
        'TESTSUITE "S"\n\n'
        'TESTCASE "screen"\n'
        '    MOCK CICS "SEND MAP"\n    END-MOCK\n'
        '    MOCK CICS "RETURN"\n    END-MOCK\n'
        "    PERFORM MAIN-PARA\n"
        '    *> VERIFY CICS "SEND MAP" WAS CALLED <count not exact -- x>\n'
        '    *> VERIFY CICS "GONE" WAS CALLED <count not exact -- no such mock>\n'
        '    *> VERIFY CICS "RETURN" WAS CALLED <count not exact -- x>\n'
    )
    suite = parse_cut(text)
    scan = scan_stub_expectations(text, suite)
    assert count_targets(scan, suite) == {
        1: [(MockCategory.CICS, "SEND MAP"), (MockCategory.CICS, "RETURN")]
    }
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n"
        "__LUCILLE__ CASE 001 START: screen\n"
        "__LUCILLE__ COUNT 001 1: 2\n"
        "__LUCILLE__ COUNT 001 2: 0\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    report = RecordingReport(counts=recorded_counts(scan, suite, result))
    rewritten = rewrite_cut_text(text, report)
    assert rewritten is not None
    assert '    VERIFY CICS "SEND MAP" WAS CALLED 2 TIMES\n' in rewritten
    assert '    VERIFY CICS "RETURN" WAS CALLED 0 TIMES\n' in rewritten
    # A comment naming no mock of the case stays a comment.
    assert '*> VERIFY CICS "GONE" WAS CALLED <count not exact' in rewritten
    assert "CHARACTERIZATION" in rewritten
    parse_cut(rewritten)


def test_a_crashed_case_keeps_its_count_comments():
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.dsl.stub_expectations import scan_stub_expectations
    from lucille.mock.report.record_rewrite import recorded_counts
    from lucille.mock.report.results import parse_stdout

    text = (
        'TESTSUITE "S"\n\nTESTCASE "screen"\n'
        '    MOCK CICS "RETURN"\n    END-MOCK\n    PERFORM MAIN-PARA\n'
        '    *> VERIFY CICS "RETURN" WAS CALLED <count not exact -- x>\n'
    )
    suite = parse_cut(text)
    scan = scan_stub_expectations(text, suite)
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: screen\n"
    )
    assert recorded_counts(scan, suite, result) == []


def _control_byte_report(raw: str, picture: str | None = "X(3)"):
    from lucille.mock.dsl.stub_expectations import StubExpectation, StubScanResult
    from lucille.mock.report.record_rewrite import build_recording_report
    from lucille.mock.report.results import parse_stdout

    scan = StubScanResult(stubs=[StubExpectation(5, "ERRMSGO", None, 1)], skipped=[])
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: c\n"
        f"__LUCILLE__ RECORD 001 ERRMSGO: {raw}\n__LUCILLE__ VALUE-END\n"
        "__LUCILLE__ CASE 001 END\n"
    )
    pictures = {"ERRMSGO": picture} if picture else None
    return build_recording_report(scan, result, pictures=pictures)


def test_a_value_with_control_bytes_is_skipped_not_quoted():
    report = _control_byte_report("AB\x00\x00")
    assert report.recorded == []
    assert "LOW-VALUES" in report.skipped[0].reason


def test_a_value_of_only_low_values_is_recorded_as_low_values():
    from lucille.mock.report.record_rewrite import rewrite_cut_text

    report = _control_byte_report("\x00\x00\x00")
    assert report.skipped == []
    assert [r.rendered for r in report.recorded] == ["LOW-VALUES"]
    text = "\n".join(f"*> line {n}" for n in range(1, 5))
    text += '\n    *> STUB EXPECT ERRMSGO -- sent by CICS "SEND MAP"\n'
    rewritten = rewrite_cut_text(text, report, label=False)
    assert rewritten is not None
    assert "    EXPECT ERRMSGO TO BE LOW-VALUES" in rewritten


def test_low_values_in_a_numeric_or_unknown_field_stay_skipped():
    for picture in ("S9(4)", None):
        report = _control_byte_report("\x00\x00", picture)
        assert report.recorded == [], picture
        assert "LOW-VALUES" in report.skipped[0].reason
