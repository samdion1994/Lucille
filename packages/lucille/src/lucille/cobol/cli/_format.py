"""One way to choose the output format, on every subcommand.

Every subcommand that prints a result takes ``--format`` and ``--json``:

* ``--format`` lists ``json`` and, unless the output is source, records or
  an AST (:data:`NO_TEXT`), ``text``; a command keeps any format of its own
  (``sarif``, ``mermaid``, ``csv``, ...) and its default.
* ``--json`` is the same as ``--format json``, whatever the default.

A command with a text renderer of its own (``lint``, ``diff``, the question
subcommands, ...) prints it; any other prints its JSON report through
:func:`~lucille.cobol.cli._render.render_report_text`, so ``--format text``
works everywhere in the same layout. :func:`install_format_flags` adds the
flags once every subparser is built; :func:`resolve_format` reads them after
parsing.
"""

from __future__ import annotations

import argparse
from contextvars import ContextVar, Token

from ._help import Subparsers

FormatTokens = tuple[Token[str | None], Token[bool]]

#: Subcommands with no format at all: ``preprocess`` and ``format`` print COBOL
#: source; ``ask`` and ``init`` emit plain text (or hook output for ``ask --hook``).
NO_FORMAT = frozenset({"preprocess", "format", "ask", "init"})

#: Subcommands whose output is source, records or an AST, which a text
#: rendering would only make longer: ``--json`` but no ``text``.
NO_TEXT = frozenset(
    {
        "parse",
        "batch",
        "tokenize",
        "expand",
        "gen-data",
        "decode",
        "gen-fixtures",
        "chunks",
        "rename",
    }
)

#: Subcommands whose output defaults to text: a person reads them.
TEXT_DEFAULT = frozenset(
    {
        "compare",
        "config",
        "slice",
        "brief",
        "callers-of",
        "where-from",
        "find-statements",
        "change-scope",
        "dataset-users",
        "jobs-running",
    }
)

#: The command whose JSON report :func:`~lucille.cobol.cli._common._json_out`
#: prints as text instead (set by :func:`resolve_format` for ``--format
#: text`` on a command with no text renderer of its own).
GENERIC_TEXT: ContextVar[str | None] = ContextVar("generic_text", default=None)

#: Whether ``--caveat-envelope`` was passed on this invocation, so JSON report
#: output includes a structured ``caveat_envelope`` alongside ``caveats``.
CAVEAT_ENVELOPE: ContextVar[bool] = ContextVar("caveat_envelope", default=False)

_JSON_HELP = "Same as --format json"
_CAVEAT_ENVELOPE_HELP = (
    "Include a structured 'caveat_envelope' object alongside 'caveats' in JSON output"
)


def _format_action(parser: argparse.ArgumentParser) -> argparse.Action | None:
    for action in parser._actions:
        if "--format" in action.option_strings:
            return action
    return None


def install_format_flags(subparsers: Subparsers) -> None:
    """Give every subcommand ``--format`` (with ``json`` and ``text`` where
    they apply), ``--json``, and ``--caveat-envelope``, recording on each
    whether its handler renders text itself (``_native_text``)."""
    for name, parser in subparsers.choices.items():
        if name in NO_FORMAT:
            continue
        action = _format_action(parser)
        dest = "output_format" if action is None else action.dest
        if action is None:
            choices = ["json"] if name in NO_TEXT else ["json", "text"]
            default = "text" if name in TEXT_DEFAULT else "json"
            parser.add_argument(
                "--format",
                dest="output_format",
                choices=choices,
                default=default,
                help=f"Output format (default: {default})",
            )
            native = name in TEXT_DEFAULT
        else:
            choices = list(action.choices or ())
            native = "text" in choices
            if not native and name not in NO_TEXT:
                action.choices = [*choices, "text"]
        parser.add_argument("--json", action="store_true", help=_JSON_HELP)
        parser.add_argument(
            "--caveat-envelope",
            action="store_true",
            default=False,
            help=_CAVEAT_ENVELOPE_HELP,
        )
        parser.set_defaults(_native_text=native, _format_dest=dest)


def reset_format(tokens: FormatTokens) -> None:
    """Restore :data:`GENERIC_TEXT` and :data:`CAVEAT_ENVELOPE` to their prior values."""
    generic_token, caveat_token = tokens
    GENERIC_TEXT.reset(generic_token)
    CAVEAT_ENVELOPE.reset(caveat_token)


def resolve_format(
    args: argparse.Namespace, argv: list[str]
) -> tuple[str | None, FormatTokens]:
    """Fold ``--json`` into the ``--format`` value (``args.output_format``,
    or the dest a command's own ``--format`` uses) and arm the generic text
    rendering when it applies. Returns ``(error_message, reset_tokens)`` where
    ``error_message`` is non-None when ``--json`` contradicts ``--format``.
    Callers must restore ``reset_tokens`` via :func:`reset_format` in a
    ``finally`` block."""
    caveat_token = CAVEAT_ENVELOPE.set(bool(getattr(args, "caveat_envelope", False)))
    dest = getattr(args, "_format_dest", None)
    if dest is None:
        return None, (GENERIC_TEXT.set(None), caveat_token)
    chosen = getattr(args, dest)
    if getattr(args, "json", False):
        typed = any(a == "--format" or a.startswith("--format=") for a in argv)
        if typed and chosen != "json":
            return f"--json contradicts --format {chosen}", (
                GENERIC_TEXT.set(None),
                caveat_token,
            )
        chosen = "json"
        setattr(args, dest, chosen)
    args.json = chosen == "json"
    generic_value = (
        getattr(args, "command", None) or "parse"
        if chosen == "text" and not getattr(args, "_native_text", True)
        else None
    )
    return None, (GENERIC_TEXT.set(generic_value), caveat_token)
