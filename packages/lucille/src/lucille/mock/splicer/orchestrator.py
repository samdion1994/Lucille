"""Collects and applies every splice for a suite: mocked boundary sites of
all categories get their EVALUATE dispatch block, and unmocked EXEC
SQL/CICS/DLI sites get a trap stub program-wide (GnuCOBOL cannot compile a
raw EXEC block, so reachability is not enough for those).

All spans are computed up front from the original (pre-splice)
boundaries/statement locations, then applied to `lines` in descending
start-line order. Applying bottom-up keeps every not-yet-applied span's
line numbers valid: `comment_and_replace` returns a list that has grown by
`len(replacement)` lines, which would silently shift every later
(higher-line-number) span if splices were applied top-down instead --
verified concretely during Task 14 review: a second top-down splice landed
one line short and commented out the following paragraph's header instead
of its CALL statement.

Nested sites ARE spliced here, at the span `annotate_nested_sites`
validated for them (site.span); the refusal gate guarantees any nested
site that still needs a splice carries one (UNSUPPORTED_NESTED_MOCK_TARGET
/ NESTED_EXEC refuse the unspliceable ones first), and this module raises
if that invariant is violated. Top-level sites get the parallel guard:
`annotate_nested_sites` stamps an `unspliceable_reason` on any top-level
site that does not own its source line(s) (sibling code on the statement's
line -- e.g. a one-line paragraph `P1. CALL "X".` -- would be silently
deleted by the whole-line splice), the gate refuses those
(UNSUPPORTED_MOCK_TARGET_LAYOUT / UNSPLICEABLE_EXEC), and this module
raises if one still arrives. An unmocked nested non-EXEC site is left in
place as before (plain COBOL; if it was reachable the refusal gate already
fired).

Statements are deduped by id(): several BoundarySite entries can reference
one physical statement only via distinct sites in the same paragraph list,
but one statement must get exactly one splice.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from typing import Any

from lucille.mock._lines import strip_inline_comment
from lucille.mock._source_edits import comment_and_replace, insert_lines_after
from lucille.mock.analysis.cics_resp import EIB_RESP_NAMES
from lucille.mock.analysis.clause_bodies import (
    LiftedClause,
    lift_clause_bodies,
    scan_words,
)
from lucille.mock.analysis.declaratives import MODE_CODES, USE_GUARD
from lucille.mock.analysis.flow_mocks import FlowMockPlan
from lucille.mock.analysis.flow_probes import FlowProbePlan
from lucille.mock.analysis.mock_surface import (
    BoundarySite,
    MockSurface,
    is_answered_site,
)
from lucille.mock.analysis.refusal import (
    GotoExitPlan,
    TerminatorPlan,
    directive_matches_site,
)
from lucille.mock.analysis.source_map import boundary_parents, statement_span
from lucille.mock.analysis.sql_whenever import whenever_check_lines
from lucille.mock.model import (
    EXEC_CATEGORIES,
    MockCategory,
    MockDirective,
    MockTestSuite,
)
from lucille.mock.splicer.behaviour import cursor_host_variables
from lucille.mock.splicer.file_keys import rewrite_foreign_record_keys
from lucille.mock.splicer.injector import (
    build_chain_check,
    build_cics_terminator_exit,
    build_exec_trap,
    build_flow_dispatch,
    build_goto_exit_replacement,
    build_site_dispatch,
    build_terminator_neutralization,
    build_unmocked_trap,
    prefix_loop_conditions,
)
from lucille.mock.splicer.naming import TallyRegistry, site_marker_lines


def _span_ends_sentence(lines: list[str], start: int, end: int) -> bool:
    """True when the last code on lines [start, end] (1-indexed, inclusive)
    ends with a period, i.e. the replaced statement closed its sentence.

    Judged on code only: `CALL "X". *> note` ends its sentence even though
    the line ends in comment text, and a trailing full-line `*>` comment
    inside the span is not the statement's last line. Reading the raw line
    instead dropped the period from the replacement, leaving an
    unterminated sentence that ran into the next paragraph header."""
    for index in range(end, start - 1, -1):
        code = strip_inline_comment(lines[index - 1]).rstrip()
        if code.strip():
            return code.endswith(".")
    return False


#: A reference to SQLSTATE as a COBOL word (not RETURNED_SQLSTATE).
_SQLSTATE_RE = re.compile(r"(?<![\w-])SQLSTATE(?![\w-])", re.IGNORECASE)
_DECIMAL_COMMA_RE = re.compile(r"\bDECIMAL-POINT\s+IS\s+COMMA\b", re.IGNORECASE)


def _has_decimal_point_is_comma(lines: Sequence[str]) -> bool:
    """Fallback scan for `DECIMAL-POINT IS COMMA` when callers invoke
    `splice_program` directly without passing `decimal_comma`."""
    for line in lines:
        code = strip_inline_comment(line)
        if code.lstrip().startswith("*"):
            continue
        if _DECIMAL_COMMA_RE.search(code):
            return True
    return False


_SQL_WORD_RE = re.compile(r"[A-Za-z0-9_#@$-]+")
#: FETCH orientation / sensitivity words before the cursor name;
#: ABSOLUTE / RELATIVE also take an operand.
_FETCH_LEAD_WORDS = frozenset(
    {
        "NEXT",
        "PRIOR",
        "FIRST",
        "LAST",
        "CURRENT",
        "BEFORE",
        "AFTER",
        "SENSITIVE",
        "INSENSITIVE",
        "WITH",
        "CONTINUE",
        "ROWSET",
        "STARTING",
        "AT",
        "FROM",
    }
)


def _sql_cursor(text: str | None) -> str | None:
    """The cursor an EXEC SQL `OPEN` / `FETCH` statement names, from its
    normalized text, or None for any other statement."""
    words: list[str] = [w.upper() for w in _SQL_WORD_RE.findall(text or "")]
    if len(words) < 2:
        return None
    if words[0] == "OPEN":
        return words[1]
    if words[0] != "FETCH":
        return None
    index = 1
    while index < len(words):
        word = words[index]
        if word in ("ABSOLUTE", "RELATIVE"):
            index += 2
        elif word in _FETCH_LEAD_WORDS:
            index += 1
        else:
            return word
    return None


def _open_rewind_lines(
    surface: MockSurface, registry: TallyRegistry
) -> dict[int, list[str]]:
    """id(OPEN statement) -> the MOVEs that start the ROWS of what it opens
    again at row 1 (`TallyRegistry.rewind_name`): a file OPEN rewinds the
    READ ROWS mocks of that file, an EXEC SQL OPEN the FETCH ROWS mocks
    whose FETCH sites all fetch from that cursor. A real file is read
    again from its first record after CLOSE and OPEN, and a cursor's
    result set is fetched again from its first row; the mocks handed out
    "end of data" for the whole second pass instead."""
    keys = registry.rewound_keys()
    if not keys:
        return {}

    by_file: dict[str, list[tuple[MockCategory, str]]] = {}
    by_cursor: dict[str, list[tuple[MockCategory, str]]] = {}
    for category, key in keys:
        if category is MockCategory.READ:
            parts = key.split()
            file_name = parts[0].upper() if parts else key.upper()
            by_file.setdefault(file_name, []).append((category, key))
            continue
        probe = MockDirective(category=category, key=key)
        cursors = {
            _sql_cursor(site.match_text)
            for site in surface.boundary_sites
            if directive_matches_site(probe, site)
        }
        if len(cursors) == 1 and None not in cursors:
            by_cursor.setdefault(cursors.pop() or "", []).append((category, key))
    rewinds: dict[int, list[str]] = {}
    for site in surface.boundary_sites:
        if site.category is MockCategory.OPEN:
            found = [k for name in site.keys for k in by_file.get(name.upper(), [])]
        elif site.category is MockCategory.SQL:
            cursor = _sql_cursor(site.match_text)
            words = _SQL_WORD_RE.findall(site.match_text or "")
            is_open = bool(words) and words[0].upper() == "OPEN"
            found = by_cursor.get(cursor or "", []) if is_open else []
        else:
            continue
        if found:
            rewinds[id(site.statement)] = [
                f"           MOVE {registry.name(*k)} TO {registry.rewind_name(*k)}"
                for k in dict.fromkeys(found)
            ]
    return rewinds


def _end_sentence(replacement: list[str]) -> list[str]:
    """`replacement` with a sentence-ending period on its last line."""
    return replacement[:-1] + [replacement[-1] + "."]


@dataclasses.dataclass
class _Splice:
    """One `splice_program` run: the program's lines, what every site's
    dispatch needs to know about the program, and the replace / insert
    operations collected so far (applied bottom-up by `apply`)."""

    lines: list[str]
    boundaries: list[int]
    surface: MockSurface
    suite: MockTestSuite
    registry: TallyRegistry
    file_status_fields: dict[str, str] | None
    trace: bool
    column_offset: int
    behaviour: bool
    site_markers: bool
    last_line: int = 0
    eib_resp_names: tuple[str, ...] = ()
    sqlstate: bool = False
    sqlcode: bool = False
    dibstat: bool = False
    cursor_hosts: dict[str, list[str]] | None = None
    sqlerrd: bool = False
    sqlwarn: tuple[str, ...] = ()
    real_cursors: dict[str, tuple[tuple[str, str | None], ...]] | None = None
    real_cursor_likes: dict[str, frozenset[str]] | None = None
    decimal_comma: bool | None = None
    open_rewinds: dict[int, list[str]] = dataclasses.field(default_factory=dict)
    # Pass 1: which sites get a splice, and how ("mock", "exec", "trap").
    kinds: dict[int, tuple[BoundarySite, str]] = dataclasses.field(default_factory=dict)
    # id(mocked site) -> the spliced sites nested in its clause bodies.
    inner: dict[int, list[BoundarySite]] = dataclasses.field(default_factory=dict)
    enclosed: set[int] = dataclasses.field(default_factory=set)
    spans: list[tuple[int, int, list[str]]] = dataclasses.field(default_factory=list)
    insertions: list[tuple[int, list[str]]] = dataclasses.field(default_factory=list)
    # Branch probes splitting the line their arm starts on:
    # (line, 0-based column in the normalized source, counting lines).
    splits: list[tuple[int, int, list[str]]] = dataclasses.field(default_factory=list)

    def __post_init__(self) -> None:
        lines = self.lines
        self.last_line = len(lines)
        if self.decimal_comma is None:
            self.decimal_comma = _has_decimal_point_is_comma(lines)
        # EIBRESP / EIBRESP2 exist only when the program has an EIB
        # (declared, or synthesized because it references one); every CICS
        # mock resets them only then (issue #320).
        program_words = {
            word.strip(",;()") for _, _, word in scan_words("\n".join(lines))
        }
        self.eib_resp_names = tuple(n for n in EIB_RESP_NAMES if n in program_words)
        self.sqlstate = any(_SQLSTATE_RE.search(line) for line in lines)
        # A mocked SQL / DL/I statement reports success first (SQLCODE 0,
        # DIBSTAT blank) when the program has those fields: an SQLCA
        # (INCLUDE SQLCA, or its own copy), a DIB (declared, or synthesized
        # because the program references DIBSTAT).
        self.sqlcode = bool({"SQLCA", "SQLCODE"} & program_words)
        self.dibstat = "DIBSTAT" in program_words
        # USE REAL SQL: SQLERRD(3) is written where the program has the
        # field (the generated SQLCA, or its own), and an OPEN sends its
        # cursor's DECLARE host variables.
        self.sqlerrd = bool({"SQLCA", "SQLERRD"} & program_words)
        # ... and each SQL warning flag the program has (an SQLCA has both)
        self.sqlwarn = tuple(
            name for name in ("SQLWARN0", "SQLWARN1") if {"SQLCA", name} & program_words
        )
        if any(d.real_sql for case in self.suite.test_cases for d in case.mocks):
            from lucille.mock.runtime.db2_sqlite import (
                declared_cursors,
                like_pattern_vars,
                translate_db2_sql,
            )

            declared = declared_cursors(lines)
            self.real_cursors = {
                name: translate_db2_sql(text).in_vars for name, text in declared.items()
            }
            self.real_cursor_likes = {
                name: like_pattern_vars(text) for name, text in declared.items()
            }
        # Baselines: a mocked `OPEN cursor` also records the cursor's
        # DECLARE host variables (splicer.behaviour).
        self.cursor_hosts = cursor_host_variables(lines) if self.behaviour else None
        self.open_rewinds = _open_rewind_lines(self.surface, self.registry)

    def _span_of(self, statement: Any) -> tuple[int, int]:
        return statement_span(statement, self.boundaries, self.last_line, self.lines)

    def _ended(self, start: int, end: int, replacement: list[str]) -> list[str]:
        """`replacement`, ending the sentence when the replaced span did."""
        if _span_ends_sentence(self.lines, start, end):
            return _end_sentence(replacement)
        return replacement

    def _led(self, start: int, site: BoundarySite, replacement: list[str]) -> list[str]:
        return _with_lead(self.lines, start, site, replacement, self.column_offset)

    # Pass 1 -------------------------------------------------------------

    def classify_sites(self, fallthrough_traps: frozenset[int] | set[int]) -> None:
        for site in self.surface.boundary_sites:
            if site.category is None or id(site.statement) in self.kinds:
                continue
            # A site only USE REAL FILE pass-throughs match runs as written
            # in every case: nothing to splice (so a nested one needs no
            # span).
            mocked = any(
                directive_matches_site(directive, site)
                and getattr(directive, "real_file", None) is None
                for case in self.suite.test_cases
                for directive in case.mocks
            )
            if mocked:
                self.kinds[id(site.statement)] = (site, "mock")
            elif site.category in EXEC_CATEGORIES:
                # Unmocked EXEC still has to go: cobc cannot compile it. The
                # refusal gate refuses any test case that can reach it
                # (PERFORM and GO TO edges, section PERFORMs, and
                # SEARCH/EVALUATE bodies are all modeled; DECLARATIVES and
                # ALTER refuse the whole program), so the trap only fires if
                # reachability analysis and reality disagree -- and then it
                # fails loudly.
                self.kinds[id(site.statement)] = (site, "exec")
            elif id(site.statement) in fallthrough_traps:
                self.kinds[id(site.statement)] = (site, "trap")
            # Unmocked non-EXEC sites are plain COBOL: leave them alone. (If
            # one were reachable, the refusal gate already fired.)

    def nest_sites(self) -> None:
        """A site nested in the clause body of another site that is spliced
        too (`READ ... NOT AT END CALL "X"` with both mocked) is not spliced
        in place: the enclosing splice comments its lines out. A mock of the
        enclosing statement re-runs its clause bodies from a lifted copy, and
        the nested site is spliced into that copy instead; a trap removes it
        with the rest of the statement."""
        parents = boundary_parents(self.surface)
        for key, (site, _) in self.kinds.items():
            parent = parents.get(key)
            while parent is not None and id(parent.statement) not in self.kinds:
                parent = parents.get(id(parent.statement))
            if parent is None:
                continue
            self.enclosed.add(key)
            if self.kinds[id(parent.statement)][1] == "mock":
                self.inner.setdefault(id(parent.statement), []).append(site)

    def site_span(self, site: BoundarySite) -> tuple[int, int]:
        if site.nested:
            if site.span is None:
                raise ValueError(
                    f"nested {site.label} site at line {site.line} reached "
                    f"the splicer without a validated span -- the refusal "
                    f"gate (UNSUPPORTED_NESTED_MOCK_TARGET / NESTED_EXEC) "
                    f"should have refused it"
                )
            return site.span
        if site.unspliceable_reason:
            raise ValueError(
                f"top-level {site.label} site at line {site.line} "
                f"reached the splicer although it "
                f"{site.unspliceable_reason} -- the refusal gate "
                f"(UNSUPPORTED_MOCK_TARGET_LAYOUT / UNSPLICEABLE_EXEC) "
                f"should have refused it; splicing would delete the "
                f"sibling code sharing its line"
            )
        return self._span_of(site.statement)

    def site_replacement(self, site: BoundarySite, kind: str) -> list[str]:
        """The site's replacement block, with every site nested in its
        clause bodies already spliced into the lifted copy -- but neither
        its span's clause-header lead nor a sentence period."""
        if kind == "exec":
            return build_exec_trap(site.label, site.line)
        if kind == "trap":
            return build_unmocked_trap(site.label, site.line)
        start, end = self.site_span(site)
        own = _without_lead(
            self.lines[start - 1 : end], site.span_lead, self.column_offset
        )
        lifted = self._lifted_with_children(site)
        lifted, use_before, use_after = _with_use_procedures(
            site, self.surface, lifted, self.file_status_fields or {}
        )
        replacement = (
            (site_marker_lines(site.line, self.registry) if self.site_markers else [])
            + use_before
            + self._dispatch(site, own, lifted)
            + use_after
            + self.open_rewinds.get(id(site.statement), [])
        )
        if site.sort_procedure is not None:
            # A mixed-form SORT/MERGE: the mock answers its file side, and
            # its procedure runs on the other side, as the SORT runs it.
            side, first, thru = site.sort_procedure
            perform = f"           PERFORM {first}" + (f" THRU {thru}" if thru else "")
            if side == "INPUT":
                replacement = [perform] + replacement
            else:
                replacement = replacement + [perform]
        # What the DB2 precompiler puts after the statement for every
        # `EXEC SQL WHENEVER ... GO TO` above it (issue #195).
        return replacement + [
            f"           {line}" for line in whenever_check_lines(site.whenever_checks)
        ]

    def _lifted_with_children(
        self, site: BoundarySite
    ) -> tuple[LiftedClause, ...] | None:
        """The site's lifted clause bodies, with the sites nested in them
        spliced in."""
        lifted = lift_clause_bodies(site.statement, self.lines, self.column_offset)
        for child in self.inner.get(id(site.statement), []):
            if lifted is None:
                raise ValueError(
                    f"{child.label} site at line {child.line} is nested in "
                    f"the clause body of the mocked {site.label} at line "
                    f"{site.line}, whose clause bodies cannot be lifted -- "
                    f"the refusal gate (UNLIFTABLE_CLAUSE_BODY) should have "
                    f"refused it"
                )
            lifted = _splice_into_lifted(
                lifted,
                self.site_span(child),
                self.site_replacement(child, self.kinds[id(child.statement)][1]),
                child,
            )
        return lifted

    def _dispatch(
        self,
        site: BoundarySite,
        own: list[str],
        lifted: tuple[LiftedClause, ...] | None,
    ) -> list[str]:
        return build_site_dispatch(
            site,
            self.suite,
            self.registry,
            self.file_status_fields,
            trace=self.trace,
            statement_text="\n".join(own),
            layout=self.surface.data_layout,
            # A nested site with clauses of its own reaches here only with a
            # span bounded by its own scope terminator (#258), so its bodies
            # lift exactly like a top-level site's.
            lifted_clauses=lifted,
            sqlstate=self.sqlstate,
            sqlcode=self.sqlcode,
            dibstat=self.dibstat,
            passthrough=(_statement_lines(own, 1, len(own)) if site.opt_in else None),
            eib_resp_names=self.eib_resp_names,
            real_statement=_statement_lines(own, 1, len(own)),
            behaviour=self.behaviour,
            cursor_hosts=self.cursor_hosts,
            sqlerrd=self.sqlerrd,
            real_cursors=self.real_cursors,
            sqlwarn=self.sqlwarn,
            real_cursor_likes=self.real_cursor_likes,
            decimal_comma=bool(self.decimal_comma),
        )

    def splice_sites(self, cics_terminators: dict[int, TerminatorPlan]) -> None:
        for key, (site, kind) in self.kinds.items():
            if key in self.enclosed:
                continue
            start, end = self.site_span(site)
            replacement = self.site_replacement(site, kind)
            cics_plan = cics_terminators.get(key)
            if cics_plan is not None:
                prefix, suffix = build_cics_terminator_exit(
                    cics_plan.exit_kind, cics_plan.resp_field
                )
                replacement = prefix + replacement + suffix
            replacement = self._led(start, site, replacement)
            # If the replaced statement carried its sentence's terminating
            # period (i.e. it was the last statement of the sentence /
            # paragraph), the replacement block must terminate the sentence
            # too -- otherwise the unterminated sentence runs into the next
            # paragraph header and cobc rejects it.
            self.spans.append((start, end, self._ended(start, end, replacement)))

    def splice_whenever(self) -> None:
        """`EXEC SQL WHENEVER` declarations (issue #195): their effect is
        the checks appended to each SQL dispatch; the statement itself has
        no runtime behavior, and cobc cannot compile it. check_nested_exec
        refuses one with no safe span before any splicing."""
        for site in self.surface.whenever_sites:
            if site.nested:
                if site.span is None:
                    raise ValueError(
                        f"nested EXEC SQL WHENEVER at line {site.line} reached "
                        f"the splicer without a validated span -- the refusal "
                        f"gate (NESTED_EXEC) should have refused it"
                    )
                start, end = site.span
            else:
                if site.unspliceable_reason:
                    raise ValueError(
                        f"EXEC SQL WHENEVER at line {site.line} reached the "
                        f"splicer although it {site.unspliceable_reason} -- the "
                        f"refusal gate (UNSPLICEABLE_EXEC) should have refused it"
                    )
                start, end = self._span_of(site.statement)
            replacement = self._ended(start, end, ["           CONTINUE"])
            self.spans.append((start, end, self._led(start, site, replacement)))

    def splice_answered(self) -> None:
        """STOP <literal> (waits for the operator) and a screen DISPLAY
        (would switch GnuCOBOL to screen mode): under a test the console
        answers at once, CONTINUE. One nested in an IF / EVALUATE / inline
        PERFORM is spliced through its validated span (issue #422); one
        nested in another boundary's clause body, or with no safe span, is
        refused by the gate when a case reaches it, and left as written
        otherwise."""
        for site in self.surface.boundary_sites:
            if not is_answered_site(site):
                continue
            if site.nested:
                assert site.span is not None  # is_answered_site
                start, end = site.span
            else:
                start, end = self._span_of(site.statement)
            replacement = self._ended(start, end, ["           CONTINUE"])
            self.spans.append((start, end, self._led(start, site, replacement)))

    def splice_terminators(self, terminator_plans: Sequence[TerminatorPlan]) -> None:
        """Terminator neutralization: replace the STOP RUN/GOBACK
        statement's own span, exactly like any other boundary replacement."""
        seen_terminator_ids: set[int] = set()
        for plan in terminator_plans:
            site = plan.site
            if plan.is_cics or id(site.statement) in seen_terminator_ids:
                continue
            seen_terminator_ids.add(id(site.statement))
            replacement = build_terminator_neutralization(
                plan.exit_kind, plan.return_code
            )
            start, end = self._terminator_span(site)
            replacement = self._ended(start, end, replacement)
            self.spans.append((start, end, self._led(start, site, replacement)))

    def _terminator_span(self, site: BoundarySite) -> tuple[int, int]:
        if site.nested:
            if site.span is None:
                raise ValueError(
                    f"nested {site.label} site at line {site.line} reached "
                    f"the splicer without a validated span -- "
                    f"check_terminator_layout (UNSUPPORTED_TERMINATOR_LAYOUT) "
                    f"should have refused it"
                )
            return site.span
        if site.unspliceable_reason:
            raise ValueError(
                f"top-level {site.label} site at line {site.line} "
                f"reached the splicer although it "
                f"{site.unspliceable_reason} -- "
                f"check_terminator_layout (UNSUPPORTED_TERMINATOR_LAYOUT) "
                f"should have refused it"
            )
        return self._span_of(site.statement)

    def splice_gotos(self, goto_exit_plans: Sequence[GotoExitPlan]) -> None:
        """GO-TO-to-EXIT-PARAGRAPH splices
        (design/mock/2026-08-17-goto-exit-paragraph-simplification-design.md,
        STATUS: not yet verified against real GnuCOBOL): replace the GO TO
        statement's own span. `plan.span` is precomputed by
        find_goto_exit_plans -- a top-level GO TO's span via statement_span,
        a nested one's (inside an IF/EVALUATE branch) via
        nested_statement_span -- and must be used as-is here, NOT recomputed
        with statement_span directly: statement_span alone does not know
        about block words like END-IF and can silently swallow one when the
        GO TO is nested (see nested_statement_span's docstring)."""
        seen_goto_ids: set[int] = set()
        for goto_plan in goto_exit_plans:
            if id(goto_plan.statement) in seen_goto_ids:
                continue
            seen_goto_ids.add(id(goto_plan.statement))
            if goto_plan.span is None:
                raise ValueError(
                    f"GO TO in paragraph '{goto_plan.paragraph_name}' reached "
                    f"the splicer without a precomputed span -- "
                    f"find_goto_exit_plans should never return a plan with "
                    f"span=None"
                )
            start, end = goto_plan.span
            replacement = build_goto_exit_replacement(goto_plan.exit_kind)
            self.spans.append((start, end, self._ended(start, end, replacement)))

    def splice_flows(self, flow_plans: Sequence[FlowMockPlan]) -> None:
        """Flow-mock header splices (MOCK PARAGRAPH/SECTION): replace ONLY
        the header line with header + EVALUATE dispatch + relocated real
        header. The original body lines never move, so every span computed
        before (a boundary dispatch or terminator inside that body) stays
        valid -- bottom-up application shifts already-applied replacements
        down as one block when this lower-line splice grows the file.
        Deliberately OUTSIDE the trailing-period propagation the other
        replacements get: the header line always ends with "." and the
        replacement is already sentence-complete (its own EVALUATE period
        plus the new header's) -- propagating would emit a doubled period
        after the real header."""
        for flow_plan in flow_plans:
            self.spans.append(
                (
                    flow_plan.header_line,
                    flow_plan.header_line,
                    build_flow_dispatch(
                        flow_plan, self.suite, self.registry, trace=self.trace
                    ),
                )
            )

    def insert_probes(self, probe_plans: Sequence[FlowProbePlan]) -> None:
        for probe in probe_plans:
            counting = [
                f"           {line}"
                for line in self.registry.count_lines(probe.category, probe.key)
            ]
            if probe.sentence:
                # After a header: a sentence of its own. In front of an arm's
                # first statement it is one more statement of the arm
                # instead.
                counting[-1] += "."
            if probe.split_column is not None:
                # The arm's first statement shares its line with the ELSE /
                # WHEN / IF before it: split there, once every other splice
                # is known (`_apply_splits`).
                self.splits.append((probe.insert_after, probe.split_column, counting))
                continue
            self.insertions.append((probe.insert_after, counting))

    def _apply_splits(self) -> None:
        """Put each split probe's counting lines between the code that opens
        its line and the arm's first statement: the line is replaced by
        [code before, counting..., the rest at its own column]. A site
        spliced from that line already keeps the code before it on a line
        of its own (`BoundarySite.span_lead`), so there the counting goes
        right after that lead line. Several probes on one line (`ELSE IF A
        = 1 MOVE ...`) split it right to left. Runs after `extend_loops`, so
        a loop condition it rewrote on the line is kept."""
        by_line: dict[int, list[tuple[int, list[str]]]] = {}
        for line, column, counting in getattr(self, "splits", ()):
            by_line.setdefault(line, []).append((column, counting))
        for line, entries in by_line.items():
            index = next(
                (i for i, (start, _, _) in enumerate(self.spans) if start == line),
                None,
            )
            if index is None:
                start, end, replacement = line, line, [self.lines[line - 1]]
            else:
                start, end, replacement = self.spans[index]
            original = self.lines[line - 1]
            for column, counting in sorted(entries, key=lambda e: -e[0]):
                width = self.column_offset + column
                head = replacement[0]
                if head[:width].rstrip() != original[:width].rstrip():
                    raise ValueError(
                        f"branch probe on line {line}: the splice of that line "
                        f"no longer starts with the code before column "
                        f"{column + 1} -- check_flow_probes should have "
                        f"refused it"
                    )
                rest = head[width:]
                replacement = [
                    head[:width].rstrip(),
                    *counting,
                    *([" " * width + rest] if rest.strip() else []),
                    *replacement[1:],
                ]
            if index is None:
                self.spans.append((start, end, replacement))
            else:
                self.spans[index] = (start, end, replacement)

    def _chain_span(self, plan: TerminatorPlan, perform: Any) -> tuple[int, int]:
        # A PERFORM nested in an IF/EVALUATE branch or inline PERFORM body
        # has a precomputed nested span (issue #337): statement_span would
        # end at the next TOP-LEVEL statement, past the enclosing
        # END-IF/END-PERFORM.
        nested_span = plan.chain_spans.get(id(perform))
        if nested_span is not None:
            return nested_span
        return self._span_of(perform)

    def insert_chain_checks(self, terminator_plans: Sequence[TerminatorPlan]) -> None:
        """Chain-check insertion: every intermediate PERFORM statement
        across every plan, deduped by identity (several plans can share the
        same PERFORM edge -- e.g. two terminators reached through one common
        wrapper paragraph). Represented as insert-only operations and merged
        with `spans` into ONE combined, position-sorted bottom-up pass (see
        `apply`) -- a separate second pass is unsafe."""
        seen_perform_ids: set[int] = set()
        for plan in terminator_plans:
            for perform in plan.chain_performs:
                if id(perform) in seen_perform_ids:
                    continue
                seen_perform_ids.add(id(perform))
                start, end = self._chain_span(plan, perform)
                chain_check = build_chain_check(
                    plan.chain_exit_kinds.get(id(perform), "PARAGRAPH")
                )
                # If the PERFORM this follows ended its own sentence with a
                # period, the inserted IF/END-IF block is itself a brand-new,
                # unterminated sentence -- give it its own closing period, or
                # an unterminated END-IF runs straight into the next
                # paragraph/SECTION header and cobc rejects it. Unlike the
                # `spans` (replace) path, `insert_lines_after` never touches
                # the original PERFORM line, so there's no period to "move"
                # here -- the PERFORM's own sentence is already correctly
                # terminated; only the newly-inserted block needs one of its
                # own.
                self.insertions.append((end, self._ended(start, end, chain_check)))

    def extend_loops(self, terminator_plans: Sequence[TerminatorPlan]) -> None:
        """Loop PERFORMs on a chain get their UNTIL extended in place: the
        line count does not change, so every span and insertion point
        collected before stays valid."""
        seen_loop_ids: set[int] = set()
        for plan in terminator_plans:
            for perform in plan.loop_performs:
                if id(perform) in seen_loop_ids:
                    continue
                seen_loop_ids.add(id(perform))
                start, end = self._chain_span(plan, perform)
                self.lines = prefix_loop_conditions(self.lines, start, end)

    def _validate_ops(self) -> None:
        """Guard against inverted spans, overlapping replacement spans, and
        insertions that land strictly inside a replacement span."""
        bounds: list[tuple[int, int]] = []
        for start, end, _ in self.spans:
            if start > end:
                raise ValueError(f"invalid splice span [{start}, {end}]")
            bounds.append((start, end))
        bounds.sort()
        for index in range(1, len(bounds)):
            prev_start, prev_end = bounds[index - 1]
            cur_start, cur_end = bounds[index]
            if cur_start <= prev_end:
                raise ValueError(
                    f"overlapping splice spans: [{prev_start}, {prev_end}] "
                    f"and [{cur_start}, {cur_end}]"
                )
        for line_number, _ in self.insertions:
            for start, end in bounds:
                if start <= line_number < end:
                    raise ValueError(
                        f"splice insertion at line {line_number} falls inside "
                        f"replacement span [{start}, {end}]"
                    )

    def apply_with_origins(self) -> tuple[list[str], list[int | None]]:
        """Every replace and insert, in ONE position-sorted bottom-up pass,
        returning `(spliced_lines, origins)` where `origins[i]` is the 1-based
        normalized source line number that `spliced_lines[i]` represents (or
        None for purely synthesized insertions)."""
        self._apply_splits()
        self.splits = []  # applied: a second apply must not split again
        self._validate_ops()
        lines = self.lines
        origins: list[int | None] = list(range(1, len(lines) + 1))
        ops: list[tuple[int, str, int, int, list[str]]] = [
            (end, "replace", start, end, replacement)
            for start, end, replacement in self.spans
        ] + [
            (line_number, "insert", line_number, line_number, new_lines)
            for line_number, new_lines in self.insertions
        ]
        # Tie-break on the same line: apply "insert" BEFORE "replace" in the
        # bottom-up pass so post-line insertions land AFTER the replacement
        # body, never between the commented-out original and its replacement.
        for _, (_, kind, start, end, replacement) in sorted(
            enumerate(ops),
            key=lambda item: (
                item[1][0],
                1 if item[1][1] == "insert" else 0,
                item[0],
            ),
            reverse=True,
        ):
            if kind == "replace":
                lines = comment_and_replace(lines, start, end, replacement)
                origins = origins[:end] + [start] * len(replacement) + origins[end:]
            else:
                lines = insert_lines_after(lines, start, replacement)
                origins = origins[:start] + [None] * len(replacement) + origins[start:]
        return lines, origins

    def apply(self) -> list[str]:
        """Every replace and insert, in ONE position-sorted bottom-up pass."""
        return self.apply_with_origins()[0]


def splice_program_with_origins(
    lines: list[str],
    boundaries: list[int],
    surface: MockSurface,
    suite: MockTestSuite,
    registry: TallyRegistry,
    terminator_plans: Sequence[TerminatorPlan] = (),
    flow_plans: Sequence[FlowMockPlan] = (),
    file_status_fields: dict[str, str] | None = None,
    trace: bool = False,
    goto_exit_plans: Sequence[GotoExitPlan] = (),
    column_offset: int = 0,
    fallthrough_traps: frozenset[int] | set[int] = frozenset(),
    behaviour: bool = False,
    site_markers: bool = False,
    probe_plans: Sequence[FlowProbePlan] = (),
    decimal_comma: bool | None = None,
) -> tuple[list[str], list[int | None]]:
    """Like `splice_program`, also returning the exact 1-based normalized
    source line origin (`int | None`) for every emitted line."""
    splice = _Splice(
        rewrite_foreign_record_keys(lines, surface),
        boundaries,
        surface,
        suite,
        registry,
        file_status_fields,
        trace,
        column_offset,
        behaviour,
        site_markers,
        decimal_comma=decimal_comma,
    )
    splice.classify_sites(fallthrough_traps)
    splice.nest_sites()
    # EXEC CICS RETURN/XCTL/ABEND plans (issue #215): the site keeps its
    # ordinary dispatch, wrapped with the early exit.
    splice.splice_sites(
        {id(plan.site.statement): plan for plan in terminator_plans if plan.is_cics}
    )
    splice.splice_whenever()
    splice.splice_answered()
    splice.splice_terminators(terminator_plans)
    splice.splice_gotos(goto_exit_plans)
    splice.splice_flows(flow_plans)
    splice.insert_probes(probe_plans)
    splice.insert_chain_checks(terminator_plans)
    splice.extend_loops(terminator_plans)
    return splice.apply_with_origins()


def splice_program(
    lines: list[str],
    boundaries: list[int],
    surface: MockSurface,
    suite: MockTestSuite,
    registry: TallyRegistry,
    terminator_plans: Sequence[TerminatorPlan] = (),
    flow_plans: Sequence[FlowMockPlan] = (),
    file_status_fields: dict[str, str] | None = None,
    trace: bool = False,
    goto_exit_plans: Sequence[GotoExitPlan] = (),
    column_offset: int = 0,
    fallthrough_traps: frozenset[int] | set[int] = frozenset(),
    behaviour: bool = False,
    site_markers: bool = False,
    probe_plans: Sequence[FlowProbePlan] = (),
    decimal_comma: bool | None = None,
) -> list[str]:
    """`probe_plans` (`analysis.flow_probes`): a VERIFY on a PARAGRAPH /
    SECTION the case does not mock counts the real one's entries, through
    one counting sentence inserted after its header.

    `site_markers` (`run --boundary-coverage`): every mocked boundary
    site prints its SITE marker the first time a case reaches it
    (`naming.site_marker_lines`), before anything else it runs.

    `fallthrough_traps` (`StaticCheckResult.fallthrough_traps`, issue
    #351): ids of unmocked boundary statements a case reaches only by GO
    TO fall-through. Each is replaced by `build_unmocked_trap` instead of
    being left to run for real.

    `column_offset` is how many columns every line of `lines` has been
    shifted right of the normalized source the AST's columns index --
    `export` splices lines with the 7-column sequence area restored
    (issue #325); the only column-sensitive step, the clause-body lift,
    needs it.

    A SELECT whose RECORD KEY is declared outside the file's FD record
    (CardDemo's CBEXPORT) is made compilable first
    (`splicer.file_keys`): the file is mocked, so its key is never used."""
    spliced, _ = splice_program_with_origins(
        lines,
        boundaries,
        surface,
        suite,
        registry,
        terminator_plans=terminator_plans,
        flow_plans=flow_plans,
        file_status_fields=file_status_fields,
        trace=trace,
        goto_exit_plans=goto_exit_plans,
        column_offset=column_offset,
        fallthrough_traps=fallthrough_traps,
        behaviour=behaviour,
        site_markers=site_markers,
        probe_plans=probe_plans,
        decimal_comma=decimal_comma,
    )
    return spliced


#: The file statements a USE AFTER EXCEPTION procedure follows.
_USE_CATEGORIES = frozenset(
    {
        MockCategory.OPEN,
        MockCategory.CLOSE,
        MockCategory.READ,
        MockCategory.WRITE,
        MockCategory.REWRITE,
        MockCategory.DELETE,
        MockCategory.START,
        MockCategory.UNLOCK,
    }
)


def _with_use_procedures(
    site: BoundarySite,
    surface: MockSurface,
    lifted: tuple[LiftedClause, ...] | None,
    file_status_fields: dict[str, str],
) -> tuple[tuple[LiftedClause, ...] | None, list[str], list[str]]:
    """What a mocked file statement adds for the program's USE AFTER
    EXCEPTION procedures (`analysis.declaratives`): (its lifted clauses
    with one more that PERFORMs the applicable USE section on an exception
    outcome, lines to put before the dispatch, lines to put after it).

    The added clause comes last in the clause `EVALUATE TRUE`, so an AT
    END / INVALID KEY phrase of the statement handles its own condition
    first, as at run time. An OPEN records each file's open mode first
    (`UseProcedures.mode_field`). A statement naming several files (`OPEN
    INPUT A OUTPUT B`, `CLOSE A B`) checks each file's own FILE STATUS
    field after the dispatch instead: one outcome cannot speak for both."""
    uses = surface.use_procedures
    if uses is None:
        return lifted, [], []
    if uses.declarative_statement_ids:
        if id(site.statement) in uses.declarative_statement_ids:
            return lifted, [], []
    elif site.paragraph_name and site.paragraph_name in uses.declarative_names:
        return lifted, [], []
    if site.category is MockCategory.GENERATE:
        before = [
            f"           {line}"
            for key in site.keys
            for line in uses.reporting_perform_lines(key)
        ]
        return lifted, before, []
    if site.category not in _USE_CATEGORIES:
        return lifted, [], []
    files = list(dict.fromkeys(uses.file_of(key) for key in site.keys))
    modes = site.open_modes or {}
    before = [
        f'           MOVE "{MODE_CODES[modes[name]]}" TO {mode_field}'
        for name in files
        if (mode_field := uses.mode_field(name)) is not None
        and modes.get(name) in MODE_CODES
    ]
    after: list[str] = []
    if len(files) == 1:
        body = uses.perform_lines(files[0], modes.get(files[0]))
        if body:
            lifted = (
                *(lifted or ()),
                LiftedClause("use_procedure", USE_GUARD, tuple(body)),
            )
        return lifted, before, after
    for name in files:
        status = file_status_fields.get(name)
        body = uses.perform_lines(name, modes.get(name))
        if status and body:
            after.append(
                f'           IF {status} NOT = SPACES AND {status}(1:1) NOT = "0"'
            )
            after.extend(f"               {line}" for line in body)
            after.append("           END-IF")
    return lifted, before, after


def _with_lead(
    lines: list[str],
    start: int,
    site: BoundarySite,
    replacement: list[str],
    column_offset: int,
) -> list[str]:
    """`replacement` behind the code the site's span opens with
    (`BoundarySite.span_lead`): a clause header (`AT END CALL "X"`) or, at
    the top level, statements that close their sentence (`PERFORM A.
    CLOSE F.`). That code stays as written, on a line of its own."""
    if not site.span_lead:
        return replacement
    lead_width = column_offset + len(site.span_lead)
    return [lines[start - 1][:lead_width].rstrip(), *replacement]


def _statement_lines(lines: list[str], start: int, end: int) -> list[str]:
    """The statement on `lines[start - 1 : end]`, one entry per source line
    with its indentation and any sentence-ending period dropped -- the real
    statement an opt-in site's dispatch runs for cases that do not mock it
    (`build_site_dispatch`'s `passthrough`). The period goes because the
    replacement block gets its own when the span ended the sentence."""
    text = [line.strip() for line in lines[start - 1 : end] if line.strip()]
    if text and text[-1].endswith("."):
        text[-1] = text[-1][:-1].rstrip()
    return [line for line in text if line]


def _without_lead(
    span_lines: list[str], lead: str | None, column_offset: int = 0
) -> list[str]:
    """`span_lines` with the clause header a span opens with
    (`BoundarySite.span_lead`, measured on the normalized source, which
    `span_lines` sits `column_offset` columns right of) blanked out of its
    first line."""
    if not lead or not span_lines:
        return list(span_lines)
    width = column_offset + len(lead)
    return [" " * width + span_lines[0][width:], *span_lines[1:]]


def _splice_into_lifted(
    lifted: tuple[LiftedClause, ...],
    span: tuple[int, int],
    replacement: list[str],
    site: BoundarySite,
) -> tuple[LiftedClause, ...]:
    """`lifted` with the lines of `span` -- a site nested in one of its
    clause bodies -- replaced by `replacement` in the body that holds them.
    The span was validated against the source (`annotate_nested_sites`):
    it opens with the site's own line, ends before the next statement,
    clause header or scope word, and the lift copied those lines verbatim
    (`LiftedClause.source_line_numbers`), less the clause header and any
    sentence period, which stay the enclosing statement's."""
    start, end = span
    result = list(lifted)
    for index, clause in enumerate(lifted):
        numbers = clause.source_line_numbers
        if start not in numbers:
            continue
        keep = [k for k, number in enumerate(numbers) if not start <= number <= end]
        first = numbers.index(start)
        before = [k for k in keep if k < first]
        after = [k for k in keep if k > first]
        result[index] = dataclasses.replace(
            clause,
            source_lines=(
                *(clause.source_lines[k] for k in before),
                *replacement,
                *(clause.source_lines[k] for k in after),
            ),
            source_line_numbers=(
                *(numbers[k] for k in before),
                *(0 for _ in replacement),
                *(numbers[k] for k in after),
            ),
        )
        return tuple(result)
    raise ValueError(
        f"{site.label} site at line {site.line} is nested in a clause body "
        f"the lift did not copy its line {start} from"
    )
