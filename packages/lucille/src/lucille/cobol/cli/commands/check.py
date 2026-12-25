"""``check``: after an edit, the COBOL and JCL references it broke.

Run with no arguments it checks the working tree's changes against ``HEAD``;
``--since REF`` checks a branch against where it left *REF* (CI on a pull
request); ``--hook`` reads a Claude Code ``PostToolUse`` event from stdin and
checks the one file the agent just edited. In every mode:

1. **What the change reaches.** A changed program; every program that COPYs
   a changed (or deleted) copybook, through nested COPYs too; every program
   that names a changed or deleted program in a quoted literal (its
   callers); every JCL member that names a changed program or procedure, and
   every changed JCL member and procedure.
2. **What is broken there** (:class:`~lucille.cobol.analysis.reference_check.
   ReferenceChecker`): missing copybooks, undefined data / paragraph / file
   names, CALL interface mismatches and unknown CALL targets, JCL that
   rejects, missing PROCs and INCLUDE members, PGM= programs that do not
   exist, DD names a program OPENs that its step does not code.
3. **What is new.** The same files are checked again as they were at the
   baseline (``HEAD``, or the merge base with ``--since REF``), read
   straight from git, and only findings the baseline did not have are
   reported, so a legacy codebase with old problems still gets a quiet
   answer for a clean edit. ``--all`` reports everything; ``--baseline none``
   skips the comparison.

Where copybooks, called programs and procedures live comes from
``--copybook-path`` / ``--callee-path`` / ``--proc-path`` or ``lucille.toml``;
when neither names them, the folders under ``--root`` that hold copybook,
program and procedure files are used, so the check works in a checkout with
no configuration (a hook must).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import git_revision, is_option_like
from lucille.core.exit_codes import FAIL_ON_CHOICES
from lucille.core.lines import split_source_lines
from lucille.core.paths import find_executable
from lucille.core.severity import Severity
from lucille.core.source_io import read_source

from ...preprocess.path_resolver import may_be_program, sniff_member
from .._changed_files import unborn_head_base
from .._common import (
    _add_compact_arg,
    _add_copybook_args,
    _add_debug_lines_arg,
    _add_output_arg,
    _fail,
    _text_out,
)
from .._help import Subparsers

PROGRAM_EXTENSIONS: tuple[str, ...] = (".cbl", ".cob", ".cobol")
COPYBOOK_EXTENSIONS: tuple[str, ...] = (
    ".cpy",
    ".copy",
    ".cpyb",
    ".cbk",
    ".inc",
    ".dcl",  # DCLGEN members (CardDemo app/*/dcl/), bug hunt 1213
)
JCL_EXTENSIONS: tuple[str, ...] = (".jcl", ".job", ".jcljob")
PROC_EXTENSIONS: tuple[str, ...] = (".proc", ".prc")

#: Folders never walked for sources.
SKIPPED_DIRECTORIES: frozenset[str] = frozenset(
    {
        "node_modules",
        "__pycache__",
        "venv",
        "htmlcov",
        "site-packages",
        "build",
        "dist",
        "target",
    }
)

HOOK_MARKER = "lu cobol check edits:"

_PROGRAM_ID = re.compile(r"PROGRAM-ID\s*\.?\s*['\"]?([A-Za-z0-9@#$-]+)", re.IGNORECASE)
#: A quoted literal on one line (a continued one ends at the line's end).
_LITERAL = re.compile(r"'[^'\n]*(?:'|$)|\"[^\"\n]*(?:\"|$)", re.MULTILINE)


class CheckError(Exception):
    """The check cannot run (not a git repository, an unknown ref)."""


# -- git ----------------------------------------------------------------------


def _git(args: Sequence[str], cwd: str, *, input_bytes: bytes | None = None) -> bytes:
    # An absolute path: a bare "git" is also looked up in the current folder
    # (CreateProcess on Windows) and in empty or relative PATH entries.
    git = find_executable("git", exclude=[Path(cwd)])
    if git is None:
        raise CheckError("git is not installed or not on PATH")
    try:
        done = subprocess.run(
            [git, *args],
            cwd=cwd,
            input=input_bytes,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CheckError("git is not installed or not on PATH") from exc
    if done.returncode != 0:
        detail = (
            done.stderr.decode(errors="replace").strip() or f"exit {done.returncode}"
        )
        raise CheckError(f"git {' '.join(args)}: {detail}")
    return done.stdout


def git_toplevel(path: str) -> str | None:
    """The work tree holding *path*, or None outside git."""
    directory = path if os.path.isdir(path) else os.path.dirname(path) or "."
    try:
        return _git(["rev-parse", "--show-toplevel"], directory).decode().strip()
    except CheckError:
        return None


def merge_base(ref: str, top: str) -> str:
    if is_option_like(ref):
        raise CheckError(f"not a git revision: {ref!r}")
    try:
        empty = unborn_head_base(ref, lambda args: _git(args, top).decode(), CheckError)
        return empty or _git(["merge-base", ref, "HEAD"], top).decode().strip()
    except CheckError as exc:
        raise CheckError(
            f"cannot find where HEAD left {ref!r} ({exc}). In CI, check out the "
            "full history (actions/checkout with fetch-depth: 0) or fetch the "
            "base branch first."
        ) from exc


def changes_since(base: str, top: str) -> tuple[list[str], list[str], dict[str, str]]:
    """``(changed, deleted, renamed)`` since commit *base*, relative to
    *top*: changed holds committed, staged, unstaged and untracked (not
    ignored) files; a renamed file is in both (its new name changed, its old
    one deleted) and *renamed* maps old name to new."""
    status = _git(["diff", "--name-status", "-M", "-z", base, "--"], top).decode()
    fields = status.split("\0")
    changed: set[str] = set()
    deleted: set[str] = set()
    renamed: dict[str, str] = {}
    index = 0
    while index < len(fields) and fields[index]:
        code = fields[index]
        if code[:1] in ("R", "C"):
            old, new = fields[index + 1], fields[index + 2]
            index += 3
            changed.add(new)
            if code[:1] == "R":
                deleted.add(old)
                renamed[old] = new
            continue
        path = fields[index + 1]
        index += 2
        (deleted if code[:1] == "D" else changed).add(path)
    untracked = _git(["ls-files", "--others", "--exclude-standard", "-z"], top).decode()
    changed |= {p for p in untracked.split("\0") if p}
    return sorted(changed), sorted(deleted), renamed


def read_tree_files(ref: str, top: str, paths: Iterable[str]) -> dict[str, bytes]:
    """The content of each of *paths* (relative to *top*) at *ref*; a path
    *ref* does not have is left out."""
    wanted = sorted(set(paths))
    if not wanted:
        return {}
    request = "".join(f"{ref}:{p}\n" for p in wanted).encode()
    out = _git(["cat-file", "--batch"], top, input_bytes=request)
    contents: dict[str, bytes] = {}
    pos = 0
    for path in wanted:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        pos = end + 1
        if len(header) < 3 or header[1] != b"blob":
            continue  # "<ref>:<path> missing", or a tree
        size = int(header[2])
        contents[path] = out[pos : pos + size]
        pos += size + 1
    return contents


def tree_listing(ref: str, top: str) -> list[str]:
    if is_option_like(ref):
        raise CheckError(f"not a git revision: {ref!r}")
    return [
        p
        for p in _git(["ls-tree", "-r", "--name-only", "-z", ref], top)
        .decode()
        .split("\0")
        if p
    ]


# -- the source layout --------------------------------------------------------


def _norm_exts(exts: Iterable[str]) -> tuple[str, ...]:
    return tuple(e.lower() if e.startswith(".") else "." + e.lower() for e in exts)


def _posix_rel(path: str, root: str) -> str:
    """*path* relative to *root*, with "/" on every OS (the way findings
    name files)."""
    return os.path.relpath(path, root).replace(os.sep, "/")


def _under(path: str, directories: Iterable[str]) -> bool:
    for directory in directories:
        rel = os.path.relpath(path, directory)
        if rel == "." or not rel.startswith(".."):
            return True
    return False


@dataclass
class Layout:
    """Where everything is, as absolute paths under ``root``."""

    root: str
    programs: list[str] = field(default_factory=list)
    jcl: list[str] = field(default_factory=list)
    procs: list[str] = field(default_factory=list)
    copybook_dirs: list[str] = field(default_factory=list)
    callee_dirs: list[str] = field(default_factory=list)
    proc_dirs: list[str] = field(default_factory=list)
    program_exts: tuple[str, ...] = PROGRAM_EXTENSIONS
    #: Which of the three folder lists were found by walking, not configured.
    discovered: list[str] = field(default_factory=list)

    def kind_of(self, path: str) -> str | None:
        """``program``, ``copybook``, ``jcl``, ``proc`` or None for *path*
        (absolute), whether or not it still exists."""
        suffix = Path(path).suffix.lower()
        if suffix in JCL_EXTENSIONS and (
            # a discovered copybook folder holds copybooks; a job beside them
            # stays a job
            "copybook path" in self.discovered or not _under(path, self.copybook_dirs)
        ):
            return (
                "proc"
                if _under(path, self.proc_dirs) and path not in self.jcl
                else "jcl"
            )
        if suffix in PROC_EXTENSIONS:
            return "proc"
        if (suffix == "" or _under(path, self.copybook_dirs)) and os.path.abspath(
            path
        ) in {os.path.abspath(p) for p in self.programs}:
            # a program kept beside copybooks, or a suffix-less PDS member
            # (it declares a PROGRAM-ID)
            return "program"
        if _under(path, self.copybook_dirs) or suffix in COPYBOOK_EXTENSIONS:
            return "copybook"
        if suffix in self.program_exts:
            return "program"
        if suffix == "" and _under(path, self.proc_dirs):
            return "proc"
        return None


def _layout_walk(root: str) -> Iterator[tuple[str, list[str]]]:
    from lucille.core.discovery import fill_exclusions, path_excluded

    excluded = fill_exclusions()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".")
            and d not in SKIPPED_DIRECTORIES
            and not path_excluded(Path(dirpath) / d, excluded)
        )
        yield (
            dirpath,
            sorted(
                name
                for name in filenames
                if not path_excluded(Path(dirpath) / name, excluded)
            ),
        )


def discover_layout(
    root: str,
    *,
    copybook_paths: Sequence[str] = (),
    callee_paths: Sequence[str] = (),
    proc_paths: Sequence[str] = (),
    program_exts: Sequence[str] = PROGRAM_EXTENSIONS,
) -> Layout:
    """Walk *root* once for every program, JCL and procedure file; fill the
    folder lists not given from where those files are."""
    exts = _norm_exts(program_exts) or PROGRAM_EXTENSIONS
    layout = Layout(root=root, program_exts=exts)
    layout.copybook_dirs = [os.path.abspath(p) for p in copybook_paths]
    layout.callee_dirs = [os.path.abspath(p) for p in callee_paths]
    layout.proc_dirs = [os.path.abspath(p) for p in proc_paths]
    copy_dirs: set[str] = set()
    program_dirs: set[str] = set()
    proc_dirs: set[str] = set()
    jcl_dirs: set[str] = set()
    found_programs: list[str] = []
    for dirpath, filenames in _layout_walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            suffix = Path(name).suffix.lower()
            if suffix in COPYBOOK_EXTENSIONS:
                copy_dirs.add(dirpath)
            elif suffix in exts:
                found_programs.append(path)
            elif suffix in JCL_EXTENSIONS:
                layout.jcl.append(path)
                jcl_dirs.add(dirpath)
            elif suffix in PROC_EXTENSIONS:
                layout.procs.append(path)
                proc_dirs.add(dirpath)
            elif suffix == "" and not name.startswith("."):
                _add_member(
                    layout, path, found_programs, (copy_dirs, jcl_dirs, proc_dirs)
                )
    if not layout.copybook_dirs:
        layout.copybook_dirs = sorted(copy_dirs)
        layout.discovered.append("copybook path")
    layout.programs = [
        p
        for p in found_programs
        if not _under(p, layout.copybook_dirs) or may_be_program(p)
    ]
    for path in layout.programs:
        program_dirs.add(os.path.dirname(path))
    if not layout.callee_dirs:
        layout.callee_dirs = sorted(program_dirs)
        layout.discovered.append("callee path")
    if not layout.proc_dirs:
        layout.proc_dirs = sorted(proc_dirs | jcl_dirs)
        layout.discovered.append("procedure path")
    else:
        # A member of a configured procedure folder is a procedure, not a job.
        jobs = [p for p in layout.jcl if not _under(p, layout.proc_dirs)]
        layout.procs += [p for p in layout.jcl if p not in jobs]
        layout.jcl = jobs
    return layout


def _add_member(
    layout: Layout,
    path: str,
    programs: list[str],
    dirs: tuple[set[str], set[str], set[str]],
) -> None:
    """File the suffix-less member *path* by :func:`sniff_member`."""
    copy_dirs, jcl_dirs, proc_dirs = dirs
    kind = sniff_member(path)
    folder = os.path.dirname(path)
    if kind == "program":
        programs.append(path)
    elif kind == "copybook":
        copy_dirs.add(folder)
    elif kind == "jcl":
        layout.jcl.append(path)
        jcl_dirs.add(folder)
    elif kind == "proc":
        layout.procs.append(path)
        proc_dirs.add(folder)


# -- what the change reaches --------------------------------------------------


def _read_text(path: str, cache: dict[str, str]) -> str:
    if path not in cache:
        try:
            cache[path] = read_source(path)
        except OSError:
            cache[path] = ""
    return cache[path]


def program_ids(text: str) -> set[str]:
    """The PROGRAM-IDs *text* declares; a comment line (``*`` or ``/`` in
    column 7) or an inline ``*>`` comment declares none."""
    code = "\n".join(
        line.split("*>", 1)[0]
        for line in split_source_lines(text)
        if not (len(line) > 6 and line[6] in "*/")
    )
    inside = [m.span() for m in _LITERAL.finditer(code)]
    return {
        m.group(1).upper()
        for m in _PROGRAM_ID.finditer(code)
        # `VALUE 'PROGRAM-ID. X'` in a copybook declares nothing
        if not any(start < m.start() < end for start, end in inside)
    }


@dataclass
class Plan:
    programs: list[str] = field(default_factory=list)
    jcl: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)

    def add(self, kind: str, path: str, reason: str) -> None:
        target = self.programs if kind == "program" else self.jcl
        if path not in target:
            target.append(path)
            self.reasons[path] = reason


def _kind_of(
    layout: Layout, path: str, old_names: dict[str, set[str]] | None
) -> str | None:
    """:meth:`Layout.kind_of`, and ``program`` for a suffix-less member
    whose baseline text names a PROGRAM-ID (*old_names*): a deleted one
    wherever it was (a copybook or procedure folder too), an edited one
    only when the working tree no longer files it (its PROGRAM-ID gone)."""
    kind = layout.kind_of(path)
    if (
        kind != "program"
        and not Path(path).suffix
        and (old_names or {}).get(path)
        and (kind is None or not os.path.exists(path))
    ):
        return "program"
    return kind


def _classify_changed_paths(
    layout: Layout,
    changed: Sequence[str],
    deleted: Sequence[str],
    old_names: dict[str, set[str]] | None,
    plan: Plan,
    texts: dict[str, str],
) -> tuple[list[str], dict[str, set[str]], set[str]]:
    """Classify changed/deleted paths into copybooks, program names, and proc names."""
    copybooks: list[str] = []
    program_names: dict[str, set[str]] = {}
    proc_names: set[str] = set()

    for path in [*changed, *deleted]:
        kind = _kind_of(layout, path, old_names)
        exists = os.path.exists(path)
        if kind == "program":
            names = {Path(path).stem.upper()} | (old_names or {}).get(path, set())
            if exists:
                names |= program_ids(_read_text(path, texts))
                plan.add("program", path, "changed")
            program_names[path] = names
        elif kind == "copybook":
            copybooks.append(path)
        elif kind in ("jcl", "proc"):
            if exists:
                plan.add("jcl", path, "changed")
            if kind == "proc":
                proc_names.add(Path(path).stem.upper())
    return copybooks, program_names, proc_names


def _add_program_dependents(
    layout: Layout,
    program_names: dict[str, set[str]],
    plan: Plan,
    texts: dict[str, str],
) -> None:
    """Add programs and JCL/PROCs that reference any of *program_names*."""
    wanted = {name for names in program_names.values() for name in names}
    literal = re.compile(
        r"['\"](" + "|".join(re.escape(n) for n in sorted(wanted)) + r")['\"]",
        re.IGNORECASE,
    )
    for program in layout.programs:
        if program in program_names:
            continue
        hits = {
            m.group(1).upper() for m in literal.finditer(_read_text(program, texts))
        }
        if hits:
            plan.add("program", program, "names " + ", ".join(sorted(hits)))
    word = re.compile(
        r"\b(" + "|".join(re.escape(n) for n in sorted(wanted)) + r")\b",
        re.IGNORECASE,
    )
    for member in [*layout.jcl, *layout.procs]:
        hits = {m.group(1).upper() for m in word.finditer(_read_text(member, texts))}
        if hits:
            plan.add("jcl", member, "runs " + ", ".join(sorted(hits)))


def _add_proc_dependents(
    layout: Layout, proc_names: set[str], plan: Plan, texts: dict[str, str]
) -> None:
    """Add JCL members that invoke any changed/deleted PROC in *proc_names*."""
    word = re.compile(
        r"\bEXEC\s+(?:PROC=)?("
        + "|".join(re.escape(n) for n in sorted(proc_names))
        + r")\b",
        re.IGNORECASE,
    )
    for member in layout.jcl:
        hits = {m.group(1).upper() for m in word.finditer(_read_text(member, texts))}
        if hits:
            plan.add("jcl", member, "invokes " + ", ".join(sorted(hits)))


def plan_check(
    layout: Layout,
    changed: Sequence[str],
    deleted: Sequence[str] = (),
    *,
    old_names: dict[str, set[str]] | None = None,
) -> Plan:
    """Which programs and JCL members to check for a change to *changed*
    (and the removal of *deleted*), all absolute paths. *old_names* maps a
    changed program to the PROGRAM-IDs it had at the baseline, so callers
    of a renamed program are found too."""
    from ...cli._changed_files import select_changed_programs

    plan = Plan()
    texts: dict[str, str] = {}
    copybooks, program_names, proc_names = _classify_changed_paths(
        layout, changed, deleted, old_names, plan, texts
    )

    if copybooks:
        selection = select_changed_programs(
            copybooks, layout.programs, layout.copybook_dirs, layout.program_exts
        )
        for program, members in selection.via_copybook.items():
            plan.add("program", os.path.abspath(program), "COPYs " + ", ".join(members))

    if program_names:
        _add_program_dependents(layout, program_names, plan, texts)

    if proc_names:
        _add_proc_dependents(layout, proc_names, plan, texts)

    plan.programs.sort()
    plan.jcl.sort()
    return plan


# -- running ------------------------------------------------------------------


#: Programs in another language a COBOL CALL may name (an assembler date
#: routine): their member names are programs too (bug hunt 1212).
_OTHER_PROGRAM_EXTENSIONS = (".asm", ".hlasm", ".mlc", ".pli", ".pl1")


def _other_language_programs(root: str) -> set[str]:
    found: set[str] = set()
    for _folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            stem, suffix = os.path.splitext(name)
            if suffix.lower() in _OTHER_PROGRAM_EXTENSIONS and _is_program(
                os.path.join(_folder, name), suffix.lower()
            ):
                found.add(stem.upper())
    return found


#: A PL/I procedure statement (``NAME: PROC``); an %INCLUDE member of
#: declarations has none.
_PLI_PROC = re.compile(r"[A-Z@#$_][\w@#$]*\s*:\s*PROC(?:EDURE)?\b", re.IGNORECASE)
#: A PL/I string (so a ``'/*'`` in it opens no comment) or comment
#: (one cut off by the read runs to its end).
_PLI_COMMENT = re.compile(
    r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\")|/\*.*?(?:\*/|\Z)", re.DOTALL
)
#: An assembler macro definition (``MACRO`` as the first operation).
_ASM_MACRO = re.compile(r"^\s+MACRO\b", re.IGNORECASE | re.MULTILINE)


def _is_program(path: str, suffix: str) -> bool:
    """Whether the member at *path* is a program a CALL may load, not a
    PL/I include of declarations or an assembler macro."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(65536).decode("latin-1")
    except OSError:
        return False
    if suffix in (".pli", ".pl1"):
        # ``PAY: /* entry */ PROC`` is a procedure too
        # strings and comments blanked: neither ``'/*'`` nor ``'X: PROC'``
        # in a string is code
        code = _PLI_COMMENT.sub(" ", head)
        return bool(_PLI_PROC.search(code))
    first = next(
        (line for line in split_source_lines(head) if line.strip() and line[:1] != "*"),
        "",
    )
    return not _ASM_MACRO.match(first)


def _checker(layout: Layout, debug_lines: bool) -> Any:
    from ...analysis.reference_check import ReferenceChecker

    names: set[str] = set()
    for program in layout.programs:
        names.add(Path(program).stem.upper())
    names |= _other_language_programs(layout.root)
    return ReferenceChecker(
        copybook_paths=layout.copybook_dirs,
        callee_paths=layout.callee_dirs,
        proc_paths=layout.proc_dirs,
        program_names=names,
        debug_lines=debug_lines,
    )


def _rebase(path: str, old_root: str, new_root: str) -> str:
    return os.path.join(new_root, os.path.relpath(path, old_root))


def _baseline_callee_dirs(layout: Layout, gone: Sequence[str]) -> list[str]:
    """The callee path at the baseline: a discovered one also holds the
    folders of the deleted programs *gone*."""
    if "callee path" not in layout.discovered:
        return list(layout.callee_dirs)
    extra = {os.path.dirname(p) for p in gone} - set(layout.callee_dirs)
    return [*layout.callee_dirs, *sorted(extra)]


def _baseline_program_names(
    layout: Layout,
    changed: Sequence[str],
    deleted: Sequence[str],
    baseline_ref: str,
    git_top: str,
) -> dict[str, set[str]]:
    """Map changed/deleted program paths to their baseline PROGRAM-IDs."""
    old_names: dict[str, set[str]] = {}
    programs_changed = [
        p
        for p in [*changed, *deleted]
        if layout.kind_of(p) == "program"
        # a deleted suffix-less member, in any folder, or an edited one
        # nothing files now: its baseline text says (PROGRAM-ID)
        or (not Path(p).suffix and (p in deleted or layout.kind_of(p) is None))
    ]
    old = read_tree_files(
        baseline_ref,
        git_top,
        [os.path.relpath(p, git_top).replace(os.sep, "/") for p in programs_changed],
    )
    for path in programs_changed:
        key = os.path.relpath(path, git_top).replace(os.sep, "/")
        if key in old:
            old_names[path] = program_ids(old[key].decode(errors="replace"))
    return old_names


def _check_baseline_tree(
    layout: Layout,
    plan: Plan,
    deleted: Sequence[str],
    old_names: dict[str, set[str]],
    baseline_ref: str,
    git_top: str,
    listing: list[str],
    prefix: str,
    debug_lines: bool,
    renamed: dict[str, str] | None,
) -> Any:
    """Materialise baseline files in a temp tree, check them, and remap renamed paths."""
    from ...analysis.reference_check import ReferenceCheckReport

    root = layout.root
    # a deleted program still resolves at the baseline: its folder may have
    # left the discovered callee path with it (cpy/T1 the only program there)
    gone = [p for p in deleted if old_names.get(p)]
    callee_dirs = _baseline_callee_dirs(layout, gone)
    dirs = [*layout.copybook_dirs, *callee_dirs, *layout.proc_dirs]
    back = {new: old for old, new in (renamed or {}).items()}
    base_programs = [back.get(p, p) for p in plan.programs]
    base_jcl = [back.get(p, p) for p in plan.jcl]
    wanted_rel = {
        os.path.relpath(p, root).replace(os.sep, "/")
        for p in [*base_programs, *base_jcl]
    }
    dir_rel = [os.path.relpath(d, root).replace(os.sep, "/") for d in dirs]
    needed = [
        git_path
        for git_path in listing
        if (rel := git_path[len(prefix) :]) in wanted_rel
        or any(d == "." or rel.startswith(d.rstrip("/") + "/") for d in dir_rel)
    ]
    base_files = read_tree_files(baseline_ref, git_top, needed)
    with tempfile.TemporaryDirectory(prefix="cobol-check-") as tmp:
        for git_path, data in base_files.items():
            target = os.path.join(tmp, git_path[len(prefix) :])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)
        for directory in dirs:
            os.makedirs(_rebase(directory, root, tmp), exist_ok=True)
        base_layout = Layout(
            root=tmp,
            programs=[_rebase(p, root, tmp) for p in [*layout.programs, *gone]],
            copybook_dirs=[_rebase(d, root, tmp) for d in layout.copybook_dirs],
            callee_dirs=[_rebase(d, root, tmp) for d in callee_dirs],
            proc_dirs=[_rebase(d, root, tmp) for d in layout.proc_dirs],
            program_exts=layout.program_exts,
        )
        base_report: ReferenceCheckReport = _checker(base_layout, debug_lines).check(
            [
                q
                for q in (_rebase(p, root, tmp) for p in base_programs)
                if os.path.exists(q)
            ],
            [q for q in (_rebase(p, root, tmp) for p in base_jcl) if os.path.exists(q)],
        )
        base = base_report.relativized(tmp)
    moves = {
        _posix_rel(old, root): _posix_rel(new, root)
        for old, new in (renamed or {}).items()
    }
    for finding in base.findings:
        finding.file = moves.get(finding.file, finding.file)
        if finding.program:
            finding.program = moves.get(finding.program, finding.program)
    return base


def run_check(
    layout: Layout,
    changed: Sequence[str],
    deleted: Sequence[str] = (),
    *,
    baseline_ref: str | None = None,
    git_top: str | None = None,
    report_all: bool = False,
    debug_lines: bool = False,
    renamed: dict[str, str] | None = None,
) -> Any:
    """Plan, check, and (with *baseline_ref*) drop what the baseline had.
    Returns a :class:`ReferenceCheckReport` with paths relative to the root.
    *renamed* maps a file's old path to its new one (absolute), so findings
    the file already had under its old name stay old."""
    root = layout.root
    listing: list[str] = []
    prefix = ""
    old_names: dict[str, set[str]] = {}
    if baseline_ref and git_top:
        prefix = os.path.relpath(root, git_top)
        prefix = "" if prefix == "." else prefix.replace(os.sep, "/") + "/"
        listing = [
            p for p in tree_listing(baseline_ref, git_top) if p.startswith(prefix)
        ]
        old_names = _baseline_program_names(
            layout, changed, deleted, baseline_ref, git_top
        )

    plan = plan_check(layout, changed, deleted, old_names=old_names)
    checker = _checker(layout, debug_lines)
    report = checker.check(plan.programs, plan.jcl)
    report.reasons.update(plan.reasons)
    if layout.discovered and (plan.programs or plan.jcl):
        report.caveats.append(
            f"no {', '.join(layout.discovered)} configured: used the folders "
            "under --root that hold such files (set them in lucille.toml for an "
            "exact answer)"
        )
    current = report.relativized(root)
    if not baseline_ref or not git_top or report_all or not (plan.programs or plan.jcl):
        return current

    # The baseline: the same files, and everything they resolve against, as
    # they were at the baseline commit, in a temporary tree.
    base = _check_baseline_tree(
        layout,
        plan,
        deleted,
        old_names,
        baseline_ref,
        git_top,
        listing,
        prefix,
        debug_lines,
        renamed,
    )
    return current.new_since(base, baseline_ref)


# -- the subcommand -----------------------------------------------------------


def _build_check_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "check",
        help="After an edit, flag the COBOL and JCL references it broke "
        "(missing copybooks, undefined names, CALL mismatches, missing PROCs, "
        "programs and DDs), in every program and job the change reaches",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol check edits --format text        # working-tree changes vs HEAD\n"
            "  lu cobol check edits src/PROG1.cbl         # one file, new findings vs HEAD\n"
            "  lu cobol check edits --since origin/main --format github   # CI\n"
            "  lu cobol check edits --hook                # Claude Code PostToolUse hook\n"
            "\n"
            "Only findings the baseline did not have count (--all: every one).\n"
            "Exit 0: nothing at --fail-on or worse; 1: something is; 2: the\n"
            "check could not run. With --hook: exit 2 with the findings on\n"
            "stderr, which Claude Code hands back to the agent, and 1 when\n"
            "the check could not run (shown to the user only)."
        ),
    )
    p.add_argument(
        "files",
        nargs="*",
        help="Changed files (programs, copybooks, JCL, PROCs). Default: what git "
        "reports changed since the baseline",
    )
    p.add_argument(
        "--since",
        metavar="REF",
        default=None,
        type=git_revision,
        help="Check what changed since the merge base of REF and HEAD, and compare "
        "with that commit",
    )
    p.add_argument(
        "--baseline",
        metavar="REF",
        default=None,
        type=git_revision,
        help="Report only findings REF did not have (default: the --since merge "
        "base, else HEAD inside git; 'none' compares with nothing)",
    )
    p.add_argument(
        "--all",
        action="store_true",
        dest="report_all",
        help="Report every finding in the checked files, not only new ones",
    )
    p.add_argument(
        "--hook",
        action="store_true",
        help="Read a Claude Code PostToolUse event on stdin and check the file it "
        "edited; exit 2 with the new findings on stderr",
    )
    p.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="Top of the source tree (default: the git work tree, else the "
        "current directory)",
    )
    _add_copybook_args(p)
    p.add_argument(
        "--callee-path",
        action="append",
        default=None,
        metavar="DIR",
        help="Folder of program sources CALLs and PGM= are looked up in "
        "(repeatable; default: every folder under --root holding programs)",
    )
    p.add_argument(
        "--proc-path",
        action="append",
        default=None,
        metavar="DIR",
        help="Folder of cataloged PROCs and INCLUDE members (repeatable; "
        "default: every folder under --root holding .proc/.prc or JCL)",
    )
    p.add_argument(
        "--extension",
        action="append",
        dest="extensions",
        metavar="EXT",
        help="Program extension, repeatable (default: .cbl, .cob, .cobol)",
    )
    p.add_argument(
        "--fail-on",
        choices=list(FAIL_ON_CHOICES),
        default="warning",
        help="Exit 1 (2 with --hook) when a reported finding is this severe "
        "(default: warning)",
    )
    p.add_argument(
        "--format",
        dest="check_format",
        choices=["json", "text", "github"],
        default="json",
        help="Output format (default: json; github: workflow commands)",
    )
    _add_compact_arg(p)
    _add_output_arg(p)
    _add_debug_lines_arg(p)
    p.set_defaults(func=_cmd_check)


def _hook_event() -> tuple[str | None, str | None]:
    """``(file_path, cwd)`` of the PostToolUse event on stdin."""
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return None, None
    if not isinstance(event, dict):
        return None, None
    tool_input = event.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    cwd = event.get("cwd")
    return (str(path) if path else None), (str(cwd) if cwd else None)


def _github_lines(report: Any, fail_on: str) -> str:
    from ...analysis.reference_check import SEVERITIES

    out = []
    gated = fail_on in SEVERITIES
    for f in report.findings:
        level = (
            "error"
            if gated and Severity(f.severity).at_least(fail_on)
            else ("warning" if f.severity != "info" else "notice")
        )
        where = f"file={f.file}" + (f",line={f.line}" if f.line else "")
        message = (
            f.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        )
        out.append(f"::{level} {where},title=check/{f.rule}::{message}")
    out.append(report.to_text(verbose=False).splitlines()[-1])
    return "\n".join(out)


def _cmd_check(args: argparse.Namespace) -> None:
    hook = bool(args.hook)
    try:
        _run(args, hook)
    except CheckError as exc:
        if hook:
            # Never block the agent on our own failure: exit 1 shows the
            # message to the user only.
            print(f"lu cobol check edits could not run: {exc}", file=sys.stderr)
            sys.exit(1)
        _fail(str(exc))


def _resolve_check_root(
    args: argparse.Namespace, files: list[str], cwd: str
) -> tuple[str, str | None]:
    """Resolve ``(root, git_top)`` for a check run."""
    top = git_toplevel(files[0] if files else cwd)
    if args.root:
        root = os.path.abspath(args.root)
    elif top:
        root = top
    elif files and not all(_under(f, [cwd]) for f in files):
        # Outside git, files named elsewhere: their common folder.
        root = os.path.commonpath([os.path.dirname(f) for f in files])
    else:
        root = cwd
    if top and not _under(root, [top]):
        top = None
    return root, top


def _resolve_check_baseline(args: argparse.Namespace, top: str | None) -> str | None:
    """Resolve the git baseline revision for a check run, or None."""
    if args.baseline and args.baseline.lower() == "none":
        return None
    if top is None:
        return None
    if args.since:
        return merge_base(args.since, top)
    if args.baseline:
        return str(args.baseline)
    try:
        _git(["rev-parse", "--verify", "HEAD"], top)
    except CheckError:
        return None  # a repository with no commit yet
    return "HEAD"


def _discover_git_changes(
    args: argparse.Namespace, top: str | None, baseline: str | None
) -> tuple[list[str], list[str], dict[str, str]]:
    """Collect ``(changed, deleted, renamed)`` absolute paths from git."""
    if top is None:
        raise CheckError(
            "not inside a git work tree: name the changed files, or run in a checkout"
        )
    # merge_base("HEAD") with no commit yet (the first commit's hook) is
    # the empty tree: everything is new
    since = (
        merge_base(args.since or "HEAD", top)
        if args.since or not baseline
        else baseline
    )
    changed_rel, deleted_rel, renamed_rel = changes_since(since, top)
    files = [os.path.join(top, p) for p in changed_rel]
    deleted = [os.path.join(top, p) for p in deleted_rel]
    renamed = {
        os.path.join(top, old): os.path.join(top, new)
        for old, new in renamed_rel.items()
    }
    return files, deleted, renamed


def _emit_hook_result(
    report: Any, failing: list[Any], files: list[str], root: str
) -> None:
    """Print hook-formatted findings to stderr and exit 2 if any findings failed."""
    if not failing:
        return
    lines = [
        f"{HOOK_MARKER} this edit broke {len(failing)} reference(s) "
        + (f"(new since {report.baseline})" if report.baseline else "")
        + ":"
    ]
    for f in failing:
        where = f"{f.file}:{f.line}" if f.line else f.file
        via = ""
        if f.program and report.reasons.get(f.program, "changed") != "changed":
            via = f" ({f.program} {report.reasons[f.program]})"
        elif f.program not in (None, f.file):
            via = f" (checked through {f.program})"
        lines.append(f"  {where}: {f.severity} [{f.rule}] {f.message}{via}")
    lines.append(
        "Fix them, or say why they are intended. Rerun: lu cobol check edits "
        + " ".join(shlex.quote(_posix_rel(f, root)) for f in files)
    )
    print("\n".join(lines), file=sys.stderr)
    sys.exit(2)


def _emit_check_output(
    args: argparse.Namespace, report: Any, failing: list[Any]
) -> None:
    """Write check output in JSON, GitHub, or text format and exit 1 on failure."""
    if args.check_format == "json":
        indent = None if args.compact else 2
        _text_out(json.dumps(report.to_dict(), indent=indent), args.output)
    elif args.check_format == "github":
        _text_out(_github_lines(report, args.fail_on), args.output)
    else:
        _text_out(report.to_text(), args.output)
    if failing:
        sys.exit(1)


def _run(args: argparse.Namespace, hook: bool) -> None:
    files: list[str] = list(args.files)
    cwd = os.getcwd()
    if hook:
        path, event_cwd = _hook_event()
        if not path:
            return
        cwd = event_cwd or cwd
        files = [path if os.path.isabs(path) else os.path.join(cwd, path)]

    files = [os.path.abspath(os.path.join(cwd, f)) for f in files]
    root, top = _resolve_check_root(args, files, cwd)

    layout = discover_layout(
        root,
        copybook_paths=args.copybook_path or [],
        callee_paths=args.callee_path or [],
        proc_paths=args.proc_path or [],
        program_exts=args.extensions or PROGRAM_EXTENSIONS,
    )

    baseline = _resolve_check_baseline(args, top)
    deleted: list[str] = []
    renamed: dict[str, str] = {}
    if not files and not hook:
        files, deleted, renamed = _discover_git_changes(args, top, baseline)
    for outside in [f for f in files if not _under(f, [root])]:
        print(
            f"warning: {outside} is outside --root {root}; not checked", file=sys.stderr
        )
    files = [f for f in files if _under(f, [root])]
    deleted = [f for f in deleted if _under(f, [root])]
    if hook and not any(
        layout.kind_of(f)
        # a suffix-less program edited out of its PROGRAM-ID: the baseline
        # still names it
        or (not Path(f).suffix and _under(f, layout.callee_dirs))
        for f in files
    ):
        return  # not a COBOL / JCL file: nothing to say

    label = args.since or baseline
    report = run_check(
        layout,
        files,
        deleted,
        baseline_ref=baseline,
        git_top=top,
        report_all=args.report_all,
        debug_lines=args.debug_lines,
        renamed=renamed,
    )
    if report.baseline is not None and label:
        report.baseline = label

    failing = report.at_or_above(args.fail_on)
    if hook:
        _emit_hook_result(report, failing, files, root)
        return

    _emit_check_output(args, report, failing)
