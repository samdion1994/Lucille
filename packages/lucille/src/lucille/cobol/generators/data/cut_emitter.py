"""Emit runnable ``.cut`` test suites directly from a :class:`FixtureBundle`.

Closes the loop from ``lu cobol generate fixtures`` to a ``lu mock`` suite
without importing ``lucille.mock`` (preserving the strict layer ordering
``mock > cobol``). The emitted syntax targets the ``.cut`` DSL parsed by
``lucille.mock.dsl.parser.parse_cut``:

* ``TESTSUITE "<program>"``
* ``PROGRAM "<path>"`` (when *program_path* is supplied)
* One ``TESTCASE "<scenario>"`` per bundle scenario
* ``MOVE`` setup lines for ``entry_parameters`` (when present)
* ``MOCK ... END-MOCK`` directives populated from each boundary fixture's
  ``sequence``, ``status``, and ``terminal`` data (plus placeholder mocks for
  output-only boundaries referenced only by expectations)
* ``PERFORM <entry>``
* ``VERIFY ... WAS CALLED N TIMES`` for exact ``call_count`` expectations,
  ``EXPECT <field> TO BE <value>`` for ``field_equals`` expectations, and
  ``*> STUB EXPECT ...`` comments for ``stub`` expectations.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ...layout.fields import FieldCategory, FieldSpec
from .bundle import BoundaryFixture, Expectation, FixtureBundle, Scenario

#: Boundary categories whose key is quoted in ``MOCK`` / ``VERIFY`` directives.
_QUOTED_CATEGORIES: frozenset[str] = frozenset({"CALL", "SQL", "CICS", "DLI"})

#: Boundary categories whose key is a bare COBOL identifier.
_BARE_CATEGORIES: frozenset[str] = frozenset(
    {
        "DYNCALL",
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
    if upper_cat == "DYNCALL":
        return f"CALL {key.upper()}"
    if upper_cat in _QUOTED_CATEGORIES:
        return f'{upper_cat} "{_escape_cut_string(key)}"'
    return f"{upper_cat} {key.upper()}"


def _boundary_identity(category: str, key: str) -> tuple[str, str]:
    """Deduplication/lookup key preserving static CALL literal case."""
    upper_cat = category.upper()
    if upper_cat == "CALL":
        return (upper_cat, key)
    return (upper_cat, key.upper())


def _sanitize_comment(text: str) -> str:
    return " ".join(text.splitlines()).strip()


_SPECIAL_REGISTERS = frozenset(
    {
        "RETURN-CODE",
        "SQLCODE",
        "SQLSTATE",
        "EIBRESP",
        "EIBRESP2",
        "TALLY",
        "SORT-RETURN",
    }
)


def _is_qualifiable_path(spec: FieldSpec) -> bool:
    if len(spec.path) <= 1 or spec.name.upper() in _SPECIAL_REGISTERS:
        return False
    return all("@" not in part for part in spec.path[:-1])


def _ambiguous_field_names(scenario: Scenario) -> set[str]:
    """Bare field names that appear under more than one distinct real path."""
    paths_by_name: dict[str, set[tuple[str, ...]]] = {}
    all_fixtures = list(scenario.fixtures)
    if scenario.entry_parameters is not None:
        all_fixtures.append(scenario.entry_parameters)
    for fixture in all_fixtures:
        for spec in fixture.layout:
            if spec.is_filler or not _is_qualifiable_path(spec):
                continue
            upper_path = tuple(p.upper() for p in spec.path)
            paths_by_name.setdefault(spec.name.upper(), set()).add(upper_path)
    return {name for name, paths in paths_by_name.items() if len(paths) > 1}


def _field_ref(spec: FieldSpec, ambiguous: set[str]) -> str:
    if spec.name.upper() in ambiguous and _is_qualifiable_path(spec):
        ref = " OF ".join(reversed(spec.path))
    else:
        ref = spec.name
    if spec.subscripts:
        subs = ", ".join(str(s) for s in spec.subscripts)
        return f"{ref}({subs})"
    return ref


def _row_moves(
    layout: list[FieldSpec],
    row: dict[str, str],
    indent: str,
    ambiguous: set[str],
) -> list[str]:
    lines: list[str] = []
    for spec in layout:
        if spec.is_filler or spec.column not in row:
            continue
        lit = _format_literal(row[spec.column], spec.category)
        lines.append(f"{indent}MOVE {lit} TO {_field_ref(spec, ambiguous)}")
    return lines


_FILE_IO_CATEGORIES: frozenset[str] = frozenset(
    {"OPEN", "CLOSE", "READ", "WRITE", "REWRITE", "DELETE", "START", "UNLOCK"}
)


def _status_category(category: str, field_name: str) -> FieldCategory | None:
    upper_cat = category.upper()
    upper_name = field_name.upper()
    if upper_name in _SPECIAL_REGISTERS:
        return FieldCategory.NUMERIC
    if upper_cat in _FILE_IO_CATEGORIES:
        return FieldCategory.ALPHANUMERIC
    return None


def _status_moves(category: str, status: dict[str, str], indent: str) -> list[str]:
    lines: list[str] = []
    for field_name, val in status.items():
        lit = _format_literal(val, _status_category(category, field_name))
        lines.append(f"{indent}MOVE {lit} TO {field_name}")
    return lines


def _non_default_status_pairs(category: str, status: dict[str, str]) -> list[str]:
    """Status overrides to append to each ROWS tuple when non-default."""
    pairs: list[str] = []
    for field_name, val in status.items():
        if category == "SQL" and field_name.upper() == "SQLCODE" and val.strip() == "0":
            continue
        if category == "READ" and val.strip() == "00":
            continue
        lit = _format_literal(val, _status_category(category, field_name))
        pairs.append(f"{field_name} = {lit}")
    return pairs


def _render_rows_block(
    fixture: BoundaryFixture,
    header: str,
    category: str,
    ambiguous: set[str],
) -> list[str]:
    lines = [f"    {header} ROWS"]
    status_pairs = _non_default_status_pairs(category, fixture.status)
    for row in fixture.sequence:
        pairs: list[str] = []
        for spec in fixture.layout:
            if spec.is_filler or spec.column not in row:
                continue
            lit = _format_literal(row[spec.column], spec.category)
            pairs.append(f"{_field_ref(spec, ambiguous)} = {lit}")
        pairs.extend(status_pairs)
        if pairs:
            lines.append(f"        ( {', '.join(pairs)} )")
    if category != "SQL" and fixture.terminal:
        term_pairs = ", ".join(
            f"{field_name} = {_format_literal(val, _status_category(category, field_name))}"
            for field_name, val in fixture.terminal.items()
        )
        lines.append(f"        TERMINAL ( {term_pairs} )")
    lines.append("    END-MOCK")
    return lines


def _render_mock(fixture: BoundaryFixture, ambiguous: set[str]) -> list[str]:
    category = fixture.ref.category.upper()
    key = fixture.ref.key
    header = f"MOCK {_directive_target(category, key)}"
    has_rows = bool(fixture.sequence and fixture.layout)
    if has_rows and category in ("SQL", "READ"):
        return _render_rows_block(fixture, header, category, ambiguous)
    lines = [f"    {header}"]
    if has_rows:
        lines.extend(
            _row_moves(fixture.layout, fixture.sequence[0], "        ", ambiguous)
        )
    pinned = _non_default_status_pairs(category, fixture.status)
    if fixture.terminal and not fixture.sequence and not pinned:
        # No rows: the first call already meets the end (file status 10,
        # SQLCODE 100). `status` is what a call that returns a row sets;
        # one a scenario pinned to a failure (status 30) still wins.
        lines.extend(_status_moves(category, fixture.terminal, "        "))
    elif fixture.status:
        lines.extend(_status_moves(category, fixture.status, "        "))
    lines.append("    END-MOCK")
    return lines


def _render_output_only_mocks(
    expectations: list[Expectation],
    declared: set[tuple[str, str]],
) -> list[str]:
    """Emit placeholder mocks for output-only boundaries seen only in expectations."""
    lines: list[str] = []
    for expectation in expectations:
        if expectation.kind not in ("stub", "call_count") or ":" not in expectation.ref:
            continue
        cat_raw, _, key = expectation.ref.partition(":")
        cat = cat_raw.upper()
        if cat not in _SUPPORTED_CATEGORIES or not key:
            continue
        ident = _boundary_identity(cat, key)
        if ident in declared:
            continue
        declared.add(ident)
        lines.append(f"    MOCK {_directive_target(cat, key)}")
        lines.append("        CONTINUE")
        lines.append("    END-MOCK")
    return lines


def _build_field_lookup(
    bundle: FixtureBundle,
) -> tuple[dict[str, FieldSpec], set[str]]:
    """Map uppercased qualified_name -> FieldSpec and collect ambiguous bare names."""
    by_qname: dict[str, FieldSpec] = {}
    paths_by_name: dict[str, set[tuple[str, ...]]] = {}
    all_specs: list[FieldSpec] = []
    for specs in bundle.layouts.values():
        all_specs.extend(specs)
    all_specs.extend(bundle.expected_fields)
    for scenario in bundle.scenarios:
        if scenario.entry_parameters is not None:
            all_specs.extend(scenario.entry_parameters.layout)
        for fixture in scenario.fixtures:
            all_specs.extend(fixture.layout)
    for spec in all_specs:
        if spec.is_filler:
            continue
        by_qname.setdefault(spec.qualified_name.upper(), spec)
        upper_path = tuple(p.upper() for p in spec.path)
        paths_by_name.setdefault(spec.name.upper(), set()).add(upper_path)
    ambiguous = {name for name, paths in paths_by_name.items() if len(paths) > 1}
    return by_qname, ambiguous


def _render_expectation(
    expectation: Expectation,
    declared_mocks: set[tuple[str, str]],
    field_lookup: dict[str, FieldSpec],
    ambiguous_names: set[str],
) -> list[str]:
    if expectation.kind == "call_count":
        cat_raw, _, key = expectation.ref.partition(":")
        cat = cat_raw.upper()
        ident = _boundary_identity(cat, key)
        if ident not in declared_mocks or cat not in _SUPPORTED_CATEGORIES:
            return []
        target = _directive_target(cat, key)
        return [f"    VERIFY {target} WAS CALLED {expectation.value} TIMES"]
    if expectation.kind == "field_equals" and expectation.value is not None:
        raw = str(expectation.value)
        base, paren, rest = expectation.ref.partition("(")
        suffix = f"({rest}" if paren else ""
        spec = field_lookup.get(base.strip().upper())
        if spec is not None:
            if spec.name.upper() in ambiguous_names and "." in base:
                return [
                    f"    *> STUB EXPECT {expectation.ref} -- ambiguous name; "
                    f"EXPECT takes no OF qualification (expected {raw})"
                ]
            ref_name = f"{spec.name}{suffix}"
            lit = _format_literal(raw, spec.category)
            return [f"    EXPECT {ref_name} TO BE {lit}"]
        if "." in base:
            return [
                f"    *> STUB EXPECT {expectation.ref} -- unresolved qualified name "
                f"(expected {raw})"
            ]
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
        ident = _boundary_identity(cat, fixture.ref.key)
        if ident in seen:
            continue
        seen.add(ident)
        kept.append(fixture)
    return kept


def _render_scenario(
    scenario: Scenario,
    field_lookup: dict[str, FieldSpec],
    ambiguous_names: set[str],
) -> list[str]:
    ambiguous = _ambiguous_field_names(scenario)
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
                ambiguous,
            )
        )
        lines.extend(
            f"    MOVE {copy['from']} TO {copy['to']}({copy['start']}:{copy['length']})"
            for copy in scenario.entry_copies
        )

    declared: set[tuple[str, str]] = set()
    for fixture in _dedupe_fixtures(scenario.fixtures):
        declared.add(_boundary_identity(fixture.ref.category, fixture.ref.key))
        lines.extend(_render_mock(fixture, ambiguous))

    lines.extend(_render_output_only_mocks(scenario.expectations, declared))

    if scenario.entry:
        lines.append(f"    PERFORM {scenario.entry}")
    else:
        lines.append("    *> PERFORM <entry-paragraph>")

    for expectation in scenario.expectations:
        lines.extend(
            _render_expectation(expectation, declared, field_lookup, ambiguous_names)
        )

    return lines


def _resolve_program_directive(
    program_path: str, output_path: str | None = None
) -> str:
    """Resolve *program_path* so ``lu mock`` discovery locates the COBOL file."""
    src = Path(program_path)
    if src.is_absolute():
        return program_path
    if output_path:
        out_dir = Path(output_path).resolve().parent
        rel = os.path.relpath(src.resolve(), out_dir)
        return Path(rel).as_posix()
    if src.exists():
        return str(src.resolve())
    return program_path


def emit_cut_suite(
    bundle: FixtureBundle,
    *,
    program_path: str | None = None,
    output_path: str | None = None,
) -> str:
    """Render *bundle* as a runnable ``.cut`` test suite string."""
    suite_name = bundle.program_name or "PROGRAM"
    lines: list[str] = [f'TESTSUITE "{_escape_cut_string(suite_name)}"']
    if program_path:
        resolved_prog = _resolve_program_directive(program_path, output_path)
        lines.append(f'PROGRAM "{_escape_cut_string(resolved_prog)}"')
    lines.append(
        f"*> Generated by `lu cobol generate fixtures --emit-test` (seed={bundle.seed})"
    )
    if bundle.unresolved:
        lines.append(
            f"*> Note: {len(bundle.unresolved)} unresolved item(s) in fixture bundle"
        )
    field_lookup, ambiguous_names = _build_field_lookup(bundle)
    for scenario in bundle.scenarios:
        lines.append("")
        lines.extend(_render_scenario(scenario, field_lookup, ambiguous_names))
    return "\n".join(lines) + "\n"
