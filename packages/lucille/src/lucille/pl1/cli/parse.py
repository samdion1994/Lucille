"""Command-line interface for the PL/1 parser.

Supports subcommands: parse, deps, batch, tokenize. The global flags
(``--no-raw``, ``--margins``, ``--error-recovery``, ``--config``,
``--no-config`` and the output flags ``--format``, ``--json``, ``-o``,
``--indent``) may come before or after the subcommand, and ``parse DIR``
runs ``batch``.

Settings come from the command line, then the ``[pl1]`` table of the project
config (``lucille.toml``, or ``[tool.lucille.pl1]`` in a ``pyproject.toml``),
then the built-in default.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import (
    add_config,
    add_discovery,
    add_error_recovery,
    add_jobs,
    add_output,
    extension_list,
    usage_error,
)
from lucille.core.config import ConfigError, load_config, read_config, resolve
from lucille.core.discovery import iter_sources
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.core.isolated import map_isolated
from lucille.core.output import emit
from lucille.core.source_io import read_source

from .._margins import Margins, apply_margins
from .._source_manager import extract_source_manager_includes
from ..lexer import Lexer
from ..parser import ParseResult, PL1Parser, add_source_warnings
from ..plugins.options import ErrorRecoveryMode

#: The program name in usage lines; ``lucille`` sets the verb the user typed.
PROG = "lu pl1"

#: Exit code of a parse that returned an AST with errors (collect-all
#: skipped statements), or of a file whose reading warned (a lossy decode,
#: EBCDIC records with no separators): the output is there but may miss
#: what they held.
PARTIAL = FINDINGS

COMMANDS = ("parse", "deps", "batch", "tokenize")

#: What ``batch`` takes when neither ``--extensions`` nor the config says.
DEFAULT_EXTENSIONS = (".pl1", ".pli", ".plx", ".pl1x", ".pls")

#: The keys the ``[pl1]`` config table may hold.
CONFIG_KEYS = ("error_recovery", "margins", "extensions")


def main(argv: Sequence[str] | None = None, prog: str | None = None) -> int:
    base = _base_prog(PROG if prog is None else prog)
    ap = _build_argparser(base)
    given = list(sys.argv[1:] if argv is None else argv)
    typed = _subcommand_index(ap, given)
    args = ap.parse_args(_parse_dir_as_batch(ap, given))
    # Messages name the verb the user typed (``parse DIR`` runs batch).
    args.prog = f"{base} {given[typed] if typed is not None else args.command}"
    try:
        _apply_config(args)
    except (ConfigError, ValueError) as exc:
        return usage_error(args.prog, str(exc))
    parser = PL1Parser(
        keep_raw=not args.no_raw,
        margins=args.margins,
        error_recovery=args.error_recovery,
    )

    if args.command == "parse":
        return _cmd_parse(args, parser)
    elif args.command == "deps":
        return _cmd_deps(args, parser)
    elif args.command == "batch":
        return _cmd_batch(args)
    elif args.command == "tokenize":
        return _cmd_tokenize(args)
    return OK


def _base_prog(prog: str) -> str:
    """*prog* without a trailing subcommand word: ``lucille`` passes the verb
    the user typed (``lu pl1 parse``), and argparse adds it again."""
    head, _, last = prog.rpartition(" ")
    return head if head and last in COMMANDS else prog


def _valued_flags(ap: argparse.ArgumentParser) -> frozenset[str]:
    """Every option of *ap* and its subcommands that takes a value."""
    flags: set[str] = set()
    parsers = [ap]
    for action in ap._actions:
        if isinstance(action, argparse._SubParsersAction):
            parsers.extend(action.choices.values())
    for p in parsers:
        for action in p._actions:
            if action.nargs != 0:
                flags.update(action.option_strings)
    return frozenset(flags)


def _subcommand_index(ap: argparse.ArgumentParser, argv: list[str]) -> int | None:
    """The index of the subcommand word in *argv*, or None."""
    valued = _valued_flags(ap)
    skip = False
    for i, arg in enumerate(argv):
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in valued
        else:
            return i if arg in COMMANDS else None
    return None


def _parse_dir_as_batch(ap: argparse.ArgumentParser, argv: list[str]) -> list[str]:
    """``parse DIR`` is ``batch DIR``: a directory among ``parse``'s
    positionals turns the command into ``batch``."""
    i = _subcommand_index(ap, argv)
    if i is None or argv[i] != "parse":
        return argv
    valued = _valued_flags(ap)
    skip = False
    for arg in argv[i + 1 :]:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in valued
        elif os.path.isdir(arg):
            return [*argv[:i], "batch", *argv[i + 1 :]]
    return argv


def _margins_spec(text: str) -> str:
    """Check a ``--margins`` value; it is parsed once the config is read."""
    try:
        _parse_margins(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return text


def _add_global_flags(ap: argparse.ArgumentParser, *, subcommand: bool) -> None:
    """The flags every subcommand reads. On the root parser the settings a
    config file can give default to None (not given); on a subcommand every
    flag defaults to SUPPRESS, so a flag given before the subcommand keeps
    its value unless it is repeated after it."""
    first = len(ap._actions)
    ap.add_argument(
        "--no-raw",
        action="store_true",
        help="Omit raw statements from output",
    )
    add_error_recovery(ap)
    ap.add_argument(
        "--margins",
        type=_margins_spec,
        metavar="auto|none|L,R",
        help=(
            "Source margins: 'auto' (default) applies the MARGINS option of the "
            "*PROCESS statements the source starts with, else MARGINS(2,72) "
            "when the source looks sequence-numbered, 'none' reads whole "
            "lines, 'L,R' reads columns L to R"
        ),
    )
    add_config(ap)
    for action in ap._actions[first:]:
        if subcommand:
            action.default = argparse.SUPPRESS
        elif action.dest in ("error_recovery", "margins"):
            action.default = None


def _add_output_flags(ap: argparse.ArgumentParser, *, subcommand: bool) -> None:
    first = len(ap._actions)
    add_output(ap, ("json",), "json")
    if subcommand:
        for action in ap._actions[first:]:
            action.default = argparse.SUPPRESS


def _build_argparser(prog: str = PROG) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog,
        description="Parse PL/1 source files and extract dependency information as JSON.",
    )
    _add_global_flags(ap, subcommand=False)
    _add_output_flags(ap, subcommand=False)
    common = argparse.ArgumentParser(add_help=False)
    _add_global_flags(common, subcommand=True)
    output = argparse.ArgumentParser(add_help=False)
    _add_output_flags(output, subcommand=True)

    sub = ap.add_subparsers(dest="command", required=True)

    def add_parser(
        name: str, help: str, *, json_out: bool = True, epilog: str | None = None
    ) -> argparse.ArgumentParser:
        parents = [common, output] if json_out else [common]
        return sub.add_parser(name, help=help, parents=parents, epilog=epilog)

    p_parse = add_parser(
        "parse",
        help="Parse PL/1 file(s) and output full JSON",
        # a folder as the only argument runs batch, whose flags it then takes
        epilog="A folder given as the only FILE runs `batch` over it: batch's "
        "flags then apply (--extensions, --glob, --exclude, -j N; see lu pl1 "
        "batch --help), and parse's own --errors and --stats do not.",
    )
    p_parse.add_argument(
        "files", nargs="+", help="PL/1 source file(s) to parse, or a folder"
    )
    p_parse.add_argument(
        "--errors",
        action="store_true",
        help="Add the parse errors and warnings to the JSON output",
    )
    p_parse.add_argument("--stats", action="store_true", help="Show parse statistics")

    p_deps = add_parser("deps", help="Output only the dependency list")
    p_deps.add_argument("files", nargs="+", help="PL/1 source file(s) to parse")
    p_deps.add_argument(
        "--calls-only", action="store_true", help="Show only CALL targets"
    )

    p_batch = add_parser("batch", help="Scan a directory for PL/1 files")
    p_batch.add_argument("directory", help="Root directory to scan")
    add_discovery(p_batch)
    add_jobs(p_batch)

    p_tok = add_parser(
        "tokenize", help="Tokenize a PL/1 file and show tokens", json_out=False
    )
    p_tok.add_argument("file", help="PL/1 source file to tokenize")

    return ap


# --- configuration ---------------------------------------------------------


def _config_table(args: argparse.Namespace) -> dict[str, Any]:
    if args.no_config:
        return {}
    found = read_config(Path(args.config)) if args.config else load_config()
    table = found.table("pl1") if found is not None else None
    if not table:
        return {}
    unknown = sorted(set(table) - set(CONFIG_KEYS))
    if unknown:
        raise ConfigError(
            f"{found.path if found else args.config}: unknown [pl1] key(s): "
            + ", ".join(unknown)
            + " (known: "
            + ", ".join(CONFIG_KEYS)
            + ")"
        )
    return table


def _config_str(table: dict[str, Any], key: str) -> str | None:
    value = table.get(key)
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"[pl1] {key} must be a string, got {value!r}")
    return value


def _config_extensions(table: dict[str, Any]) -> list[str] | None:
    value = table.get("extensions")
    if value is None:
        return None
    if isinstance(value, str):
        return extension_list(value)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return extension_list(",".join(value))
    raise ConfigError(f"[pl1] extensions must be a string or a list, got {value!r}")


def _config_recovery(table: dict[str, Any]) -> ErrorRecoveryMode | None:
    value = _config_str(table, "error_recovery")
    if value is None:
        return None
    try:
        return ErrorRecoveryMode(value.strip().lower().replace("-", "_"))
    except ValueError:
        raise ConfigError(
            f"[pl1] error_recovery must be 'fail-fast' or 'collect-all', got {value!r}"
        ) from None


def _apply_config(args: argparse.Namespace) -> None:
    """Fill the settings the command line left out from the config file,
    then from the defaults, and parse ``--margins``."""
    table = _config_table(args)
    args.error_recovery = resolve(
        args.error_recovery, _config_recovery(table), ErrorRecoveryMode.COLLECT_ALL
    )
    margins = resolve(args.margins, _config_str(table, "margins"), "auto")
    try:
        args.margins = _parse_margins(margins)
    except ValueError as exc:
        if args.margins is None:
            raise ConfigError(f"[pl1] margins: {exc}") from None
        raise
    if args.command == "batch":
        args.extensions = resolve(
            args.extensions, _config_extensions(table), list(DEFAULT_EXTENSIONS)
        )


# --- reporting -------------------------------------------------------------


def _report(prog: str, name: str, result: ParseResult, read_warnings: int) -> None:
    """Print a parse's warnings, and the errors of a partial AST, to stderr.

    The first *read_warnings* warnings came from reading the file and name
    it themselves, so they are printed without the ``<name>: `` prefix.
    A failed parse (no AST) is reported by the command itself. Under
    collect-all a parse can return an AST and errors: the skipped
    statements are named here so the partial output is not mistaken for a
    clean one.
    """
    _print_read_warnings(prog, result.warnings[:read_warnings])
    for message in result.warnings[read_warnings:]:
        print(f"{prog}: warning: {name}: {message}", file=sys.stderr)
    if result.ast is not None:
        for error in result.errors:
            print(f"{prog}: error: {name}: {error}", file=sys.stderr)


def _print_read_warnings(prog: str, messages: Sequence[str]) -> None:
    """Print what reading a file warned; each message names the file."""
    for message in messages:
        print(f"{prog}: warning: {message}", file=sys.stderr)


def _read_and_parse(
    prog: str, name: str, parser: PL1Parser
) -> tuple[ParseResult, int] | int:
    """Read and parse one ``parse`` / ``deps`` file: its result and how
    many of its warnings came from reading it (they lead the result's), or
    the usage exit code when the file is missing or cannot be read."""
    path = Path(name)
    if not path.is_file():
        return usage_error(prog, f"file not found: {name}")
    source_warnings: list[str] = []
    try:
        source = read_source(path, warnings=source_warnings)
    except OSError as exc:
        return usage_error(prog, f"cannot read {name}: {exc}")
    result = parser.parse(source, filename=path.name)
    return add_source_warnings(result, source_warnings), len(source_warnings)


def _exit_code(partial: bool) -> int:
    """0 for clean parses, 1 when an AST came back with errors (collect-all
    skipped statements) or a file was misread, so the output may miss what
    they held."""
    return PARTIAL if partial else OK


def _emit(args: argparse.Namespace, document: Any) -> int | None:
    """Write *document* where ``-o`` says; a usage exit code if it cannot."""
    try:
        emit(document, output=args.output, indent=args.indent)
    except OSError as exc:
        return usage_error(args.prog, f"cannot write {args.output}: {exc}")
    return None


# --- commands --------------------------------------------------------------


def _cmd_parse(args: argparse.Namespace, parser: PL1Parser) -> int:
    results = []
    partial = failed = False
    for f in args.files:
        parsed = _read_and_parse(args.prog, f, parser)
        if isinstance(parsed, int):
            return parsed
        result, read_warnings = parsed
        _report(args.prog, f, result, read_warnings)
        if result.ast is None:
            # The entry stays {} (with --errors, the errors); the exit code
            # says the parse failed.
            print(f"{args.prog}: error: failed to parse: {f}", file=sys.stderr)
            failed = True
        partial = (
            partial
            or bool(result.ast is not None and result.errors)
            or bool(read_warnings)
        )
        output: dict[str, Any] = result.ast.to_dict() if result.ast else {}

        if getattr(args, "errors", False) and result.errors:
            output["errors"] = [str(e) for e in result.errors]
        if getattr(args, "errors", False) and result.warnings:
            output["warnings"] = list(result.warnings)

        if getattr(args, "stats", False):
            output["statistics"] = result.statistics.to_dict()

        results.append(output)

    write_error = _emit(args, results[0] if len(results) == 1 else results)
    if write_error is not None:
        return write_error
    return USAGE if failed else _exit_code(partial)


def _cmd_deps(args: argparse.Namespace, parser: PL1Parser) -> int:
    results = []
    partial = False
    for f in args.files:
        parsed = _read_and_parse(args.prog, f, parser)
        if isinstance(parsed, int):
            return parsed
        result, read_warnings = parsed
        _report(args.prog, f, result, read_warnings)
        if result.ast is None:
            return usage_error(args.prog, f"failed to parse: {f}")
        partial = partial or bool(result.errors) or bool(read_warnings)
        entry: dict[str, Any] = {
            "file_name": result.ast.file_name,
            "program_name": result.ast.program_name,
        }
        if args.calls_only:
            entry["call_targets"] = result.ast.call_targets
        else:
            entry["dependencies"] = result.ast.dependencies
        results.append(entry)

    write_error = _emit(args, results[0] if len(results) == 1 else results)
    if write_error is not None:
        return write_error
    return _exit_code(partial)


def _parse_member(
    path: str,
    relative: str,
    keep_raw: bool,
    margins: Margins,
    error_recovery: ErrorRecoveryMode,
) -> tuple[ParseResult, int] | str:
    """Parse one ``batch`` member: its result and how many of its warnings
    came from reading it (they lead the result's), or why it could not be
    read.

    Module-level so ``--jobs`` can run it in a worker process.
    """
    source_warnings: list[str] = []
    try:
        source = read_source(path, warnings=source_warnings)
    except OSError as exc:
        return str(exc)
    parser = PL1Parser(
        keep_raw=keep_raw, margins=margins, error_recovery=error_recovery
    )
    result = parser.parse(source, filename=relative)
    return add_source_warnings(result, source_warnings), len(source_warnings)


def _cmd_batch(args: argparse.Namespace) -> int:
    root = Path(args.directory)
    if not root.is_dir():
        return usage_error(args.prog, f"directory not found: {args.directory}")

    paths = iter_sources(
        [root], suffixes=args.extensions, globs=args.glob, exclude=args.exclude
    )
    # Name each program by its path under the batch root, so two members
    # with the same file name in different directories can be told apart
    # (and match what parse_files() reports).
    relatives = [p.relative_to(root).as_posix() for p in paths]
    jobs = [
        (str(p), rel, not args.no_raw, args.margins, args.error_recovery)
        for p, rel in zip(paths, relatives, strict=True)
    ]
    if args.jobs > 1 and len(jobs) > 1:
        # Isolated workers (#58): a worker that dies costs that member only.
        outcomes = map_isolated(
            _parse_member,
            jobs,
            workers=min(args.jobs, len(jobs)),
            failure=lambda _index, reason: reason,
        )
    else:
        outcomes = [_parse_member(*job) for job in jobs]

    results = []
    failed = 0
    partial = False
    for relative, outcome in zip(relatives, outcomes, strict=True):
        if isinstance(outcome, str):
            print(
                f"{args.prog}: error: cannot read {relative}: {outcome}",
                file=sys.stderr,
            )
            failed += 1
            continue
        result, read_warnings = outcome
        _report(args.prog, relative, result, read_warnings)
        partial = partial or bool(read_warnings)
        if result.ast:
            partial = partial or bool(result.errors)
            results.append(result.ast.to_dict())
        else:
            reason = "; ".join(str(e) for e in result.errors) or "no AST"
            print(
                f"{args.prog}: error: failed to parse {relative}: {reason}",
                file=sys.stderr,
            )
            failed += 1

    write_error = _emit(args, results)
    if write_error is not None:
        return write_error
    if args.output:
        print(f"Wrote {len(results)} program(s) to {args.output}", file=sys.stderr)
    return USAGE if failed else _exit_code(partial)


def _parse_margins(spec: str) -> Margins:
    """Turn ``--margins auto|none|L,R`` into a :class:`PL1Parser` argument."""
    text = spec.strip().lower()
    if text == "auto":
        return "auto"
    if text == "none":
        return None
    left, sep, right = text.partition(",")
    try:
        if not sep:
            raise ValueError
        lo, hi = int(left), int(right)
    except ValueError:
        raise ValueError(f"expected auto, none or L,R, got {spec!r}") from None
    if not 1 <= lo <= hi:
        raise ValueError(f"need 1 <= L <= R, got {spec!r}")
    return (lo, hi)


def _cmd_tokenize(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        return usage_error(args.prog, f"file not found: {args.file}")

    source_warnings: list[str] = []
    try:
        source = read_source(path, warnings=source_warnings)
    except OSError as exc:
        return usage_error(args.prog, f"cannot read {args.file}: {exc}")
    _print_read_warnings(args.prog, source_warnings)
    # The same steps the parser runs before lexing (source-manager records
    # blanked, then margins), so the dump shows what it reads (#57).
    source, _includes = extract_source_manager_includes(source, args.margins)
    tokens = Lexer(apply_margins(source, args.margins)).tokenize()

    for tok in tokens:
        print(f"  {tok.type.name:20s}  {tok.line:4d}:{tok.column:<3d}  {tok.value!r}")

    return _exit_code(bool(source_warnings))


if __name__ == "__main__":
    sys.exit(main())
