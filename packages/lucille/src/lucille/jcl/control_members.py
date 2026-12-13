"""Control cards kept in a library member.

A sort's ``SORT``/``OUTFIL`` statements, IDCAMS commands, an ICETOOL
``TOOLIN`` or a TSO ``SYSTSIN`` often sit in a member of a control library
(``//SYSIN DD DSN=PROD.CTL(SORTC),DISP=SHR``), downloaded beside the JCL as
``ctl/SORTC.ctl``. Everything that reads control statements reads the DD's
in-stream data, so :func:`attach_control_members` puts the member's text
there: the DD still names its dataset (a read of the library), and the
utility's outputs, deletes and renames are then found as for in-stream
cards.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from .model import DDStatement, Job, Step, iter_execution_steps

#: Suffixes of a control member downloaded from a control library.
CONTROL_SUFFIXES: frozenset[str] = frozenset(
    {".ctl", ".cntl", ".ctlcard", ".card", ".cards", ".sysin", ".srt", ".sort"}
)
#: Folder names that hold control members: there, a member with no suffix
#: (or ``.txt``) is one too.
CONTROL_FOLDERS: frozenset[str] = frozenset(
    {
        "ctl",
        "cntl",
        "ctlcard",
        "ctlcards",
        "card",
        "cards",
        "control",
        "controlcards",
        "parm",
        "parms",
        "parmlib",
        "sysin",
    }
)
#: DDs a utility reads its control statements from.
CONTROL_DDS: frozenset[str] = frozenset(
    {"SYSIN", "SYSTSIN", "TOOLIN", "DFSPARM", "INPUT", "SYSIPT"}
)
#: ``LIB(MEMBER)``: a member, not a generation (``(+1)``, ``(0)``).
_MEMBER = re.compile(r"^[^()]+\(([A-Z@#$][A-Z0-9@#$]{0,7})\)$", re.IGNORECASE)
#: The most members a folder walk indexes.
_WALK_LIMIT = 50_000
#: A control member larger than this is not control cards.
_SIZE_LIMIT = 256 * 1024


def is_control_dd(name: str) -> bool:
    """True for a DD a utility reads its control statements from: SYSIN,
    SYSTSIN, TOOLIN, DFSPARM, an ICETOOL/DFSORT ``xxxxCNTL``, FTP's INPUT."""
    upper = name.upper()
    return upper in CONTROL_DDS or (upper.endswith("CNTL") and 4 < len(upper) <= 8)


def member_of(dsn: str | None) -> str | None:
    """The member a ``LIB(MEMBER)`` dataset name names, upper case."""
    if not dsn:
        return None
    found = _MEMBER.match(dsn.strip())
    return found.group(1).upper() if found else None


def _control_dds(step: Step) -> Iterable[DDStatement]:
    """The control DDs of *step*, concatenation members included."""
    owner = ""
    for dd in [*step.dd_statements, *step.dd_overrides.values()]:
        owner = dd.name or owner
        if owner and is_control_dd(owner):
            yield dd


def control_member_names(job: Job) -> list[str]:
    """The members *job*'s control DDs name (``DSN=LIB(MEMBER)`` with no
    in-stream data), in order, once each."""
    names: list[str] = []
    for step in iter_execution_steps(job.steps):
        for dd in _control_dds(step):
            name = member_of(dd.dataset_name) if dd.inline_data is None else None
            if name and name not in names:
                names.append(name)
    return names


def attach_control_members(job: Job, lookup: Callable[[str], str | None]) -> list[str]:
    """Give each control DD of *job* that names a library member the text
    *lookup* finds for it, as in-stream data. Returns the member names
    looked up (found or not), in order."""
    looked: list[str] = []
    for step in iter_execution_steps(job.steps):
        for dd in _control_dds(step):
            if dd.inline_data is not None:
                continue
            name = member_of(dd.dataset_name)
            if not name:
                continue
            if name not in looked:
                looked.append(name)
            text = lookup(name)
            if text is not None:
                dd.inline_data = text
    return looked


def is_control_member(path: Path) -> bool:
    """True for a file that may hold a control member: a control suffix, or
    no suffix (or ``.txt``) in a control folder."""
    suffix = path.suffix.lower()
    if suffix in CONTROL_SUFFIXES:
        return True
    return suffix in ("", ".txt") and path.parent.name.lower() in CONTROL_FOLDERS


def read_member(path: Path) -> str | None:
    """The text of the control member at *path* (``None`` when unreadable
    or too large), the sequence area (columns 73-80) cut."""
    try:
        if path.stat().st_size > _SIZE_LIMIT:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    return "\n".join(line[:72].rstrip() for line in text.splitlines())


class ControlMemberIndex:
    """The control members under some folders, by member name (the file's
    stem, upper case), walked once when first asked."""

    def __init__(self, roots: Sequence[Path]) -> None:
        self.roots = [Path(r) for r in roots]
        self._by_name: dict[str, Path] | None = None

    def _walk(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        seen = 0
        for root in self.roots:
            if not root.is_dir():
                continue
            for directory, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for entry in sorted(files):
                    seen += 1
                    if seen > _WALK_LIMIT:
                        return found
                    path = Path(directory, entry)
                    if is_control_member(path):
                        found.setdefault(path.stem.upper(), path)
        return found

    def lookup(self, member: str) -> str | None:
        if self._by_name is None:
            self._by_name = self._walk()
        path = self._by_name.get(member.upper())
        return read_member(path) if path is not None else None


def control_roots(target: Path) -> list[Path]:
    """Where the control members of the jobs in *target* (a folder or a
    file) are looked for: *target*'s folder and its sibling control folders
    (``jcl/`` beside ``ctl/``)."""
    folder = target if target.is_dir() else target.parent
    roots = [folder]
    try:
        siblings = sorted(folder.parent.iterdir())
    except OSError:
        return roots
    roots += [
        s
        for s in siblings
        if s.is_dir() and s != folder and s.name.lower() in CONTROL_FOLDERS
    ]
    return roots


__all__ = [
    "CONTROL_DDS",
    "CONTROL_FOLDERS",
    "CONTROL_SUFFIXES",
    "ControlMemberIndex",
    "attach_control_members",
    "control_member_names",
    "control_roots",
    "is_control_dd",
    "is_control_member",
    "member_of",
    "read_member",
]
