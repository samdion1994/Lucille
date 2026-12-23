"""Project-level configuration: the ``[mock]`` table of ``lucille.toml``.

One file per project (:mod:`lucille.core.config`): the nearest ``lucille.toml``, or a
``pyproject.toml`` with ``[tool.lucille]``, at or above the start directory.
Two of its tables matter here:

1. **``[cobol.project]``** -- the settings every lucille tool shares
   (copybook paths, seed), read and validated by `lucille.cobol.config`.
2. **``[mock]``** -- the settings only ``lu mock`` understands. They
   override ``[cobol.project]`` key by key, so a project can share a seed
   and still pin a different one for test generation.

Every recognized key is optional; precedence at the call site is always
explicit CLI flag > config file > built-in default. This module never
overrides a flag the user actually passed.

``mockymock.toml``, ``[tool.mockymock]`` and ``cobol.yml``'s ``mockymock:``
section are no longer read: ``lu config migrate`` moves them into
``[mock]``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import config as shared_config
from lucille.core.config import ConfigError as ConfigError
from lucille.core.config import resolve as resolve
from lucille.core.paths import is_within_directory
from lucille.mock.project.ai_mode import CONFIG_KEY as _AI_MODE_KEY
from lucille.mock.project.ai_mode import MODES as _AI_MODES
from lucille.mock.runtime.dialect import DialectConfig

_STRING_LIST_KEY = "copybook_path"
_INT_KEYS = ("seed",)
_STRING_KEYS = ("test_root", "source_root", _AI_MODE_KEY)
# Member-name aliasing (project/copybook_aliases.py): a table of member name ->
# file, and the extensions a differently-cased file may carry.
_ALIASES_KEY = "copybook_aliases"
_EXTENSIONS_KEY = "copybook_extensions"
# CALL names `generate` answers as DL/I calls (USING function, PCB, ...) on
# top of CBLTDLI/CEETDLI: a site's own wrappers around the DL/I interface.
_IMS_CALLS_KEY = "ims_call_names"
_DIALECT_KEY = "dialect"
_PROFILES_KEY = "profiles"
# A COBOL text-name: letters, digits, hyphens, and the national characters a
# PDS member name allows. Never a path, so an alias cannot name a member
# like `../x`.
_MEMBER_NAME = re.compile(r"[A-Za-z0-9@#$][A-Za-z0-9@#$_-]*")
# Only HOME / USERPROFILE are expanded in config paths so a config file can
# never interpolate arbitrary secrets (e.g. $RUNNER_TOKEN) into paths or
# ConfigError diagnostics.
_HOME_VAR_RE = re.compile(
    r"\$\{(HOME|USERPROFILE)\}|\$(HOME|USERPROFILE)(?![A-Za-z0-9_])"
)
# Every key a config file may carry. Anything else is rejected rather
# than ignored: a typo'd `copybook-path` (hyphen) or a `timeout` key
# (deliberately not config-overridable -- see `_apply_config_to_args` in
# cli/_common.py) that quietly did nothing would be a config the user
# believes is in effect and isn't.
_KNOWN_KEYS = frozenset(
    {
        _STRING_LIST_KEY,
        *_INT_KEYS,
        *_STRING_KEYS,
        _ALIASES_KEY,
        _EXTENSIONS_KEY,
        _IMS_CALLS_KEY,
        _DIALECT_KEY,
        _PROFILES_KEY,
    }
)


@dataclass(frozen=True)
class MockProfile:
    """One named reusable mock profile under ``[mock.profiles.<name>]``."""

    name: str
    mocks: tuple[str, ...] = ()
    cut_path: Path | None = None
    description: str = ""


@dataclass(frozen=True)
class MockConfig:
    # The file that had the last word. When both a universal and a
    # tool-specific file are in play this is the tool-specific one, since
    # that is where `skills mode --set` would write.
    source: Path | None = None
    copybook_path: tuple[str, ...] = field(default_factory=tuple)
    seed: int | None = None
    # How much the packaged AI assistant checks in while it builds a
    # suite (src/lucille/mock/project/ai_mode.py). None means "no ai_mode key
    # anywhere", which is distinct from the default mode being written
    # out explicitly -- `lu mock skills mode` reports the provenance,
    # so the two must stay distinguishable.
    ai_mode: str | None = None
    # Relative to the config file that declared it (like copybook_path),
    # so `lu mock run` from a subdirectory still finds the same suites
    # as from the project root. "." with no config file means cwd.
    test_root: str = "."
    # Where the programs live, for mirroring tests/ (project/discovery.py).
    # Absolute once read, like test_root; None means the project root.
    source_root: str | None = None
    # Every file that contributed (today only ever the one lucille.toml);
    # `doctor` reports them.
    sources: tuple[Path, ...] = field(default_factory=tuple)
    # The file whose `[mock]` table set `ai_mode`, None when none did.
    ai_mode_source: Path | None = None
    # Member name (upper case) -> absolute file, relative entries resolved
    # against the config file that declared them, like copybook_path.
    copybook_aliases: dict[str, str] = field(default_factory=dict)
    # None means "not configured": copybook_aliases.DEFAULT_COPYBOOK_EXTENSIONS.
    # An empty tuple turns the automatic matching off.
    copybook_extensions: tuple[str, ...] | None = None
    # Upper-cased program names `generate` treats like CBLTDLI/CEETDLI.
    ims_call_names: tuple[str, ...] = field(default_factory=tuple)
    # `[wrappers.NAME] wraps = "dli"` with its own argument order: NAME ->
    # (function, PCB, I/O area, first SSA) positions and fixed function.
    dli_orders: dict[
        str, tuple[int | None, int | None, int | None, int | None, str | None]
    ] = field(default_factory=dict)
    # Shop compiler parity options from `[mock.dialect]`.
    dialect: DialectConfig | None = None
    # Reusable opt-in mock profiles from `[mock.profiles.<name>]`.
    profiles: dict[str, MockProfile] = field(default_factory=dict)


def _expand_home_vars(entry: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        value = os.environ.get(name)
        return value if value is not None else match.group(0)

    return _HOME_VAR_RE.sub(_replace, entry)


def _expanded(entry: str) -> Path:
    """`entry` with `~` and `$HOME` / `${HOME}` (and `USERPROFILE`) expanded.
    Arbitrary environment variables are intentionally not expanded so untrusted
    config files cannot exfiltrate secrets through error messages or staging."""
    return Path(_expand_home_vars(os.path.expanduser(entry)))


def _normalize_copybook_path(value: object, source: Path) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            f"lu mock: {source}: 'copybook_path' must be a string or a list of strings"
        )
    base = source.parent
    resolved = []
    for entry in value:
        entry_path = _expanded(entry)
        resolved.append(
            str(entry_path if entry_path.is_absolute() else base / entry_path)
        )
    return tuple(resolved)


def _normalize_copybook_aliases(
    value: object, source: Path, allowed_roots: tuple[Path, ...] = ()
) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(
            f"lu mock: {source}: '{_ALIASES_KEY}' must be a table of member name = file"
        )
    roots = (source.parent, *allowed_roots)
    aliases: dict[str, str] = {}
    for member, file_name in value.items():
        if not isinstance(member, str) or not _MEMBER_NAME.fullmatch(member):
            raise ConfigError(
                f"lu mock: {source}: '{_ALIASES_KEY}' key {member!r} is not "
                f"a copybook member name"
            )
        if not isinstance(file_name, str):
            raise ConfigError(
                f"lu mock: {source}: '{_ALIASES_KEY}.{member}' must be a "
                f"file path string"
            )
        path = _expanded(file_name)
        if not path.is_absolute():
            path = source.parent / path
        if not any(is_within_directory(path, root) for root in roots):
            raise ConfigError(
                f"lu mock: {source}: '{_ALIASES_KEY}.{member}' path "
                f"{file_name!r} escapes project directory"
            )
        if not path.is_file():
            raise ConfigError(
                f"lu mock: {source}: '{_ALIASES_KEY}.{member}' names "
                f"{file_name!r}, which is not a file"
            )
        aliases[member.upper()] = str(path)
    return aliases


def _normalize_copybook_extensions(value: object, source: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            f"lu mock: {source}: '{_EXTENSIONS_KEY}' must be a list of strings"
        )
    extensions = []
    for ext in value:
        if ext and not ext.startswith("."):
            ext = f".{ext}"
        if "/" in ext or "\\" in ext:
            raise ConfigError(
                f"lu mock: {source}: '{_EXTENSIONS_KEY}' entry {ext!r} is "
                f"not a file extension"
            )
        extensions.append(ext)
    return tuple(extensions)


def _normalize_ims_call_names(value: object, source: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            f"lu mock: {source}: '{_IMS_CALLS_KEY}' must be a list of strings"
        )
    for name in value:
        if not _MEMBER_NAME.fullmatch(name):
            raise ConfigError(
                f"lu mock: {source}: '{_IMS_CALLS_KEY}' entry {name!r} is "
                f"not a program name"
            )
    return tuple(name.upper() for name in value)


def _normalize_dialect(value: object, source: Path) -> DialectConfig:
    if not isinstance(value, dict):
        raise ConfigError(f"lu mock: {source}: '{_DIALECT_KEY}' must be a table")
    try:
        return DialectConfig.from_mapping(value)
    except ValueError as exc:
        raise ConfigError(f"lu mock: {source}: {exc}") from exc


def _normalize_one_profile(name: str, entry: object, source: Path) -> MockProfile:
    if not isinstance(entry, dict):
        raise ConfigError(
            f"lu mock: {source}: '{_PROFILES_KEY}.{name}' must be a table"
        )
    allowed = {"mocks", "cut", "description"}
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise ConfigError(
            f"lu mock: {source}: '{_PROFILES_KEY}.{name}' has unknown key(s) "
            f"{', '.join(unknown)}"
        )
    raw_mocks = entry.get("mocks", [])
    if not isinstance(raw_mocks, list) or not all(
        isinstance(m, str) for m in raw_mocks
    ):
        raise ConfigError(
            f"lu mock: {source}: '{_PROFILES_KEY}.{name}.mocks' must be a list of strings"
        )
    cut_path: Path | None = None
    if "cut" in entry:
        raw_cut = entry["cut"]
        if not isinstance(raw_cut, str) or not raw_cut.strip():
            raise ConfigError(
                f"lu mock: {source}: '{_PROFILES_KEY}.{name}.cut' must be a file path"
            )
        candidate = _expanded(raw_cut)
        cut_path = candidate if candidate.is_absolute() else source.parent / candidate
    desc = entry.get("description", "")
    if not isinstance(desc, str):
        raise ConfigError(
            f"lu mock: {source}: '{_PROFILES_KEY}.{name}.description' must be a string"
        )
    return MockProfile(
        name=name,
        mocks=tuple(raw_mocks),
        cut_path=cut_path,
        description=desc,
    )


def _normalize_profiles(value: object, source: Path) -> dict[str, MockProfile]:
    if not isinstance(value, dict):
        raise ConfigError(
            f"lu mock: {source}: '{_PROFILES_KEY}' must be a table of named profiles"
        )
    out: dict[str, MockProfile] = {}
    for name, entry in value.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(
                f"lu mock: {source}: '{_PROFILES_KEY}' names must be non-empty strings"
            )
        out[name.strip()] = _normalize_one_profile(name.strip(), entry, source)
    return out


def _extract_tables(data: dict[str, Any], source: Path, values: dict[str, Any]) -> None:
    if _DIALECT_KEY in data:
        values["dialect"] = _normalize_dialect(data[_DIALECT_KEY], source)
    if _PROFILES_KEY in data:
        values["profiles"] = _normalize_profiles(data[_PROFILES_KEY], source)


def _check_key_types(data: dict[str, Any], source: Path) -> None:
    """Validate config key names and scalar int/string types."""
    unknown = sorted(set(data) - _KNOWN_KEYS)
    if unknown:
        raise ConfigError(
            f"lu mock: {source}: unknown key(s) {', '.join(unknown)} "
            f"(recognized: {', '.join(sorted(_KNOWN_KEYS))})"
        )
    for key in _INT_KEYS:
        # bool is an int subclass; `seed = true` is a mistake, not seed 1.
        if key in data and (
            isinstance(data[key], bool) or not isinstance(data[key], int)
        ):
            raise ConfigError(f"lu mock: {source}: '{key}' must be an integer")
    for key in _STRING_KEYS:
        if key in data and not isinstance(data[key], str):
            raise ConfigError(f"lu mock: {source}: '{key}' must be a string")


def _resolve_config_root(raw: str, source: Path) -> str:
    """Expand and resolve a relative root setting against *source*'s directory."""
    resolved = _expanded(raw)
    if not resolved.is_absolute():
        resolved = source.parent / resolved
    return str(resolved)


def _normalize_ai_mode(ai_mode: str, source: Path) -> str:
    if ai_mode not in _AI_MODES:
        raise ConfigError(
            f"lu mock: {source}: '{_AI_MODE_KEY}' must be one of "
            f"{', '.join(_AI_MODES)} (got {ai_mode!r})"
        )
    return ai_mode


def _validated_values(
    data: dict[str, Any],
    source: Path,
    extra_copybook_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Validate one config table and return only the keys it actually sets.

    Returning present-keys-only (rather than a fully defaulted config) is
    what lets the two layers merge without a defaulted key in the
    tool-specific file silently erasing a real value from the universal one.
    """
    _check_key_types(data, source)

    values: dict[str, Any] = {}
    if _STRING_LIST_KEY in data:
        values["copybook_path"] = _normalize_copybook_path(
            data[_STRING_LIST_KEY], source
        )
    if "seed" in data:
        values["seed"] = data["seed"]
    if _ALIASES_KEY in data:
        allowed_roots = tuple(
            Path(p) for p in (*extra_copybook_paths, *values.get("copybook_path", ()))
        )
        values["copybook_aliases"] = _normalize_copybook_aliases(
            data[_ALIASES_KEY], source, allowed_roots
        )
    if _EXTENSIONS_KEY in data:
        values["copybook_extensions"] = _normalize_copybook_extensions(
            data[_EXTENSIONS_KEY], source
        )
    if _IMS_CALLS_KEY in data:
        values["ims_call_names"] = _normalize_ims_call_names(
            data[_IMS_CALLS_KEY], source
        )
    if _AI_MODE_KEY in data:
        values["ai_mode"] = _normalize_ai_mode(data[_AI_MODE_KEY], source)
    if "test_root" in data:
        values["test_root"] = _resolve_config_root(data["test_root"], source)
    if "source_root" in data:
        values["source_root"] = _resolve_config_root(data["source_root"], source)
    _extract_tables(data, source, values)
    return values


# -- loading -------------------------------------------------------------------


def _cobol_values(path: Path) -> dict[str, Any]:
    """The shared settings of ``[cobol.project]``, through lucille.cobol's
    reader so the two never disagree on its schema."""
    from lucille.cobol.api import ConfigError as ParserConfigError
    from lucille.cobol.api import load_project_config

    try:
        project = load_project_config(path=path)
    except ParserConfigError as exc:
        raise ConfigError(f"lu mock: {exc}") from exc
    values: dict[str, Any] = {}
    if project.copybook_path:
        values["copybook_path"] = tuple(project.copybook_path)
    if project.seed is not None:
        values["seed"] = project.seed
    return values


# -- the command line's choice -------------------------------------------------

# Set for the length of one command by `--config FILE` / `--no-config`: a
# (file, disabled) pair every `load_config()` call honours, so the commands
# that load the config again deep inside (doctor, skills, report) read the
# same file the command line named. None means "search as usual".
_SELECTED: ContextVar[tuple[Path | None, bool] | None] = ContextVar(
    "lucille_mock_config", default=None
)


@contextmanager
def selected_config(path: Path | None, *, disabled: bool = False) -> Iterator[None]:
    """Within the block, `load_config()` reads *path* (or, *disabled*, no
    file at all) instead of searching. Neither given: the block inherits
    the enclosing choice, so a command run in-process by another
    (`app run` -> `run`) keeps the outer command line's file."""
    if path is None and not disabled:
        yield
        return
    token = _SELECTED.set((path, disabled))
    try:
        yield
    finally:
        _SELECTED.reset(token)


def config_argv() -> list[str]:
    """The `--config` / `--no-config` words that pass the current choice
    on to a `lu mock` child process (empty when nothing was chosen).

    The path is absolute: a child may run in another working directory
    (#73)."""
    selected = _SELECTED.get()
    if selected is None:
        return []
    path, disabled = selected
    if disabled or path is None:
        return ["--no-config"] if disabled else []
    return ["--config", str(path.resolve())]


def _find_project_file(start_dir: Path | None) -> shared_config.ProjectFile | None:
    selected = _SELECTED.get()
    if selected is None:
        return shared_config.load_config(start_dir or Path.cwd())
    path, disabled = selected
    if disabled or path is None:
        return None
    return shared_config.read_config(path)


def _dli_wrappers(found: shared_config.ProjectFile) -> tuple[str, ...]:
    """The ``[wrappers.NAME] wraps = "dli"`` programs that take CBLTDLI's
    arguments in its order (no ``*_arg``, ``function`` or ``segments``
    key): ``lu mock`` mocks a CALL to one as a DL/I call, as
    ``[mock] ims_call_names`` does. A wrapper with its own argument order
    is left to ``ims_call_names`` alone (the mock reads CBLTDLI's order)."""
    from lucille.core.wrappers import wrappers_from

    try:
        wrappers = wrappers_from(found)
    except shared_config.ConfigError as exc:
        raise ConfigError(f"lu mock: {exc}") from exc
    return tuple(
        name
        for name, w in wrappers.items()
        if w.function is None
        and not w.segments
        and (w.function_arg, w.pcb_arg, w.io_area_arg, w.ssa_arg)
        # CBLTDLI's order; a call with no SSA (GU/GN with no qualification)
        # names the first three alone
        in ((None,) * 4, (1, 2, 3, 4), (1, 2, 3, None))
    )


def _dli_orders(
    found: shared_config.ProjectFile,
) -> dict[str, tuple[int | None, int | None, int | None, int | None, str | None]]:
    """The DL/I wrappers `_dli_wrappers` leaves out (their own argument
    order or a fixed function), each as (function, PCB, I/O area, first
    SSA) argument positions and its fixed function: `lu mock generate`
    reads their calls through these. One that names neither its function
    nor its PCB stays a plain CALL."""
    from lucille.core.wrappers import wrappers_from

    plain = set(_dli_wrappers(found))
    orders: dict[
        str, tuple[int | None, int | None, int | None, int | None, str | None]
    ] = {}
    for name, w in wrappers_from(found).items():
        if name in plain or w.pcb_arg is None:
            continue
        if w.function_arg is None and w.function is None:
            continue
        orders[name.upper()] = (
            w.function_arg,
            w.pcb_arg,
            w.io_area_arg,
            w.ssa_arg,
            w.function,
        )
    return orders


def load_config(start_dir: Path | None = None) -> MockConfig:
    """Search `start_dir` (default: cwd) and its parents for ``lucille.toml``,
    or read the file `--config` named (none at all after `--no-config`).

    Returns an all-default `MockConfig` (source=None) when there is no
    config file anywhere in the walk -- the common case and not an error.
    """
    try:
        found = _find_project_file(start_dir)
        mock = None if found is None else found.table("mock")
    except shared_config.ConfigError as exc:
        raise ConfigError(f"lu mock: {exc}") from exc
    if found is None:
        return MockConfig()
    values = _cobol_values(found.path)
    mock_values = _validated_values(
        mock or {}, found.path, extra_copybook_paths=values.get("copybook_path", ())
    )
    values.update(mock_values)
    wrapped = _dli_wrappers(found)
    values["dli_orders"] = _dli_orders(found)
    if wrapped:
        known = tuple(values.get("ims_call_names", ()))
        values["ims_call_names"] = known + tuple(n for n in wrapped if n not in known)
    if "ai_mode" in mock_values:
        values["ai_mode_source"] = found.path
    return MockConfig(source=found.path, sources=(found.path,), **values)


def resolve_copybook_paths(
    cli_value: list[str] | None, config: MockConfig
) -> list[str]:
    """`--copybook-path` is `action="append"` (default `[]`), so an
    explicit flag list always wins outright (it is not merged with the
    config's list -- the user asked for exactly these directories). With no
    flag at all, the config's list is used, in the order it was written."""
    if cli_value:
        return list(cli_value)
    return list(config.copybook_path)
