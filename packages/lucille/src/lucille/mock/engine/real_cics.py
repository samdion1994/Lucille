"""Cases that run as one task of a CICS session (`lu mock screens`).

`expand_real_cics` gives each such case a `MockDirective(real_cics=True)`
for every EXEC CICS statement it reaches that no explicit `MOCK CICS`
answers. The refusal gate then sees the statement as answered, and the
splicer replaces it by the lines of `splicer.cics_wire`, which send the
command through the runtime broker to the session.
"""

from __future__ import annotations

from typing import Any

from lucille.mock.analysis.refusal._gates import _exec_match_form, matching_directives
from lucille.mock.engine.real_sql import reachable_sites
from lucille.mock.model import MockCategory, MockDirective, MockTestSuite


def expand_real_cics(suite: MockTestSuite, ast: Any, surface: Any, out: Any) -> None:
    """Add the session's directives to every `real_cics` case of *suite*,
    and set ``out.uses_broker`` / ``out.uses_cics_session``. An explicit
    `MOCK CICS` keeps its statement: the case answers that one itself."""
    hooks = [*suite.before_each_steps, *suite.after_each_steps]
    for case in suite.test_cases:
        if not case.real_cics:
            continue
        own: list[MockDirective] = []
        seen: set[str] = set()
        for site in reachable_sites(ast, surface, case, hooks, MockCategory.CICS):
            if matching_directives(case.mocks, site):
                continue
            text = (site.match_text or "").strip()
            form = _exec_match_form(text)
            if form in seen:
                continue
            seen.add(form)
            own.append(
                MockDirective(category=MockCategory.CICS, key=text, real_cics=True)
            )
        case.mocks = [*case.mocks, *own]
        out.uses_broker = True
        out.uses_cics_session = True
