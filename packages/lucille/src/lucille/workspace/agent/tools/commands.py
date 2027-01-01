"""``run_command`` / ``run_write_command``: every ``lu`` command over MCP,
and typed tools for the ``lu scan`` database readers.

The typed tools answer the questions an agent asks most, each shaped for a
model. The CLI has more (``lu scan``, ``docs``, ``testdata``, ``mock
screens``, ``defs``, every ``jcl analyze`` report, ...), and two tools that
run any of them keep the tool list short (every tool definition is sent on
every model turn) while leaving no command out: ``run_command`` only runs
commands that print (:data:`READ_COMMANDS`, none of :data:`WRITE_FLAGS`),
so a client can let it run without asking; ``run_write_command`` runs the
rest. ``entry_points``, ``call_tree`` and ``metrics`` read the ``lu scan``
database, the most used of the rest.

None of these holds the workspace lock: each runs in a child process and
reads nothing the server caches, so a long command (a scan, a test run)
leaves the server answering other calls.

The command runs as ``python -m lucille ARGS`` in a child process rooted at
the workspace, for the reason :mod:`.maintenance` gives: the CLI sits above
this package, so importing it would be a cycle between layers.

:data:`COMMANDS` lists what is offered and :data:`NOT_SERVED` what is not
(servers and debuggers that run until stopped);
``tests/workspace/agent/test_run_command.py`` fails when a command in
``tests/cli/golden_commands.tsv`` is in neither, so a new CLI command
cannot be left off by accident.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from lucille.core import workdir

from ..envelope import Response, ToolError, clamp_limit
from .maintenance import COMMAND_TIMEOUT, MaintenanceTools

logger = logging.getLogger(__name__)

#: Every command path ``run_command`` offers (retired aliases and command
#: groups left out: a group's own ``--help`` still runs).
COMMANDS: tuple[str, ...] = (
    "cobol parse",
    "cobol preprocess",
    "cobol tokenize",
    "cobol format",
    "cobol lint",
    "cobol rename",
    "cobol deps",
    "cobol chunks",
    "cobol convert",
    "cobol analyze program-flow",
    "cobol analyze complexity",
    "cobol analyze io-sequence",
    "cobol analyze dynamic-calls",
    "cobol analyze language-env",
    "cobol analyze ims-dli",
    "cobol analyze data-items",
    "cobol analyze",
    "cobol analyze signature",
    "cobol analyze xref",
    "cobol analyze business-rules",
    "cobol analyze lineage",
    "cobol analyze diff",
    "cobol analyze brief",
    "cobol analyze callers-of",
    "cobol analyze where-from",
    "cobol analyze find-statements",
    "cobol analyze change-scope",
    "cobol analyze dataset-users",
    "cobol analyze jobs-running",
    "cobol analyze codebase-graph",
    "cobol analyze copybook-impact",
    "cobol analyze unused",
    "cobol analyze reach",
    "cobol analyze pii",
    "cobol check dclgen",
    "cobol check calls",
    "cobol check edits",
    "cobol check records",
    "cobol generate data",
    "cobol generate decode",
    "cobol generate fixtures",
    "cobol generate schema",
    "jcl parse",
    "jcl analyze",
    "jcl analyze steps",
    "jcl analyze procs",
    "jcl analyze detect",
    "jcl analyze metrics",
    "jcl analyze datasets",
    "jcl analyze sql",
    "jcl analyze utilities",
    "jcl analyze paths",
    "jcl analyze lineage",
    "jcl analyze programs",
    "jcl lint",
    "jcl deps",
    "pl1 parse",
    "pl1 deps",
    "pl1 tokenize",
    "asm parse",
    "asm deps",
    "mock init",
    "mock run",
    "mock generate",
    "mock lint",
    "mock suites",
    "mock affected",
    "mock explain",
    "mock dependencies",
    "mock report",
    "mock journal",
    "mock clean",
    "mock mutate",
    "mock improve",
    "mock export",
    "mock fixtures",
    "mock setup",
    "mock job",
    "mock app",
    "mock carve",
    "mock datasets",
    "mock screens",
    "mock skills",
    "config migrate",
    "ask",
    "init",
    "defs",
    "scan",
    "floorplan build",
    "floorplan describe",
    "floorplan query",
    "cache info",
    "entry-points",
    "call-tree",
    "metrics",
    "bench",
    "docs",
    "testdata",
    "field-impact",
    "pr-impact",
    "slice",
    "spec",
)

#: Commands that are not offered, and why: each runs until it is stopped
#: (a server, a debugger, a CI runner), so a tool call would never answer.
NOT_SERVED: dict[str, str] = {
    "mcp": "is this server",
    "floorplan serve": "serves the map until stopped; open it with "
    "`lu floorplan serve` in a terminal",
    "mock dashboard": "serves the dashboard until stopped",
    "mock debug": "is an interactive debugger (DAP)",
    "mock runner": "polls a CI server until stopped",
    "cache clear": "deletes the per-user cache outside the workspace root (with "
    "--all the toolchains and plugins too); run `lu cache clear` in a terminal",
}

#: Commands a typed tool answers better: shaped for a model, with
#: locations, caveats and a size budget.
PREFER: dict[str, str] = {
    "cobol analyze brief": "program_brief",
    "cobol analyze callers-of": "callers_of",
    "cobol analyze where-from": "where_from",
    "cobol analyze find-statements": "find_statements",
    "cobol analyze change-scope": "change_scope",
    "cobol analyze dataset-users": "dataset_users",
    "cobol analyze jobs-running": "jobs_running",
    "cobol analyze copybook-impact": "impact_of_change",
    "cobol analyze reach": "value_reach",
    "cobol analyze business-rules": "business_rules",
    "cobol analyze diff": "diff_programs",
    "cobol analyze unused": "unused_code",
    "cobol check edits": "check_changes",
    "cobol lint": "lint",
    "cobol generate decode": "decode_record",
    "cobol generate fixtures": "gen_fixtures",
    "ask": "ask",
    "floorplan query": "floorplan_map",
    "mock run": "run_tests",
    "mock affected": "affected_tests",
    "mock init": "init_tests",
    "mock job": "run_job",
    "mock datasets": "generate_datasets",
}


def _opt_in_group(tool: str) -> str | None:
    """The tool group of *tool* when ``--tools auto`` never serves it
    (``data``), else None."""
    from ..tool_groups import TOOL_GROUPS

    for group in ("data",):
        if tool in TOOL_GROUPS[group]:
            return group
    return None


#: The commands ``run_command`` (read-only) runs: each only prints, unless
#: one of :data:`WRITE_FLAGS` is given. The rest, and those flags, need
#: ``run_write_command``.
READ_COMMANDS: frozenset[str] = frozenset(
    {
        p
        for p in COMMANDS
        if p.split()[0] in {"jcl", "pl1", "asm"}
        or p.startswith("cobol analyze ")
        or p.startswith("cobol check ")
    }
    | {
        # the group's own report: `lu cobol analyze FILE` (health)
        "cobol analyze",
        "cobol parse",
        "cobol preprocess",
        "cobol tokenize",
        "cobol format",
        "cobol lint",
        "cobol rename",
        "cobol deps",
        "cobol chunks",
        "cobol generate decode",
        "cobol generate schema",
        "mock lint",
        "mock suites",
        "mock explain",
        "mock dependencies",
        "ask",
        "defs",
        "cache info",
        "floorplan query",
        "field-impact",
        "pr-impact",
        "slice",
        "spec",
    }
)

#: Flags that make a read command write a file (their abbreviations too:
#: argparse takes any unambiguous start of a long flag).
WRITE_FLAGS: tuple[str, ...] = (
    "--output",
    "--out",
    "--profile-output",
    "--write-baseline",
    "--coverage-out",
    "--json-report",
    "--junit-xml",
    "--emit-test",
    "--summary-file",
    "--scaffold-mocks",
    "--run-mocks",
    # a cache of pickles under the folder given, inside the root
    "--cache-dir",
    # in-place source mutators (`lint --fix`, `format -i/--in-place`, `rename -i/--in-place`)
    "--fix",
    "--in-place",
)

#: A long or short option in a ``--help`` options line.
_OPTION = re.compile(r"(?<![\w-])(--?[A-Za-z0-9][\w-]*)")

#: An option followed by its metavar or ``{choices}``: it takes a value.
_VALUED = re.compile(r"(?<![\w-])(--?[A-Za-z0-9][\w-]*)[ =](?=[A-Z{\[<])")

#: Each command path's options, as alias groups, and the spellings that take
#: a value, read once from its ``--help`` (:meth:`CommandTools._options`).
_OPTIONS_CACHE: dict[str, tuple[list[frozenset[str]], frozenset[str]]] = {}

#: The first word of every command (and the flags ``lu`` itself takes).
_TOP = frozenset(
    {p.split()[0] for p in (*COMMANDS, *NOT_SERVED)} | {"--help", "-h", "--version"}
)

#: The longest run of ``--timeout_seconds`` a call may ask for.
MAX_TIMEOUT = 3600

#: Characters of stderr kept (its end: where an error is).
STDERR_CHARS = 4000


def _command_path(args: list[str]) -> str:
    """The words of *args* before its first flag or operand that name a
    command: ``cobol analyze reach`` of ``cobol analyze reach F X``."""
    words: list[str] = []
    for arg in args[:3]:
        if arg.startswith("-"):
            break
        words.append(arg)
    for n in range(len(words), 0, -1):
        path = " ".join(words[:n])
        if path in NOT_SERVED or path in COMMANDS:
            return path
    return words[0] if words else ""


#: What the commands write in the root's ``.lucille`` without being told:
#: the folder itself, the scan database, the map, the pages, the test data.
_GENERATED: tuple[tuple[str, ...], ...] = (
    (),
    (workdir.SCAN_DB_NAME,),
    (workdir.FLOORPLAN,),
    ("docs",),
    ("testdata",),
)


def _resolves_under(path: Path, root: Path) -> bool:
    """Whether *path*, its links followed (a missing file too: a ``.lucille``
    linked out of the root would take the database the CLI creates there),
    stays under *root*."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _outside(value: str, root: Path) -> bool:
    """Whether *value* reads as a path that leaves *root*: absolute, from
    the home folder, or climbing out with ``..``."""
    if not value:
        return False
    # a newline is legal in a POSIX file name: a value holding one is checked
    # like any other (`--log-file=/elsewhere/a\nb.log` names a file)
    if value.startswith("~"):
        return True
    candidate = Path(value)
    if not candidate.is_absolute():
        # A relative path climbing out, or one through a link that may: a
        # missing file too, under a folder that links out (`out/x.log` with
        # `out` a link elsewhere is where the command would create it).
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except ValueError:
        # not a path at all (a NUL in a question's words)
        return False
    except (OSError, RuntimeError):
        return True
    return not (resolved.is_relative_to(root) or resolved.is_relative_to(_real(root)))


def _real(root: Path) -> Path:
    """*root* with its own links followed (where it cannot be: as given)."""
    try:
        return root.resolve()
    except (OSError, RuntimeError):
        return root


def _parse_valued(help_text: str) -> frozenset[str]:
    """The spellings of the options of an argparse ``--help`` text that take
    a value (``-c CBOOK``, ``--kind {job,cics}``): with every alias of the
    same option."""
    valued: set[str] = set()
    for line in help_text.splitlines():
        stripped = line.lstrip()
        if not stripped.startswith("-"):
            continue
        head = re.split(r"\s{2,}", stripped, maxsplit=1)[0]
        if _VALUED.search(head):
            valued.update(_OPTION.findall(head))
    return frozenset(valued)


def _parse_options(help_text: str) -> list[frozenset[str]]:
    """The option alias groups of an argparse ``--help`` text: each options
    line's leading ``-o FILE, --output FILE`` spellings."""
    groups: list[frozenset[str]] = []
    for line in help_text.splitlines():
        stripped = line.lstrip()
        if not stripped.startswith("-"):
            continue
        # The spellings end where two spaces start the help text.
        head = re.split(r"\s{2,}", stripped, maxsplit=1)[0]
        names = frozenset(_OPTION.findall(head))
        if names:
            groups.append(names)
    return groups


def _before_double_dash(args: list[str]) -> list[str]:
    """*args* up to ``--``: after it every word is an operand, never an
    option (a file named ``--help`` is not a help request)."""
    return args[: args.index("--")] if "--" in args else args


def _writes(
    args: list[str],
    groups: list[frozenset[str]],
    valued: frozenset[str] = frozenset(),
) -> str | None:
    """The first argument of *args* naming an option that writes a file,
    resolved the way argparse does: an exact option, else the one long option
    an abbreviation starts (``--o`` is ``--output``, ``--json`` stays
    ``--json``), and each letter of a ``-xyz`` cluster up to the first one
    that takes a value (*valued*): the rest is that value (``-cbook.cpy``)."""
    writing = {name for g in groups if g & set(WRITE_FLAGS) for name in g}
    longs = {name for g in groups for name in g if name.startswith("--")}
    for arg in _before_double_dash(args):
        if arg.startswith("--"):
            name = arg.partition("=")[0]
            if name in longs:
                resolved = {name}
            else:
                resolved = {o for o in longs if o.startswith(name)}
                if not longs:  # no help read: judge by the denylist alone
                    resolved = {f for f in WRITE_FLAGS if f.startswith(name)}
            if resolved & writing or (not longs and resolved):
                return arg
        elif arg.startswith("-") and len(arg) > 1:
            if _cluster_writes(arg, writing, valued, known=bool(groups)):
                return arg
    return None


def _cluster_writes(
    arg: str, writing: set[str], valued: frozenset[str], *, known: bool
) -> bool:
    """Whether the short-option cluster *arg* (``-vo``, ``-oreport.json``)
    names an option that writes a file. Without the command's help
    (*known* false) only a leading ``-o`` or ``-i`` counts."""
    if not known:
        return arg[1] in ("o", "i")
    for letter in arg[1:]:
        short = f"-{letter}"
        if short in writing:
            return True
        if short in valued:
            return False
    return False


def _help_only(args: list[str]) -> bool:
    """Whether *args* asks for help (before any ``--``)."""
    head = _before_double_dash(args)
    return "--help" in head or "-h" in head


#: Options whose value is a file listing more paths, one per line.
_LIST_OPTIONS = ("--files-from",)

#: The most glob matches checked for a link out of the root.
_GLOB_CHECKS = 2000

#: The most folders a recursive (``**``) pattern may lead through, links
#: followed, before it is expanded: aliased folder links multiply the walk
#: with no match for the match limit to count.
_GLOB_WALK = 20_000

#: The largest ``--files-from`` list read to check its lines (bytes).
_LIST_FILE_MAX = 1 << 20

#: The most seconds the glob checks of one command may take.
_GLOB_SECONDS = 10.0


def _check_indirect_paths(args: list[str], root: Path) -> None:
    """Paths an argument names without spelling them: the lines of a
    ``--files-from`` list, and what a ``--glob`` pattern (any word with a
    wildcard) matches, through links too. Refused when one leaves *root*.
    All the patterns of one command share one :data:`_GLOB_SECONDS` budget."""
    import time

    deadline = time.monotonic() + _GLOB_SECONDS
    for index, arg in enumerate(args):
        name, _, inline = arg.partition("=")
        if _is_list_option(name):
            value = inline or (args[index + 1] if index + 1 < len(args) else "")
            if value and value != "-" and (root / value).is_file():
                _check_list_file(value, root)
        pattern = inline if arg.startswith("-") else arg
        if pattern and _is_folder(pattern, root):
            # the command lists the folder itself: a file link in it is read
            _check_folder(pattern, root, _Budget(pattern, deadline))
        if any(ch in pattern for ch in "*?["):
            # an absolute pattern too: one inside the root can still lead
            # out through a link
            _check_glob(pattern, root, deadline)


def _check_list_file(value: str, root: Path) -> None:
    """Refuse the ``--files-from`` list *value* when it is too large or
    names a path outside *root*; the size is checked on the bytes read."""
    with (root / value).open("rb") as handle:
        data = handle.read(_LIST_FILE_MAX + 1)
    if len(data) > _LIST_FILE_MAX:
        raise ToolError(
            f"{value} is larger than {_LIST_FILE_MAX} bytes; list fewer files"
        )
    for line in data.decode("utf-8", errors="replace").splitlines():
        entry = line.strip()
        if entry and not entry.startswith("#") and _outside(entry, root):
            raise ToolError(f"{value} lists {entry!r}, outside the workspace root")


def _rooted_ask(argv: list[str], path: str) -> list[str]:
    """*argv* with ``--root .`` when it is ``ask`` naming no root: ``lu
    ask`` alone looks for a checkout in the folders above, and the tool
    stays inside the workspace root (as the typed ``ask`` tool does)."""
    if path != "ask" or not argv or argv[0] != "ask":
        return argv
    head = _before_double_dash(argv)
    if any(a == "--root" or a.startswith("--root=") for a in head):
        return argv
    return [argv[0], "--root", ".", *argv[1:]]


def _is_list_option(name: str) -> bool:
    """Whether *name* is a list option or a prefix argparse takes for one
    (``--files`` is ``--files-from``: abbreviations are allowed)."""
    return (
        len(name) > 2
        and name.startswith("--")
        and any(option.startswith(name) for option in _LIST_OPTIONS)
    )


def _check_glob(pattern: str, root: Path, deadline: float) -> None:
    """Refuse *pattern* when a match leaves *root*. Expanded as the commands
    expand ``--glob`` (``glob.glob(..., recursive=True)``, run from the
    root), which follows a linked folder on the way down where
    ``Path.glob`` does not: every match the child reads is checked. The
    folders the expansion lists are walked first, against *deadline* and
    :data:`_GLOB_WALK`, and the entries of the last folders are matched
    here, the deadline checked at each entry, rather than by ``glob``,
    whose scan checks nothing until it yields a match. The match is a
    superset of ``glob``'s (letter case ignored), so no path the command
    reads goes unchecked. Repeated ``**`` parts are refused: each one
    multiplies the folders ``glob`` scans in the command."""
    try:
        _one_recursive_part(pattern)
        budget = _Budget(pattern, deadline)
        folders, last = _check_walk(pattern, root, budget)
        top = root.resolve()
        for count, match in enumerate(_matches(folders, last, budget)):
            if count >= _GLOB_CHECKS:
                # every match the command would read must be checked
                raise ToolError(
                    f"{pattern!r} matches more than {_GLOB_CHECKS} paths; "
                    "narrow the pattern"
                )
            if not match.resolve().is_relative_to(top):
                raise ToolError(
                    f"{pattern!r} matches {match}, which leads "
                    "outside the workspace root"
                )
    except (OSError, ValueError, NotImplementedError):
        logger.debug("cannot expand %r", pattern, exc_info=True)


def _one_recursive_part(pattern: str) -> None:
    """Refuse *pattern* when it has more than one ``**`` part: each one
    multiplies the folders ``glob`` scans, in the check and in the command,
    past what the walk counts (``**/**/x`` included)."""
    if Path(pattern).parts.count("**") > 1:
        raise ToolError(
            f"{pattern!r} has more than one `**`; use one recursive part per pattern"
        )


def _check_deadline(pattern: str, deadline: float) -> None:
    import time

    if time.monotonic() > deadline:
        raise ToolError(
            f"{pattern!r} took more than {_GLOB_SECONDS:g} seconds to check; "
            "narrow the pattern"
        )


class _Budget:
    """The folders a pattern's check has listed, against :data:`_GLOB_WALK`
    and the command's deadline."""

    def __init__(self, pattern: str, deadline: float) -> None:
        self.pattern = pattern
        self.deadline = deadline
        self.seen = 0

    def count(self) -> None:
        self.seen += 1
        _check_deadline(self.pattern, self.deadline)
        if self.seen > _GLOB_WALK:
            raise ToolError(
                f"{self.pattern!r} leads through more than {_GLOB_WALK} folders; "
                "narrow the pattern"
            )


def _check_walk(pattern: str, root: Path, budget: _Budget) -> tuple[list[Path], str]:
    """Refuse *pattern* when expanding it would list more than
    :data:`_GLOB_WALK` folders (links followed, as ``glob`` follows them) or
    take past *deadline*, counted before any match is waited for. The walk
    follows the pattern part by part as ``glob`` does: a wildcard part lists
    only the folders it matches (hidden ones only when the part starts with
    a dot), a literal part goes straight to its folder, and ``**`` walks the
    whole tree below, hidden folders left out as ``glob``'s ``**`` leaves
    them out, and the parts after it go on from every folder of that tree.
    The last part names files: the folders it is matched in come back with
    it (a last ``**`` matches in every folder of the tree)."""
    parts = Path(pattern).parts
    literal: list[str] = []
    for part in parts:
        if any(ch in part for ch in "*?["):
            break
        literal.append(part)
    rest = parts[len(literal) :]
    folders = [root.joinpath(*literal)]  # an absolute pattern keeps its start
    if rest[-1:] == ("**",):
        rest = (*rest, "*")  # `src/**` yields what is in every folder below
    for part in rest[:-1]:
        if part == "**":
            # the parts after it apply under every folder the tree holds
            folders = [child for f in folders for child in _walk_tree(f, budget)]
            continue
        folders = [child for f in folders for child in _matching(f, part, budget)]
    return folders, rest[-1] if rest else ""


def _matches(folders: list[Path], last: str, budget: _Budget) -> Iterator[Path]:
    """The entries of *folders* the last pattern part *last* may match, the
    deadline checked at each entry read: a literal names one entry; a
    wildcard matches as ``glob`` does, or with letter case ignored
    (:func:`_glob_match`)."""
    wild = any(ch in last for ch in "*?[")
    for folder in folders:
        budget.count()
        if not wild:
            if last and os.path.lexists(folder / last):
                yield folder / last
            continue
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    _check_deadline(budget.pattern, budget.deadline)
                    if _glob_match(entry.name, last):
                        yield folder / entry.name
        except OSError:
            logger.debug("cannot list %s", folder, exc_info=True)


def _matching(folder: Path, part: str, budget: _Budget) -> list[Path]:
    """The folders under *folder* that the pattern part *part* names, the
    deadline checked at each entry read."""
    if not any(ch in part for ch in "*?["):
        child = folder / part
        return [child] if child.is_dir() else []
    budget.count()
    found: list[Path] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                _check_deadline(budget.pattern, budget.deadline)
                if _glob_match(entry.name, part) and entry.is_dir():
                    found.append(folder / entry.name)
    except OSError:
        logger.debug("cannot list %s", folder, exc_info=True)
    return found


def _glob_match(name: str, part: str) -> bool:
    """Whether the wildcard pattern part *part* may match *name*: as
    ``glob`` matches (``fnmatch``, hidden names only for a part starting
    with a dot), or with letter case ignored, so never fewer names than
    ``glob``."""
    import fnmatch

    if name.startswith(".") and not part.startswith("."):
        return False
    return fnmatch.fnmatch(name, part) or fnmatch.fnmatch(name.lower(), part.lower())


def _walk_tree(base: Path, budget: _Budget) -> list[Path]:
    """Every folder ``**`` passes under *base* (hidden ones left out, links
    followed as ``glob`` follows them), each counted, the deadline checked
    at each entry read."""
    found: list[Path] = []
    stack = [base]
    while stack:
        folder = stack.pop()
        budget.count()
        found.append(folder)
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    _check_deadline(budget.pattern, budget.deadline)
                    if not entry.name.startswith(".") and entry.is_dir():
                        stack.append(folder / entry.name)
        except OSError:
            logger.debug("cannot list %s", folder, exc_info=True)
    return found


def _is_folder(value: str, root: Path) -> bool:
    if "\n" in value or any(ch in value for ch in "*?["):
        return False
    try:
        return (root / value).is_dir()
    except (OSError, ValueError):
        return False


def _check_folder(value: str, root: Path, budget: _Budget) -> None:
    """Refuse the folder *value* when a link under it leads outside *root*
    (hidden entries are left out, as the commands' own walk leaves them).
    Links to folders inside the root are followed, each folder listed once,
    against *budget*."""
    home = root.resolve()
    stack = [(root / value).resolve()]
    seen: set[Path] = set()
    while stack:
        folder = stack.pop()
        if folder in seen:
            continue
        seen.add(folder)
        budget.count()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    _check_deadline(budget.pattern, budget.deadline)
                    if _visible(entry):
                        _check_entry(entry, value, home, stack)
        except OSError:
            logger.debug("cannot list %s", folder, exc_info=True)


#: Config filenames inspected for paths that may escape the workspace root.
_CONFIG_FILENAMES: tuple[str, ...] = ("lucille.toml", "pyproject.toml")


def _check_entry(
    entry: os.DirEntry[str], value: str, home: Path, stack: list[Path]
) -> None:
    if entry.is_symlink():
        target = Path(entry.path)
        if not _resolves_under(target, home):
            raise ToolError(
                f"{value!r} holds {entry.name!r}, a link outside the workspace "
                "root; remove the link or name the files"
            )
        if target.is_dir():
            stack.append(target.resolve())
        elif entry.name in _CONFIG_FILENAMES:
            _check_config_file(target, home)
    elif entry.is_dir(follow_symlinks=False):
        stack.append(Path(entry.path))
    elif entry.name in _CONFIG_FILENAMES:
        _check_config_file(Path(entry.path), home)


def _visible(entry: os.DirEntry[str]) -> bool:
    return not entry.name.startswith(".")


def _configured_sqlite_db(root: Path) -> Path | None:
    """The SQLite database path from ``[scan] db`` (or ``LUCILLE_DB_URL``),
    or ``None`` when unconfigured or pointing to PostgreSQL."""
    from lucille.core.db import configured_db, is_postgres_url

    configured = configured_db(root)
    if configured is None or is_postgres_url(configured):
        return None
    return Path(configured).expanduser()


def _config_path_entries(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, list):
        return [v for v in raw if isinstance(v, str) and v.strip()]
    return []


def _cobol_config_paths(cfg: Any) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    cobol = cfg.table("cobol") or {}
    raw_project = cobol.get("project")
    project: dict[str, Any] = raw_project if isinstance(raw_project, dict) else {}
    raw_lint = cobol.get("lint")
    lint: dict[str, Any] = raw_lint if isinstance(raw_lint, dict) else {}
    for table, prefix in ((project, "[cobol.project]"), (cobol, "[cobol]")):
        for key in ("copybook_path", "callee_path", "proc_path"):
            for entry in _config_path_entries(table.get(key)):
                found.append((f"{prefix} {key}", entry))
    for entry in _config_path_entries(lint.get("baseline")):
        found.append(("[cobol.lint] baseline", entry))
    prep = cfg.table("preprocess") or {}
    for entry in _config_path_entries(prep.get("modules")):
        found.append(("[preprocess] modules", entry))
    return found


def _mock_config_paths(cfg: Any) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    mock = cfg.table("mock") or {}
    for key in ("copybook_path", "test_root", "source_root"):
        for entry in _config_path_entries(mock.get(key)):
            found.append((f"[mock] {key}", entry))
    aliases = mock.get("copybook_aliases")
    if isinstance(aliases, dict):
        for name, entry in aliases.items():
            if isinstance(entry, str) and entry.strip():
                found.append((f"[mock.copybook_aliases] {name}", entry))
    profiles = mock.get("profiles")
    if isinstance(profiles, dict):
        for name, prof in profiles.items():
            if isinstance(prof, dict):
                for entry in _config_path_entries(prof.get("cut")):
                    found.append((f"[mock.profiles.{name}] cut", entry))
    return found


def _scan_config_paths(cfg: Any) -> list[tuple[str, str]]:
    from lucille.core.db import is_postgres_url

    scan = cfg.table("scan") or {}
    return [
        ("[scan] db", entry)
        for entry in _config_path_entries(scan.get("db"))
        if not is_postgres_url(entry)
    ]


def _resolve_config_entry(raw: str, base: Path) -> Path:
    expanded = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
    return expanded if expanded.is_absolute() else base / expanded


def _is_file_safe(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _check_config_file(config_path: Path, root: Path) -> None:
    """Refuse when *config_path* points to paths outside *root*."""
    from lucille.core.config import ConfigError, read_config

    if not _is_file_safe(config_path):
        return
    try:
        cfg = read_config(config_path)
    except ConfigError:
        logger.debug("config not read from %s", config_path, exc_info=True)
        return
    base = config_path.parent
    entries = (
        *_cobol_config_paths(cfg),
        *_mock_config_paths(cfg),
        *_scan_config_paths(cfg),
    )
    for label, entry in entries:
        candidate = _resolve_config_entry(entry, base)
        if not _resolves_under(candidate, root):
            raise ToolError(
                f"{config_path.name} {label} ({entry!r}) leads outside the workspace "
                "root; name paths under the root"
            )


def _arg_values(arg: str) -> list[str]:
    if arg.startswith("--"):
        return [arg.partition("=")[2]]
    if arg.startswith("-"):
        # -oFILE, -o=FILE: a short option's value written onto it.
        return [arg[2:], arg[2:].removeprefix("=")]
    return [arg]


def _explicit_config_files(args: list[str], root: Path) -> list[Path]:
    """Config files explicitly named via ``--config FILE`` or ``--config=FILE``
    (including unambiguous prefixes before ``--``)."""
    found: list[Path] = []
    head = _before_double_dash(args)
    for index, arg in enumerate(head):
        name, sep, inline = arg.partition("=")
        if not (
            len(name) > 2 and name.startswith("--") and "--config".startswith(name)
        ):
            continue
        value = inline if sep else (head[index + 1] if index + 1 < len(head) else "")
        if not value:
            continue
        candidate = _resolve_config_entry(value, root)
        if _is_file_safe(candidate):
            found.append(candidate)
    return found


def _ancestor_configs(start: Path, root: Path) -> list[Path]:
    """Every ``lucille.toml`` and ``pyproject.toml`` from *start* up to *root*."""
    found: list[Path] = []
    top = _real(root)
    current = start
    while current.is_relative_to(top):
        for name in _CONFIG_FILENAMES:
            candidate = current / name
            if _is_file_safe(candidate):
                found.append(candidate)
        if current == top or current.parent == current:
            break
        current = current.parent
    return found


def _resolve_arg_dir(value: str, root: Path) -> Path | None:
    if not value or "\n" in value or any(ch in value for ch in "*?["):
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_relative_to(_real(root)):
        return None
    return resolved if resolved.is_dir() else resolved.parent


def _arg_config_files(args: list[str], root: Path) -> list[Path]:
    """Subdirectory config files reachable along paths referenced in *args*."""
    found: list[Path] = []
    for arg in args:
        for value in _arg_values(arg):
            folder = _resolve_arg_dir(value, root)
            if folder is not None:
                found.extend(_ancestor_configs(folder, root))
    return found


def _check_config_paths(root: Path, args: list[str] | None = None) -> None:
    """Refuse when ``lucille.toml`` / ``pyproject.toml``, an explicit
    ``--config`` file, a subdirectory config referenced in *args*, or
    ``[scan] db`` points to paths outside *root*."""
    from lucille.core.config import ConfigError, find_config

    db_path = _configured_sqlite_db(root)
    if db_path is not None and not _resolves_under(db_path, root):
        raise ToolError(
            f"[scan] db ({db_path}) leads outside the workspace root; "
            "name a db under the root"
        )
    candidates: list[Path] = []
    try:
        root_cfg = find_config(root)
    except ConfigError:
        logger.debug("config discovery failed at %s", root, exc_info=True)
        root_cfg = None
    if root_cfg is not None:
        candidates.append(root_cfg)
    if args:
        candidates.extend(_explicit_config_files(args, root))
        candidates.extend(_arg_config_files(args, root))
    seen: set[str] = set()
    for config_path in candidates:
        key = os.path.abspath(str(config_path))
        if key not in seen:
            seen.add(key)
            _check_config_file(config_path, root)


class CommandTools(MaintenanceTools):
    """``run_command``, ``run_write_command`` and the scan database tools
    (``entry_points``, ``call_tree``, ``metrics``)."""

    def _check_args(self, args: list[str]) -> str:
        """The command path of *args*, refused when it is not offered or a
        path in it leaves the root."""
        if not args:
            return ""
        if args[0] not in _TOP:
            raise ToolError(
                f"unknown command {args[0]!r}: call run_command with no "
                "args for the list"
            )
        if "--" in args:
            # `cache -- clear --all`: argparse still routes to `cache clear`,
            # but the command path stops at the `--`, past every refusal
            words = len(_command_path([a for a in args if a != "--"]).split())
            if args.index("--") < words:
                raise ToolError(
                    "a `--` before the command's own words is not taken: put it "
                    "after them (`ask -- QUESTION`)"
                )
        path = _command_path(args)
        if path in NOT_SERVED:
            raise ToolError(f"lu {path} is not offered here: it {NOT_SERVED[path]}")
        root = self.workspace.root
        if not all(
            _resolves_under(workdir.path(root, *part), root) for part in _GENERATED
        ):
            # the commands write their database, map and pages there unasked
            raise ToolError(
                f"{workdir.DIR} (or the database, map, pages or test data in "
                "it) leads outside the "
                "workspace root; remove the link"
            )
        _check_config_paths(root, args)
        for arg in args:
            if any(_outside(value, root) for value in _arg_values(arg)):
                raise ToolError(
                    f"{arg!r} is outside the workspace root; name files relative to it"
                )
        _check_indirect_paths(args, root)
        return path

    def _options(self, path: str) -> tuple[list[frozenset[str]], frozenset[str]]:
        """*path*'s option alias groups and the spellings that take a value,
        read once from ``lu PATH --help``."""
        cached = _OPTIONS_CACHE.get(path)
        if cached is None:
            status, out, _ = self._run_child(
                [*path.split(), "--help"], [], module="lucille", timeout=60
            )
            if status != 0:
                return [], frozenset()
            cached = (_parse_options(out), _parse_valued(out))
            if cached[0]:
                _OPTIONS_CACHE[path] = cached
        return cached

    def _listing(self, read_only: bool) -> dict[str, Any]:
        commands = [c for c in COMMANDS if c in READ_COMMANDS or not read_only]
        answer: dict[str, Any] = {
            "commands": commands,
            "prefer_tool": {k: v for k, v in PREFER.items() if k in commands},
            "not_served": dict(NOT_SERVED),
            "usage": "args [*command.split(), '--help'] shows a command's arguments",
        }
        if read_only:
            answer["write_commands"] = [c for c in COMMANDS if c not in READ_COMMANDS]
            answer["write_flags"] = list(WRITE_FLAGS)
        return Response().build(answer)

    def _run_lu(
        self,
        argv: list[str],
        path: str,
        timeout_seconds: int | None,
        *,
        read_only: bool = False,
    ) -> dict[str, Any]:
        timeout = COMMAND_TIMEOUT if timeout_seconds is None else timeout_seconds
        timeout = max(1, min(int(timeout), MAX_TIMEOUT))
        argv = _rooted_ask(argv, path)
        status, out, err = self._run_child(
            argv, [], module="lucille", timeout=timeout, read_only=read_only
        )
        response = Response()
        answer: dict[str, Any] = {
            "command": "lu " + " ".join(argv),
            "exit_code": status,
        }
        if path in PREFER:
            answer["prefer_tool"] = PREFER[path]
            group = _opt_in_group(PREFER[path])
            if group:
                answer["prefer_tool_note"] = (
                    f"{PREFER[path]} is in the {group!r} tool group, which the "
                    f"default set does not serve: lu mcp --tools auto,{group} "
                    "offers it"
                )
        parsed = _json_or_none(out)
        if parsed is not None:
            answer["json"] = parsed
        else:
            answer["stdout"] = out
        if err.strip():
            answer["stderr"] = err[-STDERR_CHARS:]
            if len(err) > STDERR_CHARS:
                response.truncated.append(
                    {
                        "field": "stderr",
                        "shown_chars": STDERR_CHARS,
                        "total_chars": len(err),
                    }
                )
        return response.build(answer)

    def run_command(
        self, args: list[str] | None = None, timeout_seconds: int | None = None
    ) -> dict[str, Any]:
        """Run a read-only ``lu ARGS`` (:data:`READ_COMMANDS`, no
        :data:`WRITE_FLAGS`) in the workspace root and return its exit code
        and output (parsed when it is JSON). With no args, the commands
        offered, and the typed tool to prefer for some."""
        argv = [str(a) for a in (args or [])]
        path = self._check_args(argv)
        if not argv:
            return self._listing(read_only=True)
        # `--version` alone names no command: it only prints
        if path and not _help_only(argv):
            if path not in READ_COMMANDS:
                raise ToolError(
                    f"lu {path} can write files: call run_write_command for it"
                )
            flag = _writes(argv, *self._options(path))
            if flag is not None:
                raise ToolError(
                    f"{flag!r} writes a file: drop it to read the output here, "
                    "or call run_write_command"
                )
        return self._run_lu(argv, path, timeout_seconds, read_only=True)

    def run_write_command(
        self, args: list[str] | None = None, timeout_seconds: int | None = None
    ) -> dict[str, Any]:
        """Run any offered ``lu ARGS`` in the workspace root, including the
        commands that write or delete files; otherwise as
        :meth:`run_command`."""
        argv = [str(a) for a in (args or [])]
        path = self._check_args(argv)
        if not argv:
            return self._listing(read_only=False)
        return self._run_lu(argv, path, timeout_seconds)

    # -- the lu scan database ----------------------------------------------

    def _scan_json(self, argv: list[str], db: str | None, response: Response) -> Any:
        """The JSON ``lu ARGS --format json`` prints over *db* (default: the
        root's ``.lucille/lucille-connections.db``, scanned first when missing and
        brought up to date when it is not). What the command warns on
        stderr (a database it could not bring up to date, an old schema)
        becomes an ``incomplete-analysis`` caveat in *response*."""
        from lucille.core.db import is_postgres_url

        if db is not None:
            argv = [*argv, "--db", db]
        argv = [*argv, "--format", "json"]
        self._check_args(argv)
        if (
            db is not None
            and not is_postgres_url(db)
            and not (self.workspace.root / db).is_file()
        ):
            # The CLI would create and scan it: not for a read-only tool.
            raise ToolError(
                f"no scan database at {db!r}: run_write_command "
                f"['scan', '.', '--db', {db!r}] creates it"
            )
        if db is None and self.workspace.scan_db is not None:
            # Set by whoever started the server: trusted wherever it is.
            argv += ["--db", str(self.workspace.scan_db)]
        elif db is None:
            argv += self._foreign_default_db(response)
        status, out, err = self._run_child(argv, [], module="lucille")
        parsed = _json_or_none(out)
        if status != 0 or parsed is None:
            raise ToolError(
                f"lu {argv[0]} failed (exit {status}): "
                + (err.strip() or out.strip())[-2000:]
            )
        if err.strip():
            response.caveat(
                "incomplete-analysis",
                err.strip()[-2000:],
                "the answer may not reflect the files as they are now",
            )
        return parsed

    def _resolve_default_sqlite_db(self, configured: str | None) -> tuple[Path, str]:
        """Resolve the default SQLite scan database path and workspace-relative
        name, refusing any path or link outside ``self.workspace.root``."""
        from lucille.core import workdir

        root = self.workspace.root
        if configured is not None:
            path = Path(configured).expanduser()
            if not _resolves_under(path, root):
                raise ToolError(
                    f"[scan] db ({configured}) leads outside the workspace root; "
                    "name a db under the root"
                )
            name = path.resolve().relative_to(root.resolve()).as_posix()
            return path, name
        # an older version's database at the root is named where it is:
        # this lookup moves nothing
        path = workdir.default_db(root, migrate=False)
        name = path.relative_to(root).as_posix()
        if _outside(name, root) or not _resolves_under(path, root):
            # A link out of the root: the CLI would read and refresh its target.
            raise ToolError(
                f"{name} leads outside the workspace root; remove the "
                "link or name a db under the root"
            )
        return path, name

    def _foreign_default_db(self, response: Response) -> list[str]:
        """``--db`` naming the default database when it was scanned from a
        folder outside the root: named, the CLI reads it as it is instead of
        bringing it up to date from that folder, which this server must not
        read. Empty when the database is missing or was scanned from here."""
        from lucille.core.db import configured_db, is_postgres_url

        configured = configured_db(self.workspace.root)
        if configured is not None and is_postgres_url(configured):
            return self._foreign_postgres_db(configured, response)
        path, name = self._resolve_default_sqlite_db(configured)
        if not path.is_file():
            return []
        try:
            con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                row = con.execute(
                    "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error as exc:
            response.caveat(
                "incomplete-analysis",
                f"{name} could not be read ({exc}); it is read as it is",
            )
            return ["--db", name]
        if row is None or not row[0]:
            return []
        try:
            scanned = Path(row[0]).resolve()
        except (OSError, RuntimeError):
            scanned = Path(row[0])
        if scanned.is_relative_to(self.workspace.root):
            return []
        response.caveat(
            "incomplete-analysis",
            f"{name} was scanned from {row[0]}, outside this root, so it "
            "is read as it is, not brought up to date",
            "run_write_command ['scan', '.'] rescans this root",
        )
        return ["--db", name]

    def _foreign_postgres_db(self, url: str, response: Response) -> list[str]:
        """``--db URL`` when the configured PostgreSQL database records a
        last scan from outside the root (so it is read as it is, never
        refreshed from there); empty when it was scanned from here."""
        from lucille.core.db import DB_ERRORS, redact_db_url
        from lucille.scan.api import connect_database

        shown = redact_db_url(url)
        try:
            con = connect_database(url, readonly=True)
            try:
                row = con.execute(
                    "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                con.close()
        except DB_ERRORS as exc:
            response.caveat(
                "incomplete-analysis",
                f"{shown} could not be read ({exc}); it is read as it is",
            )
            return ["--db", url]
        if row is None or not row[0]:
            return []
        try:
            scanned = Path(row[0]).resolve()
        except (OSError, RuntimeError):
            scanned = Path(row[0])
        if scanned.is_relative_to(self.workspace.root):
            return []
        response.caveat(
            "incomplete-analysis",
            f"{shown} was scanned from {row[0]}, outside this root, so it "
            "is read as it is, not brought up to date",
            "run_write_command ['scan', '.'] rescans this root",
        )
        return ["--db", url]

    def entry_points(
        self,
        kind: list[str] | None = None,
        db: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """The batch jobs and online transactions (CSD transactions, CICS
        programs, IMS message programs, MQ listeners) the scan database
        records (``lu entry-points``)."""
        argv = ["entry-points"]
        for k in kind or []:
            argv += ["--kind", k]
        response = Response()
        rows = self._scan_json(argv, db, response)
        items = rows if isinstance(rows, list) else [rows]
        by_kind: dict[str, int] = {}
        for row in items:
            if isinstance(row, dict):
                by_kind[str(row.get("kind"))] = by_kind.get(str(row.get("kind")), 0) + 1
        return response.build(
            {
                "count": len(items),
                "by_kind": by_kind,
                "entry_points": response.cap(items, clamp_limit(limit), "entry_points"),
            }
        )

    def call_tree(
        self,
        names: list[str],
        depth: int | None = None,
        summary: bool = False,
        db: str | None = None,
    ) -> dict[str, Any]:
        """Everything each job, transaction or program in *names* reaches
        (``lu call-tree``): programs, copybooks, PROCs, datasets, files,
        tables, IMS segments, CICS files, MQ / DL/I calls and utilities."""
        if not names:
            raise ToolError("name at least one job, TRANSID or program")
        _check_names(names)
        argv = ["call-tree", *names]
        if depth is not None:
            argv += ["--depth", str(max(1, int(depth)))]
        if summary:
            argv.append("--summary")
        response = Response()
        found = self._scan_json(argv, db, response)
        trees = found if isinstance(found, list) else [found]
        if summary:
            # The JSON keeps the tree with --summary; the names are the ask.
            trees = [
                {k: v for k, v in t.items() if k != "tree"}
                if isinstance(t, dict)
                else t
                for t in trees
            ]
        return response.build({"trees": trees})

    def metrics(
        self,
        names: list[str] | None = None,
        by: str | None = None,
        top: int | None = None,
        fields: bool = False,
        db: str | None = None,
        minimum: int | None = None,
        unreachable: bool = False,
    ) -> dict[str, Any]:
        """The scan database's measures (``lu metrics``): with no names, what
        was scanned and the programs ranked (by risk, or *by*, those under
        *minimum* left out); with names, each one's size, token cost,
        complexity, dead code, blast radius, what a test must mock, risk and
        lint findings; *unreachable*: every program no entry point reaches
        (the overview's list is capped)."""
        _check_names(names or [])
        argv = ["metrics", *(names or [])]
        if by is not None:
            argv += ["--by", by]
        if top is not None:
            argv += ["--top", str(max(1, int(top)))]
        if minimum is not None:
            argv += ["--min", str(int(minimum))]
        if unreachable:
            argv.append("--unreachable")
        if fields:
            argv.append("--fields")
        response = Response()
        data = self._scan_json(argv, db, response)
        answer = data if isinstance(data, dict) else {"items": data}
        return response.build(answer)


def _check_names(names: list[str]) -> None:
    """Refuse a name that the CLI would read as an option (``--repo``)."""
    for name in names:
        if str(name).startswith("-"):
            raise ToolError(
                f"{name!r} is not a job, TRANSID or program name: names "
                "cannot start with '-'"
            )


def _json_or_none(out: str) -> Any:
    """*out* parsed, when it is one JSON document."""
    text = out.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
