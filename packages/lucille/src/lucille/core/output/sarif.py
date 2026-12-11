"""SARIF 2.1.0 logs, the format GitHub code scanning, Azure DevOps and most
IDE problem panes read.

The language turns its findings into :class:`SarifResult` and its run notes
into :class:`SarifNotification`, and passes its tool name and rule
descriptions to :func:`sarif_log`. One run per log, one ``rules`` entry per
rule id that produced a result. A location under *base* (the working
directory by default) is relative with ``uriBaseId`` ``%SRCROOT%``, which is
what code scanning resolves against the checkout; any other is an absolute
``file:`` URI. Both are percent-encoded URI references. A relative file is taken from the working directory, where
the command that found it was given its paths, not from *base*. Both sides
are resolved, so a symlinked checkout or temp directory still matches. A
finding with no line has no ``locations`` rather than a made-up one, unless
the language asks (``file_locations=True``) for one that names the file as
a whole. A rule is described by a plain string (its ``shortDescription``) or
by a :class:`SarifRule`, which can add a ``name`` and a ``fullDescription``.
"""

from __future__ import annotations

import os
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille import __version__

from ..severity import Severity

__all__ = [
    "INFORMATION_URI",
    "LEVELS",
    "SARIF_SCHEMA",
    "SARIF_VERSION",
    "SarifNotification",
    "SarifResult",
    "SarifRule",
    "sarif_log",
]

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
INFORMATION_URI = "https://github.com/samdion1994/Lucille"

#: Severities to SARIF ``level``s.
LEVELS = {"error": "error", "warning": "warning", "info": "note"}

#: The ``level`` values SARIF allows on a notification.
_NOTIFICATION_LEVELS = frozenset({"none", "note", "warning", "error"})


@dataclass
class SarifResult:
    """One finding, in the terms SARIF needs."""

    rule: str
    severity: str
    message: str
    file: str | None = None
    line: int | None = None
    column: int | None = None
    #: Extra facts kept in ``properties``.
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SarifRule:
    """A rule's ``reportingDescriptor`` beyond its id."""

    short_description: str
    name: str | None = None
    full_description: str | None = None


@dataclass
class SarifNotification:
    """A note about the run itself (a caveat, a rule that did not run)."""

    message: str
    level: str = "note"
    file: str | None = None


def _level(severity: str) -> str:
    """The SARIF ``level`` of *severity*; raises ``ValueError`` on a name
    that is not a severity, rather than filing it quietly as a note."""
    return LEVELS[Severity.parse(severity, "SARIF result severity").value]


def _notification_level(level: str) -> str:
    """*level* as a SARIF notification level: a SARIF level, or a severity
    name (``info`` becomes ``note``)."""
    lowered = level.lower() if isinstance(level, str) else level
    if lowered in _NOTIFICATION_LEVELS:
        return str(lowered)
    return LEVELS[Severity.parse(level, "SARIF notification level").value]


def _resolve_path(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        # Python 3.11 / 3.12 raise RuntimeError on a symlink loop.
        return Path(os.path.abspath(path))


def _artifact(file: str, base: Path) -> dict[str, Any]:
    absolute = _resolve_path(Path(file))
    try:
        relative = absolute.relative_to(base)
    except ValueError:
        return {"uri": absolute.as_uri()}
    # A URI reference, so "#", "%" and spaces are percent-encoded (#76),
    # the same rule ``as_uri()`` applies to a file outside *base*.
    uri = urllib.parse.quote(relative.as_posix())
    return {"uri": uri, "uriBaseId": "%SRCROOT%"}


def _base_uri(root: Path) -> str:
    """*root* as a directory URI ending in exactly one ``/`` (a filesystem
    root's URI already ends in one)."""
    uri = root.as_uri()
    return uri if uri.endswith("/") else uri + "/"


def _rule(rule: str, description: str | SarifRule | None) -> dict[str, Any]:
    if not isinstance(description, SarifRule):
        return {"id": rule, "shortDescription": {"text": description or rule}}
    descriptor: dict[str, Any] = {"id": rule}
    if description.name:
        descriptor["name"] = description.name
    descriptor["shortDescription"] = {"text": description.short_description}
    if description.full_description:
        descriptor["fullDescription"] = {"text": description.full_description}
    return descriptor


def _result(
    result: SarifResult, rule_index: int, root: Path, file_locations: bool
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "ruleId": result.rule,
        "ruleIndex": rule_index,
        "level": _level(result.severity),
        "message": {"text": result.message},
    }
    if result.file and result.line is not None and result.line > 0:
        region: dict[str, Any] = {"startLine": int(result.line)}
        if result.column is not None and result.column > 0:
            region["startColumn"] = int(result.column)
        entry["locations"] = [
            {
                "physicalLocation": {
                    "artifactLocation": _artifact(result.file, root),
                    "region": region,
                }
            }
        ]
    elif result.file and file_locations:
        entry["locations"] = [
            {"physicalLocation": {"artifactLocation": _artifact(result.file, root)}}
        ]
    if result.properties:
        entry["properties"] = dict(result.properties)
    return entry


def _notification(note: SarifNotification, root: Path) -> dict[str, Any]:
    item: dict[str, Any] = {
        "level": _notification_level(note.level),
        "message": {"text": note.message},
    }
    if note.file:
        item["locations"] = [
            {"physicalLocation": {"artifactLocation": _artifact(note.file, root)}}
        ]
    return item


def sarif_log(
    results: Iterable[SarifResult],
    notifications: Iterable[SarifNotification] = (),
    *,
    tool_name: str,
    rule_descriptions: Mapping[str, str | SarifRule] | None = None,
    tool_version: str = __version__,
    information_uri: str = INFORMATION_URI,
    base: str | Path | None = None,
    file_locations: bool = False,
) -> dict[str, Any]:
    """A SARIF 2.1.0 log of one run of *tool_name* holding *results*. A rule
    missing from *rule_descriptions* is described by its id. With
    *file_locations*, a result with a file but no line points at the whole
    file. A severity or notification level that is not a known name raises
    ``ValueError``."""
    descriptions = rule_descriptions or {}
    root = _resolve_path(Path(base) if base else Path.cwd())
    results = list(results)
    rule_ids = list(dict.fromkeys(result.rule for result in results))
    index = {rule: i for i, rule in enumerate(rule_ids)}
    run: dict[str, Any] = {
        "tool": {
            "driver": {
                "name": tool_name,
                "version": tool_version,
                "informationUri": information_uri,
                "rules": [_rule(rule, descriptions.get(rule)) for rule in rule_ids],
            }
        },
        "originalUriBaseIds": {"%SRCROOT%": {"uri": _base_uri(root)}},
        "invocations": [
            {
                "executionSuccessful": True,
                "toolExecutionNotifications": [
                    _notification(note, root) for note in notifications
                ],
            }
        ],
        "results": [_result(r, index[r.rule], root, file_locations) for r in results],
    }
    return {"$schema": SARIF_SCHEMA, "version": SARIF_VERSION, "runs": [run]}
