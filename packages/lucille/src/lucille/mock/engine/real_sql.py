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

import sqlite3
from collections.abc import Mapping, Sequence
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
from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.db2_sqlite import (
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    UnsupportedDdl,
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


def reachable_sites(
    ast: Any,
    surface: Any,
    case: MockTestCase,
    hook_steps: Sequence[Any] = (),
    category: MockCategory = MockCategory.SQL,
) -> list[Any]:
    """The sites of *category* *case* reaches: through its own PERFORMs and
    through the BEFORE-EACH / AFTER-EACH PERFORMs (*hook_steps*), which run
    inside the case with the case's mocks."""
    sql_sites = [site for site in surface.boundary_sites if site.category is category]
    if not sql_sites:
        return []
    reachable: set[str] = set()
    targets: list[tuple[str, str | None]] = [
        (step.target, step.thru)
        for step in (*hook_steps, *case.steps)
        if step.kind == "PERFORM"
    ]
    if case.perform_target:
        targets.append((case.perform_target, case.perform_thru))
    for target, thru in targets:
        found, _ = _reachable_paragraphs(ast, target, thru)
        reachable.update(name.upper() for name in found)
    if not reachable:
        return sql_sites
    return [site for site in surface.sites_in(reachable) if site.category is category]


def _ddl_problem(ddl_path: Path) -> str | None:
    """Why the SQLite emulation cannot load *ddl_path* as it stands (a
    fixed-point column it could not keep exactly), found at check time so
    the run never returns a rounded value as a success."""
    engine = Db2SqliteEngine()
    try:
        engine.load_ddl(ddl_path)
    except (UnsupportedDdl, sqlite3.Error) as exc:
        return str(exc)
    finally:
        engine.close()
    return None


def _seed_problem(real_sql: RealSql, cut_dir: Path) -> str | None:
    """Why the seed of *real_sql* does not load into its tables (a row the
    table refuses: a duplicate key, a null in a NOT NULL column, a value
    beyond its column; a file that does not read), found at check time so
    the run never stops on a traceback."""
    try:
        handler = build_real_sql_handler(real_sql, cut_dir)
    except (UnsupportedDdl, sqlite3.Error, ValueError, OSError) as exc:
        return str(exc)
    handler.engine.close()
    return None


def _schema_refusal(case: MockTestCase, real_sql: Any, cut_dir: Path) -> str | None:
    """Why the case's DDL or seed rows cannot be loaded, or None."""
    if real_sql.ddl is not None:
        unsupported = _ddl_problem(cut_dir / real_sql.ddl)
        if unsupported is not None:
            return (
                f"refused (REAL_SQL_DDL_UNSUPPORTED): TESTCASE {case.name!r} "
                f"(.cut line {real_sql.line}): USE REAL SQL FROM "
                f"{real_sql.ddl!r}: {unsupported}"
            )
    if real_sql.seed is not None:
        refused = _seed_problem(real_sql, cut_dir)
        if refused is not None:
            return (
                f"refused (REAL_SQL_SEED_REFUSED): TESTCASE {case.name!r} "
                f"(.cut line {real_sql.line}): USE REAL SQL SEED "
                f"{real_sql.seed!r}: {refused}"
            )
    return None


def _expand_case_real_sql(
    case: MockTestCase,
    ast: Any,
    surface: Any,
    cut_dir: Path,
    anchor: Path,
    hook_steps: Sequence[Any] = (),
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
            # a profile's paths stay inside the profile's own folder
            anchor=Path(real_sql.anchor).resolve() if real_sql.anchor else anchor,
            case_name=case.name,
            line=real_sql.line,
        )
        if err is not None:
            problems.append(err)
    if problems:
        return problems, False
    refused = _schema_refusal(case, real_sql, cut_dir)
    if refused is not None:
        return [refused], False
    own: list[MockDirective] = []
    seen_forms: set[str] = set()
    for site in reachable_sites(ast, surface, case, hook_steps):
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
            case,
            ast,
            surface,
            cut_dir,
            anchor,
            [*suite.before_each_steps, *suite.after_each_steps],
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
    cursors: Mapping[str, str] | None = None,
) -> Db2SqliteBrokerHandler:
    """Instantiate an isolated :class:`Db2SqliteBrokerHandler` for *real_sql*.

    *cursors* (`db2_sqlite.declared_cursors`): the program's cursor
    declarations, registered once the schema is loaded, since a DECLARE is
    not a statement the program runs."""
    engine = Db2SqliteEngine(current_date=current_date)
    if real_sql.ddl is not None:
        engine.load_ddl(cut_dir / real_sql.ddl)
    if real_sql.seed is not None:
        seed_path = cut_dir / real_sql.seed
        if seed_path.suffix.lower() == ".json":
            engine.seed_json(seed_path)
        else:
            engine.seed_csv(seed_path.stem.upper(), seed_path)
    for declaration in (cursors or {}).values():
        engine.execute_sql(declaration)
    return Db2SqliteBrokerHandler(engine)


def build_shared_sql_handler(
    engine: Db2SqliteEngine,
    cursors: Mapping[str, str] | None = None,
    *,
    replace_cursors: bool = True,
) -> Db2SqliteBrokerHandler:
    """Wrap an externally managed :class:`Db2SqliteEngine` as a broker handler.

    Registers the program's declared *cursors* on *engine* (replacing any
    previous program's declarations when *replace_cursors* is True) without
    taking ownership of the engine's lifecycle.
    """
    if cursors is not None:
        engine.register_cursors(cursors, replace=replace_cursors)
    return Db2SqliteBrokerHandler(engine)


#: The request field `splicer.broker_splice` names the asking case in.
_CASE_FIELD = "__CASE"


class RealSqlCaseRouter:
    """The broker handler of a `lu mock run`: each `USE REAL SQL` test case
    gets its own database, built from its FROM and SEED the first time the
    case asks, so no case sees what another one wrote.

    When *shared_engine* is provided (e.g. a batch job step running against
    one persistent database across steps), every `USE REAL SQL` case routes
    to *shared_engine* and :meth:`close` leaves *shared_engine* open.
    """

    def __init__(
        self,
        suite: MockTestSuite,
        cut_dir: Path,
        cursors: Mapping[str, str] | None = None,
        *,
        shared_engine: Db2SqliteEngine | None = None,
    ) -> None:
        self._real = {
            f"{index:03d}": case.real_sql
            for index, case in enumerate(suite.test_cases, start=1)
            if case.real_sql is not None
        }
        self._cut_dir = cut_dir
        self._cursors = dict(cursors or {})
        self._shared_engine = shared_engine
        self._shared_handler: Db2SqliteBrokerHandler | None = None
        self._handlers: dict[str, Db2SqliteBrokerHandler] = {}

    def _case_handler(self, case_id: str) -> Db2SqliteBrokerHandler | None:
        real_sql = self._real.get(case_id)
        if real_sql is None:
            return None
        if self._shared_engine is not None:
            if self._shared_handler is None:
                self._shared_handler = build_shared_sql_handler(
                    self._shared_engine, self._cursors
                )
            return self._shared_handler
        handler = self._handlers.get(case_id)
        if handler is None:
            handler = build_real_sql_handler(
                real_sql, self._cut_dir, cursors=self._cursors
            )
            self._handlers[case_id] = handler
        return handler

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        case_id = request.fields.get(_CASE_FIELD, "")
        handler = self._case_handler(case_id)
        if handler is None:
            return BrokerResponse(
                seq=request.seq,
                status="-901",
                fields={
                    "SQLCODE": "-901",
                    "SQLSTATE": "58004",
                    "SQLERRMC": f"no USE REAL SQL database for case {case_id}",
                },
            )
        return handler.handle(request)

    def close(self) -> None:
        for handler in self._handlers.values():
            handler.engine.close()
        self._handlers.clear()
        self._shared_handler = None
