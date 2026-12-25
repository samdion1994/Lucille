"""The shared verb words of ``lu cobol`` and the cobol command each runs.

``lu cobol analyze dead-code FILE`` is cobol's ``dead-code FILE``;
``parse`` of several files or a directory is ``batch``, ``preprocess
--expand`` is ``expand`` and ``analyze [NAME] --tree DIR`` is ``scan``. The
words are matched longest first. :func:`lucille.cobol.api.main` reads them;
cobol's own command names (``python -m lucille.cobol dead-code``) stay as they
are.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Verb:
    """``words`` run cobol's ``command``; ``help`` empty means the command's."""

    words: tuple[str, ...]
    command: str
    help: str = ""
    hidden: bool = False
    #: A ``lu <verb>`` of its own (``lu config``), not listed under
    #: ``lu cobol``.
    top_level: bool = False


def _v(words: str, command: str, help: str = "", **flags: bool) -> Verb:
    return Verb(tuple(words.split()), command, help, **flags)


#: ``analyze NAME`` -> the cobol command that runs analyzer NAME.
ANALYZE: dict[str, str] = {
    "dead-code": "dead-code",
    "unused-variables": "unused-variables",
    "program-flow": "program-flow",
    "complexity": "complexity",
    "redundancy": "redundancy",
    "io-sequence": "io-sequence",
    "dynamic-calls": "analyze",
    "language-env": "language-env",
    "ims-dli": "ims-dli",
    "data-items": "data-items",
    "signature": "program-signature",
    "xref": "xref",
    "business-rules": "business-rules",
    "lineage": "lineage",
    "diff": "diff",
    "slice": "slice",
    "brief": "brief",
    "callers-of": "callers-of",
    "where-from": "where-from",
    "find-statements": "find-statements",
    "change-scope": "change-scope",
    "dataset-users": "dataset-users",
    "jobs-running": "jobs-running",
    "codebase-graph": "codebase-graph",
    "copybook-impact": "copybook-impact",
    "unused": "unused",
    "field-impact": "field-impact",
    "reach": "reach",
    "le-info": "le-info",
    "pii": "pii",
}

#: ``check NAME`` -> the cobol command that runs check NAME.
CHECK: dict[str, str] = {
    "recursion": "recursion-check",
    "move-types": "move-type-check",
    "linkage": "linkage-check",
    "sql-cics": "sql-cics-check",
    "dclgen": "dclgen-check",
    "calls": "call-check",
    "edits": "check",
    "widen": "widen-check",
    "records": "compare",
}

#: Verbs another verb now covers. They still run, but no help lists them and
#: ``lu`` says which spelling replaced them (``lucille.cli.RETIRED``).
RETIRED: frozenset[str] = frozenset(
    {
        "analyze dead-code",
        "analyze unused-variables",
        "analyze redundancy",
        "analyze slice",
        "analyze field-impact",
        "analyze le-info",
        "check recursion",
        "check move-types",
        "check linkage",
        "check sql-cics",
        "check widen",
    }
)

#: ``command --flag`` runs another command: ``unused --inside`` is
#: ``redundancy``. The flag is dropped and the other words stay as they are.
MODES: dict[tuple[str, str], str] = {
    ("unused", "--inside"): "redundancy",
    ("reach", "--all-paths"): "field-impact",
    ("language-env", "--lookup"): "le-info",
}


def mode_argv(argv: list[str]) -> list[str]:
    """*argv* (cobol's command, then its words) with a :data:`MODES` flag
    turned into the command it stands for."""
    for (command, flag), target in MODES.items():
        if argv[:1] == [command] and flag in argv[1:]:
            return [target, *[a for a in argv[1:] if a != flag]]
    return argv


#: ``deps`` is not a command of cobol's parser: :mod:`.commands.deps` runs it.
DEPS = "deps"

VERBS: tuple[Verb, ...] = (
    _v(
        "parse",
        "parse",
        "Parse COBOL to a JSON AST (several files or a DIR: in parallel)",
    ),
    _v(
        "preprocess",
        "preprocess",
        "Normalize fixed format; --expand also expands copybooks",
    ),
    _v("tokenize", "tokenize", "Print the token stream", hidden=True),
    _v("format", "format", "Format COBOL source from its parsed AST"),
    _v("lint", "lint", "Lint rules, text/JSON/SARIF/GitHub output"),
    _v(
        "rename",
        "rename",
        "Safely rename a COBOL data item, paragraph, section, or file",
    ),
    _v("deps", DEPS, "The program's CALL and COPY dependencies"),
    _v(
        "chunks",
        "chunks",
        "Emit structure-aware paragraph/section chunks with static metadata",
    ),
    _v(
        "convert",
        "convert",
        "Convert record data bidirectionally (record <-> csv/json/jsonl)",
    ),
    _v(
        "analyze",
        "health",
        "Health report; analyze NAME runs one analyzer, --tree DIR a whole tree",
    ),
    *(
        _v(f"analyze {name}", command, hidden=f"analyze {name}" in RETIRED)
        for name, command in ANALYZE.items()
    ),
    *(
        _v(f"check {name}", command, hidden=f"check {name}" in RETIRED)
        for name, command in CHECK.items()
    ),
    _v("generate data", "gen-data", "Test data from a copybook"),
    _v("generate decode", "decode", "Record image to rows"),
    _v("generate fixtures", "gen-fixtures", "Fixture bundle for a program"),
    _v(
        "generate schema",
        "gen-schema",
        "Schema or typed record codec from a copybook",
    ),
    _v(
        "config",
        "config",
        "Show the project configuration (lucille.toml)",
        top_level=True,
    ),
    _v("ask", "ask", "Ask a question about the code", top_level=True),
    _v(
        "init",
        "init",
        "Write AGENTS.md and CLAUDE.md routing for a checkout",
        top_level=True,
    ),
    _v(
        "defs",
        "defs",
        "CICS CSD/BMS, DB2 DDL, IMS DBD/PSB/ACBGEN definitions",
        top_level=True,
    ),
    # `lu jcl analyze programs`: the step-to-program map needs COBOL.
    _v("jcl", "jcl", "Step to COBOL program and DD map", hidden=True, top_level=True),
    # The same, as `lucille` routes it, so its usage line names the lucille verb.
    _v(
        "jcl analyze programs",
        "jcl",
        "Step to COBOL program and DD map",
        hidden=True,
        top_level=True,
    ),
)

#: One line about ``lu cobol``, for the group help.
DESCRIPTION = "COBOL: parse, lint, analyze, check, generate"


def match(argv: list[str]) -> tuple[Verb, list[str]] | None:
    """The longest verb whose words start *argv*, and the words after it."""
    best: Verb | None = None
    for verb in VERBS:
        n = len(verb.words)
        if tuple(argv[:n]) == verb.words and (best is None or n > len(best.words)):
            best = verb
    if best is None:
        return None
    return best, argv[len(best.words) :]


def _positionals(argv: list[str], valued: frozenset[str]) -> list[str]:
    """The positional arguments of *argv*: not a flag, nor the value of one
    of the *valued* flags (``--find-type CallStatement``)."""
    out: list[str] = []
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in valued
        else:
            out.append(arg)
    return out


def _valued_flags(
    build_parser: Callable[[], argparse.ArgumentParser], command: str
) -> frozenset[str]:
    """The flags of cobol's *command* that take a value."""
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            sub = action.choices[command]
            return frozenset(
                option
                for act in sub._actions
                if act.nargs != 0
                for option in act.option_strings
            )
    return frozenset()  # pragma: no cover - cobol always has subcommands


def command_argv(
    verb: Verb,
    rest: list[str],
    build_parser: Callable[[], argparse.ArgumentParser],
) -> list[str]:
    """cobol's own command line for *verb* followed by *rest*."""
    if verb.words == ("parse",):
        files = _positionals(rest, _valued_flags(build_parser, "parse"))
        many = len(files) > 1 or any(os.path.isdir(f) for f in files)
        if many or "--jobs" in rest or any(a.startswith("--jobs=") for a in rest):
            rest = [
                "--workers" if a == "--jobs" else a.replace("--jobs=", "--workers=")
                for a in rest
            ]
            return ["batch", *rest]
    if verb.words == ("preprocess",) and "--expand" in rest:
        return ["expand", *[a for a in rest if a != "--expand"]]
    if verb.words[:1] == ("analyze",) and "--tree" in rest:
        rest = [a for a in rest if a != "--tree"]
        analyzer = [] if verb.words == ("analyze",) else ["--analyzer", verb.command]
        return ["scan", *rest, *analyzer]
    return mode_argv([verb.command, *rest])
