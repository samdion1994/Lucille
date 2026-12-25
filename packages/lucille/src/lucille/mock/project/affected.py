"""Which suites an edit can break, and the files each suite depends on.

A suite depends on its `.cut` file, its program, every copybook the
program COPYs (transitively, as lucille.cobol's `expand_copybooks` finds
them), and every program a `USE REAL CALL ... FROM` line links. An edit
to any of those files can change what the suite proves, so `lucille
mock affected` runs exactly the suites whose dependency set holds a changed
file. Docker-free and compile-free; the runs themselves happen in the
CLI command (`cli/commands/affected.py`).

The baseline half (`baseline_tree`) materialises one suite's files as
a git revision (`--since`, default HEAD) has them into a scratch folder,
so a failure can be split into "new with this edit" and "already failing
before it". A file the revision does not have is copied as it is on
disk: a suite written since then runs against the old program, which is
the baseline wanted.

See .okf/cli.md ("lu mock affected").
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from lucille.cobol.api import COPYBOOK_SUFFIXES as COBOL_COPYBOOK_SUFFIXES
from lucille.cobol.api import SOURCE_SUFFIXES as COBOL_SOURCE_SUFFIXES
from lucille.core.cli_flags import is_option_like
from lucille.core.config import CONFIG_FILE
from lucille.core.paths import find_executable
from lucille.core.source_io import read_source
from lucille.mock.project.discovery import (
    DiscoveryError,
    ProjectLayout,
    effective_copybook_paths,
    project_cut_files,
    resolve_program,
)

if TYPE_CHECKING:
    from lucille.mock.project.config import MockConfig

#: File extensions an edit to which can change a suite's outcome.
#: Programs, copybooks, suites. Lower-cased before comparison.
WATCHED_EXTENSIONS = frozenset(
    {*COBOL_SOURCE_SUFFIXES, *COBOL_COPYBOOK_SUFFIXES, ".cpyb", ".cbk", ".inc", ".cut"}
)

#: Config files a suite run reads from the project root; copied into a
#: baseline tree so copybook paths resolve the same way there.
_CONFIG_FILE_NAMES = (CONFIG_FILE, "pyproject.toml")

# Mirrors dsl/parser.py's _USE_REAL_RE; a raw-text scan keeps pairing
# working for a suite with a syntax error further down.
_USE_REAL_RE = re.compile(
    r"""^\s*USE\s+REAL\s+CALL\s+(["'])[^"']*\1\s+FROM\s+(["'])(?P<path>[^"']*)\2\s*$""",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class SuiteDeps:
    """One suite, its program, and every file its outcome depends on."""

    cut: Path
    program: Path
    files: frozenset[Path]
    #: Why the dependency set may be incomplete (a copybook that could not
    #: be expanded); the suite is still matched on what was found.
    note: str | None = None
    #: Copybook members the program COPYs that no copybook folder holds
    #: (upper case): a deleted or renamed `<member>.<ext>` is matched by
    #: its stem (#507).
    missing_members: frozenset[str] = frozenset()
    #: The explicit/config copybook folders the set was worked out with,
    #: so the baseline can search the same folders in the revision (#197).
    copybook_paths: tuple[str, ...] = ()


@dataclass
class AffectedResult:
    """What `affected_suites` found for one set of changed files."""

    changed: list[Path]
    suites: list[SuiteDeps] = field(default_factory=list)
    #: Changed programs no suite covers (candidates for `lu mock init`).
    uncovered_programs: list[Path] = field(default_factory=list)
    #: Suites whose program could not be resolved (skipped).
    unpaired: list[tuple[Path, str]] = field(default_factory=list)


def is_watched(path: str | Path) -> bool:
    return Path(path).suffix.lower() in WATCHED_EXTENSIONS


def is_program_file(path: Path) -> bool:
    return path.suffix.lower() in COBOL_SOURCE_SUFFIXES


def _resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:  # pragma: no cover - unresolvable path
        return path.absolute()


def real_program_paths(cut: Path) -> list[Path]:
    """The programs a suite links with `USE REAL CALL ... FROM "<path>"`,
    resolved against the `.cut` file's folder."""
    try:
        text = cut.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [_resolve(cut.parent / m.group("path")) for m in _USE_REAL_RE.finditer(text)]


_MISSING_COPYBOOK_RE = re.compile(r"Copybook '([^']+)' not found")


def copybooks_of(
    program: Path, copybook_paths: Sequence[str]
) -> tuple[list[Path], str | None]:
    """Every copybook `program` COPYs, transitively. Missing members are
    skipped (the suite's own run reports them), so the list is what exists.
    Returns (copybooks, note) where note says why expansion stopped early."""
    found, note, _missing = _copybooks_and_missing(program, copybook_paths)
    return found, note


def _copybooks_and_missing(
    program: Path, copybook_paths: Sequence[str]
) -> tuple[list[Path], str | None, set[str]]:
    """`copybooks_of`, plus the members no copybook folder holds (#507)."""
    from lucille.cobol.api import expand_copybooks

    if not copybook_paths:
        return [], None, set()
    try:
        text = read_source(program)
        expansion = expand_copybooks(
            text,
            copybook_paths=list(copybook_paths),
            skip_missing_copybooks=True,
        )
    except Exception as exc:  # noqa: BLE001 -- reported, never fatal
        return [], f"copybook expansion stopped: {exc}", set()
    missing = {
        m.group(1).upper()
        for warning in expansion.statistics.warnings
        for m in _MISSING_COPYBOOK_RE.finditer(str(warning))
    }
    return [_resolve(Path(p)) for p in expansion.included_copybooks], None, missing


def suite_dependencies(
    cut: Path, program: Path, copybook_paths: Sequence[str]
) -> SuiteDeps:
    """The dependency set of one (suite, program) pair. `copybook_paths`
    are the explicit/config paths; the program's conventional copybook
    folders are added the way `run` adds them."""
    paths = effective_copybook_paths(program, list(copybook_paths))
    files = {_resolve(cut), _resolve(program)}
    copybooks, note, missing = _copybooks_and_missing(program, paths)
    files.update(copybooks)
    for real in real_program_paths(cut):
        files.add(real)
        real_copybooks, _, real_missing = _copybooks_and_missing(
            real, effective_copybook_paths(real, list(copybook_paths))
        )
        files.update(real_copybooks)
        missing |= real_missing
    return SuiteDeps(
        cut=cut,
        program=program,
        files=frozenset(files),
        note=note,
        missing_members=frozenset(missing),
        copybook_paths=tuple(copybook_paths),
    )


def affected_suites(
    changed: Iterable[Path],
    layout: ProjectLayout,
    copybook_paths: Sequence[str] = (),
) -> AffectedResult:
    """Every suite of the project whose dependency set holds a changed
    file, in suite-path order."""
    changed_list = [Path(p) for p in changed]
    wanted = {_resolve(p) for p in changed_list}
    result = AffectedResult(changed=changed_list)
    if not wanted:
        return result
    # A watched file that is gone (deleted, or the old name of a rename)
    # matches a suite whose program COPYs a member of that name no folder
    # holds any more (#507).
    gone = {p.stem.upper(): p for p in wanted if not p.exists()}
    covered: set[Path] = set()
    for cut in project_cut_files(layout):
        try:
            program, _rule = resolve_program(cut, layout)
        except DiscoveryError as exc:
            result.unpaired.append((cut, str(exc)))
            continue
        deps = suite_dependencies(cut, program, copybook_paths)
        hit = deps.files & wanted
        hit |= {gone[m] for m in deps.missing_members if m in gone}
        if hit:
            result.suites.append(deps)
            covered.update(hit)
    for path in changed_list:
        resolved = _resolve(path)
        if (
            resolved not in covered
            and is_program_file(resolved)
            and resolved.is_file()
            and _looks_like_program(resolved)
        ):
            result.uncovered_programs.append(path)
    return result


def _looks_like_program(path: Path) -> bool:
    """A program, not a copybook that happens to end in .cbl."""
    try:
        text = read_source(path)
    except OSError:
        return False
    return re.search(r"PROCEDURE\s+DIVISION", text, re.IGNORECASE) is not None


# -- hook events and git ------------------------------------------------------


def hook_event_files(event_text: str) -> list[Path]:
    """The file a Claude Code PostToolUse event edited (Edit, Write,
    MultiEdit, NotebookEdit), or nothing for any other tool or a
    malformed event."""
    try:
        event = json.loads(event_text or "{}")
    except json.JSONDecodeError:
        return []
    if not isinstance(event, dict):
        return []
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return []
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path:
        return []
    candidate = Path(path)
    if not candidate.is_absolute():
        cwd = event.get("cwd")
        if isinstance(cwd, str) and cwd:
            candidate = Path(cwd) / candidate
    return [candidate]


def hook_event_is_shell(event_text: str) -> bool:
    """Whether a PostToolUse event is a shell command (Bash), which can
    change any file without naming it: the hook then looks at git."""
    try:
        event = json.loads(event_text or "{}")
    except json.JSONDecodeError:
        return False
    if not isinstance(event, dict):
        return False
    tool_input = event.get("tool_input")
    return event.get("tool_name") == "Bash" or (
        isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str)
    )


def changes_fingerprint(files: Iterable[Path]) -> str:
    """One hash of the changed files' paths and contents, so the hook can
    tell a shell command that changed nothing from one that did."""
    import hashlib

    digest = hashlib.sha256()
    for path in sorted({_resolve(Path(p)) for p in files}):
        digest.update(str(path).encode())
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except OSError:
            digest.update(b"<missing>")
    return digest.hexdigest()


def _hook_state_file(root: Path) -> Path | None:
    out = _git(["rev-parse", "--git-path", "lucille-mock-affected.state"], root)
    if not out:
        return None
    path = Path(out.decode().strip())
    return path if path.is_absolute() else root / path


def changes_already_checked(root: Path, fingerprint: str) -> bool:
    """True when the last hook run saw exactly these changes; otherwise
    remembers them (in the git directory) and returns False."""
    state = _hook_state_file(root)
    if state is None:
        return False
    try:
        if state.read_text(encoding="utf-8").strip() == fingerprint:
            return True
    except OSError:
        pass
    try:
        state.write_text(fingerprint + "\n", encoding="utf-8")
    except OSError:
        pass
    return False


def _git(args: Sequence[str], cwd: Path) -> bytes | None:
    # An absolute path: a bare "git" is also looked up in the current folder
    # (CreateProcess on Windows) and in empty or relative PATH entries.
    git = find_executable("git", exclude=[cwd])
    if git is None:
        return None
    try:
        proc = subprocess.run(
            [git, *args],
            cwd=str(cwd),
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def git_toplevel(path: Path) -> Path | None:
    out = _git(["rev-parse", "--show-toplevel"], path if path.is_dir() else path.parent)
    return Path(out.decode().strip()).resolve() if out else None


def git_changed_files(root: Path, since: str = "HEAD") -> list[Path] | None:
    """Watched files changed in the work tree since `since` (tracked
    changes plus untracked files), or None outside git."""
    if is_option_like(since):
        return None  # git would read it as an option (#25)
    top = git_toplevel(root)
    if top is None:
        return None
    # --no-renames: a rename lists both names, so the old one (now gone)
    # is seen too (#507).
    diff = _git(["diff", "--name-only", "--no-renames", "-z", since, "--"], top)
    if diff is None:
        return None
    untracked = _git(["ls-files", "--others", "--exclude-standard", "-z"], top) or b""
    names = [n for n in (diff + b"\0" + untracked).decode().split("\0") if n]
    seen: dict[Path, None] = {}
    for name in names:
        path = top / name
        # A deleted file counts as changed (#507): every suite that
        # depended on it can no longer build.
        if is_watched(path) and (path.is_file() or not path.exists()):
            seen.setdefault(path, None)
    return list(seen)


def _head_blob(top: Path, path: Path, ref: str) -> bytes | None:
    try:
        rel = path.relative_to(top).as_posix()
    except ValueError:
        return None
    return _git(["show", f"{ref}:{rel}"], top)


def rebase_paths(paths: list[str], root: Path, dest: Path) -> list[str]:
    """*paths* (copybook folders or a config file, absolute or relative to
    *root*, where the suite runs) moved from *root* to the baseline copy
    under *dest*, so the baseline run reads HEAD's copybooks, not the
    edited ones (#82). A path outside *root* (a shared copybook library)
    is kept as it is: the change cannot have edited it."""
    root = _resolve(root)
    moved = []
    for text in paths:
        path = _resolve(root / text)
        try:
            moved.append(str(dest / path.relative_to(root)))
        except ValueError:
            moved.append(str(path))
    return moved


def baseline_tree(
    deps: SuiteDeps, layout: ProjectLayout, dest: Path, ref: str = "HEAD"
) -> tuple[Path, Path] | None:
    """Write the suite's files as `ref` has them under `dest`, keeping
    their paths relative to the project root, plus the root's config
    files. Returns the (cut, program) paths inside `dest`, or None when
    the project is not in git or a dependency lies outside the root
    (no faithful baseline can be built)."""
    root = _resolve(layout.root)
    top = git_toplevel(root)
    if top is None:
        return None
    for name in _CONFIG_FILE_NAMES:
        source = root / name
        if source.is_file():
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    for path in deps.files:
        try:
            rel = path.relative_to(root)
        except ValueError:
            return None
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        blob = _head_blob(top, path, ref)
        if blob is not None:
            target.write_bytes(blob)
        elif path.is_file():
            shutil.copyfile(path, target)
    for program in (deps.program, *real_program_paths(deps.cut)):
        _add_revision_copybooks(program, deps.copybook_paths, root, top, dest, ref)
    return (
        dest / _resolve(deps.cut).relative_to(root),
        dest / _resolve(deps.program).relative_to(root),
    )


def _materialize_missing_members(
    listings: list[dict[str, list[str]]],
    missing: set[str],
    dest: Path,
    root_in_top: Path,
    top: Path,
    ref: str,
) -> bool:
    """Write any missing revision copybook members into *dest*; return True if any added."""
    added = False
    for members in listings:
        for member in missing:
            for rel in members.get(member, ()):
                target = dest / Path(rel).relative_to(root_in_top)
                if target.exists():
                    continue
                blob = _git(["show", f"{ref}:{rel}"], top)
                if blob is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
                added = True
    return added


def _add_revision_copybooks(
    program: Path,
    copybook_paths: Sequence[str],
    root: Path,
    top: Path,
    dest: Path,
    ref: str,
) -> None:
    """Copy into *dest* each copybook the revision's copy of *program*
    COPYs, directly or nested, that the dependency set (worked out from the
    work tree) left out: a COPY the edit dropped or renamed, a copybook it
    deleted, a nested COPY an edited copybook no longer has (#197). Members
    are looked up, by name, in the copybook folders inside the root as the
    revision has them; one the revision lacks too stays missing."""
    try:
        rel_program = _resolve(program).relative_to(root)
    except ValueError:
        return
    copy = dest / rel_program
    if not copy.is_file():
        return
    folders = [
        folder
        for text in effective_copybook_paths(program, list(copybook_paths))
        if (folder := _resolve(root / text)).is_relative_to(root)
    ]
    if not folders:
        return
    search = rebase_paths([str(f) for f in folders], root, dest)
    listings = [_revision_members(top, folder, ref) for folder in folders]
    root_in_top = root.relative_to(top)
    while True:
        _found, _note, missing = _copybooks_and_missing(copy, search)
        if not _materialize_missing_members(
            listings, missing, dest, root_in_top, top, ref
        ):
            return


def _revision_members(top: Path, folder: Path, ref: str) -> dict[str, list[str]]:
    """The watched files directly in *folder* as *ref* has them, by member
    name (upper-cased stem), as paths relative to the git top level."""
    rel = folder.relative_to(top).as_posix()
    out = _git(["ls-tree", "--name-only", "-z", ref, "--", f"{rel}/"], top)
    members: dict[str, list[str]] = {}
    for name in (out or b"").decode().split("\0"):
        if name and is_watched(name):
            members.setdefault(Path(name).stem.upper(), []).append(name)
    return members


def resolved_copybook_paths(
    cli_value: list[str] | None, config: MockConfig | None
) -> list[str]:
    """The explicit `--copybook-path` list, else the config's."""
    if cli_value:
        return list(cli_value)
    if config is None:
        return []
    return list(config.copybook_path)
