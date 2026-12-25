"""Probes: VERIFYs that count real program flow instead of a mock's calls.

A `VERIFY` normally counts the calls a `MOCK` answers. Two forms count the
program's own flow instead, with the code running as written:

* `VERIFY PARAGRAPH|SECTION X WAS PERFORMED ...` in a test case that does
  not mock X counts every entry into X -- a PERFORM, a fall-through, a GO TO
  -- through one counting sentence the splice puts right after its header;
* `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>" WAS TAKEN ...` counts entries
  into one IF / EVALUATE arm (THEN, ELSE, WHEN_<n>, WHEN_OTHER: the arm keys
  lu cobol names branch scenarios by) through one counting statement put
  just before the arm's first statement.

That is what a generated branch scenario asserts to prove it reached the
arm it is named for (design/mock/2026-09-04-scenario-branch-verification.md).

Refused, so a probe never splices where it cannot be sound:

* a name the PROCEDURE DIVISION does not declare, or declares twice; a
  branch whose paragraph, statement or arm is not there
  (UNRESOLVED_PROBE_TARGET). A key whose line no longer holds a branch,
  after an edit above it, still resolves when its paragraph has exactly
  one IF (for THEN / ELSE) or EVALUATE (for WHEN arms): `_moved_branch`;
* a header that does not own its line, `P1. MOVE ...` (PROBE_HEADER_LAYOUT):
  the count goes on a line of its own; an arm whose first statement shares
  its line with the IF / ELSE / WHEN before it (`ELSE MOVE 1 TO X`) is
  counted by splitting that line in two, unless another statement (not an
  IF / EVALUATE) comes before it on the line;
* an arm with no statement -- an IF without ELSE, a WHEN that falls into the
  next (PROBE_HEADER_LAYOUT): there is nothing to put the count before;
* a PARAGRAPH / SECTION some case mocks (PROBE_ON_MOCKED_TARGET): the flow
  mock replaces the very header line the probe follows;
* a PARAGRAPH the program ALTERs (PROBE_ON_ALTERED_PARAGRAPH): an alterable
  paragraph must be one GO TO sentence, so a counting sentence after its
  header makes every ALTER of it fail to compile (#494);
* a branch inside a clause body (READ ... NOT AT END, ON SIZE ERROR, ...)
  of a statement the suite mocks (PROBE_IN_MOCKED_CLAUSE): the mock runs
  that body from a lifted copy of its text, so a count put in the original
  would be commented out with the rest of the statement.

A branch inside a clause body of a statement that runs as written is
found and counted like any other.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from lucille.cobol.ast import EvaluateStatement, IfStatement, PerformStatement
from lucille.mock.analysis._program_walk import _nested_statement_lists
from lucille.mock.analysis.alter import alterations
from lucille.mock.analysis.flow_mocks import _header_line_problem, _refusal
from lucille.mock.analysis.flow_targets import bare_name, section_name_hint
from lucille.mock.analysis.mock_surface import _all_paragraphs
from lucille.mock.model import (
    FLOW_CATEGORIES,
    PROBE_CATEGORIES,
    MockCategory,
    MockTestSuite,
)


@dataclass(frozen=True)
class FlowProbePlan:
    """Count every entry into (category, key): insert the counting lines
    after line `insert_after`, as a sentence of their own (`sentence`, after
    a paragraph / section header) or as one more statement of an arm."""

    category: MockCategory
    key: str
    insert_after: int
    sentence: bool = True
    #: An arm whose first statement shares its line with the IF / ELSE /
    #: WHEN before it (`ELSE MOVE 1 TO X`): the count goes between the two,
    #: so line `insert_after` is split at this 0-based column (where the
    #: statement starts, in the normalized source) instead.
    split_column: int | None = None


def probe_keys(suite: MockTestSuite) -> list[tuple[MockCategory, str]]:
    """Every probe some test case VERIFYs, in first-appearance order."""
    keys: list[tuple[MockCategory, str]] = []
    for case in suite.test_cases:
        for key in case_probe_keys(case):
            if key not in keys:
                keys.append(key)
    return keys


def case_probe_keys(case: Any) -> list[tuple[MockCategory, str]]:
    """The probes one test case VERIFYs: every BRANCH, and every PARAGRAPH /
    SECTION it does not mock."""
    mocked = {(m.category, m.key) for m in case.mocks}
    return list(
        dict.fromkeys(
            key
            for verification in case.verifications
            for key in verification.keys()
            if key[0] in PROBE_CATEGORIES and key not in mocked
        )
    )


# --- branch arms -----------------------------------------------------------

_BRANCH_KEY_RE = re.compile(
    r"^(?P<para>[A-Z0-9][A-Z0-9-]*)@(?P<line>\d+)(?::(?P<col>\d+))?"
    r"/(?P<arm>THEN|ELSE|WHEN_OTHER|WHEN_\d+)$"
)


def walk_statements(statements: Any) -> Any:
    """Every statement of `statements`, nested ones included: IF / EVALUATE
    arms, inline PERFORM bodies and every clause body (AT END / NOT AT END,
    INVALID KEY, ON SIZE ERROR, ON EXCEPTION, SEARCH WHEN, ...)."""
    for statement, _owners in _walk_with_owners(statements or (), ()):
        yield statement


def _walk_with_owners(statements: Any, owners: tuple[Any, ...]) -> Any:
    """(statement, the statements whose clause body holds it), for every
    statement nested in `statements`. IF / EVALUATE arms and inline PERFORM
    bodies are not clause bodies: their statement is not an owner."""
    for statement in statements:
        yield statement, owners
        plain = isinstance(statement, IfStatement | EvaluateStatement) or (
            isinstance(statement, PerformStatement)
        )
        inner = owners if plain else (*owners, statement)
        for nested in _nested_statement_lists(statement):
            yield from _walk_with_owners(nested, inner)


def arm_statements(branch: Any, arm: str) -> list[Any] | None:
    """The statements of one arm of an IF / EVALUATE: THEN, ELSE, WHEN_<n>
    (the nth group of stacked WHENs) or WHEN_OTHER; None when the statement
    has no such arm."""
    if isinstance(branch, IfStatement):
        if arm == "THEN":
            return list(branch.then_statements or [])
        if arm == "ELSE":
            return list(branch.else_statements or [])
        return None
    if isinstance(branch, EvaluateStatement):
        if arm == "WHEN_OTHER":
            other = branch.default_when
            return list(other.statements or []) if other is not None else None
        if arm.startswith("WHEN_"):
            groups = branch.when_groups()
            index = int(arm.removeprefix("WHEN_")) - 1
            if 0 <= index < len(groups):
                return list(groups[index][-1].statements or [])
    return None


def find_arm(program: Any, key: str) -> tuple[list[Any] | None, str | None]:
    """(the arm's statements, None) for a branch key, or (None, why not)."""
    statements, _owners, problem = find_arm_with_owners(program, key)
    return statements, problem


def _branch_paragraphs(procedure: Any, para: str, line: int) -> list[Any]:
    """The paragraphs a branch key's `para` can mean. A branch key spells
    the paragraph's own name; a paragraph whose name two SECTIONs share is
    keyed `X OF S` (`qualify_shared_paragraphs`), and the one holding an IF
    / EVALUATE on the key's line is the one meant."""
    owners = [
        p
        for p in _all_paragraphs(procedure)
        if bare_name(p.paragraph_name.strip(".").upper()) == para
    ]
    if len(owners) > 1:
        holding = [
            p
            for p in owners
            if any(
                isinstance(statement, IfStatement | EvaluateStatement)
                and statement.location.line == line
                for statement in walk_statements(p.statements)
            )
        ]
        owners = holding or owners
    return owners


def branch_paragraph(program: Any, key: str) -> str | None:
    """The name (as lu mock keys it, `X OF S` for a shared one) of the
    paragraph a branch key's IF / EVALUATE is in, or None."""
    m = _BRANCH_KEY_RE.match(key)
    procedure = program.get_division("PROCEDURE") if program is not None else None
    if m is None or procedure is None:
        return None
    owners = _branch_paragraphs(procedure, m.group("para"), int(m.group("line")))
    if len(owners) != 1:
        return None
    return str(owners[0].paragraph_name).strip(".").upper()


def find_arm_with_owners(
    program: Any, key: str
) -> tuple[list[Any] | None, tuple[Any, ...], str | None]:
    """`find_arm`, plus the statements whose clause body holds the branch
    (outermost first; empty for a branch outside any clause body)."""
    m = _BRANCH_KEY_RE.match(key)
    if m is None:
        return None, (), f"'{key}' is not a branch key"
    procedure = program.get_division("PROCEDURE") if program is not None else None
    if procedure is None:
        return None, (), "the program has no PROCEDURE DIVISION"
    owners = _branch_paragraphs(procedure, m.group("para"), int(m.group("line")))
    if len(owners) != 1:
        return (
            None,
            (),
            (
                f"no paragraph named '{m.group('para')}'"
                if not owners
                else f"paragraph '{m.group('para')}' is declared {len(owners)} times"
            ),
        )
    line = int(m.group("line"))
    column = int(m.group("col")) if m.group("col") else None
    in_paragraph = [
        (statement, clause_owners)
        for statement, clause_owners in _walk_with_owners(owners[0].statements, ())
        if isinstance(statement, (IfStatement, EvaluateStatement))
    ]
    branches = [
        (statement, clause_owners)
        for statement, clause_owners in in_paragraph
        if statement.location.line == line
        and (column is None or statement.location.column == column)
    ]
    if not branches:
        branches = _moved_branch(in_paragraph, m.group("arm"))
    if len(branches) != 1:
        return (
            None,
            (),
            (
                f"no IF or EVALUATE at line {line} of '{m.group('para')}'"
                if not branches
                else f"{len(branches)} IF / EVALUATE statements at line {line} -- "
                "give the column too (@<line>:<column>)"
            ),
        )
    branch, clause_owners = branches[0]
    statements = arm_statements(branch, m.group("arm"))
    if statements is None:
        return (
            None,
            (),
            (
                f"the {type(branch).__name__.removesuffix('Statement').upper()} "
                f"at line {line} has no {m.group('arm')} arm"
            ),
        )
    return statements, clause_owners, None


def _moved_branch(in_paragraph: list[Any], arm: str) -> list[Any]:
    """The branch a key names when nothing sits at its line any more: the
    paragraph's only statement of the kind the arm belongs to (IF for
    THEN / ELSE, EVALUATE for WHEN_<n> / WHEN_OTHER), or nothing.

    A key spells the line the branch had when the suite was written, so an
    edit that adds or removes lines above it (splitting a paragraph out for
    one caller, say) used to fail every VERIFY BRANCH below the edit with
    "no IF or EVALUATE at line N" although the branch, its arm and what it
    does are unchanged. The paragraph name stays exact; only a paragraph
    with one such statement is re-resolved, so a key never moves to a
    different branch of a paragraph that has several."""
    kind = IfStatement if arm in ("THEN", "ELSE") else EvaluateStatement
    found = [pair for pair in in_paragraph if isinstance(pair[0], kind)]
    return found if len(found) == 1 else []


def boundary_clause_owner(
    program: Any, key: str, mocked: Any = None, surface: Any = None
) -> Any:
    """The outermost statement whose clause body holds the branch and that
    is a boundary site -- mocked by `mocked(site)` when given, any boundary
    site otherwise -- or None. `surface`: the program's `MockSurface`, when
    the caller has it."""
    _statements, clause_owners, problem = find_arm_with_owners(program, key)
    if problem is not None or not clause_owners:
        return None
    if surface is None:
        from lucille.mock.analysis.mock_surface import analyze

        surface = analyze(program)
    sites = {
        id(site.statement): site
        for site in surface.boundary_sites
        if site.category is not None
    }
    for owner in clause_owners:
        site = sites.get(id(owner))
        if site is not None and (mocked is None or mocked(site)):
            return owner
    return None


def _suite_mocks(suite: MockTestSuite) -> Any:
    """`mocked(site)` for `boundary_clause_owner`: some case's MOCK matches
    the site (a USE REAL FILE pass-through runs as written)."""
    from lucille.mock.analysis.refusal._gates import directive_matches_site

    def mocked(site: Any) -> bool:
        return any(
            directive_matches_site(directive, site)
            and getattr(directive, "real_file", None) is None
            for case in suite.test_cases
            for directive in case.mocks
        )

    return mocked


def arm_insert_problem(
    lines: list[str], statements: list[Any], program: Any = None
) -> tuple[int | None, str | None]:
    """(the line after which a count goes in front of the arm, None), or
    (None, why it cannot). For an arm whose first statement shares its
    line, the line itself (`arm_insert_point` says where to split it)."""
    after, _column, problem = arm_insert_point(lines, statements, program)
    return after, problem


def arm_insert_point(
    lines: list[str], statements: list[Any], program: Any = None
) -> tuple[int | None, int | None, str | None]:
    """(line, split column, None) for where a count goes in front of an
    arm, or (None, None, why it cannot).

    The count goes on a line of its own before the arm's first statement:
    after the line before it when the statement starts its line (split
    column None), or between the code before it and the statement when the
    two share a line (`ELSE MOVE 1 TO X`, `WHEN "B" PERFORM P`): the line
    is split there. Only when nothing before it on that line is a statement
    other than an IF / EVALUATE (`ELSE IF A = 1 MOVE ...` is fine; `MOVE 1
    TO Y ELSE MOVE 2 TO X` is not: the MOVE in front may itself be spliced,
    and a splice replaces whole lines). `program` is what that is checked
    against; without it a shared line is refused."""
    if not statements:
        return None, None, "the arm has no statement to put the count in front of"
    first = statements[0]
    line, column = first.location.line, first.location.column
    if not (1 <= line <= len(lines)):
        return None, None, f"its first statement's line {line} is outside the source"
    if not lines[line - 1][: max(column - 1, 0)].strip():
        return line - 1, None, None
    shared = (
        f"its first statement shares line {line} with the code before it "
        f"({lines[line - 1].strip()!r})"
    )
    if program is None:
        return None, None, f"{shared} -- put it on a line of its own"
    before = _statements_before(program, line, column)
    if before:
        return (
            None,
            None,
            (
                f"{shared}, which holds the {before} before it -- put the arm's "
                f"first statement on a line of its own"
            ),
        )
    return line, column - 1, None


def _statements_before(program: Any, line: int, column: int) -> str | None:
    """The verb of a statement other than an IF / EVALUATE starting on
    `line` before `column`, or None."""
    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return None
    for paragraph in _all_paragraphs(procedure):
        for statement in walk_statements(paragraph.statements):
            location = getattr(statement, "location", None)
            if (
                location is not None
                and location.line == line
                and location.column < column
                and not isinstance(statement, IfStatement | EvaluateStatement)
            ):
                return str(getattr(statement, "statement_type", "") or "statement")
    return None


# --- planning --------------------------------------------------------------


def _procedure_header_lines(
    program: Any,
) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    procedure = program.get_division("PROCEDURE") if program is not None else None
    paragraph_lines: dict[str, list[int]] = {}
    section_lines: dict[str, list[int]] = {}
    if procedure is None:
        return paragraph_lines, section_lines
    for paragraph in _all_paragraphs(procedure):
        name = paragraph.paragraph_name.strip(".").upper()
        if name and getattr(paragraph, "location", None) is not None:
            paragraph_lines.setdefault(name, []).append(paragraph.location.line)
    for name, section in procedure._sections.items():
        if name and getattr(section, "location", None) is not None:
            section_lines.setdefault(name.upper(), []).append(section.location.line)
    return paragraph_lines, section_lines


def _plan_branch_probe(
    program: Any, suite: MockTestSuite, lines: list[str], key: str
) -> tuple[FlowProbePlan | None, Any | None]:
    described = f'VERIFY BRANCH "{key}"'
    after, column, problem = _branch_point(program, lines, key)
    if problem is not None:
        return None, None
    assert after is not None
    owner = boundary_clause_owner(program, key, _suite_mocks(suite))
    if owner is not None:
        verb = str(getattr(owner, "statement_type", "") or "statement")
        return None, _refusal(
            "PROBE_IN_MOCKED_CLAUSE",
            f"{described} sits in a clause body of the {verb} at "
            f"line {owner.location.line}, which this suite mocks: "
            f"the mock runs that body from a lifted copy, so the "
            f"branch cannot be counted in place -- VERIFY a "
            f"PARAGRAPH the arm PERFORMs instead",
        )
    return (
        FlowProbePlan(
            MockCategory.BRANCH, key, after, sentence=False, split_column=column
        ),
        None,
    )


def _plan_flow_probe(
    category: MockCategory,
    key: str,
    mocked_anywhere: set[tuple[MockCategory, str]],
    altered: Any,
    paragraph_lines: dict[str, list[int]],
    section_lines: dict[str, list[int]],
    lines: list[str],
) -> tuple[FlowProbePlan | None, Any | None]:
    described = f"VERIFY {category.keyword} {key}"
    is_section = category is MockCategory.SECTION
    if (category, key) in mocked_anywhere:
        return None, _refusal(
            "PROBE_ON_MOCKED_TARGET",
            f"{described} counts the real {category.keyword.lower()} "
            f"in a test case that does not mock it, but another case "
            f"has MOCK {category.keyword} {key}: one {category.keyword} "
            f"cannot be both mocked and counted in one suite -- add the "
            f"MOCK to this case too, or move the cases apart",
        )
    if not is_section and key.upper() in altered:
        return None, _refusal(
            "PROBE_ON_ALTERED_PARAGRAPH",
            f"{described}: the program ALTERs {key}, and an alterable "
            f"paragraph must be a single GO TO sentence, so it cannot "
            f"carry a counting sentence -- VERIFY a PARAGRAPH one of "
            f"its GO TO targets starts instead",
        )
    found = (section_lines if is_section else paragraph_lines).get(key.upper(), [])
    if len(found) != 1:
        hint = "" if is_section else section_name_hint(key, paragraph_lines)
        detail = (
            f"no {category.keyword} named '{key}' in the PROCEDURE DIVISION{hint}"
            if not found
            else f"'{key}' is declared {len(found)} times"
        )
        return None, _refusal("UNRESOLVED_PROBE_TARGET", f"{described}: {detail}")
    problem = _header_line_problem(lines, found[0], key, is_section)
    if problem is not None:
        return None, _refusal(
            "PROBE_HEADER_LAYOUT",
            f"{described} (line {found[0]}) {problem} -- the count goes "
            "on the line after the header",
        )
    return FlowProbePlan(category, key, found[0]), None


def find_flow_probe_plans(
    program: Any, suite: MockTestSuite, lines: list[str]
) -> tuple[list[FlowProbePlan], list[Any]]:
    """The probes to splice, and the refusals of PARAGRAPH / SECTION probes
    that cannot be. A BRANCH probe that cannot be counted is not refused but
    left out (`missing_branch_probes`): branch keys name a line, and a suite
    replayed against an edited program (a change-impact run) must still
    run -- its VERIFY reports the branch gone instead."""
    keys = probe_keys(suite)
    if not keys:
        return [], []
    mocked_anywhere = {
        (m.category, m.key)
        for case in suite.test_cases
        for m in case.mocks
        if m.category in FLOW_CATEGORIES
    }
    paragraph_lines, section_lines = _procedure_header_lines(program)
    altered = alterations(program)
    plans: list[FlowProbePlan] = []
    reasons: list[Any] = []
    for category, key in keys:
        if category is MockCategory.BRANCH:
            plan, reason = _plan_branch_probe(program, suite, lines, key)
        else:
            plan, reason = _plan_flow_probe(
                category,
                key,
                mocked_anywhere,
                altered,
                paragraph_lines,
                section_lines,
                lines,
            )
        if plan is not None:
            plans.append(plan)
        if reason is not None:
            reasons.append(reason)
    return plans, reasons


def _branch_point(
    program: Any, lines: list[str], key: str
) -> tuple[int | None, int | None, str | None]:
    statements, problem = find_arm(program, key)
    if problem is not None:
        return None, None, problem
    return arm_insert_point(lines, statements or [], program)


def missing_branch_probes(
    program: Any, suite: MockTestSuite, lines: list[str]
) -> dict[str, str]:
    """Branch key -> why it cannot be counted, for each `VERIFY BRANCH` of
    the suite whose arm is not there (or not countable). The run goes on;
    the driver fails each VERIFY on such a branch with this reason."""
    missing: dict[str, str] = {}
    for category, key in probe_keys(suite):
        if category is MockCategory.BRANCH:
            problem = _branch_point(program, lines, key)[2]
            if problem is not None:
                missing[key] = problem
    return missing


def check_flow_probes(
    program: Any, suite: MockTestSuite, lines: list[str]
) -> list[Any]:
    return find_flow_probe_plans(program, suite, lines)[1]
