"""Boundary coverage: of the program's mockable boundaries, which the suite
reached, and which of those a VERIFY pins.

`lucille mock run --boundary-coverage FILE` builds the suite with a SITE
marker on every mocked boundary site (`splicer.naming.site_marker_lines`):
the first time a case reaches a site it prints `__LUCILLE__ SITE:
<line>`, parsed into `TestResult.site_hits`. This module sets those hits
against every boundary site `analysis.mock_surface` found:

* the denominator is every site with a mock category (CALL, file I/O,
  EXEC SQL/CICS/DLI, ACCEPT, SORT/MERGE, Report Writer): what the program
  says to the world outside it. Detected-but-unmockable sites (a dynamic
  CALL with no identifier, INVOKE, ...) are counted apart: no suite can
  reach them, so they would only lower the figure;
* a site is *reached* when at least one case printed its marker. A site no
  case mocks is never spliced, so it can only be unreached (the refusal
  gate refuses a case that could reach it unmocked);
* a reached site is *verified* when a case whose own calls reached it (not
  only its BEFORE-EACH / AFTER-EACH PERFORMs, which a VERIFY does not
  count) VERIFYs (count or order) a mock answering it. A site that is reached but never verified
  is exercised without the suite saying what it expects of it: its calls
  could double or vanish and every test would still pass.

Line coverage says which statements ran; this says which conversations
with the outside world the suite pinned down, the number that matters for
a program whose job is mostly its boundaries.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lucille.core.output import render
from lucille.mock.analysis.refusal import directive_matches_site
from lucille.mock.model import EXEC_CATEGORIES, MockCategory

if TYPE_CHECKING:
    from lucille.mock.analysis.mock_surface import BoundarySite, MockSurface
    from lucille.mock.model import MockTestSuite
    from lucille.mock.report.results import TestSuiteResult

BOUNDARY_COVERAGE_JSON_VERSION = 1

#: Normalized line -> (file name or None for the program itself, line).
Origin = tuple[str | None, int] | None


@dataclass
class SiteCoverage:
    line: int
    """The site's line in the normalized source (what the marker carries)."""
    label: str
    category: str
    keys: tuple[str, ...]
    paragraph: str
    origin: Origin = None
    cases: list[str] = field(default_factory=list)
    """Names of the cases that reached the site, in run order."""
    verified: bool = False
    quoted: bool = False
    """Keys written as literals in a .cut (`CALL "X"`, `SQL "SELECT"`)."""

    @property
    def reached(self) -> bool:
        return bool(self.cases)

    def describe(self) -> str:
        keys = " ".join(f'"{key}"' if self.quoted else key for key in self.keys)
        return f"{self.label} {keys}".strip()


@dataclass
class BoundaryCoverage:
    sites: list[SiteCoverage]
    unmockable: int = 0

    @property
    def total(self) -> int:
        return len(self.sites)

    @property
    def reached(self) -> int:
        return sum(1 for site in self.sites if site.reached)

    @property
    def verified(self) -> int:
        return sum(1 for site in self.sites if site.verified)

    @property
    def percent(self) -> float:
        """Reached share of the boundaries; 100 for a program with none."""
        return 100.0 if not self.sites else 100.0 * self.reached / self.total

    def by_category(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for site in self.sites:
            row = out.setdefault(
                site.category, {"boundaries": 0, "reached": 0, "verified": 0}
            )
            row["boundaries"] += 1
            row["reached"] += int(site.reached)
            row["verified"] += int(site.verified)
        return out


def _quoted_categories() -> Any:

    return frozenset({MockCategory.CALL, *EXEC_CATEGORIES})


def _program_sites(surface: MockSurface) -> tuple[list[BoundarySite], int]:
    """The mockable sites (one per statement, in source order) and the
    count of unmockable ones."""
    seen: set[int] = set()
    sites: list[BoundarySite] = []
    unmockable = 0
    for site in surface.boundary_sites:
        if id(site.statement) in seen:
            continue
        seen.add(id(site.statement))
        if site.category is None:
            unmockable += 1
        else:
            sites.append(site)
    sites.sort(key=lambda site: site.line)
    return sites, unmockable


def measure(
    surface: MockSurface,
    suite: MockTestSuite,
    suite_result: TestSuiteResult,
    lookup: Callable[[int], Origin] = lambda line: None,
) -> BoundaryCoverage:
    """Boundary coverage of one run. `suite` is the suite as run (the same
    case order as the driver's ids), `lookup` maps a normalized line to its
    original file and line for the report."""

    quoted_categories = _quoted_categories()
    sites, unmockable = _program_sites(surface)
    measured: list[tuple[BoundarySite, SiteCoverage]] = [
        (
            site,
            SiteCoverage(
                line=site.line,
                label=site.label,
                category=site.category.keyword,
                keys=tuple(site.keys),
                paragraph=site.paragraph_name,
                origin=lookup(site.line),
                quoted=site.category in quoted_categories,
            ),
        )
        for site in sites
        if site.category is not None  # `_program_sites` keeps none without
    ]
    # A marker carries a line. Two sites on one line (a sentence of two
    # statements) are never both spliced -- the refusal gate refuses such a
    # site -- but each still counts in the denominator.
    by_line: dict[int, list[tuple[BoundarySite, SiteCoverage]]] = {}
    for pair in measured:
        by_line.setdefault(pair[0].line, []).append(pair)
    for result in suite_result.results:
        case = _case_of(suite, result.case_id)
        own = set(result.own_site_hits)
        for line in dict.fromkeys(result.site_hits):
            for site, coverage in by_line.get(line, []):
                coverage.cases.append(result.case_name)
                # A VERIFY counts only the case's own calls: a site only a
                # BEFORE-EACH / AFTER-EACH PERFORM reached is not pinned.
                if case is None or coverage.verified or line not in own:
                    continue
                answering = {
                    (directive.category, directive.key)
                    for directive in case.mocks
                    if directive_matches_site(directive, site)
                }
                coverage.verified = any(
                    answering.intersection(verification.keys())
                    for verification in case.verifications
                )
    return BoundaryCoverage(
        sites=[coverage for _, coverage in measured], unmockable=unmockable
    )


def _case_of(suite: MockTestSuite, case_id: str) -> Any:
    """The test case a driver case id ("001") names, None for an id that
    is not one (the suite phase)."""
    try:
        index = int(case_id)
    except ValueError:
        return None
    if 1 <= index <= len(suite.test_cases):
        return suite.test_cases[index - 1]
    return None


def _where(site: SiteCoverage) -> str:
    if site.origin is None:
        return f"line {site.line} (normalized)"
    file, line = site.origin
    return f"{file}:{line}" if file else f"line {line}"


def format_boundary_coverage_json(
    coverage: BoundaryCoverage,
    cut_file: str,
    program_file: str,
    cases_run: int,
) -> str:
    def site_json(site: SiteCoverage) -> dict[str, Any]:
        file, line = site.origin if site.origin is not None else (None, None)
        return {
            "line": line,
            "file": file,
            "normalizedLine": site.line,
            "category": site.category,
            "label": site.label,
            "keys": list(site.keys),
            "paragraph": site.paragraph,
            "reached": site.reached,
            "verified": site.verified,
            "cases": site.cases,
        }

    document = {
        "version": BOUNDARY_COVERAGE_JSON_VERSION,
        "cutFile": cut_file,
        "programFile": program_file,
        "casesRun": cases_run,
        "summary": {
            "boundaries": coverage.total,
            "reached": coverage.reached,
            "verified": coverage.verified,
            "percent": round(coverage.percent, 2),
            "unmockable": coverage.unmockable,
        },
        "byCategory": coverage.by_category(),
        "sites": [site_json(site) for site in coverage.sites],
    }
    return render(document)


def format_boundary_coverage_console(coverage: BoundaryCoverage) -> str:
    lines = [
        f"Boundary coverage: {coverage.reached}/{coverage.total} boundaries "
        f"reached ({coverage.percent:.1f}%), {coverage.verified} pinned by a VERIFY"
    ]
    if coverage.unmockable:
        lines.append(
            f"  ({coverage.unmockable} detected boundary statement(s) cannot be "
            "mocked and are not counted)"
        )
    unreached = [site for site in coverage.sites if not site.reached]
    if unreached:
        lines.append("  not reached by any case:")
        lines.extend(
            f"    {_where(site)}  {site.describe()}  ({site.paragraph})"
            for site in unreached
        )
    unverified = [site for site in coverage.sites if site.reached and not site.verified]
    if unverified:
        lines.append("  reached, but no VERIFY says how often or in what order:")
        lines.extend(
            f"    {_where(site)}  {site.describe()}  ({site.paragraph})"
            for site in unverified
        )
    return "\n".join(lines)
