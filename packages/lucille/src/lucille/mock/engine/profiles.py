"""Explicit opt-in mock profiles (`USE PROFILE "<name>"`) for `.cut` suites.

Suites opt into reusable mock sets defined under ``[mock.profiles.<name>]``
in ``lucille.toml`` by writing ``USE PROFILE "<name>"``. No profile is ever
applied implicitly: active profiles are recorded on
:class:`~lucille.mock.engine.checks.StaticCheckResult` and surfaced in CLI
notes. Case-level ``MOCK`` blocks always override profile mocks for the same
``(category, key)``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
    RealFile,
    RealSql,
)
from lucille.mock.project.config import MockProfile


def _wrap_mock_snippets(snippets: tuple[str, ...]) -> str:
    body = "\n".join(snippets)
    return (
        'TESTSUITE "PROFILE"\n'
        "BEFORE-EACH\n"
        f"{body}\n"
        "END-BEFORE\n"
        'TESTCASE "placeholder"\n'
        "    PERFORM MAIN-PARA\n"
    )


def _from_cut_dir(
    path: str | None, profile_dir: Path, cut_dir: Path | None
) -> str | None:
    """*path*, written relative to the profile ``.cut``, as the suite's
    ``.cut`` folder reaches it (an absolute path stays as it is)."""
    if path is None or cut_dir is None or Path(path).is_absolute():
        return path
    return os.path.relpath(profile_dir / path, cut_dir).replace(os.sep, "/")


def _rebase(
    directive: MockDirective, profile_dir: Path, cut_dir: Path | None
) -> MockDirective:
    """The paths of a profile's directive, made relative to the suite: a
    ``FROM CSV`` reads from the profile's folder, a ``USE REAL CALL ...
    FROM`` names its source as the suite's ``.cut`` reaches it."""
    for source in directive.csv_rows:
        source.base = str(profile_dir)
    directive.real_source = _from_cut_dir(directive.real_source, profile_dir, cut_dir)
    return directive


def _real_uses(
    case: MockTestCase, profile_dir: Path, cut_dir: Path | None
) -> tuple[list[RealFile], RealSql | None]:
    """The USE REAL FILE / USE REAL SQL of a profile's BEFORE-EACH (on its
    placeholder case), their paths made relative to the suite's ``.cut``."""
    files = [
        replace(
            f,
            source=_from_cut_dir(f.source, profile_dir, cut_dir),
            anchor=str(profile_dir),
        )
        for f in case.real_files
    ]
    sql = case.real_sql
    if sql is not None:
        sql = replace(
            sql,
            ddl=_from_cut_dir(sql.ddl, profile_dir, cut_dir),
            seed=_from_cut_dir(sql.seed, profile_dir, cut_dir),
            anchor=str(profile_dir),
        )
    return files, sql


def resolve_profile_mocks(
    profile: MockProfile,
    cut_dir: Path | None = None,
    reals: list[tuple[list[RealFile], RealSql | None]] | None = None,
) -> list[MockDirective]:
    """Parse all ``MOCK`` directives declared by *profile* (inline + cut file).

    A profile ``.cut``'s paths are relative to it: they are rebased on
    *cut_dir*, the suite's folder. Its BEFORE-EACH ``USE REAL FILE`` /
    ``USE REAL SQL`` are appended to *reals* when given."""
    directives: list[MockDirective] = []
    if profile.cut_path is not None:
        if not profile.cut_path.is_file():
            raise FileNotFoundError(
                f"profile {profile.name!r} cut file {profile.cut_path} does not exist"
            )
        suite = parse_cut(profile.cut_path.read_text(encoding="utf-8"))
        profile_dir = profile.cut_path.resolve().parent
        found = [
            *suite.before_all_mocks,
            *suite.before_each_mocks,
            *(d for case in suite.test_cases for d in case.mocks),
        ]
        # a BEFORE-EACH mock is also in each case's mocks: rebase it once
        unique = list({id(d): d for d in found}.values())
        for directive in unique:
            _rebase(directive, profile_dir, cut_dir)
        directives.extend(found)
        if reals is not None and suite.test_cases:
            reals.append(_real_uses(suite.test_cases[0], profile_dir, cut_dir))
    if profile.mocks:
        wrapped = _wrap_mock_snippets(profile.mocks)
        suite = parse_cut(wrapped)
        directives.extend(suite.before_each_mocks)
    return directives


def _apply_real_uses(
    suite: MockTestSuite, reals: list[tuple[list[RealFile], RealSql | None]]
) -> None:
    for case in suite.test_cases:
        for files, sql in reals:
            own = {f.file.upper() for f in case.real_files}
            case.real_files.extend(f for f in files if f.file.upper() not in own)
            if case.real_sql is None and sql is not None:
                case.real_sql = sql


def _slot(directive: MockDirective) -> tuple[object, str]:
    """What one directive mocks. A static CALL literal matches its site
    exactly (`"worker"` and `"WORKER"` are two programs); every other
    category matches without regard to case."""
    if directive.category is MockCategory.CALL:
        return (directive.category, directive.key)
    return (directive.category, directive.key.upper())


def _dedup_directives(directives: list[MockDirective]) -> list[MockDirective]:
    seen: set[tuple[object, str]] = set()
    out: list[MockDirective] = []
    for d in directives:
        key = _slot(d)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def apply_profiles(
    suite: MockTestSuite,
    profiles: Mapping[str, MockProfile],
    cut_dir: Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Expand ``suite.profiles`` into ``suite`` as shared ``BEFORE-EACH`` defaults.

    A profile's BEFORE-EACH ``USE REAL FILE`` / ``USE REAL SQL`` go to every
    case that has none of its own for that file (or no USE REAL SQL).
    Returns ``(problems, notes, active_profile_names)``.
    """
    reals: list[tuple[list[RealFile], RealSql | None]] = []
    if not suite.profiles:
        return [], [], []
    problems: list[str] = []
    active: list[str] = []
    collected: list[MockDirective] = []
    for idx, name in enumerate(suite.profiles):
        line = suite.profile_lines[idx] if idx < len(suite.profile_lines) else 0
        loc = f" (.cut line {line})" if line else ""
        profile = profiles.get(name)
        if profile is None:
            available = ", ".join(sorted(profiles)) or "none configured"
            problems.append(
                f"refused (UNKNOWN_MOCK_PROFILE): USE PROFILE {name!r}{loc}: "
                f"no [mock.profiles.{name}] in lucille.toml (available: {available})"
            )
            continue
        try:
            directives = resolve_profile_mocks(profile, cut_dir, reals)
        except (OSError, CutParseError, UnicodeError) as exc:
            # UnicodeError: a profile .cut that is not UTF-8.
            problems.append(
                f"refused (INVALID_MOCK_PROFILE): USE PROFILE {name!r}{loc}: {exc}"
            )
            continue
        collected.extend(directives)
        active.append(name)
    if problems:
        return problems, [], []
    merged = _dedup_directives(collected)
    if merged:
        suite.before_each_mocks = _dedup_directives([*suite.before_each_mocks, *merged])
        for case in suite.test_cases:
            existing = {_slot(d) for d in case.mocks}
            for d in merged:
                if _slot(d) not in existing:
                    case.mocks.append(d)
                    existing.add(_slot(d))
    _apply_real_uses(suite, reals)
    notes = [f"active mock profile(s): {', '.join(active)}"] if active else []
    return [], notes, active
