"""Fixture-bundle normalization passes run before scaffolding: READ forms,
OPEN modes, per-site call counts and ACCEPT keys."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from lucille.cobol.ast import ClauseAttr
from lucille.mock.analysis.mock_surface import BoundarySite, MockSurface, accept_key
from lucille.mock.dsl.fixture_bundle import BoundaryFixture, Expectation, FixtureBundle
from lucille.mock.dsl.generator._context import (
    _DEFAULT_SUCCESS_CODES,
    MOCK_OUTCOME_FIELD,
)
from lucille.mock.dsl.generator.keys import (
    open_site_key,
    split_open_files,
    split_read_files,
)
from lucille.mock.model import MockCategory

#: The fixed scenario family whose failure path lu cobol (3.1+) leaves
#: uncounted on purpose: the program's error path may skip the READ loop or
#: the CLOSE, so only the failed boundary's own count is known.
_ERROR_STATUS_SCENARIO_PREFIX = "error status:"
#: The file-status family (`file status 23: START CUST`): one statement is
#: given a status the program tests, so its flow after that statement is the
#: failure path too -- a browse loop driven by the status a failed START
#: leaves behind never runs (issue #430).
_FILE_STATUS_SCENARIO = re.compile(r"^file status \w{2}:", re.IGNORECASE)


def _is_failure_path_scenario(name: str) -> bool:
    """Whether a scenario injects a failing status, so that lu cobol
    leaves the counts after it uncounted on purpose and no per-site count
    may be restored (`_with_site_call_counts`)."""
    return name.lower().startswith(_ERROR_STATUS_SCENARIO_PREFIX) or bool(
        _FILE_STATUS_SCENARIO.match(name)
    )


#: The lu cobol note on a keyed READ whose key it cannot know; a
#: keyed READ mock keeps the key the program asked for instead.
_UNKNOWN_READ_KEY_NOTE = "the record key it reads by has no value known"


def _site_lines_by_key(surface: MockSurface) -> dict[tuple[str, str], list[int]]:
    site_lines: dict[tuple[str, str], list[int]] = {}
    for site in surface.boundary_sites:
        if site.category is None:
            continue
        for key in site.keys:
            site_lines.setdefault((site.category.value, key.upper()), []).append(
                site.line
            )
    return {pair: sorted(set(lines)) for pair, lines in site_lines.items()}


def _bundle_lines_by_key(bundle: FixtureBundle) -> dict[tuple[str, str], set[int]]:
    bundle_lines: dict[tuple[str, str], set[int]] = {}
    for scenario in bundle.scenarios:
        for fixture in scenario.fixtures:
            if fixture.line is not None:
                bundle_lines.setdefault(
                    (fixture.category, fixture.key.upper()), set()
                ).add(fixture.line)
    return bundle_lines


def _compute_line_remapping(
    site_lines: dict[tuple[str, str], list[int]],
    bundle_lines: dict[tuple[str, str], set[int]],
) -> dict[tuple[str, str], dict[int, int]]:
    moved: dict[tuple[str, str], dict[int, int]] = {}
    for pair, lines in bundle_lines.items():
        known = site_lines.get(pair)
        if not known or lines <= set(known):
            continue
        ordered = sorted(lines)
        if len(known) == 1:
            moved[pair] = dict.fromkeys(ordered, known[0])
        elif len(ordered) == len(known):
            moved[pair] = dict(zip(ordered, known, strict=True))
    return moved


def _with_site_lines(bundle: FixtureBundle, surface: MockSurface) -> FixtureBundle:
    """`bundle` with each fixture's `line` moved onto the line lu mock
    sees for the same site, when the two disagree.

    The passes below find a fixture's site by line (`site.line ==
    fixture.line`: the AT END that adds the end-of-file read, the READ
    form, the OPEN mode, the DL/I function). A bundle built from another
    copybook expansion (`--fixtures` from a separate lu cobol run, a
    copylib laid out differently) numbers every line after a COPY
    differently, so no site matched and a READ ... AT END loop got the row
    count without its end-of-file read (10 where the program reads 11).
    The sites of one (category, key) keep their order in both numberings,
    so a fixture whose line is no site of its key takes the site of the
    same rank among that key's lines, or the only site when there is one."""
    moved = _compute_line_remapping(
        _site_lines_by_key(surface), _bundle_lines_by_key(bundle)
    )
    if not moved:
        return bundle
    scenarios = []
    for scenario in bundle.scenarios:
        fixtures = []
        for fixture in scenario.fixtures:
            to_site = moved.get((fixture.category, fixture.key.upper()))
            if to_site is not None and fixture.line in to_site:
                fixture = replace(fixture, line=to_site[fixture.line])
            fixtures.append(fixture)
        scenarios.append(replace(scenario, fixtures=fixtures))
    return replace(bundle, scenarios=scenarios)


def _with_read_forms(bundle: FixtureBundle, surface: MockSurface) -> FixtureBundle:
    """`bundle` with each READ fixture fitted to the form of its READ site.

    - A keyed READ (`KEY` / `KEY <alternate key>`) never moves to the key
      it reads by: the record a KSDS returns has the key the program asked
      for, so the program's own value stays.
    - A status no READ of that form can give is dropped to success: an
      INVALID KEY code (2x) on a READ NEXT / PREVIOUS, an end-of-file code
      (1x) on a keyed READ. A file-wide error-status scenario otherwise
      left a browse loop reading "23" forever.
    - A file read in several forms (`split_read_files`) has its fixtures
      keyed `<file> <form>` by the site at their line, so the browse and
      the keyed lookup of one KSDS get their own MOCK. Its file-level call
      counts are dropped: the per-form ones are restored per site
      (`_with_site_call_counts`)."""
    reads = [
        site
        for site in surface.boundary_sites
        if site.category is MockCategory.READ and site.keys and site.read_form
    ]
    if not reads:
        return bundle
    split = split_read_files(surface)
    sites = {(site.keys[0].upper(), site.line): site for site in reads}
    first: dict[str, BoundarySite] = {}
    for site in reads:
        first.setdefault(site.keys[0].upper(), site)
    dropped = {f"{MockCategory.READ.value}:{name}" for name in split}
    scenarios = []
    for scenario in bundle.scenarios:
        fixtures = []
        for fixture in scenario.fixtures:
            name = fixture.key.upper()
            if fixture.category == MockCategory.READ.value and name in first:
                site = sites.get((name, fixture.line or 0)) or first[name]
                fixture = _fit_read_fixture(fixture, site, surface)
                if name in split:
                    fixture = replace(fixture, key=f"{name} {site.read_form}")
            fixtures.append(fixture)
        expectations = [
            e
            for e in scenario.expectations
            if not (e.kind == "call_count" and e.ref.upper() in dropped)
        ]
        scenarios.append(
            replace(scenario, fixtures=fixtures, expectations=expectations)
        )
    keyed_lines = {
        site.line
        for site in reads
        if site.read_form == "KEY" or str(site.read_form).startswith("KEY ")
    }
    unresolved = [
        note
        for note in bundle.unresolved
        if not (
            _UNKNOWN_READ_KEY_NOTE in note
            and any(f"(line {line})" in note for line in keyed_lines)
        )
    ]
    return replace(bundle, scenarios=scenarios, unresolved=unresolved)


def _with_open_modes(bundle: FixtureBundle, surface: MockSurface) -> FixtureBundle:
    """`bundle` with the OPEN fixtures of each file opened in several modes
    (`split_open_files`) keyed `<file> <mode>` by the site at their line,
    so a case that fails the OPEN EXTEND (35) does not fail the OPEN OUTPUT
    that creates the file, or the OPEN INPUT that reads it back. Their
    file-level call counts are dropped; `_with_site_call_counts` restores
    one per mode."""
    split = split_open_files(surface)
    if not split:
        return bundle
    sites = {
        (site.keys[0].upper(), site.line): site
        for site in surface.boundary_sites
        if site.category is MockCategory.OPEN and len(site.keys) == 1
    }
    dropped = {f"{MockCategory.OPEN.value}:{name}" for name in split}
    scenarios = []
    for scenario in bundle.scenarios:
        fixtures = []
        for fixture in scenario.fixtures:
            name = fixture.key.upper()
            if fixture.category == MockCategory.OPEN.value and name in split:
                site = sites.get((name, fixture.line or 0))
                key = open_site_key(site, split) if site is not None else None
                if key is not None:
                    fixture = replace(fixture, key=key.upper())
            fixtures.append(fixture)
        expectations = [
            e
            for e in scenario.expectations
            if not (e.kind == "call_count" and e.ref.upper() in dropped)
        ]
        scenarios.append(
            replace(scenario, fixtures=fixtures, expectations=expectations)
        )
    return replace(bundle, scenarios=scenarios)


def _fit_read_fixture(
    fixture: BoundaryFixture, site: BoundarySite, surface: MockSurface
) -> BoundaryFixture:
    """One READ fixture fitted to its site's form (`_with_read_forms`)."""
    form = site.read_form or "NEXT"
    keyed = form == "KEY" or form.startswith("KEY ")
    impossible = "1" if keyed else "2"
    status = {
        name: ("00" if code.startswith(impossible) else code)
        for name, code in fixture.status.items()
    }
    if not keyed:
        return replace(fixture, status=status)
    select = surface.file_selects.get(site.keys[0].upper())
    key_field = form[len("KEY ") :] if form != "KEY" else None
    if key_field is None and select is not None and select.organization == "INDEXED":
        key_field = select.record_key
    layout = [
        spec
        for spec in fixture.layout
        if key_field is None or str(spec.name).upper() != key_field
    ]
    unresolved = [
        note for note in fixture.unresolved if _UNKNOWN_READ_KEY_NOTE not in note
    ]
    return replace(fixture, status=status, layout=layout, unresolved=unresolved)


def _with_site_call_counts(
    bundle: FixtureBundle, surface: MockSurface
) -> FixtureBundle:
    """`bundle` with one `call_count` per fixture (per call site) for every
    mocked (category, key) the bundle gave none.

    Before 3.1, lu cobol counted every fixture: 1 for a CALL or a
    status-only boundary, and the row count (plus the call that hits end of
    file, when the statement has AT END) for one that is fed rows. Since
    3.1 (lu cobol #363) it writes one count per (category, key), and
    only when control flow makes it exact. `generate` does that exactness
    analysis itself, per case and entry (`_conditional_call_count_keys`),
    and adds counts the bundle cannot know (the extra MQGET or DL/I call
    that ends a drain loop, a FILE STATUS read loop's end-of-file read), so
    it needs a count to start from for every mocked key: a key the bundle
    left uncounted gets the per-site counts back, and the analysis demotes
    them to a commented VERIFY or corrects them as before. A count the
    bundle did write is kept as it is. An "error status" or "file status"
    scenario is left alone: there the bundle drops counts because the
    failure path makes them untrue, which no per-site count can repair --
    a happy-path READ NEXT count on a case whose START failed is a VERIFY
    the generated case cannot pass (issue #430)."""
    scenarios = []
    for scenario in bundle.scenarios:
        if _is_failure_path_scenario(scenario.name):
            scenarios.append(scenario)
            continue
        counted = {e.ref for e in scenario.expectations if e.kind == "call_count"}
        added = [
            Expectation(
                kind="call_count",
                ref=f"{fixture.category}:{fixture.key}",
                value=_site_call_count(fixture, surface),
                note="one per call site, restored by lu mock",
            )
            for fixture in scenario.fixtures
            if f"{fixture.category}:{fixture.key}" not in counted
        ]
        added += _sql_statement_counts(scenario.expectations, counted, surface)
        if added:
            scenario = replace(scenario, expectations=[*scenario.expectations, *added])
        scenarios.append(scenario)
    return replace(bundle, scenarios=scenarios)


def _sql_statement_counts(
    expectations: Sequence[Expectation], counted: set[str], surface: MockSurface
) -> list[Expectation]:
    """A count for each SQL statement the bundle gives no fixture, only a
    stub (an INSERT, UPDATE or DELETE: nothing comes back but SQLCODE):
    one per statement site of that key. The exactness analysis demotes it
    to a comment where the statement may not run once, as for any count."""
    added: list[Expectation] = []
    for expectation in expectations:
        category, _, key = expectation.ref.partition(":")
        if (
            expectation.kind != "stub"
            or category != MockCategory.SQL.value
            or expectation.ref in counted
        ):
            continue
        sites = sum(
            1
            for site in surface.boundary_sites
            if site.category is MockCategory.SQL
            and _starts_with_name(
                " ".join((site.match_text or "").upper().split()), key
            )
        )
        if sites:
            counted.add(expectation.ref)
            added.append(
                Expectation(
                    kind="call_count",
                    ref=expectation.ref,
                    value=sites,
                    note="one per statement site, added by lu mock",
                )
            )
    return added


def _site_call_count(fixture: BoundaryFixture, surface: MockSurface) -> int:
    """The count lu cobol before 3.1 gave one fixture (see
    `_with_site_call_counts`)."""
    if fixture.direction == "STATUS_ONLY" or fixture.category in (
        MockCategory.CALL.value,
        MockCategory.DYNCALL.value,
    ):
        return 1
    at_end = fixture.terminal is not None
    for site in surface.boundary_sites:
        if (
            site.category is not None
            and site.category.value == fixture.category
            and site.line == fixture.line
        ):
            at_end = bool(getattr(site.statement, ClauseAttr.AT_END, None))
            break
    return len(fixture.sequence) + (1 if at_end else 0)


#: `error status: <VERB> <KEY> <condition>[-<n>]`, lucille cobol's name for
#: a scenario that makes one boundary fail.
_ERROR_SCENARIO_RE = re.compile(
    r"^error status: (?P<verb>[A-Z-]+) (?P<key>\S+) (?P<condition>.+?)(?:-\d+)?$",
    re.IGNORECASE,
)


def _first_site(surface: MockSurface, verb: str, key: str) -> BoundarySite | None:
    """The first boundary site of category `verb` keyed `key`."""
    for site in surface.boundary_sites:
        if (
            site.category is not None
            and site.category.value == verb
            and key in (k.upper() for k in site.keys)
        ):
            return site
    return None


def _failing_code(verb: str, condition: str) -> str | None:
    """The outcome an error scenario's condition means, or None for one
    this pass does not supply: a CALL's ON EXCEPTION / ON OVERFLOW is
    "EX"; INVALID KEY is 22 (duplicate key) for a WRITE, else 23 (record
    not found); AT END is 10."""
    condition = condition.upper()
    if verb == "CALL" and condition in ("ON EXCEPTION", "ON OVERFLOW"):
        return "EX"
    if condition == "INVALID KEY":
        return "22" if verb == "WRITE" else "23"
    if condition == "AT END":
        return "10"
    return None


def _with_error_outcomes(bundle: FixtureBundle, surface: MockSurface) -> FixtureBundle:
    """`bundle` with each "error status" scenario's failure in its fixtures.

    lu cobol names a scenario after the failure it targets (`error
    status: CALL RATESUB ON EXCEPTION`, `error status: DELETE TFIL INVALID
    KEY`) but writes the failing status only where the statement has a
    status field: a file's FILE STATUS. A CALL has none, nor has a file
    declared without one, so their fixtures came out as the happy path's,
    the case never took the error branch it is named for, and `generate`
    dropped it as identical to an earlier case. Here each fixture of the
    named boundary that reports success gets the failure: in its own status
    field when it has one, else in `UT-MOCK-STATUS`, the outcome a mock body
    sets for a statement without one. A scenario where lu cobol already
    failed one of those fixtures (the one site of several it targets) is
    left as it is. A boundary the bundle gives no fixture at all (a WRITE or
    REWRITE: what it sends out is the program's, so lu cobol only
    stubs it) gets one carrying just the failure, at its first site."""
    scenarios = []
    for scenario in bundle.scenarios:
        match = _ERROR_SCENARIO_RE.match(scenario.name)
        code = (
            _failing_code(match.group("verb").upper(), match.group("condition"))
            if match
            else None
        )
        if match is None or code is None:
            scenarios.append(scenario)
            continue
        verb, key = match.group("verb").upper(), match.group("key").upper()
        targeted = [
            fixture
            for fixture in scenario.fixtures
            if fixture.category == verb and fixture.key.upper() == key
        ]
        if any(
            code_ not in _DEFAULT_SUCCESS_CODES
            for fixture in targeted
            for code_ in fixture.status.values()
        ):
            # lu cobol gave the failure to the site it targets (one of
            # several of the key): the other sites keep succeeding.
            scenarios.append(scenario)
            continue
        fixtures = []
        for fixture in scenario.fixtures:
            if not any(fixture is t for t in targeted):
                fixtures.append(fixture)
                continue
            field = next(iter(fixture.status), MOCK_OUTCOME_FIELD)
            fixtures.append(replace(fixture, status={**fixture.status, field: code}))
        if not targeted and (site := _first_site(surface, verb, key)) is not None:
            fixtures.append(
                BoundaryFixture(
                    category=verb,
                    key=key,
                    paragraph=site.paragraph_name,
                    line=site.line,
                    direction="STATUS_ONLY",
                    status={MOCK_OUTCOME_FIELD: code},
                )
            )
        scenarios.append(replace(scenario, fixtures=fixtures))
    return replace(bundle, scenarios=scenarios)


def _with_accept_keys(bundle: FixtureBundle) -> FixtureBundle:
    """`bundle` with every ACCEPT fixture and expectation keyed on the
    target's data-name, as lu mock keys the site (issue #311):
    lu cobol keys it on the whole target (`FLD OF REC-B`, `WS-ENT ( WS-I
    )`), which no `MOCK ACCEPT` line can spell. Two fixtures that now share
    a key (`ACCEPT FLD OF REC-A` and `OF REC-B`) keep the first: one MOCK
    answers both sites; their call counts are summed downstream."""
    prefix = f"{MockCategory.ACCEPT.value}:"
    scenarios = []
    for scenario in bundle.scenarios:
        fixtures: list[BoundaryFixture] = []
        seen: set[str] = set()
        for fixture in scenario.fixtures:
            if fixture.category == MockCategory.ACCEPT.value:
                key = accept_key(fixture.key)
                if key in seen:
                    continue
                seen.add(key)
                fixture = replace(fixture, key=key)
            fixtures.append(fixture)
        expectations = [
            (
                replace(e, ref=prefix + accept_key(e.ref[len(prefix) :]))
                if e.ref.startswith(prefix)
                else e
            )
            for e in scenario.expectations
        ]
        scenarios.append(
            replace(scenario, fixtures=fixtures, expectations=expectations)
        )
    return replace(bundle, scenarios=scenarios)


def _starts_with_name(text: str, key: str) -> bool:
    """Whether *text* starts with *key* and the name it ends on ends there
    too (``DELETE FROM CUST`` is no prefix of ``DELETE FROM CUSTOMER_X``)."""
    if not text.startswith(key):
        return False
    rest = text[len(key) : len(key) + 1]
    return not (rest and (rest.isalnum() or rest in "_#@$-"))
