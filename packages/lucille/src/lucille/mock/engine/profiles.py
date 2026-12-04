"""Explicit opt-in mock profiles (`USE PROFILE "<name>"`) for `.cut` suites.

Suites opt into reusable mock sets defined under ``[mock.profiles.<name>]``
in ``lucille.toml`` by writing ``USE PROFILE "<name>"``. No profile is ever
applied implicitly: active profiles are recorded on
:class:`~lucille.mock.engine.checks.StaticCheckResult` and surfaced in CLI
notes. Case-level ``MOCK`` blocks always override profile mocks for the same
``(category, key)``.
"""

from __future__ import annotations

from collections.abc import Mapping

from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.model import MockDirective, MockTestSuite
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


def resolve_profile_mocks(profile: MockProfile) -> list[MockDirective]:
    """Parse all ``MOCK`` directives declared by *profile* (inline + cut file)."""
    directives: list[MockDirective] = []
    if profile.cut_path is not None:
        if not profile.cut_path.is_file():
            raise FileNotFoundError(
                f"profile {profile.name!r} cut file {profile.cut_path} does not exist"
            )
        suite = parse_cut(profile.cut_path.read_text(encoding="utf-8"))
        directives.extend(suite.before_all_mocks)
        directives.extend(suite.before_each_mocks)
        for case in suite.test_cases:
            directives.extend(case.mocks)
    if profile.mocks:
        wrapped = _wrap_mock_snippets(profile.mocks)
        suite = parse_cut(wrapped)
        directives.extend(suite.before_each_mocks)
    return directives


def _dedup_directives(directives: list[MockDirective]) -> list[MockDirective]:
    seen: set[tuple[object, str]] = set()
    out: list[MockDirective] = []
    for d in directives:
        key = (d.category, d.key.upper())
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def apply_profiles(
    suite: MockTestSuite, profiles: Mapping[str, MockProfile]
) -> tuple[list[str], list[str], list[str]]:
    """Expand ``suite.profiles`` into ``suite`` as shared ``BEFORE-EACH`` defaults.

    Returns ``(problems, notes, active_profile_names)``.
    """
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
            directives = resolve_profile_mocks(profile)
        except (FileNotFoundError, OSError, CutParseError) as exc:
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
            existing = {(d.category, d.key.upper()) for d in case.mocks}
            for d in merged:
                if (d.category, d.key.upper()) not in existing:
                    case.mocks.append(d)
                    existing.add((d.category, d.key.upper()))
    notes = [f"active mock profile(s): {', '.join(active)}"] if active else []
    return [], notes, active
