"""Where each `.cut` assertion's expected value came from.

An `EXPECT`/`VERIFY` is only as good as the reason its value is the right
one. Two reasons are worth telling apart, and the `cobol-test` skill (and
`lu mock report`) asks for them to be written down as a comment line
directly above the assertions they cover:

    *> INTENT: BR-003 orders over 1000.00 get 5% off (ORDRPROC.cbl:212)
    EXPECT WS-NET-AMOUNT TO BE 950.00

    *> CHARACTERIZATION: recorded by run --record-expectations
    EXPECT WS-AUDIT-COUNT TO BE 3

INTENT means the value was derived from a business rule, a spec, or the
developer -- a mismatch is a suspected program bug. CHARACTERIZATION means
the value is whatever the program produced on some run -- it pins current
behavior and proves nothing about correctness.

A label covers every EXPECT/VERIFY line that follows it, up to the first
blank line, the next label, the next TESTCASE, or any other directive.
Other comment lines in between (a `*> STUB EXPECT`, a note) do not end it.

A label written at the top of a test case -- directly above its TESTCASE
line, or inside it before its first assertion, where a MOCK block or a
setup MOVE ends it before it reaches any EXPECT/VERIFY -- is the case's
label instead: it covers every assertion in that case that no label of its
own sits directly above (issue #346). Labels at the top of the case are
what people naturally write, and reading them as covering nothing turned
whole suites written with intent into "0 intent, N unlabelled".

A label written directly above a TESTCASE line still labels that case
when blank lines separate the two -- the commonest way to lay a suite out.

A label inside BEFORE-EACH is the suite's label: it covers every assertion,
in every case, that neither a label of its own nor its case's label covers.

An assertion no label covers is reported as unlabelled, and a label that
still covers nothing (one after the case's last assertion, a second label
at the top of a case that already has one) is reported as an orphan --
lint warns about it, so a label is never silently ignored.

Pure text analysis: works on any `.cut` that `parse_cut` accepts, needs no
program and no Docker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines

ORPHAN_ASSERTION_LABEL = "ORPHAN_ASSERTION_LABEL"
INTENT = "intent"
CHARACTERIZATION = "characterization"

_LABEL_RE = re.compile(
    r"^\*>\s*(?P<kind>INTENT|CHARACTERI[SZ]ATION)\b\s*:?\s*(?P<note>.*)$",
    re.IGNORECASE,
)
_TESTCASE_RE = re.compile(r'^TESTCASE\s+"(?P<name>(?:[^"]|"")*)"', re.IGNORECASE)
_ASSERTION_RE = re.compile(r"^(?P<kind>EXPECT|VERIFY)\b", re.IGNORECASE)
_HOOK_RE = re.compile(
    r"^(?P<hook>BEFORE-ALL|BEFORE-EACH|AFTER-EACH|AFTER-ALL)\.?$", re.IGNORECASE
)
_HOOK_END_RE = re.compile(r"^END-(?:BEFORE|AFTER)\.?$", re.IGNORECASE)
_RULE_ID_RE = re.compile(r"\bBR-\d+\b", re.IGNORECASE)

# The comment line `--record-expectations` writes above the EXPECTs it
# recorded (see report/record_rewrite.py), so recorded values are labelled
# without anyone having to remember to.
RECORDED_LABEL = "*> CHARACTERIZATION: recorded by lu mock run --record-expectations"


@dataclass
class LabelledAssertion:
    case_name: str
    line: int
    kind: str  # "expect" | "verify"
    text: str
    label: str | None = None  # INTENT | CHARACTERIZATION | None
    note: str = ""
    label_line: int | None = None
    rule_ids: list[str] = field(default_factory=list)
    #: "inline" (trailing comment on the assertion line), "adjacent" (the
    #: label sits directly above), "case" (the case's label from the top of
    #: the TESTCASE) or "suite" (the BEFORE-EACH label); None when unlabelled.
    label_scope: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case": self.case_name,
            "line": self.line,
            "kind": self.kind,
            "text": self.text,
            "label": self.label,
            "note": self.note,
            "labelLine": self.label_line,
            "labelScope": self.label_scope,
            "ruleIds": list(self.rule_ids),
        }


@dataclass
class OrphanLabel:
    """An INTENT/CHARACTERIZATION line that covers no assertion."""

    line: int
    label: str
    note: str
    case_name: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "label": self.label,
            "note": self.note,
            "case": self.case_name,
        }


def _extract_inline_label(line: str) -> tuple[str, str] | None:
    """Return ``(label, note)`` for a trailing ``*> INTENT: ...`` or
    ``*> CHARACTERIZATION: ...`` comment outside quoted literals on *line*,
    or ``None`` when no inline label is present."""
    quote: str | None = None
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < length and line[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        if ch == "*" and i + 1 < length and line[i + 1] == ">":
            matched = _LABEL_RE.match(line[i:])
            if matched is None:
                return None
            kind = matched.group("kind").upper()
            return (
                INTENT if kind == "INTENT" else CHARACTERIZATION,
                matched.group("note").strip(),
            )
        i += 1
    return None


def _attach_label(
    item: LabelledAssertion,
    stripped: str,
    line_no: int,
    labels: list[OrphanLabel],
    label: int | None,
    case_label: int | None,
    covered: set[int],
) -> None:
    """Attach the covering label to *item*: inline trailing comment wins
    over an adjacent label above, which wins over the TESTCASE-level label."""
    inline = _extract_inline_label(stripped)
    if inline is not None:
        item.label, item.note = inline
        item.label_line = line_no
        item.label_scope = "inline"
        item.rule_ids = sorted(
            {match.upper() for match in _RULE_ID_RE.findall(item.note)}
        )
        return
    source = label if label is not None else case_label
    if source is not None:
        found = labels[source]
        item.label, item.note, item.label_line = found.label, found.note, found.line
        item.label_scope = "adjacent" if source == label else "case"
        item.rule_ids = sorted(
            {match.upper() for match in _RULE_ID_RE.findall(item.note)}
        )
        covered.add(found.line)


def scan_assertion_labels(cut_text: str) -> list[LabelledAssertion]:
    """Every EXPECT/VERIFY inside a TESTCASE, in file order, with the label
    covering it (if any). Assertions outside any TESTCASE (a malformed file)
    are skipped -- they belong to no case the report could attribute."""
    return scan_label_placement(cut_text)[0]


@dataclass
class _LabelScanner:
    """Line-by-line state machine backing `scan_label_placement`."""

    results: list[LabelledAssertion] = field(default_factory=list)
    labels: list[OrphanLabel] = field(default_factory=list)
    covered: set[int] = field(default_factory=set)
    case_name: str | None = None
    # The label directly above whatever comes next, and the case's own
    # label (from its top), each as an index into `labels`.
    label: int | None = None
    case_label: int | None = None
    case_asserted: bool = False
    # A label separated from what follows by blank lines: kept only in case
    # the next line turns out to be a TESTCASE header.
    detached: int | None = None
    hook: str | None = None
    suite_label: int | None = None

    def end_adjacent(self) -> None:
        # A label at the top of the case that ran into a MOCK, a setup
        # line or a blank line before any assertion: the case's label.
        if (
            self.label is not None
            and self.case_name is not None
            and not self.case_asserted
            and self.labels[self.label].line not in self.covered
        ):
            self.case_label = self.label
        self.label = None

    def _handle_blank(self) -> None:
        if self.label is not None and self.labels[self.label].line not in self.covered:
            self.detached = self.label
        self.end_adjacent()
        if self.case_label == self.detached:
            self.detached = None

    def _handle_testcase(self, testcase: re.Match[str]) -> None:
        # A label directly above the TESTCASE line labels that case,
        # blank lines between them or not.
        candidate = self.label if self.label is not None else self.detached
        above = (
            candidate
            if candidate is not None and self.labels[candidate].line not in self.covered
            else None
        )
        self.detached = None
        self.hook = None
        self.case_name = testcase.group("name").replace('""', '"')
        self.case_asserted = False
        self.case_label = above
        if above is not None:
            self.labels[above].case_name = self.case_name
        self.label = None

    def _handle_label(self, line_no: int, labelled: re.Match[str]) -> None:
        self.end_adjacent()
        kind = labelled.group("kind").upper()
        self.labels.append(
            OrphanLabel(
                line=line_no,
                label=INTENT if kind == "INTENT" else CHARACTERIZATION,
                note=labelled.group("note").strip(),
                case_name=self.case_name,
            )
        )
        if self.hook == "BEFORE-EACH" and self.suite_label is None:
            self.suite_label = len(self.labels) - 1
            return
        self.label = len(self.labels) - 1
        self.detached = None

    def _handle_assertion(
        self, line_no: int, stripped: str, assertion: re.Match[str]
    ) -> None:
        if self.case_name is None:
            return
        self.case_asserted = True
        item = LabelledAssertion(
            case_name=self.case_name,
            line=line_no,
            kind=assertion.group("kind").lower(),
            text=stripped,
        )
        _attach_label(
            item,
            stripped,
            line_no,
            self.labels,
            self.label,
            self.case_label,
            self.covered,
        )
        self.results.append(item)

    def process_line(self, line_no: int, raw: str) -> None:
        stripped = raw.strip()
        if not stripped:
            self._handle_blank()
            return
        opened = _HOOK_RE.match(stripped)
        if opened:
            self.end_adjacent()
            self.hook = opened.group("hook").upper()
            self.case_name, self.case_label, self.case_asserted, self.detached = (
                None,
                None,
                False,
                None,
            )
            return
        if _HOOK_END_RE.match(stripped):
            self.end_adjacent()
            self.hook, self.detached = None, None
            return
        testcase = _TESTCASE_RE.match(stripped)
        if testcase:
            self._handle_testcase(testcase)
            return
        labelled = _LABEL_RE.match(stripped)
        if labelled:
            self._handle_label(line_no, labelled)
            return
        if stripped.startswith("*>"):
            return
        self.detached = None
        assertion = _ASSERTION_RE.match(stripped)
        if assertion is None:
            self.end_adjacent()
            return
        self._handle_assertion(line_no, stripped, assertion)

    def apply_suite_label(self) -> None:
        if self.suite_label is None:
            return
        found = self.labels[self.suite_label]
        for item in self.results:
            if item.label is None:
                item.label, item.note, item.label_line = (
                    found.label,
                    found.note,
                    found.line,
                )
                item.label_scope = "suite"
                item.rule_ids = sorted(
                    {match.upper() for match in _RULE_ID_RE.findall(found.note)}
                )
                self.covered.add(found.line)


def scan_label_placement(
    cut_text: str,
) -> tuple[list[LabelledAssertion], list[OrphanLabel]]:
    """`scan_assertion_labels`, plus every label that covers nothing."""
    scanner = _LabelScanner()
    for line_no, raw in enumerate(split_source_lines(cut_text), start=1):
        scanner.process_line(line_no, raw)
    scanner.apply_suite_label()
    orphans = [found for found in scanner.labels if found.line not in scanner.covered]
    return scanner.results, orphans


def orphan_label_warnings(cut_text: str) -> list[str]:
    """One lint warning line per label that covers no assertion (#346)."""
    warnings: list[str] = []
    for orphan in scan_label_placement(cut_text)[1]:
        where = f' in TESTCASE "{orphan.case_name}"' if orphan.case_name else ""
        warnings.append(
            f"warning ({ORPHAN_ASSERTION_LABEL}): .cut line {orphan.line}: the "
            f"{orphan.label.upper()} label{where} covers no EXPECT/VERIFY -- "
            "put it directly above the assertions it is about, at the top "
            "of the test case to cover all of them, or in BEFORE-EACH to "
            "cover the whole suite"
        )
    return warnings


def summarize_labels(items: list[LabelledAssertion]) -> dict[str, int]:
    """Counts by label: the numbers the report's headline shows."""
    return {
        "total": len(items),
        INTENT: sum(1 for i in items if i.label == INTENT),
        CHARACTERIZATION: sum(1 for i in items if i.label == CHARACTERIZATION),
        "unlabelled": sum(1 for i in items if i.label is None),
    }


def summarize_assertion_quality(cut_text: str, suite: Any) -> dict[str, Any]:
    """Assertion provenance counts plus vacuous (0-assertion) test cases for
    standard ``lu mock run`` console and JSON summaries."""
    cases = list(getattr(suite, "test_cases", None) or ())
    # The suite holds the selected cases (`--case`); the text holds all of
    # them. Count the assertions of the selected ones, so both numbers
    # describe the same cases. A provider row answers to its template's
    # name, which is the name the text records. Only provider rows
    # multiply: two ordinary cases sharing a name are already two cases in
    # the text, each with its own assertions.
    selected: set[str] = set()
    rows: dict[str, int] = {}
    for case in cases:
        template = getattr(case, "template_name", None)
        if template:
            rows[template] = rows.get(template, 0) + 1
        selected.add(template or case.name)
    # a provider template's assertions run once per row
    items = [
        item
        for item in scan_assertion_labels(cut_text)
        if not item.case_name or item.case_name in selected
        for _ in range(rows.get(item.case_name, 1) if item.case_name else 1)
    ]
    counts = summarize_labels(items)
    vacuous = [case.name for case in cases if getattr(case, "assertion_count", 0) == 0]
    return {
        **counts,
        "vacuousCases": len(vacuous),
        "vacuousCaseNames": vacuous,
    }


def format_assertion_quality_line(summary: dict[str, Any]) -> str:
    """One concise console summary line for ``lu mock run``."""
    return (
        f"lu mock run: assertions: {summary['total']} total "
        f"({summary[INTENT]} intent, {summary[CHARACTERIZATION]} characterization, "
        f"{summary['unlabelled']} unlabelled); "
        f"{summary['vacuousCases']} vacuous case(s)"
    )
