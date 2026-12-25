"""Parses __LUCILLE__-prefixed stdout lines into structured results."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from lucille.mock.dsl.parser import _SUBSCRIPTED_NAME

_MARKER = "__LUCILLE__ "
_TESTSUITE_RE = re.compile(r"^__LUCILLE__ TESTSUITE: (?P<name>.+)$")
# `.*`, not `.+`: a START marker the driver printed is never dropped, even
# for a name the parser should have refused (issue #308).
_CASE_START_RE = re.compile(r"^__LUCILLE__ CASE (?P<id>\S+) START: ?(?P<name>.*)$")
_CASE_FAIL_RE = re.compile(r"^__LUCILLE__ CASE (?P<id>\S+) FAIL: (?P<reason>.+)$")
_CASE_END_RE = re.compile(r"^__LUCILLE__ CASE (?P<id>\S+) END$")
# Emitted only in trace mode, by the splicer's mock dispatch blocks. Carries
# no case id: it is attributed to the case whose START most recently
# printed, which is exactly where the driver places it.
_VALUE_END_RE = re.compile(r"^__LUCILLE__ VALUE-END$")
_MOCK_RE = re.compile(r"^__LUCILLE__ MOCK: (?P<label>.+)$")
# Emitted only by --record-expectations, by build_driver's per-case
# record_targets addition. Unlike MOCK:, this DOES carry a case id (the
# driver already has it in scope at the splice site), so it is attributed
# by id below, the same way FAIL/END are -- not positionally like MOCK:.
# `name` reuses dsl.parser's own _SUBSCRIPTED_NAME (not a bare \S+): a
# subscripted data-name like "WS-TABLE(1, 1)" contains a space after the
# comma (scan_stub_expectations explicitly supports this shape, and
# build_driver emits it into this exact line verbatim), which a plain
# \S+ would truncate at, making the required ": " that follows never
# match and silently dropping the whole recorded value.
_RECORD_RE = re.compile(
    rf"^__LUCILLE__ RECORD (?P<id>\S+) (?P<name>{_SUBSCRIPTED_NAME}): (?P<value>.*)$"
)
# Emitted only by --record-expectations: how many times the case called
# the mock its N-th count comment names (`stub_expectations.CountStub`).
_COUNT_RE = re.compile(r"^__LUCILLE__ COUNT (?P<id>\S+) (?P<n>\d+): (?P<count>\d+)$")
# Emitted instead of a RECORD marker for a CAPTURE target whose mocked
# CALL never ran in the case (issue #384): recorded as a None value.
_UNREACHED_RE = re.compile(
    rf"^__LUCILLE__ UNREACHED (?P<id>\S+) (?P<name>{_SUBSCRIPTED_NAME})$"
)
# Emitted only by a baseline run (`splicer.behaviour`): a mocked boundary
# firing, each value it sent (hex, or "-" for a literal argument), and the
# RETURN-CODE a case ended with. EVENT/DATA carry no case id and are
# attributed like MOCK:.
_EVENT_RE = re.compile(r"^__LUCILLE__ EVENT: (?P<label>.+)$")
_DATA_RE = re.compile(r"^__LUCILLE__ DATA: (?P<hex>[0-9A-F]*\+?|-)$")
# Emitted only by a `run --boundary-coverage` build
# (`splicer.naming.site_marker_lines`): a boundary site reached in the open
# case, once per case. No case id; attributed like MOCK:.
_SITE_RE = re.compile(r"^__LUCILLE__ SITE: (?P<line>\d+)$")
# Around a case's BEFORE-EACH / AFTER-EACH PERFORMs in the same build: the
# SITE markers after `HOOK` were reached by a hook, not the case's own code.
_SITE_PHASE_RE = re.compile(r"^__LUCILLE__ SITES: (?P<phase>HOOK|OWN)$")
_RC_RE = re.compile(r"^__LUCILLE__ RC (?P<id>\S+): (?P<rc>.*)$")
_SUMMARY_RE = re.compile(
    r"^__LUCILLE__ SUMMARY: RUN=(?P<run>\d+) FAILURES=(?P<failures>\d+)$"
)


#: Lines of a case's own output (`TestResult.output`) kept as they are.
#: A case looping over a DISPLAY until the timeout printed millions of
#: lines, and keeping each one as a string took ~1 GB of memory per 5
#: seconds of the loop (2026-11-05): the rest are counted and hashed into
#: one closing line instead, so a baseline still tells two outputs apart.
MAX_CASE_OUTPUT_LINES = 2_000


@dataclass
class BehaviourEvent:
    """One mocked boundary firing in a baseline run: `label` is the
    boundary and its key ("CALL DATEUTL"), `data` the hex of each value it
    sent, in order ("-" for an argument that is not a data item)."""

    label: str
    data: list[str] = field(default_factory=list)


@dataclass
class TestResult:
    case_id: str
    case_name: str
    failure_reasons: list[str] = field(default_factory=list)
    ended: bool = False
    #: Mock labels in firing order. Only populated by a --trace run.
    mock_hits: list[str] = field(default_factory=list)
    #: Normalized-source lines of the boundary sites the case reached, in
    #: first-reached order. Only populated by a --boundary-coverage run.
    site_hits: list[int] = field(default_factory=list)
    #: The `site_hits` the case's own calls made (not a BEFORE-EACH or
    #: AFTER-EACH PERFORM's).
    own_site_hits: list[int] = field(default_factory=list)
    #: (data-name, raw displayed value) pairs. Only populated by a
    #: --record-expectations run. The value is None for a CAPTURE target
    #: whose mocked CALL never ran in the case (an UNREACHED marker).
    recorded: list[tuple[str, str | None]] = field(default_factory=list)
    #: Position of a count comment in the case (from 1) -> the calls the
    #: case made to the mock it names. Only a --record-expectations run.
    counts: dict[int, int] = field(default_factory=dict)
    #: Mocked boundary firings, in order. Only populated by a baseline run.
    events: list[BehaviourEvent] = field(default_factory=list)
    #: The RETURN-CODE the case ended with. Only set by a baseline run.
    return_code: str | None = None
    #: The program's own stdout lines while the case ran (its DISPLAYs).
    output: list[str] = field(default_factory=list)

    @property
    def crashed(self) -> bool:
        """True if the case's START marker printed but its END marker never
        did -- the process died before this case's checks finished running
        (e.g. its PERFORM target transitively reached STOP RUN)."""
        return not self.ended

    @property
    def passed(self) -> bool:
        return not self.failure_reasons and not self.crashed


@dataclass
class TestSuiteResult:
    suite_name: str
    results: list[TestResult] = field(default_factory=list)
    tests_run: int = 0
    failures: int = 0
    orphan_failures: list[tuple[str, str]] = field(default_factory=list)
    #: (case_id, previous_case_name, new_case_name) for every CASE START
    #: whose id collides with one already seen. previous_case_name is
    #: whichever name this specific collision overwrote -- not necessarily
    #: the very first START to use this id, since the same id can collide
    #: more than once. Defense in depth only -- the
    #: driver's generated ids are sequential and this should never fire
    #: against real generated output -- but a collision used to silently
    #: repoint `by_id` in parse_stdout, permanently orphaning the earlier
    #: TestResult from any later FAIL/END line for that id: it stayed
    #: `crashed` forever with no failure reason and no indication why.
    #: Recording it here turns that into a loud, attributable anomaly
    #: instead of a misleading, unexplained CRASH (audit finding 5.4).
    duplicate_case_starts: list[tuple[str, str, str]] = field(default_factory=list)
    #: Case ids seen in a CASE END line with no matching START. Recorded for
    #: diagnosability but does NOT gate all_passed: an unattributable END
    #: carries no failure evidence to lose (see orphan_failures for the
    #: FAIL-line equivalent, which does gate all_passed since a FAIL line
    #: does carry evidence).
    orphan_ends: list[str] = field(default_factory=list)
    #: (id, name, value) for a RECORD marker whose id never STARTed. Same
    #: non-gating treatment as orphan_ends -- a marker that carries no
    #: pass/fail semantics has no failure evidence to lose by going
    #: unattributed. Only ever populated by a --record-expectations run.
    orphan_records: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def all_passed(self) -> bool:
        # The per-case cross-check (2026-08-12 audit Finding 1): the
        # SUMMARY line's FAILURES= counter is the driver's own claim, but
        # the formatters render each case from its parsed FAIL/END lines.
        # Deriving the exit code solely from the counter let the two
        # disagree -- a stray stdout line matching the CASE ... FAIL:
        # shape (program-controlled DISPLAY output; no adversarial intent
        # needed) produced exit 0 alongside a rendered [FAIL]. The exit
        # code must never claim less than what the report shows.
        return (
            self.failures == 0
            and self.tests_run > 0
            and not self.orphan_failures
            and not self.duplicate_case_starts
            and all(result.passed for result in self.results)
        )


def _append_continuation(
    pending: tuple[list[Any], int], continuation: list[str]
) -> None:
    """Rejoin a raw value split at its X'0A' bytes (see `parse_stdout`)."""
    values, index = pending
    tail = "\n" + "\n".join(continuation)
    current = values[index]
    if isinstance(current, tuple):
        values[index] = (*current[:-1], current[-1] + tail)
    else:
        values[index] = current + tail


def _lines(text: str) -> Iterator[str]:
    """`text` split on LF only, one line at a time: a binary that looped
    over a DISPLAY printed millions of lines, and `str.split` built them
    all at once."""
    start = 0
    while True:
        end = text.find("\n", start)
        if end < 0:
            yield text[start:]
            return
        yield text[start:end]
        start = end + 1


class _OutputCap:
    """Keeps the first `MAX_CASE_OUTPUT_LINES` output lines of each case;
    counts and hashes the rest, closed by `finish` into one line."""

    def __init__(self) -> None:
        self._over: dict[int, tuple[TestResult, list[int], Any]] = {}

    def add(self, result: TestResult, line: str) -> None:
        if len(result.output) < MAX_CASE_OUTPUT_LINES:
            result.output.append(line)
            return
        entry = self._over.get(id(result))
        if entry is None:
            entry = self._over[id(result)] = (result, [0], hashlib.sha256())
        entry[1][0] += 1
        entry[2].update(line.encode("utf-8", "surrogatepass") + b"\n")

    def finish(self) -> None:
        for result, count, digest in self._over.values():
            result.output.append(
                f"(lu mock: {count[0]} more output line(s) not kept, "
                f"sha256 {digest.hexdigest()})"
            )
        self._over.clear()


def _case_fact(line: str, by_id: dict[str, TestResult]) -> bool:
    """Take an RC or COUNT marker (a fact about a case, by its id); False
    when `line` is neither."""
    if (m := _RC_RE.match(line)) is not None:
        target = by_id.get(m.group("id"))
        if target is not None:
            target.return_code = m.group("rc").strip()
        return True
    if (m := _COUNT_RE.match(line)) is not None:
        target = by_id.get(m.group("id"))
        if target is not None:
            target.counts[int(m.group("n"))] = int(m.group("count"))
        return True
    return False


class _Parser:
    """The state `parse_stdout` carries from one marker line to the next."""

    def __init__(self, token: str | None) -> None:
        self.suite = TestSuiteResult(suite_name="")
        self.by_id: dict[str, TestResult] = {}
        # Where the last raw-value marker's value lives -- (list, index), the
        # value being a str or the second item of a tuple -- and the lines
        # seen since it, pending a VALUE-END.
        self.pending: tuple[list[Any], int] | None = None
        self.continuation: list[str] = []
        # MOCK: carries no case id, so it belongs to the case whose START was
        # seen and whose END was not; between cases (BEFORE-ALL/AFTER-ALL) it
        # belongs to no case at all (issue #334).
        self.open_case: TestResult | None = None
        self.site_hook_phase = False
        self.output = _OutputCap()
        # With a framing token only `__LUCILLE__[token] ` starts a marker:
        # an unframed `__LUCILLE__ ` line is the program's own DISPLAY.
        self.marker = f"__LUCILLE__[{token}] " if token else _MARKER

    def feed(self, line: str) -> None:
        if line.endswith("\r"):
            line = line[:-1]
        # A marker need not start its physical line: a program's own
        # DISPLAY ... WITH NO ADVANCING leaves its text pending, and the
        # driver's next marker is appended to it ("PROGRESS...__LUCILLE__
        # CASE 001 FAIL: ..."). Anchoring at column 1 dropped that marker --
        # a failing case reported PASS, a passing one CRASH (issue #139) --
        # so parse from the first marker on the line; whatever precedes it
        # is the program's output.
        marker_at = line.find(self.marker)
        if marker_at < 0:
            self._program_line(line)
            return
        before = line[:marker_at]
        line = _MARKER + line[marker_at + len(self.marker) :]
        if _VALUE_END_RE.match(line) is not None:
            # A value ending without a newline leaves its last chunk before
            # the VALUE-END marker on the same physical line.
            if before:
                self.continuation.append(before)
            self._close_value()
            return
        if before and self.pending is None and self.open_case is not None:
            self.output.add(self.open_case, before)
        self.pending, self.continuation = None, []
        self._marker(line)

    def _program_line(self, line: str) -> None:
        if self.pending is not None:
            self.continuation.append(line)
        elif self.open_case is not None:
            self.output.add(self.open_case, line)

    def _close_value(self) -> None:
        if self.pending is not None and self.continuation:
            _append_continuation(self.pending, self.continuation)
        self.pending, self.continuation = None, []

    def _marker(self, line: str) -> None:
        for handler in (
            self._case_marker,
            self._hit_marker,
            self._record_marker,
            self._suite_marker,
        ):
            if handler(line):
                return

    def _suite_marker(self, line: str) -> bool:
        if (m := _TESTSUITE_RE.match(line)) is not None:
            self.suite.suite_name = m.group("name")
        elif (m := _SUMMARY_RE.match(line)) is not None:
            self.suite.tests_run = int(m.group("run"))
            self.suite.failures = int(m.group("failures"))
        else:
            return _case_fact(line, self.by_id)
        return True

    def _case_marker(self, line: str) -> bool:
        if (m := _CASE_START_RE.match(line)) is not None:
            self._start(m.group("id"), m.group("name"))
        elif (m := _CASE_FAIL_RE.match(line)) is not None:
            self._fail(m.group("id"), m.group("reason"))
        elif (m := _CASE_END_RE.match(line)) is not None:
            self._end(m.group("id"))
        else:
            return False
        return True

    def _start(self, case_id: str, case_name: str) -> None:
        existing = self.by_id.get(case_id)
        if existing is not None:
            self.suite.duplicate_case_starts.append(
                (case_id, existing.case_name, case_name)
            )
        result = TestResult(case_id=case_id, case_name=case_name)
        self.by_id[case_id] = result
        self.suite.results.append(result)
        self.open_case = result
        self.site_hook_phase = False

    def _fail(self, case_id: str, reason: str) -> None:
        target = self.by_id.get(case_id)
        if target is not None:
            target.failure_reasons.append(reason)
            self.pending = (target.failure_reasons, len(target.failure_reasons) - 1)
        else:
            orphans = self.suite.orphan_failures
            orphans.append((case_id, reason))
            self.pending = (orphans, len(orphans) - 1)

    def _end(self, case_id: str) -> None:
        target = self.by_id.get(case_id)
        if target is None:
            self.suite.orphan_ends.append(case_id)
            return
        target.ended = True
        if target is self.open_case:
            self.open_case = None

    def _hit_marker(self, line: str) -> bool:
        case = self.open_case
        if (m := _SITE_PHASE_RE.match(line)) is not None:
            self.site_hook_phase = m.group("phase") == "HOOK"
            return True
        if (m := _MOCK_RE.match(line)) is not None:
            if case is not None:
                case.mock_hits.append(m.group("label"))
        elif (m := _SITE_RE.match(line)) is not None:
            if case is not None:
                case.site_hits.append(int(m.group("line")))
                if not self.site_hook_phase:
                    case.own_site_hits.append(int(m.group("line")))
        elif (m := _EVENT_RE.match(line)) is not None:
            if case is not None:
                case.events.append(BehaviourEvent(label=m.group("label")))
        elif (m := _DATA_RE.match(line)) is not None:
            if case is not None and case.events:
                case.events[-1].data.append(m.group("hex"))
        else:
            return False
        return True

    def _record_marker(self, line: str) -> bool:
        if (m := _RECORD_RE.match(line)) is not None:
            name, value = m.group("name"), m.group("value")
            target = self.by_id.get(m.group("id"))
            if target is not None:
                target.recorded.append((name, value))
                self.pending = (target.recorded, len(target.recorded) - 1)
            else:
                orphans = self.suite.orphan_records
                orphans.append((m.group("id"), name, value))
                self.pending = (orphans, len(orphans) - 1)
            return True
        if (m := _UNREACHED_RE.match(line)) is not None:
            target = self.by_id.get(m.group("id"))
            if target is not None:
                target.recorded.append((m.group("name"), None))
            return True
        return False


def parse_stdout(stdout: str, token: str | None = None) -> TestSuiteResult:
    """Parse a compiled test binary's captured stdout into a TestSuiteResult.

    A FAIL or RECORD marker that DISPLAYs a raw field value is followed by
    a VALUE-END marker (issue #285, 2026-08-12 audit Finding 11): a value
    holding byte X'0A' splits its marker across physical lines, and the
    lines between the marker and VALUE-END are rejoined to it with LF, so
    neither a recorded golden nor a failure reason is cut at the byte.
    Without a VALUE-END (an older binary), the continuation is dropped as
    before.

    `token` is the framing token the driver was built with
    (`build_driver(token=...)`): only `__LUCILLE__[token] ` lines are then
    markers, so a program DISPLAYing `__LUCILLE__ CASE ... FAIL` cannot
    spoof a result."""
    parser = _Parser(token)
    # Split on LF only (dropping a CRLF's CR), never `str.splitlines()`:
    # that also breaks on form feed, VT, \x1c-\x1e, NEL and U+2028 -- bytes
    # a PIC X field can legitimately hold (X'0C' is common in data), and a
    # DISPLAY writes them raw. A FAIL/RECORD marker carrying one was cut
    # there and the rest silently dropped: a truncated failure reason, and
    # a --record-expectations golden that fails the very next run.
    for line in _lines(stdout):
        parser.feed(line)
    parser.output.finish()
    return parser.suite
