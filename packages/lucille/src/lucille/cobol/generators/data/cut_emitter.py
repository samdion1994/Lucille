"""Emit runnable ``.cut`` test suites directly from a :class:`FixtureBundle`.

Closes the loop from ``lu cobol generate fixtures`` to a ``lu mock`` suite
without importing ``lucille.mock`` (preserving the strict layer ordering
``mock > cobol``). The emitted syntax targets the ``.cut`` DSL parsed by
``lucille.mock.dsl.parser.parse_cut``:

* ``TESTSUITE "<program>"``
* One ``TESTCASE "<scenario>"`` per bundle scenario
* ``MOVE`` setup lines for ``entry_parameters`` (when present)
* ``MOCK ... END-MOCK`` directives populated from each boundary fixture's
  ``sequence``, ``status``, and ``terminal`` data
* ``PERFORM <entry>``
* ``VERIFY ... WAS CALLED N TIMES`` for exact ``call_count`` expectations,
  ``EXPECT <field> TO BE <value>`` for ``field_equals`` expectations, and
  ``*> STUB EXPECT ...`` comments for ``stub`` expectations.
"""

from __future__ import annotations

import re

from ...layout.fields import FieldCategory, FieldSpec
from .bundle import BoundaryFixture, Expectation, FixtureBundle, Scenario

#: Boundary categories whose key is quoted in ``MOCK`` / ``VERIFY`` directives.
_QUOTED_CATEGORIES: frozenset[str] = frozenset({"CALL", "SQL", "CICS", "DLI"})

#: Boundary categories whose key is a bare COBOL identifier.
_BARE_CATEGORIES: frozenset[str] = frozenset(
    {
        "OPEN",
        "CLOSE",
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "START",
        "UNLOCK",
        "ACCEPT",
        "SORT",
        "MERGE",
        "INITIATE",
        "GENERATE",
        "TERMINATE",
    }
)

_SUPPORTED_CATEGORIES: frozenset[str] = _QUOTED_CATEGORIES | _BARE_CATEGORIES
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def _escape_cut_string(value: str) -> str:
    return value.replace('"', '""')


def _format_literal(value: str, category: FieldCategory | None = None) -> str:
    """Render *value* as a COBOL literal for ``MOVE`` / ``ROWS`` / ``EXPECT``."""
    if category in (FieldCategory.NUMERIC, FieldCategory.FLOAT):
        stripped = value.strip()
        if _NUMERIC_TEXT_RE.match(stripped):
            return stripped
    if category is None and _NUMERIC_TEXT_RE.match(value.strip()):
        return value.strip()
    return f'"{_escape_cut_string(value)}"'


def _directive_target(category: str, key: str) -> str:
    upper_cat = category.upper()
    if upper_cat in _QUOTED_CATEGORIES:
        return f'{upper_cat} "{_escape_cut_string(key)}"'
    return f"{upper_cat} {key.upper()}"


def _sanitize_comment(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _field_ref(spec: FieldSpec) -> str:
    if spec.subscripts:
        subs = ", ".join(str(s) for s in spec.subscripts)
        return f"{spec.name}({subs})"
    return spec.name


def _row_moves(
    layout: list[FieldSpec],
    row: dict[str, str],
    indent: str,
) -> list[str]:
    lines: list[str] = []
    for spec in layout:
        if spec.is_filler or spec.column not in row:
            continue
        lit = _format_literal(row[spec.column], spec.category)
        lines.append(f"{indent}MOVE {lit} TO {_field_ref(spec)}")
    return lines


def _status_moves(status: dict[str, str], indent: str) -> list[str]:
    lines: list[str] = []
    for field_name, val in status.items():
        lit = _format_literal(val)
        lines.append(f"{indent}MOVE {lit} TO {field_name}")
    return lines


def _render_rows_block(
    fixture: BoundaryFixture,
    header: str,
    category: str,
) -> list[str]:
    lines = [f"    {header} ROWS"]
    for row in fixture.sequence:
        pairs: list[str] = []
        for spec in fixture.layout:
            if spec.is_filler or spec.column not in row:
                continue
            lit = _format_literal(row[spec.column], spec.category)
            pairs.append(f"{_field_ref(spec)} = {lit}")
        if pairs:
            lines.append(f"        ( {', '.join(pairs)} )")
    if category != "SQL" and fixture.terminal:
        term_pairs = ", ".join(
            f"{field_name} = {_format_literal(val)}"
            for field_name, val in fixture.terminal.items()
        )
        lines.append(f"        TERMINAL ( {term_pairs} )")
    lines.append("    END-MOCK")
    return lines


def _render_mock(fixture: BoundaryFixture) -> list[str]:
    category = fixture.ref.category.upper()
    key = fixture.ref.key
    header = f"MOCK {_directive_target(category, key)}"
    has_rows = bool(fixture.sequence and fixture.layout)
    if has_rows and (category == "SQL" or (category == "READ" and fixture.terminal)):
        return _render_rows_block(fixture, header, category)
    lines = [f"    {header}"]
    if has_rows:
        lines.extend(_row_moves(fixture.layout, fixture.sequence[0], "        "))
    if fixture.status:
        lines.extend(_status_moves(fixture.status, "        "))
    elif fixture.terminal and not fixture.sequence:
        lines.extend(_status_moves(fixture.terminal, "        "))
    lines.append("    END-MOCK")
    return lines


def _render_expectation(
    expectation: Expectation,
    declared_mocks: set[tuple[str, str]],
) -> list[str]:
    if expectation.kind == "call_count":
        cat_raw, _, key = expectation.ref.partition(":")
        cat = cat_raw.upper()
        if (cat, key.upper()) not in declared_mocks or cat not in _SUPPORTED_CATEGORIES:
            return []
        target = _directive_target(cat, key)
        return [f"    VERIFY {target} WAS CALLED {expectation.value} TIMES"]
    if expectation.kind == "field_equals" and expectation.value is not None:
        raw = str(expectation.value)
        lit = _format_literal(raw)
        return [f"    EXPECT {expectation.ref} TO BE {lit}"]
    note = f" -- {_sanitize_comment(expectation.note)}" if expectation.note else ""
    return [f"    *> STUB EXPECT {expectation.ref}{note}"]


def _dedupe_fixtures(fixtures: list[BoundaryFixture]) -> list[BoundaryFixture]:
    """Keep the first fixture per ``(category, key)`` in scenario order."""
    seen: set[tuple[str, str]] = set()
    kept: list[BoundaryFixture] = []
    for fixture in fixtures:
        cat = fixture.ref.category.upper()
        if cat not in _SUPPORTED_CATEGORIES:
            continue
        pair = (cat, fixture.ref.key.upper())
        if pair in seen:
            continue
        seen.add(pair)
        kept.append(fixture)
    return kept


def _render_scenario(scenario: Scenario) -> list[str]:
    lines: list[str] = [f'TESTCASE "{_escape_cut_string(scenario.name)}"']
    if scenario.intent:
        lines.append(f"    *> {_sanitize_comment(scenario.intent)}")
    if (scenario.verification or {}).get("status") == "unverified":
        lines.append(
            "    *> UNVERIFIED: generated data was not confirmed to reach target branch"
        )

    if scenario.entry_parameters and scenario.entry_parameters.sequence:
        lines.extend(
            _row_moves(
                scenario.entry_parameters.layout,
                scenario.entry_parameters.sequence[0],
                "    ",
            )
        )

    declared: set[tuple[str, str]] = set()
    for fixture in _dedupe_fixtures(scenario.fixtures):
        declared.add((fixture.ref.category.upper(), fixture.ref.key.upper()))
        lines.extend(_render_mock(fixture))

    if scenario.entry:
        lines.append(f"    PERFORM {scenario.entry}")
    else:
        lines.append("    *> PERFORM <entry-paragraph>")

    for expectation in scenario.expectations:
        lines.extend(_render_expectation(expectation, declared))

    return lines


def emit_cut_suite(
    bundle: FixtureBundle,
    *,
    program_path: str | None = None,
) -> str:
    """Render *bundle* as a runnable ``.cut`` test suite string."""
    suite_name = bundle.program_name or "PROGRAM"
    lines: list[str] = [
        f'TESTSUITE "{_escape_cut_string(suite_name)}"',
        f"*> Generated by `lu cobol generate fixtures --emit-test` (seed={bundle.seed})",
    ]
    if program_path:
        lines.append(f"*> Source: {program_path}")
    if bundle.unresolved:
        lines.append(
            f"*> Note: {len(bundle.unresolved)} unresolved item(s) in fixture bundle"
        )
    for scenario in bundle.scenarios:
        lines.append("")
        lines.extend(_render_scenario(scenario))
    return "\n".join(lines) + "\n"
