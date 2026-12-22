"""Cases that run as one task of a CICS session (`lu mock screens`).

`expand_real_cics` gives each such case a `MockDirective(real_cics=True)`
for every EXEC CICS statement it reaches that no explicit `MOCK CICS`
answers. The refusal gate then sees the statement as answered, and the
splicer replaces it by the lines of `splicer.cics_wire`, which send the
command through the runtime broker to the session.

A DL/I call (``CALL 'CBLTDLI'`` or ``'CEETDLI'``) and an abend call
(``CEE3ABD``, ``ILBOABN0``) get a session directive too: an IMS program run
by `lu mock screens` sends them over the same wire (`splicer.dli_wire`) to
an IMS session. An IMS case gets no EXEC CICS directive: its session
answers none, so the refusal gate stops such a program before it runs.
"""

from __future__ import annotations

from typing import Any

from lucille.mock.analysis.refusal._gates import _exec_match_form, matching_directives
from lucille.mock.engine.real_sql import reachable_sites
from lucille.mock.model import MockCategory, MockDirective, MockTestSuite

#: The CALLs a session answers: the DL/I interfaces and the abend services.
SESSION_CALLS = frozenset({"CBLTDLI", "CEETDLI", "CEE3ABD", "ILBOABN0"})


def _expand_cics_sites(
    ast: Any,
    surface: Any,
    case: Any,
    hooks: list[Any],
    effective_mocks: list[MockDirective],
) -> list[MockDirective]:
    if case.real_ims:
        # An IMS task's session answers no EXEC CICS: left unanswered, the
        # statement is refused before the program runs.
        return []
    own: list[MockDirective] = []
    seen: set[str] = set()
    for site in reachable_sites(ast, surface, case, hooks, MockCategory.CICS):
        if matching_directives(effective_mocks, site):
            continue
        text = (site.match_text or "").strip()
        form = _exec_match_form(text)
        if form in seen:
            continue
        seen.add(form)
        own.append(MockDirective(category=MockCategory.CICS, key=text, real_cics=True))
    return own


def _expand_ims_call_sites(
    ast: Any,
    surface: Any,
    case: Any,
    hooks: list[Any],
    effective_mocks: list[MockDirective],
) -> list[MockDirective]:
    if not case.real_ims:
        # Only an IMS task's session answers DL/I calls: in a CICS scenario
        # they stay unhandled CALLs, refused before the program runs.
        return []
    own: list[MockDirective] = []
    seen: set[str] = set()
    for site in reachable_sites(ast, surface, case, hooks, MockCategory.CALL):
        name = site.keys[0].upper() if site.keys else ""
        if name not in SESSION_CALLS or name in seen:
            continue
        if matching_directives(effective_mocks, site):
            continue
        seen.add(name)
        own.append(
            MockDirective(category=MockCategory.CALL, key=site.keys[0], real_cics=True)
        )
    return own


def expand_real_cics(suite: MockTestSuite, ast: Any, surface: Any, out: Any) -> None:
    """Add the session's directives to every `real_cics` / `real_ims` case of
    *suite*, and set ``out.uses_broker`` / ``out.uses_cics_session``. Explicit
    ``MOCK CICS``, ``MOCK CALL`` (e.g. ``CBLTDLI``/``CEETDLI``), and ``MOCK DLI``
    directives keep their statements; works alongside `expand_real_sql`."""
    hooks = [*suite.before_each_steps, *suite.after_each_steps]
    suite_mocks = [*suite.before_each_mocks, *suite.before_all_mocks]
    for case in suite.test_cases:
        if not (case.real_cics or case.real_ims):
            continue
        if case.real_ims:
            case.real_cics = True
        effective_mocks = [*case.mocks, *suite_mocks]
        own = [
            *_expand_cics_sites(ast, surface, case, hooks, effective_mocks),
            *_expand_ims_call_sites(ast, surface, case, hooks, effective_mocks),
        ]
        case.mocks = [*case.mocks, *own]
        out.uses_broker = True
        out.uses_cics_session = True
