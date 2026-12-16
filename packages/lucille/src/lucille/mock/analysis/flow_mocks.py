"""Flow-target mocks: `MOCK PARAGRAPH <name>` / `MOCK SECTION <name>`.

Unlike boundary mocks (which replace one statement), a flow mock replaces
what happens when a paragraph/section is entered THROUGH ITS OWN HEADER:
the splicer rewrites the header into a small dispatch paragraph/section --

    P.                                 P.
        <body>            ==>             EVALUATE UT-CURRENT-CASE
                                               WHEN "001" <mock body>
                                               WHEN OTHER PERFORM UT-REAL-1-P
                                           END-EVALUATE.
                                       UT-REAL-1-P.
                                           <body -- original lines, unmoved>

Only the single header line is replaced; the original body lines never
move, so every other line-number-derived splice (boundary dispatch blocks,
terminator neutralization, chain checks) stays valid inside the body, and
cases that do NOT mock the target run the real body via the WHEN OTHER
branch. See design/mock/2026-07-20-paragraph-section-mocks-design.md.

That trick is only sound when the target is entered exclusively through
its header by a PERFORM naming it (simple or looping): any other entry --
GO TO, fall-through from a THRU range or an enclosing performed SECTION,
or falling in from a paragraph above -- would run the dispatch AND then
fall through into the relocated real body (or bypass the dispatch
entirely). `find_flow_mock_plans` therefore refuses, fail-closed and
program-wide (one binary serves the whole suite, so a hazard anywhere is
a hazard for every case):

- UNRESOLVED_FLOW_MOCK_TARGET: the key names no (or more than one)
  paragraph/section, or names the other kind.
- UNSUPPORTED_FLOW_MOCK_TARGET:
  * the target is a GO TO target anywhere in the program (control would
    fall off the dispatch paragraph's end into the relocated body);
  * the target (or, for a SECTION, any part of it) lies inside a
    PERFORM ... THRU range -- in-program or a test case's own driver
    range -- whose fall-through walk would execute dispatch and body
    back to back;
  * the target is reachable by falling through past a GO TO target
    (refusal._go_to_fallthrough_targets -- never PERFORMed, same hazard);
  * a mocked PARAGRAPH belongs to a SECTION that is itself performed or
    jumped to as a section anywhere (a performed section executes its
    paragraphs by fall-through, straight through the dispatch);
  * the header does not own its line (`P. MOVE ...` one-liners -- the
    single-line header replace would comment out the trailing code).

Per-case checks (entry-point overlap, reachability/UNMATCHED_MOCK, and
excluding a mocked target's body from the reachable set so boundaries
inside it need no mocks of their own) live in refusal.check_test_case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from lucille.cobol.ast import PerformStatement
from lucille.mock.analysis.flow_targets import bare_name, section_name_hint
from lucille.mock.analysis.mock_surface import _all_paragraphs
from lucille.mock.model import FLOW_CATEGORIES, MockCategory, MockTestSuite

if TYPE_CHECKING:
    from lucille.mock.analysis.refusal._types import RefusalReason

_NON_COBOL_NAME_CHAR_RE = re.compile(r"[^A-Z0-9-]")
# "UT-REAL-" + index + "-" + body must stay a conservative 30-char COBOL
# word; the numeric index already guarantees uniqueness, the name tail is
# readability only.
_MAX_REAL_BODY = 18


@dataclass
class FlowMockPlan:
    """One (category, key) flow mock found safe to splice: replace the
    header line at `header_line` with a dispatch header plus a relocated
    real header named `real_name` (see module docstring)."""

    category: MockCategory
    key: str
    header_line: int
    real_name: str

    @property
    def is_section(self) -> bool:
        return self.category is MockCategory.SECTION


def _refusal(code: str, message: str) -> RefusalReason:
    # From the leaf module, not the `refusal` package: the package's gates
    # import this module, and the layering test forbids the cycle.
    from lucille.mock.analysis.refusal._types import RefusalReason

    return RefusalReason(code=code, message=message)


def _real_name(key: str, index: int) -> str:
    body = _NON_COBOL_NAME_CHAR_RE.sub("-", key.upper())
    body = re.sub(r"-{2,}", "-", body).strip("-")[:_MAX_REAL_BODY].rstrip("-")
    suffix = f"-{body}" if body else ""
    return f"UT-REAL-{index}{suffix}"


def resolved_flow_targets(
    program: Any, suite_or_case: Any
) -> tuple[set[str], set[str]]:
    """(paragraph names, section names) mocked by `suite_or_case` (anything
    with `.mocks` or `.test_cases`) that actually resolve in `program` --
    the exclusion sets the reachability BFS skips traversal into.
    Unresolvable keys are simply absent here; find_flow_mock_plans refuses
    them separately."""
    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return set(), set()
    paragraph_names = {
        p.paragraph_name
        for p in _all_paragraphs(procedure)
        if p.paragraph_name.strip(".")
    }
    section_names = {name for name in procedure._sections if name}
    cases = getattr(suite_or_case, "test_cases", None)
    if cases is None:
        cases = [suite_or_case]
    mocked_paragraphs: set[str] = set()
    mocked_sections: set[str] = set()
    for case in cases:
        for directive in case.mocks:
            if directive.category is MockCategory.PARAGRAPH:
                if directive.key in paragraph_names:
                    mocked_paragraphs.add(directive.key)
            elif directive.category is MockCategory.SECTION:
                if directive.key in section_names:
                    mocked_sections.add(directive.key)
    return mocked_paragraphs, mocked_sections


def _header_line_problem(
    lines: list[str], header_line: int, name: str, is_section: bool
) -> str | None:
    """The header must own its line and read exactly `NAME.` /
    `NAME SECTION.` -- anything else (a one-line paragraph `P1. MOVE ...`,
    a header sharing its line, or a location the AST mis-reported) makes
    the single-line header replace unsafe."""
    if not (1 <= header_line <= len(lines)):
        return f"header line {header_line} is outside the source text"
    text = lines[header_line - 1].strip()
    # A paragraph two SECTIONs share is keyed `X OF S`; its header reads `X.`.
    name = bare_name(name)
    if is_section:
        pattern = rf"^{re.escape(name)}\s+SECTION\s*\.$"
    else:
        pattern = rf"^{re.escape(name)}\s*\.$"
    if not re.match(pattern, text, re.IGNORECASE):
        return (
            f"header line {header_line} ({text!r}) is not a bare "
            f"'{name}{' SECTION' if is_section else ''}.' header on its own "
            f"line"
        )
    return None


def _qualified_reference_problem(
    lines: list[str], section: str, members: list[str]
) -> str | None:
    """Why a SECTION mock cannot be spliced when the program names one of
    the section's paragraphs qualified by it (`PERFORM P2 OF CALC`), or
    None. The splice moves every paragraph of the section under the
    relocated `UT-REAL-n-` section, so `P2 OF CALC` no longer resolves and
    cobc rejected the program after a clean lint (issue #293)."""
    if not members:
        return None
    pattern = re.compile(
        r"(?<![A-Z0-9-])("
        # A member two SECTIONs share is keyed `X OF S`; the source spells it
        # `X OF S` too, so match on its own name.
        + "|".join(re.escape(bare_name(m).upper()) for m in members)
        + r")\s+(?:OF|IN)\s+"
        + re.escape(section.upper())
        + r"(?![A-Z0-9-])"
    )
    in_procedure = False
    for number, line in enumerate(lines, start=1):
        code = line.split("*>", 1)[0].upper()
        if not in_procedure:
            in_procedure = bool(re.match(r"\s*PROCEDURE\s+DIVISION\b", code))
            continue
        found = pattern.search(code)
        if found:
            return (
                f"has its paragraph '{found.group(1)}' referenced qualified "
                f"by the section at line {number} ('{found.group(1)} OF "
                f"{section.upper()}') -- the splice moves the section's "
                f"paragraphs under the relocated real section, so that "
                f"reference would no longer resolve"
            )
    return None


def find_flow_mock_plans(
    program: Any, suite: MockTestSuite, lines: list[str]
) -> tuple[list[FlowMockPlan], list[Any]]:
    """For every distinct PARAGRAPH/SECTION (category, key) mocked anywhere
    in the suite, return either a FlowMockPlan or refusal reason(s) --
    never both for the same key. `lines` is the normalized free-form text
    the splicer edits (SourceLocation lines index into it)."""
    flow_keys = [
        (category, key)
        for category, key in suite.all_mock_keys()
        if category in FLOW_CATEGORIES
    ]
    if not flow_keys:
        return [], []

    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return [], [
            _refusal(
                "UNRESOLVED_FLOW_MOCK_TARGET",
                f"MOCK {category.keyword} {key}: program has no PROCEDURE DIVISION",
            )
            for category, key in flow_keys
        ]

    planner = _FlowMockPlanner(program, procedure, suite, lines)
    plans: list[FlowMockPlan] = []
    reasons: list[Any] = []
    for index, (category, key) in enumerate(flow_keys, start=1):
        outcome = planner.plan(index, category, key)
        if isinstance(outcome, FlowMockPlan):
            plans.append(outcome)
        else:
            reasons.append(outcome)
    return plans, reasons


class _FlowMockPlanner:
    """What `find_flow_mock_plans` checks every flow mock against: the
    program's paragraphs and sections, its GO TO and fall-through targets,
    every name used as a flow target, and every PERFORM ... THRU range."""

    def __init__(
        self, program: Any, procedure: Any, suite: MockTestSuite, lines: list[str]
    ) -> None:
        from lucille.mock.analysis.refusal._reachability import (
            _go_to_fallthrough_targets,
            _go_to_targets,
            _source_ordered_paragraphs,
        )

        self.suite = suite
        self.lines = lines
        self.paragraphs = _all_paragraphs(procedure)
        self.paragraphs_by_name: dict[str, list[Any]] = {}
        for paragraph in self.paragraphs:
            if paragraph.paragraph_name.strip("."):
                self.paragraphs_by_name.setdefault(paragraph.paragraph_name, []).append(
                    paragraph
                )
        self.sections = {name: s for name, s in procedure._sections.items() if name}
        self.paragraph_section: dict[str, str] = {}
        for section_name, section in self.sections.items():
            for paragraph in section.paragraphs:
                self.paragraph_section.setdefault(
                    paragraph.paragraph_name, section_name
                )

        self.go_to_targets = _go_to_targets(program)
        self.fallthrough = _go_to_fallthrough_targets(program, self.go_to_targets)
        self.ordered = _source_ordered_paragraphs(procedure)

        implicit_ranges = self._implicit_ranges()
        self.flow_target_names = self._flow_target_names(implicit_ranges)
        self.thru_ranges = self._thru_ranges(implicit_ranges)
        self.line_by_name = {
            p.paragraph_name: p.location.line for p in self.ordered or []
        }

    def _flow_target_names(
        self, implicit_ranges: list[tuple[str, str, str | None]]
    ) -> set[str]:
        """Every name used as a PERFORM/GO TO target anywhere (for the
        enclosing-performed-SECTION check on PARAGRAPH mocks)."""
        from lucille.mock.analysis.refusal._reachability import (
            _find_statements_of_type,
        )

        names: set[str] = set(self.go_to_targets)
        for paragraph in self.paragraphs:
            for statement in _find_statements_of_type(
                paragraph.statements, PerformStatement
            ):
                if statement.target_paragraph:
                    names.add(statement.target_paragraph)
                if statement.thru_paragraph:
                    names.add(statement.thru_paragraph)
        for _, start, thru in implicit_ranges:
            names.add(start)
            if thru:
                names.add(thru)
        return names

    def _implicit_ranges(self) -> list[tuple[str, str, str | None]]:
        """SORT/MERGE INPUT/OUTPUT PROCEDURE and XML PARSE PROCESSING
        PROCEDURE are implicit PERFORMs, ranges included (issue #261):
        (origin, start, thru or None)."""
        from lucille.mock.analysis.refusal._reachability import (
            _find_sort_merge_statements,
            _find_xml_parse_statements,
        )

        implicit_ranges: list[tuple[str, str, str | None]] = []
        for paragraph in self.paragraphs:
            origin = f"paragraph '{paragraph.paragraph_name}'"
            for statement in _find_sort_merge_statements(paragraph.statements):
                for procedure_attr, thru_attr in (
                    ("input_procedure", "input_procedure_thru"),
                    ("output_procedure", "output_procedure_thru"),
                ):
                    start = getattr(statement, procedure_attr, None)
                    if start:
                        implicit_ranges.append(
                            (
                                f"{origin} {statement.statement_type} "
                                f"{procedure_attr.replace('_', ' ').upper()}",
                                start,
                                getattr(statement, thru_attr, None),
                            )
                        )
            for statement in _find_xml_parse_statements(paragraph.statements):
                start = getattr(statement, "processing_procedure", None)
                if start:
                    implicit_ranges.append(
                        (
                            f"{origin} XML PARSE PROCESSING PROCEDURE",
                            start,
                            getattr(statement, "processing_procedure_thru", None),
                        )
                    )
        return implicit_ranges

    def _thru_ranges(
        self, implicit_ranges: list[tuple[str, str, str | None]]
    ) -> list[tuple[str, str, str]]:
        """Every PERFORM ... THRU range in the program plus each test case's
        own driver-side range, kept as (origin, start, thru) for messages."""
        from lucille.mock.analysis.refusal._reachability import (
            _find_statements_of_type,
        )

        thru_ranges: list[tuple[str, str, str]] = []
        for paragraph in self.paragraphs:
            for statement in _find_statements_of_type(
                paragraph.statements, PerformStatement
            ):
                if statement.target_paragraph and statement.thru_paragraph:
                    thru_ranges.append(
                        (
                            f"paragraph '{paragraph.paragraph_name}'",
                            statement.target_paragraph,
                            statement.thru_paragraph,
                        )
                    )
        thru_ranges.extend(
            (origin, start, thru) for origin, start, thru in implicit_ranges if thru
        )
        for case in self.suite.analysis_cases():
            if case.perform_target and case.perform_thru:
                thru_ranges.append(
                    (
                        f"test case {case.name!r} PERFORM",
                        case.perform_target,
                        case.perform_thru,
                    )
                )
        return thru_ranges

    # -- one flow mock ---------------------------------------------------

    def plan(
        self, index: int, category: MockCategory, key: str
    ) -> FlowMockPlan | RefusalReason:
        """A FlowMockPlan for (category, key), or the refusal reason."""
        described = f"MOCK {category.keyword} {key}"
        is_section = category is MockCategory.SECTION
        resolved = (
            self._resolve_section(described, key)
            if is_section
            else self._resolve_paragraph(described, key)
        )
        if not isinstance(resolved, tuple):
            return resolved
        header_line, member_names, entry_names = resolved

        problem = self._entry_problem(key, is_section, entry_names)
        if problem is None:
            problem = self._thru_problem(header_line, member_names, is_section)
        if problem is None and is_section:
            problem = _qualified_reference_problem(self.lines, key, member_names)
        if problem is None and is_section:
            problem = self._driver_qualified_problem(key)
        # --- header layout --------------------------------------------------
        if problem is None:
            problem = _header_line_problem(self.lines, header_line, key, is_section)
        if problem is not None:
            return _refusal(
                "UNSUPPORTED_FLOW_MOCK_TARGET",
                f"{described} (line {header_line}) {problem}",
            )
        return FlowMockPlan(
            category=category,
            key=key,
            header_line=header_line,
            real_name=_real_name(key, index),
        )

    def _driver_qualified_problem(self, section: str) -> str | None:
        """Why a SECTION mock cannot be spliced when a test case's own
        PERFORM names a paragraph by that section (`PERFORM X OF S`, how a
        .cut names a paragraph two SECTIONs share): the driver's PERFORM
        would no longer resolve once the section's paragraphs move under
        the relocated real section, as for `_qualified_reference_problem`."""
        for case in self.suite.analysis_cases():
            for target in (case.perform_target, case.perform_thru):
                if target and target.upper().endswith(f" OF {section.upper()}"):
                    return (
                        f"has its paragraph '{bare_name(target)}' named by the "
                        f"section in test case {case.name!r} ('PERFORM {target}') "
                        f"-- the splice moves the section's paragraphs under the "
                        f"relocated real section, so the driver's PERFORM would "
                        f"no longer resolve"
                    )
        return None

    def _resolve_section(
        self, described: str, key: str
    ) -> tuple[int, list[str], list[str]] | RefusalReason:
        """(header line, member names, entry names), or the refusal."""
        target = self.sections.get(key)
        if target is None:
            hint = (
                " (it names a paragraph -- use MOCK PARAGRAPH)"
                if key in self.paragraphs_by_name
                else ""
            )
            return _refusal(
                "UNRESOLVED_FLOW_MOCK_TARGET",
                f"{described}: no SECTION named '{key}' in the "
                f"PROCEDURE DIVISION{hint}",
            )
        member_names = [
            p.paragraph_name for p in target.paragraphs if p.paragraph_name.strip(".")
        ]
        # The section is entered at its first paragraph, named or not:
        # statements coded before the first paragraph header form an
        # unnamed paragraph, and a fall-in is recorded under '' (#457).
        # A GO TO cannot name it, so the GO-TO-target check below never
        # matches ''; the fall-through check does. '' is shared by every
        # unnamed paragraph, so this errs toward refusing, like the rest
        # of the entry-hazard checks.
        entry_names = [p.paragraph_name for p in target.paragraphs[:1]]
        return target.location.line, member_names, entry_names

    def _resolve_paragraph(
        self, described: str, key: str
    ) -> tuple[int, list[str], list[str]] | RefusalReason:
        """(header line, member names, entry names), or the refusal."""
        matches = self.paragraphs_by_name.get(key, [])
        if not matches:
            hint = (
                " (it names a SECTION -- use MOCK SECTION)"
                if key in self.sections
                else section_name_hint(key, self.paragraphs_by_name)
            )
            return _refusal(
                "UNRESOLVED_FLOW_MOCK_TARGET",
                f"{described}: no paragraph named '{key}' in the "
                f"PROCEDURE DIVISION{hint}",
            )
        if len(matches) > 1 or key in self.sections:
            return _refusal(
                "UNRESOLVED_FLOW_MOCK_TARGET",
                f"{described}: name '{key}' is ambiguous -- it names "
                f"more than one paragraph/section, so the mock "
                f"target cannot be resolved",
            )
        return matches[0].location.line, [key], [key]

    def _entry_problem(
        self, key: str, is_section: bool, entry_names: list[str]
    ) -> str | None:
        """Entry hazards (see module docstring): a GO TO target, a
        fall-through target, or a paragraph of a section entered whole."""
        if key in self.go_to_targets:
            return (
                "is a GO TO target somewhere in this program -- a "
                "paragraph/section entered via GO TO falls through past the "
                "dispatch into the relocated real body, running it even "
                "when mocked"
            )
        for name in entry_names:
            if name in self.go_to_targets and is_section:
                return (
                    f"its first paragraph '{name}' is a GO TO target "
                    f"somewhere in this program -- control entering "
                    f"there bypasses the section's mock dispatch"
                )
            if name in self.fallthrough:
                return (
                    f"is reached by falling through past the end of "
                    f"'{self.fallthrough[name]}' (itself a GO TO target) -- "
                    f"control falling into the header runs the dispatch "
                    f"and then the relocated real body back to back"
                )
        if is_section:
            return None
        return self._enclosing_section_problem(key)

    def _enclosing_section_problem(self, key: str) -> str | None:
        enclosing = self.paragraph_section.get(key)
        if enclosing is not None and enclosing in self.flow_target_names:
            return (
                f"belongs to SECTION '{enclosing}', which is itself "
                f"performed or jumped to as a section -- a performed "
                f"section executes its paragraphs by fall-through, "
                f"straight through the mock dispatch into the relocated "
                f"real body"
            )
        for case in self.suite.analysis_cases():
            if self.paragraph_section.get(key) is not None and self.paragraph_section[
                key
            ] in (case.perform_target, case.perform_thru):
                return (
                    f"belongs to SECTION '{self.paragraph_section[key]}', "
                    f"which test case {case.name!r} uses as its PERFORM "
                    f"entry point -- performing the section executes "
                    f"its paragraphs by fall-through, straight through "
                    f"the mock dispatch"
                )
        return None

    def _thru_problem(
        self, header_line: int, member_names: list[str], is_section: bool
    ) -> str | None:
        """The target (or any part of a SECTION) inside a THRU range."""
        from lucille.mock.analysis.refusal._reachability import _expand_thru_range

        for origin, start, thru in self.thru_ranges:
            members, range_problem = _expand_thru_range(
                self.ordered, start, thru, origin
            )
            if range_problem is not None:
                return (
                    f"cannot be verified against the PERFORM {start} "
                    f"THRU {thru} range ({origin}): "
                    f"{range_problem.message}"
                )
            hit = sorted(set(members) & set(member_names))
            straddles = False
            if is_section and not hit and members:
                member_lines = [
                    self.line_by_name[m] for m in members if m in self.line_by_name
                ]
                straddles = bool(member_lines) and (
                    min(member_lines) < header_line < max(member_lines)
                )
            if hit or straddles:
                return (
                    f"lies inside the PERFORM {start} THRU {thru} range "
                    f"({origin}) -- the range's fall-through walk would "
                    f"execute the mock dispatch and the relocated real "
                    f"body back to back"
                )
        return None


def check_flow_mocks(program: Any, suite: MockTestSuite, lines: list[str]) -> list[Any]:
    """Thin wrapper over find_flow_mock_plans for the CLI's refusal-gate
    loop, which only needs the refusal reasons (the plans are recomputed
    right before splicing, matching check_terminator_layout's pattern)."""
    return find_flow_mock_plans(program, suite, lines)[1]
