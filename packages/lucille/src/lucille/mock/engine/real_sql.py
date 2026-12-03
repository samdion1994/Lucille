"""Static validation & runtime wiring for `USE REAL SQL` (`lucille.mock.engine`).

At ``lu mock lint`` / ``lu mock run`` check time, :func:`expand_real_sql`
validates every reachable ``EXEC SQL`` statement in a ``USE REAL SQL`` test
case against :func:`~lucille.mock.runtime.db2_sqlite.validate_db2_sql`:

* Any statement already matched by an explicit ``MOCK SQL`` directive stays
  mocked (hybrid coexistence: override just the one untranslatable statement).
* Any other reachable untranslatable statement is refused fail-closed with
  ``UNTRANSLATABLE_SQL`` and a targeted ``MOCK SQL`` suggestion.
* Every translatable reachable ``EXEC SQL`` statement receives a synthesized
  ``MockDirective(category=MockCategory.SQL, key=..., real_sql=True)`` so the
  splicer dispatches it through the Phase 2 runtime broker to
  :class:`~lucille.mock.runtime.db2_sqlite.Db2SqliteEngine`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.core.paths import is_within_directory
from lucille.mock.analysis.refusal._gates import _exec_match_form, matching_directives
from lucille.mock.analysis.refusal._reachability import _reachable_paragraphs
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
    RealSql,
)
from lucille.mock.runtime.db2_sqlite import (
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    validate_db2_sql,
)


def _check_real_sql_path(
    raw_path: str | None,
    *,
    kind: str,
    cut_dir: Path,
    anchor: Path,
    case_name: str,
    line: int,
) -> str | None:
    if raw_path is None:
        return None
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return (
            f"refused (REAL_SQL_PATH_OUTSIDE_ROOT): TESTCASE {case_name!r} "
            f"(.cut line {line}): USE REAL SQL {kind} path {raw_path!r} must "
            "be relative to the .cut file"
        )
    resolved = cut_dir / candidate
    if not is_within_directory(resolved, anchor):
        return (
            f"refused (REAL_SQL_PATH_OUTSIDE_ROOT): TESTCASE {case_name!r} "
            f"(.cut line {line}): USE REAL SQL {kind} path {raw_path!r} "
            f"escapes {anchor}"
        )
    if not resolved.is_file():
        if kind == "FROM":
            return (
                f"refused (REAL_SQL_DDL_NOT_FOUND): TESTCASE {case_name!r} "
                f"(.cut line {line}): USE REAL SQL FROM {raw_path!r} does not exist"
            )
        return (
            f"refused (REAL_SQL_SEED_NOT_FOUND): TESTCASE {case_name!r} "
            f"(.cut line {line}): USE REAL SQL SEED {raw_path!r} does not exist"
        )
    return None


def _reachable_sql_sites(ast: Any, surface: Any, case: MockTestCase) -> list[Any]:
    sql_sites = [
        site for site in surface.boundary_sites if site.category is MockCategory.SQL
    ]
    if not sql_sites:
        return []
    reachable: set[str] = set()
    targets: list[tuple[str, str | None]] = [
        (step.target, step.thru) for step in case.steps if step.kind == "PERFORM"
    ]
    if case.perform_target:
        targets.append((case.perform_target, case.perform_thru))
    for target, thru in targets:
        found, _ = _reachable_paragraphs(ast, target, thru)
        reachable.update(name.upper() for name in found)
    if not reachable:
        return sql_sites
    return [
        site
        for site in surface.sites_in(reachable)
        if site.category is MockCategory.SQL
    ]


def _expand_case_real_sql(
    case: MockTestCase,
    ast: Any,
    surface: Any,
    cut_dir: Path,
    anchor: Path,
) -> tuple[list[str], bool]:
    real_sql = case.real_sql
    if real_sql is None:
        return [], False
    problems: list[str] = []
    for kind, path_val in (("FROM", real_sql.ddl), ("SEED", real_sql.seed)):
        err = _check_real_sql_path(
            path_val,
            kind=kind,
            cut_dir=cut_dir,
            anchor=anchor,
            case_name=case.name,
            line=real_sql.line,
        )
        if err is not None:
            problems.append(err)
    if problems:
        return problems, False
    own: list[MockDirective] = []
    seen_forms: set[str] = set()
    for site in _reachable_sql_sites(ast, surface, case):
        if matching_directives(case.mocks, site):
            # Explicit MOCK SQL takes precedence (hybrid coexistence).
            continue
        raw_sql = (site.match_text or "").strip()
        issue = validate_db2_sql(raw_sql)
        if issue is not None:
            problems.append(
                f"refused ({issue.code}): TESTCASE {case.name!r}: "
                f"line {site.line}: {issue.reason} -- {issue.suggestion}"
            )
            continue
        form = _exec_match_form(raw_sql)
        if form not in seen_forms:
            seen_forms.add(form)
            own.append(
                MockDirective(
                    category=MockCategory.SQL,
                    key=raw_sql,
                    real_sql=True,
                )
            )
    if own:
        case.mocks = [*case.mocks, *own]
    return problems, bool(own)


def expand_real_sql(
    suite: MockTestSuite,
    ast: Any,
    surface: Any,
    cut_path: Path,
    out: Any,
    *,
    root: Path | None = None,
) -> list[str]:
    """Validate and expand ``USE REAL SQL`` cases in *suite*.

    Returns refusal problem lines (empty when clean) and sets
    ``out.uses_broker = True`` when at least one SQL site is broker-dispatched.
    """
    cut_dir = cut_path.resolve().parent
    anchor = (root or cut_dir).resolve()
    problems: list[str] = []
    uses_broker = False
    for case in suite.test_cases:
        if case.real_sql is None:
            continue
        case_problems, case_broker = _expand_case_real_sql(
            case, ast, surface, cut_dir, anchor
        )
        problems.extend(case_problems)
        uses_broker = uses_broker or case_broker
    if uses_broker:
        out.uses_broker = True
    return problems


def build_real_sql_handler(
    real_sql: RealSql,
    cut_dir: Path,
    *,
    current_date: str | None = None,
) -> Db2SqliteBrokerHandler:
    """Instantiate an isolated :class:`Db2SqliteBrokerHandler` for *real_sql*."""
    engine = Db2SqliteEngine(current_date=current_date)
    if real_sql.ddl is not None:
        engine.load_ddl(cut_dir / real_sql.ddl)
    if real_sql.seed is not None:
        seed_path = cut_dir / real_sql.seed
        if seed_path.suffix.lower() == ".json":
            engine.seed_json(seed_path)
        else:
            engine.seed_csv(seed_path.stem.upper(), seed_path)
    return Db2SqliteBrokerHandler(engine)
