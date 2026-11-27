"""The two toolsets the benchmark arms work through.

``raw`` is the text-only toolkit every coding agent has: list the files,
read ranges, grep. ``lucille`` adds the ``lucille.workspace.agent`` tools,
called in process (no MCP server, no SDK) exactly as :mod:`lucille.mcp`
would: plain arguments in, the same envelope dict out, serialized compact
before it enters the conversation. Both arms keep the raw tools, so the
difference between them is only what lucille adds, never what it hides.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.workspace.agent import CobolTools, Workspace

#: Serialized payloads count as about 4 bytes to the tokenizer's token.
BYTES_PER_TOKEN = 4

READ_CAP = 400
READ_DEFAULT = 120
GREP_CAP = 200
LIST_CAP = 500
#: The lucille tools the equipped arm is offered, beyond the raw ones.
LUCILLE_TOOLS = (
    "program_brief",
    "callers_of",
    "dataset_users",
    "jobs_running",
    "record_layout",
    "explain_symbol",
    "read_procedure",
    "find_statements",
    "business_rules",
    "slice",
)


class ToolFailure(Exception):
    """A tool call an arm cannot serve (bad name, bad path, refusal)."""


class Toolset:
    """What one arm can call: ``specs`` on the wire, ``call`` in process."""

    root: Path
    specs: tuple[ToolSpec, ...]

    def call(self, name: str, args: dict[str, Any]) -> str:  # pragma: no cover
        raise NotImplementedError


def _object_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


def _str_schema(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


@dataclass(frozen=True)
class ToolSpec:
    """One tool on the wire: a name, a line about it, its JSON schema."""

    name: str
    description: str
    parameters: dict[str, Any]


RAW_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="list_files",
        description="List every file under the checkout root, relative paths.",
        parameters=_object_schema(
            {"subdir": _str_schema("Optional subdirectory to list below")},
            [],
        ),
    ),
    ToolSpec(
        name="read_file",
        description=(
            "Read lines from one file. Files are long; keep max_lines small "
            "and read what you need."
        ),
        parameters=_object_schema(
            {
                "path": _str_schema("File path relative to the checkout root"),
                "start_line": {
                    "type": "integer",
                    "description": "First line to read (1-based, default 1)",
                },
                "max_lines": {
                    "type": "integer",
                    "description": f"How many lines (default {READ_DEFAULT}, max {READ_CAP})",
                },
            },
            ["path"],
        ),
    ),
    ToolSpec(
        name="grep",
        description=(
            "Search every file for a substring (is_regex=false, the default) "
            "or a regular expression. Comments match too: a hit is not a fact."
        ),
        parameters=_object_schema(
            {
                "pattern": _str_schema("The pattern to search for"),
                "is_regex": {
                    "type": "boolean",
                    "description": "Interpret pattern as a regular expression",
                },
            },
            ["pattern"],
        ),
    ),
)

_LUCILLE_PARAMETER_SETS: dict[str, tuple[str, ...]] = {
    "program_brief": ("file", "program", "limit", "follow_calls"),
    "callers_of": ("file", "name", "program", "limit"),
    "dataset_users": ("dataset", "limit"),
    "jobs_running": ("program", "limit", "follow_calls"),
    "read_procedure": ("file", "name", "program"),
    "business_rules": ("file", "program", "kind", "procedure", "include_technical"),
    "record_layout": ("file", "record", "program", "limit"),
    "explain_symbol": ("file", "name", "program", "limit"),
    "slice": ("file", "field", "direction", "program", "limit", "aliases"),
    "find_statements": (
        "verb",
        "operand",
        "role",
        "literal",
        "paragraph",
        "file",
        "program",
        "limit",
    ),
}

_LUCILLE_ONE_LINERS: dict[str, str] = {
    "program_brief": "What one program is and touches: entry points, files, calls, caveats.",
    "callers_of": "Who reaches a program or paragraph, every form of reach.",
    "dataset_users": "Every job, step and program that uses a dataset, and what each does with it.",
    "jobs_running": "Every JCL step that runs a program, with the datasets of each step.",
    "read_procedure": "One paragraph or section of a program, whole.",
    "business_rules": "The decisions and calculations a program implements, cited.",
    "record_layout": "A record's fields with byte offsets, lengths and pictures.",
    "explain_symbol": "One data name: where it is declared, its picture and offsets, who sets it.",
    "slice": "Only the statements that compute a field or that it feeds.",
    "find_statements": "Parsed statements (COPY/EXEC included) by verb, operand, literal or paragraph; prefer it to grep.",
}

_BOOL_PARAMS = ("follow_calls", "include_technical")
_INT_PARAMS = ("limit",)
_STR_PARAMS = ("file", "program", "name", "dataset", "record", "field")

_LUCILLE_PARAM_DESCRIPTIONS: dict[str, str] = {
    "file": "the file that holds the name, relative to the root",
    "program": "the program name when the file holds more than one",
    "limit": "how many rows to return",
    "follow_calls": "follow the calls the program makes too",
    "name": "the paragraph or program or data name, as written",
    "dataset": "the dataset name, as the JCL's DSN writes it",
    "record": "the record's 01-level name",
    "field": "the data name to slice",
    "direction": "backward (who computes it) or forward (what it feeds)",
    "kind": "restrict to one rule kind",
    "procedure": "restrict to one procedure",
    "include_technical": "include technical rules, not only business ones",
    "verb": "COBOL verb to match",
    "operand": "operand to match",
    "role": "operand role to match",
    "literal": "literal to match",
    "paragraph": "paragraph to match",
}


def lucille_specs() -> tuple[ToolSpec, ...]:
    """The equipped arm's extra schemas: name, one-liner, hand-written schema."""
    specs = []
    for name in LUCILLE_TOOLS:
        params = _LUCILLE_PARAMETER_SETS[name]
        properties: dict[str, Any] = {}
        for param in params:
            if param in _INT_PARAMS:
                properties[param] = {"type": "integer"}
            elif param in _BOOL_PARAMS:
                properties[param] = {"type": "boolean"}
            else:
                properties[param] = {
                    "type": "string",
                    "description": _LUCILLE_PARAM_DESCRIPTIONS.get(param, param),
                }
        required = [p for p in ("file", "dataset", "record", "name") if p in params]
        if name == "program_brief":
            required = ["file"]
        specs.append(
            ToolSpec(
                name=name,
                description=_LUCILLE_ONE_LINERS[name],
                parameters=_object_schema(properties, required),
            )
        )
    return tuple(specs)


def _resolve_inside(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise ToolFailure(f"path escapes the root: {relative}")
    return candidate


def _text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def raw_call(root: Path, name: str, args: dict[str, Any]) -> str:
    """Run a raw tool against *root*, its text answer, or raise ToolFailure."""
    if name == "list_files":
        base = (
            root
            if not args.get("subdir")
            else _resolve_inside(root, str(args["subdir"]))
        )
        if not base.is_dir():
            raise ToolFailure(f"not a directory: {args.get('subdir')}")
        files = sorted(
            str(p.relative_to(root))
            for p in base.rglob("*")
            if p.is_file() and not p.name.startswith(".")
        )
        shown = files[:LIST_CAP]
        header = "" if len(files) <= LIST_CAP else f"({len(files) - LIST_CAP} more)\n"
        return header + "\n".join(shown)
    if name == "read_file":
        path = _resolve_inside(root, str(args.get("path", "")))
        if not path.is_file():
            raise ToolFailure(f"not a file: {args.get('path')}")
        start = max(1, int(args.get("start_line", 1) or 1))
        count = max(
            1, min(int(args.get("max_lines", READ_DEFAULT) or READ_DEFAULT), READ_CAP)
        )
        lines = _text_of(path).splitlines()
        window = lines[start - 1 : start - 1 + count]
        numbered = [f"{start + i}: {line}" for i, line in enumerate(window)]
        if start - 1 + count < len(lines):
            numbered.append(f"({len(lines) - (start - 1 + count)} more lines)")
        return "\n".join(numbered) if numbered else "(empty range)"
    if name == "grep":
        pattern = str(args.get("pattern", ""))
        if not pattern:
            raise ToolFailure("pattern is required")
        regex = bool(args.get("is_regex", False))
        try:
            finder = re.compile(pattern, re.IGNORECASE) if regex else None
        except re.error as exc:
            raise ToolFailure(f"bad pattern: {exc}") from exc
        hits: list[str] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            for number, line in enumerate(_text_of(path).splitlines(), start=1):
                text = str(line)
                if finder.search(text) if finder else pattern.lower() in text.lower():
                    clipped = text[:200]
                    hits.append(f"{path.relative_to(root)}:{number}: {clipped}")
                    if len(hits) >= GREP_CAP:
                        return "(cap reached: showing the first 200)\n" + "\n".join(
                            hits
                        )
        return "\n".join(hits) if hits else "(no matches)"
    raise ToolFailure(f"unknown tool: {name}")


class RawToolset(Toolset):
    """The raw arm: list_files, read_file, grep. Nothing else."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.specs = RAW_SPECS

    def call(self, name: str, args: dict[str, Any]) -> str:
        return raw_call(self.root, name, args)


class LucilleToolset(Toolset):
    """The raw tools plus the lucille agent tools, run in process."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspace = Workspace(root, None)
        from lucille.workspace.agent import FactsStore

        self.workspace.facts_store = FactsStore(
            self.workspace, workers=1, timeout_seconds=None, cache_dir=None
        )
        self.tools = CobolTools(self.workspace)
        self.specs = tuple(RAW_SPECS) + lucille_specs()

    def call(self, name: str, args: dict[str, Any]) -> str:
        if name in dict.fromkeys(spec.name for spec in RAW_SPECS):
            return raw_call(self.root, name, args)
        if name not in LUCILLE_TOOLS:
            raise ToolFailure(f"unknown tool: {name}")
        try:
            method = getattr(self.tools, name)
        except AttributeError as exc:  # pragma: no cover - whitelist drift
            raise ToolFailure(f"tool not available: {name}") from exc
        try:
            result = method(**args)
        except Exception as exc:
            raise ToolFailure(f"{name} failed: {exc}") from exc
        return json.dumps(result, default=str, separators=(",", ":"))


def build_toolset(arm: str, root: Path) -> RawToolset | LucilleToolset:
    """The toolset *arm* works through over *root*."""
    if arm == "raw":
        return RawToolset(root)
    if arm == "lucille":
        return LucilleToolset(root)
    raise ToolFailure(f"unknown arm: {arm}")
