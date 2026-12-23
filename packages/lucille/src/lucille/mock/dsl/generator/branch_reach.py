"""A generated branch scenario asserts it reached the arm it is named for.

lu cobol names a branch scenario after the IF / EVALUATE arms it seeds
data for and lists them in its intent (`targets branch arm
UPDATE-DB@60:5/ELSE`), but every VERIFY the scaffold writes counts a
boundary, the same whichever arm ran: a scenario whose data cannot reach
its arm passed anyway (design/mock/2026-09-04-scenario-branch-verification.md).

Each targeted arm now gets a probe (`analysis.flow_probes`):

* `VERIFY BRANCH "<arm key>" WAS TAKEN AT LEAST ONCE`, counting entries into
  the arm itself, whenever its first statement starts a line of its own;
* otherwise, for each paragraph the arm PERFORMs, `VERIFY PARAGRAPH <target>
  WAS PERFORMED AT LEAST ONCE`, when that paragraph's header is alone on its
  line.

Only for a scenario lu cobol verified (its data provably drives the
arm). lu cobol can be wrong about that (NIST IC203A: an arm testing a
value the mocked CALL hands back), and then the check fails, as it should.
`run --record-expectations` -- how a generated suite is filled and made
green -- turns such a failed check (each ends in `REACH_CHECK_MARK`) into a
`*> NOTE:` saying the case never reached its arm, instead of shipping a red
case or silently dropping the finding. An arm neither can probe (no statement, or its first statement and
every PERFORM target share a line with other code) gets no check. An arm in
a clause body of a boundary statement (`READ ... NOT AT END IF ...`) is
probed through the paragraphs it PERFORMs only: the case mocks that
statement, and its clause bodies then run from a lifted copy.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from lucille.cobol.ast import PerformStatement
from lucille.mock.analysis.flow_mocks import _header_line_problem
from lucille.mock.analysis.flow_probes import (
    arm_insert_problem,
    boundary_clause_owner,
    branch_paragraph,
    find_arm,
)
from lucille.mock.analysis.mock_surface import _all_paragraphs

if TYPE_CHECKING:
    from lucille.mock.dsl.fixture_bundle import Scenario
    from lucille.mock.dsl.generator._context import ProgramContext

#: Ends every reach check `generate` writes, so `run --record-expectations`
#: can tell it from a hand-written VERIFY (`record_rewrite.demote_reach_checks`).
REACH_CHECK_MARK = "*> reach check"

#: An arm key in a scenario's intent: `PARA@60:5/ELSE`, `P@79:5/WHEN_2`,
#: `P@79:5/WHEN_OTHER`, `P@124:17/THEN#1`.
_ARM_RE = re.compile(
    r"(?P<para>[A-Za-z0-9][A-Za-z0-9-]*)@(?P<line>\d+):(?P<column>\d+)"
    r"/(?P<arm>THEN|ELSE|WHEN_OTHER|WHEN_\d+)(?:#\d+)?"
)


def _targeted_arms(intent: str) -> list[tuple[str, int, int, str]]:
    """The arms an intent says the scenario targets, without the ones its
    path condition only passes through (`(path condition from ...)`)."""
    head = intent.split("(path condition", 1)[0]
    return [
        (
            m.group("para").upper(),
            int(m.group("line")),
            int(m.group("column")),
            m.group("arm"),
        )
        for m in _ARM_RE.finditer(head)
    ]


def _perform_targets(statements: list[Any]) -> list[str]:
    """The paragraphs or sections an arm's own statements PERFORM (an
    out-of-line PERFORM, in the arm itself, not in a nested branch)."""
    return [
        statement.target_paragraph.upper()
        for statement in statements
        if isinstance(statement, PerformStatement) and statement.target_paragraph
    ]


def _arm_reach_checks(
    key: str,
    source: ProgramContext,
    paragraphs: dict[str, list[Any]],
    sections: dict[str, Any],
) -> list[str]:
    statements, problem = find_arm(source.program, key)
    if problem is not None or statements is None:
        return []
    after, _ = arm_insert_problem(source.lines, statements, source.program)
    # An arm in a clause body of a boundary statement (READ ... NOT AT
    # END) cannot be counted in place once the case mocks that
    # statement: probe the paragraphs it PERFORMs instead.
    if after is not None and boundary_clause_owner(
        source.program, key, surface=source.surface
    ):
        after = None
    if after is not None:
        return [f'VERIFY BRANCH "{key}" WAS TAKEN AT LEAST ONCE  {REACH_CHECK_MARK}']
    checks: list[str] = []
    for target in _perform_targets(statements):
        category, header = _probe_header(target, paragraphs, sections)
        if header is None or _header_line_problem(
            source.lines, header, target, category == "SECTION"
        ):
            continue
        checks.append(
            f"VERIFY {category} {target} WAS PERFORMED AT LEAST ONCE  {REACH_CHECK_MARK}"
        )
    return checks


def branch_reach_lines(
    scenario: Scenario,
    source: ProgramContext | None,
    reachable: Collection[str] | None = None,
) -> list[str]:
    """The probe VERIFYs proving a verified branch scenario reached each arm
    it targets. `reachable`: the paragraphs the case's own PERFORM can reach
    (None when unknown); an arm in no such paragraph gets no check -- the
    case cannot reach it, which a probe would only turn into a failure
    (the scaffold drops such a case as a copy of the happy path)."""
    if source is None or source.program is None:
        return []
    if (scenario.verification or {}).get("status") != "verified":
        return []
    arms = _targeted_arms(scenario.intent or "")
    if not arms:
        return []
    procedure = source.program.get_division("PROCEDURE")
    if procedure is None:
        return []
    paragraphs: dict[str, list[Any]] = {}
    for paragraph in _all_paragraphs(procedure):
        name = paragraph.paragraph_name.strip(".").upper()
        if name:
            paragraphs.setdefault(name, []).append(paragraph)
    sections = {name.upper(): s for name, s in procedure._sections.items() if name}
    lines: list[str] = []
    reachable_names = (
        {name.upper() for name in reachable} if reachable is not None else None
    )
    for para, line, column, arm in arms:
        key = f"{para}@{line}:{column}/{arm}"
        # Branch keys spell a paragraph's own name, `X` for one keyed `X OF
        # S`: the paragraph holding the branch is the one that must be
        # reachable, not every paragraph of that name.
        if (
            reachable_names is not None
            and branch_paragraph(source.program, key) not in reachable_names
        ):
            continue
        for check in _arm_reach_checks(key, source, paragraphs, sections):
            if check not in lines:
                lines.append(check)
    return lines


def _probe_header(
    target: str, paragraphs: Any, sections: Any
) -> tuple[str, int | None]:
    """("PARAGRAPH"|"SECTION", header line) of a PERFORM target declared
    exactly once, else (_, None)."""
    if target in sections and target not in paragraphs:
        location = getattr(sections[target], "location", None)
        return "SECTION", location.line if location is not None else None
    owners = paragraphs.get(target, [])
    if len(owners) == 1 and target not in sections:
        location = getattr(owners[0], "location", None)
        return "PARAGRAPH", location.line if location is not None else None
    return "PARAGRAPH", None
