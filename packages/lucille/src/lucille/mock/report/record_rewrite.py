"""Combines a stub scan (`dsl.stub_expectations`) with a recorded test
run (`report.results`) into a rewritten `.cut` file: every stub whose case
actually reached the record point becomes a real `EXPECT` line, in place.
See design/mock/2026-08-04-record-expectations-design.md for the full design.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lucille.core.lines import split_source_lines
from lucille.mock._qualified import qualified_member
from lucille.mock.analysis.assertion_labels import (
    _LABEL_RE,
    RECORDED_LABEL,
    LabelledAssertion,
    scan_assertion_labels,
)
from lucille.mock.dsl.generator.branch_reach import REACH_CHECK_MARK
from lucille.mock.dsl.pictures import (
    has_p_scaling,
    is_alphanumeric_picture,
    leaf_name,
    picture_for,
    render_expect_value,
)
from lucille.mock.dsl.stub_expectations import (
    CountStub,
    SkippedStub,
    StubExpectation,
    StubScanResult,
)
from lucille.mock.model import MockCategory, MockTestSuite
from lucille.mock.report.results import TestSuiteResult


@dataclass
class RecordedExpectation:
    stub: StubExpectation
    #: Raw text as DISPLAY rendered it -- render_expect_value() does the
    #: bare-vs-quoted decision at rewrite time, not here.
    value: str
    #: The EXPECT value text to write as-is, bypassing render_expect_value:
    #: TRUE/FALSE for a level-88 name, the bare occurrence number for an
    #: INDEXED BY index-name (issue #237), LOW-VALUES for a field that
    #: holds nothing but X'00'.
    rendered: str | None = None


@dataclass
class RecordedCount:
    """A count comment and the calls its case made to the mock it names."""

    stub: CountStub
    count: int


@dataclass
class RecordingReport:
    recorded: list[RecordedExpectation] = field(default_factory=list)
    skipped: list[SkippedStub] = field(default_factory=list)
    counts: list[RecordedCount] = field(default_factory=list)


def count_targets(
    scan: StubScanResult, suite: MockTestSuite
) -> dict[int, list[tuple[MockCategory, str]]]:
    """Case index -> the (category, key) of each count comment's mock, in
    comment order: what the driver counts (`build_driver`'s
    `count_targets`). A comment naming no mock of its own case (edited by
    hand, or its MOCK deleted) is left out, here and in `recorded_counts`
    alike, so positions agree."""
    targets: dict[int, list[tuple[MockCategory, str]]] = {}
    for stub, key in _resolved_counts(scan, suite):
        targets.setdefault(stub.case_index, []).append(key)
    return targets


def _resolved_counts(
    scan: StubScanResult, suite: MockTestSuite
) -> list[tuple[CountStub, tuple[MockCategory, str]]]:
    resolved = []
    for stub in scan.counts:
        case = suite.test_cases[stub.case_index - 1]
        for mock in case.mocks:
            if " ".join(mock.describe().split()) == stub.directive:
                resolved.append((stub, (mock.category, mock.key)))
                break
    return resolved


def recorded_counts(
    scan: StubScanResult, suite: MockTestSuite, suite_result: TestSuiteResult
) -> list[RecordedCount]:
    """Each count comment with the count its case printed; a case that
    crashed before its checks printed none and keeps its comments."""
    by_case = {result.case_id: result.counts for result in suite_result.results}
    position: dict[int, int] = {}
    recorded = []
    for stub, _ in _resolved_counts(scan, suite):
        position[stub.case_index] = position.get(stub.case_index, 0) + 1
        count = by_case.get(f"{stub.case_index:03d}", {}).get(position[stub.case_index])
        if count is not None:
            recorded.append(RecordedCount(stub, count))
    return recorded


def build_recording_report(
    scan: StubScanResult,
    suite_result: TestSuiteResult,
    address_items: set[str] | frozenset[str] = frozenset(),
    pictures: dict[str, str] | None = None,
    condition_names: set[str] | frozenset[str] = frozenset(),
    index_names: set[str] | frozenset[str] = frozenset(),
    clock_fields: dict[str, str] | None = None,
    clock_pinned: set[tuple[int, str]] | frozenset[tuple[int, str]] = frozenset(),
) -> RecordingReport:
    """Match every stub the scanner found against this run's recorded
    values (by case id + data-name).

    `scan.stubs` only ever contains stubs whose case survived
    `--case`/`--tag` selection (the scanner is expected to run against the
    post-filter suite -- see `scan_stub_expectations`), so a stub's
    case-id having no matching recorded value here normally means the case
    started but crashed before reaching the record point (a `RECORD`
    marker, like `EXPECT`/`VERIFY` checks, is only ever printed after the
    case's own `PERFORM` returns -- a case that never gets there prints
    none of its RECORD markers, not a partial set). The one other cause is
    a RECORD marker that parsed but could not be attributed to any case
    (`suite_result.orphan_records`) -- reported with its own reason, not
    the misleading crash one (2026-08-12 audit Finding 12).

    Values are matched per (case, data-name) in emission order, NOT via a
    name-keyed dict: two stubs for the same data-name in one TESTCASE
    (e.g. a counter captured before and after a step) each consume their
    own recorded value -- a dict collapse silently gave both stubs the
    LAST value, corrupting the earlier golden (2026-08-12 audit Finding
    10). Emission order is stub line order: `record_targets` is built by
    appending stubs in scan order and the driver DISPLAYs in list order.

    `clock_fields` (`clock_value_fields`, issue #240) names the items the
    program fills from the system clock; a stub on one is skipped unless
    its case pins the clock by mocking that ACCEPT (`clock_pinned`, pairs
    of 1-based case index and uppercased item name): today's date or time
    recorded as a golden fails on a later run.
    """
    recorded_by_case: dict[str, dict[str, list[str | None]]] = {}
    for result in suite_result.results:
        queues = recorded_by_case.setdefault(result.case_id, {})
        for name, value in result.recorded:
            queues.setdefault(name, []).append(value)
    # Keyed on (case_id, data_name), not data-name alone: an orphan
    # record for an UNRELATED case id must not hijack a legitimate
    # crashed-before-record diagnosis for this stub's own case (Copilot
    # review on PR #68). The id-matching shape this catches is the
    # lost-START one: the RECORD line parsed with this case's id, but no
    # TestResult exists for that id to attach it to.
    orphaned = {(case_id, name) for case_id, name, _ in suite_result.orphan_records}

    report = RecordingReport(skipped=list(scan.skipped))
    for stub in scan.stubs:
        case_id = f"{stub.case_index:03d}"
        queue = recorded_by_case.get(case_id, {}).get(stub.data_name)
        if not queue:
            if (case_id, stub.data_name) in orphaned:
                reason = (
                    "its RECORD marker was unattributable to any case "
                    "(orphan record -- see the run's parsed output "
                    "anomalies), not recorded for this one"
                )
            else:
                reason = "case crashed before reaching the record point"
            report.skipped.append(SkippedStub(stub.line, stub.data_name, reason))
            continue
        value = queue.pop(0)
        if value is None:
            report.skipped.append(
                SkippedStub(
                    stub.line,
                    stub.data_name,
                    "the CALL it captures was not reached in this case, so it "
                    "still holds its initial value, not an argument passed",
                )
            )
            continue
        base_name = leaf_name(stub.data_name)
        clock_source = (clock_fields or {}).get(base_name)
        if clock_source is not None and (
            (stub.case_index, base_name) not in clock_pinned
        ):
            report.skipped.append(
                SkippedStub(
                    stub.line,
                    stub.data_name,
                    f"it is set by {clock_source}, so the value recorded now "
                    f"fails on a later run -- mock that ACCEPT to give the "
                    f"case a fixed clock (MOCK ACCEPT {base_name}), or "
                    f"write this EXPECT by hand",
                )
            )
            continue
        if qualified_member(stub.data_name, condition_names) and value.strip() in (
            "TRUE",
            "FALSE",
        ):
            # The driver records an 88's truth value (issue #237).
            report.recorded.append(
                RecordedExpectation(stub=stub, value=value, rendered=value.strip())
            )
            continue
        if base_name in index_names:
            # An INDEXED BY index-name DISPLAYs its occurrence number
            # (`+000000003`); quoted, the golden did not compile next run.
            try:
                occurrence = int(value.strip())
            except ValueError:
                report.skipped.append(
                    SkippedStub(
                        stub.line,
                        stub.data_name,
                        f"it is an INDEXED BY index-name whose DISPLAY text "
                        f"{value.strip()!r} is not an occurrence number",
                    )
                )
                continue
            report.recorded.append(
                RecordedExpectation(stub=stub, value=value, rendered=str(occurrence))
            )
            continue
        never = _never_recordable(
            base_name in address_items, picture_for(stub.data_name, pictures)
        )
        if never is not None:
            report.skipped.append(
                SkippedStub(stub.line, stub.data_name, never, final=True)
            )
            continue
        if (
            value
            and not value.strip("\x00")
            and is_alphanumeric_picture(picture_for(stub.data_name, pictures))
        ):
            # LOW-VALUES throughout in a text field (a map field the program
            # cleared and never filled): the figurative constant is the same
            # bytes on every compiler and code page, so it is a golden like
            # any. A numeric item holding X'00' is invalid data, and a group
            # has no PICTURE here to say it is text: both stay skipped.
            report.recorded.append(
                RecordedExpectation(stub=stub, value=value, rendered="LOW-VALUES")
            )
            continue
        not_text = _not_text_reason(value)
        if not_text is not None:
            # Bytes that are not UTF-8 (packed or binary data) are what the
            # field holds by its USAGE, so no later run records it; control
            # bytes (LOW-VALUES in a field not yet filled), or HIGH-VALUES
            # alone in a text field, may be text next time, so that stub
            # stays to be recorded.
            report.skipped.append(
                SkippedStub(
                    stub.line,
                    stub.data_name,
                    not_text,
                    final=not_text == _NOT_TEXT_BYTES
                    and not _high_values_in_text(
                        value, picture_for(stub.data_name, pictures)
                    ),
                )
            )
            continue
        report.recorded.append(RecordedExpectation(stub=stub, value=value))
    return report


def _never_recordable(address_item: bool, picture: str | None) -> str | None:
    """Why no run can record a field whatever value it holds, or None."""
    if address_item:
        # DISPLAY of a POINTER-family item prints an address, of an
        # INDEX item an implementation-defined number: neither is a
        # value a golden can pin, and `EXPECT P TO BE "0x..."` does not
        # even compile (a pointer is not comparable with a literal).
        return (
            "it is a USAGE POINTER/PROCEDURE-POINTER/INDEX item, "
            "whose DISPLAY text is an address, not data -- assert it "
            "by hand if at all (e.g. TO BE NULL)"
        )
    if has_p_scaling(picture):
        # DISPLAY shows a P-scaled item's stored digits without its
        # scaling positions (12300 in a `9(3)PP` prints `00123`), so
        # the recorded text is not the value: a golden built from it
        # fails the next run (issue #194).
        return (
            "its PICTURE has P scaling positions, which DISPLAY "
            "leaves out of the text it prints -- write this EXPECT "
            "by hand with the scaled value"
        )
    return None


def _high_values_in_text(value: str, picture: str | None) -> bool:
    """True when *value* is only HIGH-VALUES (each X'FF' printed as U+FFFD)
    and spaces, in an alphanumeric item (or group, whose picture is
    ``X(n)``): a field not filled yet, which a later run may find holding
    text. Packed or binary data mixes other bytes in, and a numeric item
    prints digits, so either stays final."""
    return (
        picture is not None
        and re.search(r"[XA]", picture.upper()) is not None
        and not value.strip(" \ufffd")
    )


def _not_text_reason(value: str) -> str | None:
    """Why `value` cannot be written as a quoted EXPECT value, or None."""
    if "\ufffd" in value:
        # The run's stdout is decoded with errors="replace", so a byte
        # that is not UTF-8 (HIGH-VALUES' X'FF', packed data) arrives
        # as U+FFFD and the real bytes are gone. Quoting the
        # replacement text wrote a golden that failed the next run
        # (issue #146): skip it, and say why. Checked first: packed
        # data holds control bytes too (X'0C'), and it is never text.
        return _NOT_TEXT_BYTES
    if any(ord(char) < 32 for char in value):
        # LOW-VALUES and other control bytes (a BMS map the program
        # cleared and never filled): a quoted literal cannot hold them.
        return (
            "its value holds LOW-VALUES or other control bytes, which a "
            "quoted value cannot carry -- write this EXPECT by hand (e.g. "
            "TO BE LOW-VALUES)"
        )
    return None


_NOT_TEXT_BYTES = (
    "its value holds bytes that are not text (HIGH-VALUES, "
    "binary or packed data) and the run's output could not "
    "carry them -- write this EXPECT by hand (e.g. TO BE "
    "HIGH-VALUES)"
)


def reach_check_lines(cut_text: str, failed_lines: set[int]) -> set[int]:
    """The lines of `failed_lines` that hold a generated reach check (a
    VERIFY line ending in `branch_reach.REACH_CHECK_MARK`): what
    `demote_reach_checks` turns into a NOTE."""
    lines = split_source_lines(cut_text)
    return {
        number
        for number in failed_lines
        if 1 <= number <= len(lines)
        and (text := lines[number - 1].strip()).startswith("VERIFY ")
        and text.endswith(REACH_CHECK_MARK)
    }


def demote_reach_checks(cut_text: str, failed_lines: set[int]) -> str | None:
    """`cut_text` with each failed generated reach check (a VERIFY line
    ending in `branch_reach.REACH_CHECK_MARK`, at one of `failed_lines`)
    replaced by a NOTE saying the case never reached that arm, or None when
    there is none. One line for one line, so every other line number holds
    (`rewrite_cut_text` runs on the result with the stub scan's numbers).
    A hand-written VERIFY is never touched."""

    lines = split_source_lines(cut_text, keepends=True)
    changed = False
    for number in sorted(failed_lines):
        if not (1 <= number <= len(lines)):
            continue
        raw = lines[number - 1]
        body = raw.rstrip("\r\n")
        ending = raw[len(body) :]
        stripped = body.strip()
        if not stripped.startswith("VERIFY ") or not stripped.endswith(
            REACH_CHECK_MARK
        ):
            continue
        check = stripped.removesuffix(REACH_CHECK_MARK).strip()
        indent = body[: len(body) - len(body.lstrip())]
        lines[number - 1] = (
            f"{indent}*> NOTE: this case never reached the arm it is named for, so "
            f"its generated data does not drive the program there (run "
            f"--record-expectations demoted the failed check: {check}){ending}"
        )
        changed = True
    if not changed:
        return None
    return "".join(lines)


def _closing_label_line(
    after: int,
    original_lines: list[str],
    by_line: dict[int, LabelledAssertion],
    recorded_lines: set[int],
) -> int | None:
    """The label line to repeat below a recorded run so the hand-written
    assertions from line *after* on keep the label they had: the label of
    the first of them not labelled by its own trailing `*> INTENT:` comment
    (an inline label covers that one line only, so copying that line would
    duplicate the assertion). None (a blank line closes the run) when no
    such assertion follows in the same block."""
    for line_no in range(after, len(original_lines) + 1):
        if line_no in recorded_lines:
            return None
        item = by_line.get(line_no)
        if item is not None:
            if item.label_scope != "inline":
                return item.label_line
            continue
        text = original_lines[line_no - 1].strip()
        if not text.startswith("*>") or _LABEL_RE.match(text):
            return None
    return None


def rewrite_cut_text(
    cut_text: str,
    report: RecordingReport,
    pictures: dict[str, str] | None = None,
    *,
    label: bool = True,
    decimal_comma: bool = False,
) -> str | None:
    """Replace each recorded stub's comment line with a real `EXPECT` line,
    preserving that line's own leading whitespace.

    `pictures` (data-name -> PICTURE) lets a plain numeric field's raw
    DISPLAY text be rendered as the numeric literal it stands for -- see
    `render_expect_value`.

    With `label` (the default) each run of consecutive recorded lines also
    gets a `*> CHARACTERIZATION: recorded by ...` comment above it (see
    analysis/assertion_labels.py), so a recorded value can never pass for
    one somebody derived from the program's intent. A recorded value pins
    what the program did, not what it should do. Should the line right
    after the run be a hand-written EXPECT/VERIFY, the label is closed off
    again (by a copy of the label that covered that line, or a blank line
    when none did) so the CHARACTERIZATION label never spreads onto it.
    Labels are inserted bottom-up, so every stub's original line number
    stays valid while the earlier ones are rewritten.

    Returns `None` (write nothing) when nothing was recorded and no stub was
    found unrecordable (`SkippedStub.final`, which becomes a `*> NOT
    RECORDABLE` note) -- a command
    that recorded zero stubs must not touch the file at all. Lines are
    joined with `cut_text`'s own newline (`\r\n` when it has one), so the
    caller must read without newline translation and write with
    `newline=""`.
    """
    final = [skip for skip in report.skipped if skip.final]
    if not report.recorded and not report.counts and not final:
        return None

    lines = split_source_lines(cut_text)
    for skip in final:
        # No run can record it: a note, so later runs stop asking for a
        # --record-expectations that would skip it again.
        original = lines[skip.line - 1]
        indent = original[: len(original) - len(original.lstrip())]
        lines[skip.line - 1] = (
            f"{indent}*> NOT RECORDABLE {skip.data_name} -- {skip.reason}"
        )
    recorded_lines: set[int] = set()
    for counted in report.counts:
        original = lines[counted.stub.line - 1]
        indent = original[: len(original) - len(original.lstrip())]
        lines[counted.stub.line - 1] = (
            f"{indent}VERIFY {counted.stub.directive} WAS CALLED {counted.count} TIMES"
        )
        recorded_lines.add(counted.stub.line)
    for item in report.recorded:
        stub = item.stub
        original = lines[stub.line - 1]
        indent = original[: len(original) - len(original.lstrip())]
        rendered = item.rendered or render_expect_value(
            item.value,
            picture_for(stub.data_name, pictures),
            decimal_comma=decimal_comma,
        )
        lines[stub.line - 1] = f"{indent}EXPECT {stub.data_name} TO BE {rendered}"
        recorded_lines.add(stub.line)

    if label:
        original_lines = split_source_lines(cut_text)
        by_line = {a.line: a for a in scan_assertion_labels(cut_text)}
        runs: list[tuple[int, int]] = []
        for line_no in sorted(recorded_lines):
            if runs and runs[-1][1] == line_no - 1:
                runs[-1] = (runs[-1][0], line_no)
            else:
                runs.append((line_no, line_no))
        for first, last in reversed(runs):
            after = last + 1
            if after <= len(lines) and re.match(
                r"^\s*(EXPECT|VERIFY)\b", lines[after - 1], re.IGNORECASE
            ):
                label_line = _closing_label_line(
                    after, original_lines, by_line, recorded_lines
                )
                closer = original_lines[label_line - 1] if label_line else ""
                lines.insert(last, closer)
            above = lines[first - 2].strip() if first >= 2 else ""
            if above != RECORDED_LABEL:
                indent_text = lines[first - 1]
                indent = indent_text[: len(indent_text) - len(indent_text.lstrip())]
                lines.insert(first - 1, f"{indent}{RECORDED_LABEL}")
    # The file's own newline convention, so a CRLF .cut is not rewritten
    # as LF throughout (issue #199); split_source_lines() above already took the
    # "\r" off every line.
    newline = "\r\n" if "\r\n" in cut_text else "\n"
    text = newline.join(lines)
    return text + newline if cut_text.endswith("\n") else text
