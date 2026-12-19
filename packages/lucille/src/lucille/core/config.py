"""The one project config file: ``lucille.toml``.

Every language reads its own table of the same file::

    [cobol.project]          # was cobol.yml's project: section
    copybook_path = ["copybooks"]

    [cobol.lint]             # was cobol.yml's lint: section
    fail_on = "error"

    [jcl.lint]               # was pyproject's [tool.jcl-parser.lint]
    select = ["JCL0*"]

    [mock]                   # was mockymock.toml (and cobol.yml's mockymock:)
    seed = 42

A ``pyproject.toml`` with a ``[tool.lucille]`` table is the alternative: the
same tables, one level down (``[tool.lucille.cobol.project]``). Discovery walks
up from the start directory the way ``git`` looks for ``.git``; in each
directory ``lucille.toml`` beats a ``pyproject.toml``, and the first directory
with either wins. Finding nothing is the ordinary case.

The old files (``cobol.yml``, ``cobol.yaml``, ``mockymock.toml`` and the
``[tool.jcl-parser]`` / ``[tool.mockymock]`` tables) are not read. ``lucille
config migrate`` writes their settings into a ``lucille.toml``
(:func:`migrate`), and :func:`legacy_config_hint` names any that would be
silently skipped.

:func:`resolve` is the precedence every setting follows: the command line,
then the config file, then the built-in default.

This module sits below every language and imports none of them. It was
``lucille.config``, which still re-exports it.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from lucille.core.source_io import decode_source

__all__ = [
    "CONFIG_FILE",
    "LEGACY_FILES",
    "ConfigError",
    "ProjectFile",
    "dump_toml",
    "find_config",
    "legacy_config_hint",
    "load_config",
    "migrate",
    "migrate_command",
    "read_config",
    "resolve",
]

_T = TypeVar("_T")

CONFIG_FILE = "lucille.toml"

#: The files ``lu config migrate`` reads; none is read at run time.
LEGACY_FILES: tuple[str, ...] = ("cobol.yml", "cobol.yaml", "mockymock.toml")

# A config file could sit at the root of a deeply nested checkout; this bounds
# the walk so a detached or networked filesystem cannot turn "no config file"
# into an unbounded stat loop.
_MAX_WALK_LEVELS = 32


class ConfigError(Exception):
    """A config file exists but could not be read, or has a bad shape."""


@dataclass(frozen=True)
class ProjectFile:
    """A found config: the file, and its lucille tables (``[tool.lucille]``'s
    contents for a ``pyproject.toml``)."""

    path: Path
    data: dict[str, Any]

    def table(self, *keys: str) -> dict[str, Any] | None:
        """The table at ``keys`` (``table("jcl", "lint")``), or ``None`` when
        it is absent. A key that holds something other than a table is a
        :class:`ConfigError` naming the file."""
        node: Any = self.data
        for depth, key in enumerate(keys):
            if not isinstance(node, Mapping) or key not in node:
                return None
            node = node[key]
            if not isinstance(node, Mapping):
                dotted = ".".join(keys[: depth + 1])
                raise ConfigError(
                    f"{self.path}: [{self._prefix}{dotted}] must be a table"
                )
        return dict(node)

    @property
    def _prefix(self) -> str:
        return "tool.lucille." if self.path.name == "pyproject.toml" else ""


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror or exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: not valid TOML: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: not UTF-8: {exc}") from exc


def read_config(path: Path) -> ProjectFile:
    """Read *path*, a ``lucille.toml`` or a ``pyproject.toml``. A pyproject
    without ``[tool.lucille]`` reads as an empty config."""
    data = _read_toml(path)
    if path.name != "pyproject.toml":
        return ProjectFile(path, data)
    tool = data.get("tool")
    lucille = tool.get("lucille", {}) if isinstance(tool, Mapping) else {}
    if not isinstance(lucille, Mapping):
        raise ConfigError(f"{path}: [tool.lucille] must be a table")
    return ProjectFile(path, dict(lucille))


#: A line that opens the ``[tool.lucille]`` table, or a ``[tool.lucille.x]`` /
#: ``[[tool.lucille.x]]`` one, spaces and quotes allowed: ``[ tool . "lucille" ]``.
_LUCILLE_HEADER = re.compile(
    r"""^\s*\[\[?\s*["']?tool["']?\s*\.\s*["']?lucille["']?\s*[\].]""", re.M
)
#: A ``tool.lucille...`` dotted key, or an inline ``tool = { lucille = ... }``.
_LUCILLE_KEY = re.compile(
    r"""^\s*["']?tool["']?\s*(\.\s*["']?lucille["']?\s*[.=]|=\s*\{.*\blucille\b)""",
    re.M,
)
#: A table header, and a ``lucille`` key (under ``[tool]``, see below).
_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]*?)\s*\]")
_BARE_LUCILLE_KEY = re.compile(r"""^\s*["']?lucille["']?\s*[.=]""")


#: TOML tokens needed to strip multiline string bodies without letting quotes
#: inside single-line strings or ``#`` comments open a multiline string.
_TOML_TOKEN = re.compile(
    r"""
      (?P<ml_basic>"{3}(?:\\.?|(?!\"{3})[^\\])*(?:"{3,5}|\Z))
    | (?P<ml_lit>'{3}(?:(?!'{3}).)*(?:'{3,5}|\Z))
    | "(?:\\[^\n]?|[^"\\\n])*(?:"|(?=\n|\Z))
    | '[^'\n]*(?:'|(?=\n|\Z))
    | \#[^\n]*
    """,
    re.S | re.X,
)


def _strip_multiline_strings(text: str) -> str:
    """Replace TOML multiline string bodies (``\"\"\"...\"\"\"`` and ``'''...'''``)
    with empty strings so headers or keys quoted inside them are ignored."""
    return _TOML_TOKEN.sub(
        lambda m: (
            '""'
            if m.group("ml_basic") is not None
            else ("''" if m.group("ml_lit") is not None else m.group(0))
        ),
        text,
    )


def _meant_as_lucille(text: str) -> bool:
    """Whether the (unparseable) pyproject *text* holds a ``[tool.lucille]``
    table in any form TOML allows: a header, a dotted key, an inline table,
    or a ``lucille`` key under ``[tool]``. A comment or a string value naming
    it, or ``[tool.lucille-x]``, does not count."""
    cleaned = _strip_multiline_strings(text)
    if _LUCILLE_HEADER.search(cleaned) or _LUCILLE_KEY.search(cleaned):
        return True
    table = ""
    for line in cleaned.split("\n"):
        header = _HEADER.match(line)
        if header:
            table = re.sub(r"""[\s"']""", "", header.group(1))
        elif table == "tool" and _BARE_LUCILLE_KEY.match(line):
            return True
    return False


def _has_lucille_table(pyproject: Path) -> bool:
    """Whether *pyproject* is a lu config. One that cannot be parsed is
    walked past unless its text holds the table (:func:`_meant_as_lucille`):
    someone else's broken project file above the checkout must not fail
    every command (#375). One that cannot be read at all still fails: it may
    be the project's own config."""
    try:
        raw = pyproject.read_bytes()
    except OSError as exc:
        raise ConfigError(f"{pyproject}: {exc.strerror or exc}") from exc
    try:
        tool = _read_toml(pyproject).get("tool")
    except ConfigError:
        if _meant_as_lucille(decode_source(raw)):
            raise
        return False
    return isinstance(tool, Mapping) and "lucille" in tool


def _walk(start_dir: Path | None) -> list[Path]:
    base = start_dir or Path.cwd()
    try:
        directory = base.resolve()
    except (OSError, RuntimeError):
        # Python 3.11 / 3.12 raise RuntimeError for a symlink loop (3.13
        # returns the path): walk from the absolute spelling instead.
        directory = Path(os.path.abspath(base))
    dirs = []
    for _ in range(_MAX_WALK_LEVELS):
        dirs.append(directory)
        if directory.parent == directory:
            break
        directory = directory.parent
    return dirs


def find_config(start_dir: Path | None = None) -> Path | None:
    """The nearest ``lucille.toml``, or ``pyproject.toml`` with ``[tool.lucille]``,
    at or above *start_dir* (default: the current directory)."""
    for directory in _walk(start_dir):
        candidate = directory / CONFIG_FILE
        if candidate.is_file():
            return candidate
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file() and _has_lucille_table(pyproject):
            return pyproject
    return None


def load_config(start_dir: Path | None = None) -> ProjectFile | None:
    """The nearest config (see :func:`find_config`), read; ``None`` when there
    is none."""
    path = find_config(start_dir)
    return None if path is None else read_config(path)


def legacy_config_hint(start_dir: Path | None = None) -> str | None:
    """A one-line hint when an old config file sits at or above *start_dir*
    and no ``lucille.toml`` does, else ``None``: its settings are no longer
    read, and the user would otherwise not know."""
    if find_config(start_dir) is not None:
        return None
    for directory in _walk(start_dir):
        for name in LEGACY_FILES:
            if (directory / name).is_file():
                return (
                    f"{directory / name} is no longer read; run "
                    f"`lu config migrate` in {directory} to move its "
                    f"settings into {CONFIG_FILE}"
                )
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file():
            try:
                tool = _read_toml(pyproject).get("tool")
            except ConfigError:
                continue
            if isinstance(tool, Mapping) and (
                "jcl-parser" in tool or "mockymock" in tool
            ):
                return (
                    f"{pyproject}: [tool.jcl-parser] and [tool.mockymock] are "
                    f"no longer read; run `lu config migrate` in {directory}"
                )
    return None


def resolve(cli: _T | None, config: _T | None, default: _T) -> _T:
    """The value a setting takes: *cli* (the command line) unless it is
    ``None``, else *config* (the config file) unless it is ``None``, else
    *default*. A falsy value such as ``0`` or ``""`` still counts as given."""
    if cli is not None:
        return cli
    if config is not None:
        return config
    return default


# -- writing TOML -------------------------------------------------------------


def _key(name: str) -> str:
    # TOML bare keys are ASCII only: "é" passes str.isalnum() but must be
    # quoted (#75).
    bare = name and all(c.isascii() and (c.isalnum() or c in "-_") for c in name)
    return name if bare else _string(name)


def _string(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_value(v) for v in value if v is not None) + "]"
    if isinstance(value, Mapping):
        inner = ", ".join(
            f"{_key(str(k))} = {_value(v)}" for k, v in value.items() if v is not None
        )
        return "{" + inner + "}" if inner else "{}"
    raise ConfigError(f"cannot write {type(value).__name__} value {value!r} as TOML")


def dump_toml(data: Mapping[str, Any]) -> str:
    """*data* as TOML text: scalars and lists first, then each nested table
    under its own ``[dotted.header]``. Enough for config files: strings,
    numbers, booleans, lists and tables. TOML has no null, so a ``None``
    value (an empty key in YAML, meaning "use the default") is left out."""
    lines: list[str] = []

    def emit(table: Mapping[str, Any], path: tuple[str, ...]) -> None:
        scalars = [
            (k, v)
            for k, v in table.items()
            if v is not None and not isinstance(v, Mapping)
        ]
        tables = [(k, v) for k, v in table.items() if isinstance(v, Mapping)]
        if path and (scalars or not tables):
            if lines:
                lines.append("")
            lines.append("[" + ".".join(_key(p) for p in path) + "]")
        for k, v in scalars:
            lines.append(f"{_key(str(k))} = {_value(v)}")
        for k, v in tables:
            emit(v, (*path, str(k)))

    emit(data, ())
    return "\n".join(lines) + "\n"


# -- migrating the old files ----------------------------------------------------

#: Reads a ``cobol.yml`` into a plain mapping (default:
#: :func:`lucille.core._legacy_yaml.parse_yaml`).
YamlReader = Callable[[str, str], Any]


def _merge(into: dict[str, Any], key: str, table: Mapping[str, Any]) -> None:
    existing = into.setdefault(key, {})
    for k, v in table.items():
        if isinstance(v, Mapping) and isinstance(existing.get(k), dict):
            _merge(existing, k, v)
        else:
            existing[k] = v


def migrate(
    directory: Path, read_yaml: YamlReader | None = None
) -> tuple[dict[str, Any], list[Path]]:
    """The ``lucille.toml`` tables the old config files in *directory* amount to,
    and the files they came from (the same order they are read in).

    - ``cobol.yml`` (else ``cobol.yaml``) becomes ``[cobol]``; its
      ``mockymock:`` section becomes ``[mock]``.
    - ``[tool.jcl-parser]`` in ``pyproject.toml`` becomes ``[jcl]``.
    - ``[tool.mockymock]``, then ``mockymock.toml``, become ``[mock]``, key by
      key over what ``cobol.yml`` said (the old precedence).
    """
    out: dict[str, Any] = {}
    sources: list[Path] = []
    if read_yaml is None:
        from ._legacy_yaml import parse_yaml

        read_yaml = parse_yaml
    cobol_yml = _migrate_cobol_yml(directory, read_yaml, out)
    if cobol_yml is not None:
        sources.append(cobol_yml)
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file() and _migrate_pyproject(pyproject, out):
        sources.append(pyproject)
    mock_toml = directory / "mockymock.toml"
    if mock_toml.is_file():
        _merge(out, "mock", _read_toml(mock_toml))
        sources.append(mock_toml)
    return out, sources


def _migrate_cobol_yml(
    directory: Path, read_yaml: YamlReader, out: dict[str, Any]
) -> Path | None:
    """Merge ``cobol.yml`` (else ``cobol.yaml``) into *out*; the file read."""
    path = next(
        (
            directory / n
            for n in ("cobol.yml", "cobol.yaml")
            if (directory / n).is_file()
        ),
        None,
    )
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    document = read_yaml(text, str(path)) or {}
    if not isinstance(document, Mapping):
        raise ConfigError(f"{path}: the top level must be a mapping")
    cobol = _cobol_tables(dict(document), path)
    mock = cobol.pop("mockymock", None)
    if mock is not None and not isinstance(mock, Mapping):
        raise ConfigError(f"{path}: 'mockymock' must be a mapping")
    if cobol:
        _merge(out, "cobol", cobol)
    if mock:
        _merge(out, "mock", mock)
    return path


#: ``cobol.yml``'s flat keys that ``lucille.toml`` reads under
#: ``[cobol.project]``, with their new spelling: copied as written they made
#: a ``lucille.toml`` every ``lu cobol`` command rejected (unknown key).
_COBOL_PROJECT_KEYS = {
    "copybook_paths": "copybook_path",
    "copybook_path": "copybook_path",
    "callee_paths": "callee_path",
    "callee_path": "callee_path",
    "proc_paths": "proc_path",
    "proc_path": "proc_path",
    "source_format": "source_format",
    "debug_lines": "debug_lines",
    "dialect": "dialect",
    "error_recovery": "error_recovery",
    "seed": "seed",
    "extensions": "extensions",
    "define": "define",
    "abend_programs": "abend_programs",
}


def _cobol_tables(document: dict[str, Any], path: Path) -> dict[str, Any]:
    """*document* (a ``cobol.yml``) with its flat project keys moved under
    ``project``, in ``lucille.toml``'s spelling."""
    raw_project = document.get("project")
    if raw_project is not None and not isinstance(raw_project, Mapping):
        raise ConfigError(f"{path}: 'project' must be a mapping")
    project = dict(raw_project or {})
    out: dict[str, Any] = {}
    for key, value in document.items():
        new = _COBOL_PROJECT_KEYS.get(key)
        if new is not None:
            project.setdefault(new, value)
        elif key != "project":
            out[key] = value
    if project:
        out["project"] = project
    return out


def _migrate_pyproject(pyproject: Path, out: dict[str, Any]) -> bool:
    """Merge ``[tool.jcl-parser]`` and ``[tool.mockymock]`` into *out*;
    whether either was there."""
    tool = _read_toml(pyproject).get("tool")
    if not isinstance(tool, Mapping):
        return False
    found = False
    for old, new in (("jcl-parser", "jcl"), ("mockymock", "mock")):
        if isinstance(tool.get(old), Mapping):
            _merge(out, new, tool[old])
            found = True
    return found


def _write_migrated(target: Path, text: str, sources: list[Path]) -> int:
    """Write *text* to *target* unless it (or a symlink) already exists."""
    import sys

    if target.exists() or target.is_symlink():
        print(
            f"error: {target} already exists; merge by hand (--dry-run prints "
            f"what the old files amount to)",
            file=sys.stderr,
        )
        return 2
    try:
        target.write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"error: {target}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    print(f"wrote {target} from {', '.join(str(s) for s in sources)}")
    print("The old files are no longer read; delete them when you are done.")
    return 0


def migrate_command(
    argv: list[str],
    prog: str = "lu config migrate",
    *,
    read_yaml: YamlReader | None = None,
    read_errors: tuple[type[Exception], ...] | None = None,
) -> int:
    """``lu config migrate [DIRECTORY] [--dry-run]``: write the settings of
    *directory*'s old config files into ``lucille.toml``. *read_yaml* reads
    ``cobol.yml`` (default: the built-in reader) and *read_errors* are the
    errors it raises for a bad file (default: the built-in reader's when
    *read_yaml* is the default, none otherwise).
    Returns the exit code: 0 written (or printed), 2 nothing to migrate, a
    bad file or a ``lucille.toml`` already there."""
    import argparse
    import sys

    p = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Move the settings of cobol.yml, mockymock.toml and pyproject's "
            "[tool.jcl-parser] / [tool.mockymock] tables into lucille.toml. The "
            "old files are left in place; delete them once lucille.toml is right."
        ),
    )
    p.add_argument(
        "directory", nargs="?", default=".", help="Project directory (default: .)"
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the lucille.toml instead of writing it",
    )
    try:
        args = p.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    directory = Path(args.directory)
    target = directory / CONFIG_FILE
    if read_errors is None and read_yaml is None:
        from ._legacy_yaml import YamlError

        read_errors = (YamlError,)
    elif read_errors is None:
        read_errors = ()
    caught: tuple[type[Exception], ...] = (ConfigError, *read_errors)
    try:
        tables, sources = migrate(directory, read_yaml)
        text = dump_toml(tables) if tables else ""
    except caught as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not sources:
        print(f"error: no old config file in {directory}", file=sys.stderr)
        return 2
    header = "# Migrated by `lu config migrate` from: " + ", ".join(
        s.name for s in sources
    )
    text = f"{header}\n\n{text}" if text else header + "\n"
    if args.dry_run:
        print(text, end="")
        return 0
    return _write_migrated(target, text, sources)
