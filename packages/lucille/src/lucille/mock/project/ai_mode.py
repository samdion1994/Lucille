"""AI assistant modes: how much the packaged Claude Code skill checks in
with the developer while it builds a `.cut` suite.

The skill (`ai/skills/lucille-mock/`) prescribes *what* an
assistant does -- paragraph pass, then whole-program pass. This module
owns the orthogonal axis: *how closely the developer is watching while it
happens*. Three modes, from most to least developer involvement:
`hands-on` (propose, wait for a yes), `guided` (the default -- narrate
every step, stop at the checkpoints), `hands-off` (run the whole workflow
and report once at the end).

A mode changes how often the assistant stops to ask. It never changes
what the assistant is allowed to destroy: `ALWAYS_ASK` is the floor, and
it holds in `hands-off` exactly as it does in `hands-on`. See
design/mock/2026-09-16-ai-assistant-modes-design.md.

The mode lives in the project config file (`ai_mode` in the `[mock]` table
of `lucille.toml`, or `[tool.lucille.mock]` in `pyproject.toml`), so it is
per-repo and survives across sessions -- a team that wants the assistant
to check in on every change commits that, and every session honors it
without being told again. `lu mock skills mode` reads it back (and
`--set` writes it); `lu mock setup --check` reports it alongside the config
file it came from.

This module is stdlib-only and imports nothing from the rest of
lucille.mock at runtime -- `project/config.py` imports `MODES`/`DEFAULT_MODE`
from here to validate the key, so the dependency may not point the other
way.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core import atomic_write

if TYPE_CHECKING:  # pragma: no cover - typing only, see module docstring
    from lucille.mock.project.config import MockConfig

CONFIG_KEY = "ai_mode"

HANDS_ON = "hands-on"
GUIDED = "guided"
HANDS_OFF = "hands-off"

# Ordered most-supervised first; `lu mock skills mode` prints them in
# this order, so it reads as a dial rather than an unordered set.
MODES = (HANDS_ON, GUIDED, HANDS_OFF)

# `guided` is what the skill described before modes existed, so an
# existing project with no `ai_mode` key keeps exactly the behavior it
# had.
DEFAULT_MODE = GUIDED


@dataclass(frozen=True)
class ModeContract:
    """What one mode actually changes about the assistant's behavior.

    Four separate fields rather than one prose blob because each is
    consumed on its own: `summary` in `doctor`'s one-line detail and the
    mode list, the other three as the body of `lu mock skills mode`
    and of `reference/modes.md`'s table.
    """

    name: str
    summary: str
    narration: str
    decides: str
    asks: str

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "summary": self.summary,
            "narration": self.narration,
            "decides": self.decides,
            "asks": self.asks,
        }


CONTRACTS: dict[str, ModeContract] = {
    HANDS_ON: ModeContract(
        name=HANDS_ON,
        summary="propose first, wait for a yes before each change",
        narration=(
            "Before every command and every edit: say what it is, on which "
            "paragraph, and what you expect. Then wait. Read-only commands "
            "(analyze, fixtures, collect, lint, explain, doctor) may be run "
            "without asking -- they change nothing."
        ),
        decides=(
            "Nothing that writes a file or runs a program. Show the MOCK "
            "block, the EXPECT, the command line -- the developer applies "
            "or approves it."
        ),
        asks=(
            "Every .cut edit, every run, and the choice of which paragraph "
            "to take next."
        ),
    ),
    GUIDED: ModeContract(
        name=GUIDED,
        summary="narrate every step, stop at the checkpoints",
        narration=(
            "One sentence before each command, the result in plain language "
            "after it, then where things stand (n of m paragraphs green) at "
            "the end of each loop iteration."
        ),
        decides=(
            "Mock bodies, EXPECT/VERIFY lines, and which paragraph is next, "
            "within the paragraph pass -- announced, not asked."
        ),
        asks=(
            "Overwriting a .cut that has hand-written cases, choosing a "
            "--scenarios mode, moving from the paragraph pass to the "
            "whole-program pass, and parking a failing paragraph."
        ),
    ),
    HANDS_OFF: ModeContract(
        name=HANDS_OFF,
        summary="run the whole workflow, report once at the end",
        narration=(
            "One report at the end: every paragraph with its verdict, the "
            "decisions you took alone and why, what is parked, and what is "
            "still open. No running commentary -- nobody is reading it."
        ),
        decides=(
            "The whole loop end to end: scaffold, paragraph pass, "
            "whole-program pass, coverage and mutation. Pick the "
            "--scenarios mode from the program's own scenario_coverage and "
            "say which you picked and why."
        ),
        asks=(
            "Nothing but the floor below. A paragraph that will not go "
            "green gets parked in writing and the run continues -- do not "
            "stall waiting for an answer nobody is there to give."
        ),
    ),
}

# The floor. These hold in every mode, `hands-off` included: a mode says
# how often the assistant checks in, never what it may destroy or
# quietly decide. Each one is irreversible, outside the suite, or a
# judgement about the program rather than the test -- the three things a
# delegated run must not settle on its own.
ALWAYS_ASK = (
    "Editing the .cbl program under test. The suite is the deliverable; "
    "the program is the developer's.",
    "Overwriting a .cut containing cases you did not write this session -- "
    "do not pass `generate --force` on the developer's behalf. Use "
    "`generate --fill <cut>` or `-o <new file>`.",
    "Turning a suspected program bug into a passing assertion. Report the "
    "expected and actual values and leave it open, in every mode -- "
    "hands-off means you do not stop, not that you guess.",
    "Anything outside the lu mock loop on the developer's behalf: git "
    "commits, pushes, deleting files, installing tooling.",
)


@dataclass(frozen=True)
class ResolvedMode:
    """The active mode plus where it came from -- the provenance matters
    as much as the value, since a mode set in a parent directory's
    config file is easy to be surprised by."""

    mode: str
    source: Path | None

    @property
    def contract(self) -> ModeContract:
        return CONTRACTS[self.mode]

    @property
    def origin(self) -> str:
        if self.source is None:
            return f"built-in default -- no {CONFIG_KEY} in any config file"
        return str(self.source)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "source": None if self.source is None else str(self.source),
            "origin": self.origin,
        }


class ModeError(Exception):
    """A mode value that isn't one of `MODES`, or a mode that cannot be
    written to the config file that's in effect. Same fail-closed
    posture as the rest of the CLI: named, actionable, never silently
    coerced to the default."""


def validate(mode: str) -> str:
    """Return `mode` unchanged if it is a known mode, else raise."""
    if mode not in CONTRACTS:
        raise ModeError(
            f"unknown AI mode {mode!r} (expected one of: {', '.join(MODES)})"
        )
    return mode


def resolve_mode(config: MockConfig | None) -> ResolvedMode:
    """The active mode for this project. `config=None` (no config loaded,
    or one that failed to parse) resolves to the built-in default rather
    than raising -- the caller that cares about a malformed config file
    reports that itself."""
    if config is None or config.ai_mode is None:
        return ResolvedMode(mode=DEFAULT_MODE, source=None)
    # The file that actually set `ai_mode`, not merely the last-loaded
    # one (see MockConfig.ai_mode_source); a config built by hand
    # without it falls back to `source` as before.
    source = getattr(config, "ai_mode_source", None) or config.source
    return ResolvedMode(mode=validate(config.ai_mode), source=source)


def _assignment_line(mode: str) -> str:
    return f'{CONFIG_KEY} = "{mode}"\n'


def _unquoted_key(text: str) -> str:
    """A TOML key with one level of matching quotes removed."""
    key = text.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
        return key[1:-1]
    return key


def _trailing_comment(value: str) -> str:
    """The ``# comment`` after a TOML value, quotes respected ("" if none)."""
    quote: str | None = None
    escaped = False
    for index, char in enumerate(value):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "#":
            return value[index:].rstrip("\r\n").rstrip()
    return ""


def _header(line: str) -> str | None:
    """The table name of a ``[name]`` header line, else None."""
    stripped = line.strip()
    if stripped.startswith("[") and not stripped.startswith("[["):
        return stripped.split("]", 1)[0][1:].strip()
    return None


def _find_mock_mode_slot(lines: list[str]) -> tuple[int | None, int | None]:
    """Locate ``ai_mode`` in ``[mock]``: return ``(existing_index, insert_at)``."""
    in_mock = False
    insert_at: int | None = None
    for index, line in enumerate(lines):
        header = _header(line)
        if header is not None:
            if in_mock:
                break
            in_mock = header == "mock"
            if in_mock:
                insert_at = index + 1
            continue
        if not in_mock:
            continue
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#"):
            insert_at = index + 1
        if "=" in stripped and _unquoted_key(stripped.split("=", 1)[0]) == CONFIG_KEY:
            return index, insert_at
    return None, insert_at


def _rewrite_config(path: Path, mode: str) -> None:
    """Replace ``ai_mode = ...`` in the ``[mock]`` table of a ``lucille.toml``,
    add it to the table, or append a ``[mock]`` table holding it.

    Line-based on purpose: it preserves comments, key order, and
    formatting, which a tomllib-read/round-trip-write cannot (tomllib is
    read-only, and lucille takes no TOML-writing dependency for one key).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ModeError(f"could not read {path}: {exc}") from exc
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    existing_index, insert_at = _find_mock_mode_slot(lines)
    if existing_index is not None:
        # TOML allows the key quoted ("ai_mode" / 'ai_mode'); keep the
        # line's trailing comment.
        stripped = lines[existing_index].lstrip()
        comment = _trailing_comment(stripped.split("=", 1)[1])
        new = _assignment_line(mode)
        if comment:
            new = new.rstrip("\n") + "  " + comment + "\n"
        lines[existing_index] = new
    elif insert_at is not None:
        lines.insert(insert_at, _assignment_line(mode))
    else:
        if lines:
            lines.append("\n")
        lines += ["[mock]\n", _assignment_line(mode)]
    try:
        atomic_write.write_text(path, "".join(lines))
    except OSError as exc:
        raise ModeError(f"could not write {path}: {exc}") from exc


def write_mode(
    mode: str, config: MockConfig | None, *, start_dir: Path | None = None
) -> Path:
    """Persist `mode` in the ``[mock]`` table and return the file written.

    Three cases: an existing ``lucille.toml`` is edited in place; no config
    file at all means a new ``lucille.toml`` in `start_dir` (default: cwd); a
    config that lives in a ``pyproject.toml`` is a **refusal**, not a silent
    redirect: a ``lucille.toml`` beside it would win and shadow the whole
    ``[tool.lucille]`` table. Naming the line to paste is the non-destructive
    answer.
    """
    validate(mode)
    source = None if config is None else config.source
    if source is not None and source.name == "pyproject.toml":
        raise ModeError(
            f"{source} configures lucille via [tool.lucille], and writing a "
            f"lucille.toml next to it would shadow that whole table. Add this "
            f"line to [tool.lucille.mock] in {source} instead:\n"
            f"    {_assignment_line(mode).rstrip()}"
        )
    if source is not None:
        _rewrite_config(source, mode)
        return source
    target = (start_dir or Path.cwd()) / "lucille.toml"
    if target.exists():
        # Only reachable when the file exists but load_config didn't
        # return it (an unreadable file, or a walk that started
        # elsewhere) -- edit it rather than clobbering it.
        _rewrite_config(target, mode)
        return target
    try:
        atomic_write.write_text(target, "[mock]\n" + _assignment_line(mode))
    except OSError as exc:
        raise ModeError(f"could not write {target}: {exc}") from exc
    return target


# Wrapped rather than emitted as one long line per field: this report is
# read in a terminal, and `doctor`'s one-line-per-check layout doesn't
# carry over to three sentences of contract text.
_WRAP_WIDTH = 76


def _wrap(text: str, label: str = "", indent: str = "  ") -> list[str]:
    prefix = f"{indent}{label}"
    return textwrap.wrap(
        text,
        width=_WRAP_WIDTH,
        initial_indent=prefix,
        subsequent_indent=" " * len(prefix),
    )


def format_mode_report(resolved: ResolvedMode) -> str:
    """The human-readable body of `lu mock skills mode`: the dial with
    the active notch marked, the active mode's contract in full, the
    floor, and how to change it. One screen -- an assistant reads this
    at the start of a session and a developer reads it to find out what
    they've delegated."""
    lines = [
        f"lu mock skills mode: {resolved.mode}  ({resolved.origin})",
        "",
    ]
    width = max(len(name) for name in MODES)
    for name in MODES:
        marker = "->" if name == resolved.mode else "  "
        lines.append(f"  {marker} {name:<{width}}  {CONTRACTS[name].summary}")
    contract = resolved.contract
    lines += [
        "",
        f"In {contract.name}:",
    ]
    lines += _wrap(contract.narration, "narrates: ")
    lines += _wrap(contract.decides, "decides:  ")
    lines += _wrap(contract.asks, "asks:     ")
    lines += ["", "Always asked, in every mode:"]
    for item in ALWAYS_ASK:
        lines += _wrap(item, "- ")
    lines += [
        "",
        f"Change it: lu mock skills mode --set <{'|'.join(MODES)}>",
        f'           (or {CONFIG_KEY} = "<mode>" in [mock] of lucille.toml, which is '
        f"what --set writes)",
    ]
    return "\n".join(lines)


def format_mode_json(resolved: ResolvedMode) -> dict[str, Any]:
    """`--json` for an assistant or the VS Code extension: the active
    mode *and* every mode's contract, so a caller can render the dial
    without hard-coding a copy of it that drifts."""
    return {
        "version": 1,
        **resolved.to_dict(),
        "default": DEFAULT_MODE,
        "config_key": CONFIG_KEY,
        "modes": [CONTRACTS[name].to_dict() for name in MODES],
        "always_ask": list(ALWAYS_ASK),
    }
