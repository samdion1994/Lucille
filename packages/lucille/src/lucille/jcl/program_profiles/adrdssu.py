"""Profile for ``ADRDSSU`` — DFSMSdss batch (DUMP/RESTORE/COPY).

Control statements are read from ``SYSIN`` and use a keyword-command form,
e.g. ``DUMP DATASET(INCLUDE(...)) OUTDDNAME(...)``.  This is a shallow
parse: it recognises the leading command keyword and, where present, the
``DATASET(INCLUDE(...))`` dataset list, without validating the full
DFSMSdss grammar (which spans many optional sub-parameters).

A statement is continued by a hyphen or plus sign as its last non-blank
character (the plus also drops the next line's leading blanks, so a name
split across lines is rejoined), ``/* ... */`` comments are ignored, and the
keyword abbreviations ``DS`` (``DATASET``) and ``INCL`` (``INCLUDE``) are
read.  Only the first word of a statement names its command, so a keyword
that shares a command's name on a continuation line (``DUMP ... -`` then
``COMPRESS``) is not a command of its own.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .base import ProgramAnalysis, ProgramProfile, _sysin_text

if TYPE_CHECKING:
    from ..model import Step

_COMMANDS = frozenset(
    {
        "DUMP",
        "RESTORE",
        "COPY",
        "RELEASE",
        "COMPRESS",
        "DEFRAG",
        "CONVERTV",
        "PRINT",
    }
)
_RE_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_RE_DATASET = re.compile(r"\b(?:DATASET|DS)\s*\(", re.IGNORECASE)
_RE_INCLUDE = re.compile(r"\b(?:INCLUDE|INCL)\s*\(([^)]*)\)", re.IGNORECASE)
_RE_EXCLUDE = re.compile(r"\b(?:EXCLUDE|EXCL)\s*\(([^)]*)\)", re.IGNORECASE)


def _blank_comment(match: re.Match[str]) -> str:
    """A comment replaced by blanks, keeping its line breaks."""
    return re.sub(r"[^\n]", " ", match.group())


def _statements(text: str) -> list[str]:
    """The logical statements of *text*: comments removed, continuations
    joined.  *text* is already cut to columns 1-71 for a card image
    (:func:`~lucille.jcl.program_profiles.base._sysin_text`)."""
    statements: list[str] = []
    continued = False
    joiner = " "
    for raw in _RE_COMMENT.sub(_blank_comment, text).split("\n"):
        line = raw.rstrip()
        mark = line[-1:] if line[-1:] in ("-", "+") else ""
        body = line[:-1].rstrip() if mark else line
        if continued:
            statements[-1] += joiner + (body.lstrip() if joiner == "" else body)
        elif body.strip():
            statements.append(body.strip())
        else:
            continue
        continued = bool(mark)
        joiner = "" if mark == "+" else " "
    return statements


def _filter_names(statement: str, keyword: re.Pattern[str]) -> list[str] | None:
    """The names of one keyword (``INCLUDE``, ``EXCLUDE``) of the
    statement's ``DATASET(...)`` filter."""
    match = _RE_DATASET.search(statement)
    if match is None:
        return None
    depth, end = 1, match.end()
    while end < len(statement) and depth:
        depth += {"(": 1, ")": -1}.get(statement[end], 0)
        end += 1
    found = keyword.search(statement, match.end(), end)
    if found is None:
        return None
    return [n for n in re.split(r"[\s,]+", found.group(1)) if n]


def _include_names(statement: str, *, keep_generic: bool = False) -> list[str] | None:
    """The ``INCLUDE`` names of the statement's ``DATASET(...)`` filter
    that it really selects: with an ``EXCLUDE``, a generic INCLUDE mask is
    left out (lineage cannot carry the exclusion, and the whole mask is
    not deleted) and so is a name an EXCLUDE mask covers. *keep_generic*
    keeps the generic mask (what a RESTORE writes: the datasets the mask
    selects, less the excluded ones, are written, so the mask stands for
    them as it does with no EXCLUDE)."""
    names = _filter_names(statement, _RE_INCLUDE)
    excludes = [_mask(n) for n in _filter_names(statement, _RE_EXCLUDE) or ()]
    if names is None or not excludes:
        return names
    # an EXCLUDE mask is matched against dataset names: a generic INCLUDE
    # kept here is the mask, its exclusions applied when it is expanded
    return [
        n
        for n in names
        if (keep_generic and _generic(n))
        or (not _generic(n) and not any(_matches(x, n.upper()) for x in excludes))
    ]


def _exclude_masks(statement: str) -> list[list[str]]:
    """The statement's ``EXCLUDE`` masks (from :func:`_mask`)."""
    return [_mask(n) for n in _filter_names(statement, _RE_EXCLUDE) or ()]


def _generic(name: str) -> bool:
    return "*" in name or "%" in name


def _mask(name: str) -> list[str]:
    """A DFSMSdss filter mask as tokens: ``**`` any qualifiers, ``*``
    within one, ``%`` one character, anything else literal text."""
    return [t for t in re.split(r"(\*\*|\*|%)", name.upper()) if t]


def _matches(mask: list[str], name: str) -> bool:
    """Whether *mask* (from :func:`_mask`) covers all of *name*: one pass
    over the tokens keeping the set of positions reached, so a mask written
    in the JCL costs tokens x characters, never a backtracking search."""
    reached = {0}
    for token in mask:
        after: set[int] = set()
        for start in sorted(reached):
            if token == "**":
                after.update(range(start, len(name) + 1))
            elif token == "*":
                end = name.find(".", start)
                after.update(range(start, (len(name) if end < 0 else end) + 1))
            elif token == "%":
                if start < len(name) and name[start] != ".":
                    after.add(start + 1)
            elif name.startswith(token, start):
                after.add(start + len(token))
        if not after:
            return False
        reached = after
    return len(name) in reached


def dump_delete_names(step: Step) -> list[str]:
    """The datasets a ``DUMP DATASET(INCLUDE(...)) ... DELETE`` (archive and
    delete) removes."""
    names: list[str] = []
    for statement in _statements(_sysin_text(step) or ""):
        words = statement.split(None, 1)
        if not words or words[0].upper() != "DUMP":
            continue
        outside = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", " ", statement)
        if re.search(r"\bDELETE\b", outside, re.IGNORECASE):
            names.extend(n.upper() for n in _include_names(statement) or ())
    return names


class ADRDSSUProfile(ProgramProfile):
    program_names = frozenset({"ADRDSSU"})

    def analyze(self, step: Step) -> ProgramAnalysis:
        text = _sysin_text(step) or ""
        notes: list[str] = []

        for statement in _statements(text):
            command = statement.split(None, 1)[0].upper()
            if command not in _COMMANDS:
                continue
            names = _include_names(statement)
            if names:
                notes.append(f"{command} DATASET(INCLUDE({' '.join(names)}))")
            else:
                notes.append(command)

        summary = (
            f"ADRDSSU: {len(notes)} command(s)"
            if notes
            else "ADRDSSU with no recognised commands"
        )
        return ProgramAnalysis(
            program="ADRDSSU",
            step_name=step.name or "",
            summary=summary,
            dataset_events=[],
            notes=notes,
            raw_control=text or None,
        )
