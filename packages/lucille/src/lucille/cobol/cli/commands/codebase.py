"""Multi-program subcommands: scan, diff, codebase-graph, copybook-impact,
call-check."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FAIL_ON_CHOICES, FINDINGS, NEVER, exit_for

from .._common import (
    _DIALECT_MAP,
    _add_cache_args,
    _add_compact_arg,
    _add_copybook_args,
    _add_debug_lines_arg,
    _add_define_args,
    _add_dialect_arg,
    _add_error_recovery_arg,
    _add_limit_args,
    _add_min_clone_statements_arg,
    _add_output_arg,
    _add_source_format_args,
    _cache_dir,
    _collect_scan_files,
    _defined_symbol_pairs,
    _fail,
    _get_error_recovery,
    _json_out,
    _limit_kwargs,
    _parse_or_fail,
    _severity_at_least,
    _source_format_kwargs,
    _text_out,
    _verbatim_out,
)
from .._help import Subparsers

# -- Subcommand: scan ---------------------------------------------------------


def _build_scan_parser(subparsers: Subparsers) -> None:
    from ...portfolio import ANALYZERS, DEFAULT_ANALYZERS

    p = subparsers.add_parser(
        "scan",
        help=(
            "Run analyzers over many files in one process, with per-file "
            "fault isolation and cross-file clone detection"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze --tree src/*.cbl\n"
            "  lu cobol analyze --tree --glob 'src/**/*.cbl' --workers 8\n"
            "  lu cobol analyze --tree --glob 'src/**/*.cbl' --analyzer health --clones\n"
            "\n"
            "Unlike running an analyzer once per file, the parse and the\n"
            "analysis both happen inside a worker and only the reports come\n"
            "back, so a whole checkout fits in one invocation. A file that\n"
            "cannot be read or parsed is reported under `failures` and costs\n"
            "the scan nothing else."
        ),
    )
    p.add_argument("files", nargs="*", help="Paths to COBOL source files")
    p.add_argument(
        "--glob",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Glob pattern to collect source files (repeatable, e.g. 'src/**/*.cbl')",
    )
    p.add_argument(
        "--files-from",
        metavar="FILE",
        help=(
            "Read the file list from FILE, one path per line (blank lines and "
            "lines starting with # are skipped; '-' reads stdin). Combines "
            "with file arguments and --glob. Needed for a list too long for "
            "the command line: a Windows command line caps at 8191 "
            "characters, which a few dozen absolute paths already exceed."
        ),
    )
    p.add_argument(
        "--analyzer",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "Analyzer to run (repeatable, or comma-separated). One of: "
            + ", ".join(ANALYZERS)
            + ". Default: "
            + ",".join(DEFAULT_ANALYZERS)
            + "."
        ),
    )
    p.add_argument(
        "--clones",
        action="store_true",
        help=(
            "Also group every scanned paragraph into cross-file clone groups. "
            "Requires the `redundancy` analyzer (in the default set); a scan "
            "without it reports no groups rather than an empty result."
        ),
    )
    p.add_argument(
        "--min-clone-members",
        type=int,
        default=2,
        metavar="N",
        help=(
            "Fewest distinct copies a cross-file clone group needs to be "
            "reported with --clones; one copybook paragraph included by "
            "several programs counts once. Default: 2."
        ),
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Number of worker processes (default: CPU count)",
    )
    _add_limit_args(p)
    p.add_argument(
        "--encoding",
        default=None,
        help=(
            "Source encoding (default: detected per file, the same way a copybook's is)"
        ),
    )
    p.add_argument(
        "--cache-dir",
        default=None,
        metavar="DIR",
        help=(
            "Keep each file's report in DIR and reuse it on the next scan "
            "while the file, its copybooks and the copybook directories are "
            "unchanged (summary.cached_file_count counts the reused ones)"
        ),
    )
    p.add_argument(
        "--format",
        choices=["json", "sarif"],
        default="json",
        dest="output_format",
        help=(
            "json (default) or a SARIF 2.1.0 log of the lint findings of "
            "every file (GitHub code scanning). sarif runs the lint "
            "analyzer, alone unless --analyzer names others too"
        ),
    )
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p)
    _add_define_args(p)
    _add_output_arg(p)
    _add_min_clone_statements_arg(p)
    p.set_defaults(func=_cmd_scan)


def _cmd_scan(args: argparse.Namespace) -> None:
    from ...portfolio import (
        ScanOptions,
        cross_file_clone_groups,
        parse_analyzer_list,
        scan_files,
    )

    files = _collect_scan_files(args)
    if not files:
        _fail("No input files specified. Provide file arguments or use --glob.")

    if args.workers is not None and args.workers < 1:
        _fail("--workers must be >= 1")

    analyzers = parse_analyzer_list(args.analyzer)
    sarif = getattr(args, "output_format", "json") == "sarif"
    if sarif:
        analyzers = (
            ("lint",)
            if not args.analyzer
            else tuple(dict.fromkeys((*analyzers, "lint")))
        )
    source_format = _source_format_kwargs(args)
    options = ScanOptions(
        analyzers=analyzers,
        dialect=_DIALECT_MAP[args.dialect],
        error_recovery=_get_error_recovery(args),
        copybook_paths=tuple(getattr(args, "copybook_path", []) or []),
        min_clone_statements=max(1, args.min_clone_statements),
        encoding=args.encoding,
        # Both halves of the layout flags: free_form alone dropped
        # --source-format fixed|free (and lucille.toml's source_format) on the
        # floor, so a tagged fixed-format member scanned as free-form.
        free_form=bool(source_format["free_form"]),
        preprocess_fixed=source_format["preprocess_fixed"],
        debug_lines=bool(source_format.get("debug_lines", False)),
        defined_symbols=_defined_symbol_pairs(args),
        abend_programs=tuple(getattr(args, "abend_programs", None) or ()),
        cache_dir=args.cache_dir,
        **_limit_kwargs(args),
    )

    try:
        report = scan_files(files, options, workers=args.workers)
    except ValueError as exc:
        # An unknown --analyzer name. argparse `choices` would reject the
        # comma-separated spelling this flag accepts, so the check lives in
        # scan_files and its message is already the one to print.
        _fail(str(exc))

    if sarif:
        from ...analysis.sarif import (
            SarifNotification,
            lint_notifications,
            lint_results,
            sarif_log,
        )

        results = []
        notes = []
        for scanned in report.ok_files:
            lint = scanned.reports.get("lint") or {}
            results += lint_results(lint, scanned.path)
            notes += lint_notifications(lint, scanned.path)
        notes += [
            SarifNotification(
                message=f"not scanned: {f.error}", level="error", file=f.path
            )
            for f in report.failed_files
        ]
        _json_out(
            sarif_log(results, notes), args.compact, getattr(args, "output", None)
        )
        if report.failed_files:
            print(
                f"warning: {len(report.failed_files)} of {len(report.files)} "
                "file(s) could not be scanned",
                file=sys.stderr,
            )
            sys.exit(2)
        return

    output = report.to_dict()
    if args.clones:
        groups = cross_file_clone_groups(
            report, min_members=max(2, args.min_clone_members)
        )
        output["cross_file_clone_groups"] = [g.to_dict() for g in groups]
        output["summary"]["cross_file_clone_group_count"] = len(groups)

    _json_out(output, args.compact, getattr(args, "output", None))

    # Like batch: a file that produced nothing to scan fails the run, so a
    # script gating on $? does not read "nothing scanned" as success (#325).
    failed = report.failed_files
    if failed:
        print(
            f"warning: {len(failed)} of {len(report.files)} file(s) could not "
            "be scanned (see the JSON output's failures)",
            file=sys.stderr,
        )
        sys.exit(2)


# -- Subcommand: diff ---------------------------------------------------------


def _build_diff_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "diff",
        help="Structurally diff two versions of a COBOL program (what changed "
        "in behavior, not which lines moved)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze diff old/PROG.cbl new/PROG.cbl\n"
            "  lu cobol analyze diff old/PROG.cbl new/PROG.cbl --format text\n"
            "  lu cobol analyze diff old/PROG.cbl new/PROG.cbl --rename-threshold 1.0"
        ),
    )
    p.add_argument("old", help="Path to the old version of the COBOL source")
    p.add_argument("new", help="Path to the new version of the COBOL source")
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    p.add_argument(
        "--rename-threshold",
        type=float,
        default=0.8,
        metavar="RATIO",
        help="How similar two unmatched bodies must be (0.0-1.0) before the "
        "pair is reported as a rename rather than a removal plus an addition "
        "(default: 0.8; 1.0 accepts only identical bodies)",
    )
    p.add_argument(
        "--expect",
        action="append",
        default=[],
        metavar="SCOPE",
        help="Expected change scope: paragraph:NAME, data:NAME, file:NAME, or "
        "bare NAME (repeatable; exits 1 on out-of-scope changes)",
    )
    p.add_argument(
        "--expect-paragraph",
        action="append",
        default=[],
        metavar="NAME",
        help="Paragraph or section name allowed to change (repeatable)",
    )
    p.add_argument(
        "--expect-data",
        action="append",
        default=[],
        metavar="NAME",
        help="Data item name (bare or qualified) allowed to change (repeatable)",
    )
    p.add_argument(
        "--expect-file",
        action="append",
        default=[],
        metavar="NAME",
        help="File (SELECT/FD) name allowed to change (repeatable)",
    )
    p.add_argument(
        "--allow-add",
        action="store_true",
        help="Allow structural additions (new paragraphs, data items, files) "
        "when checking --expect",
    )
    p.add_argument(
        "--allow-remove",
        action="store_true",
        help="Allow structural removals when checking --expect",
    )
    p.add_argument(
        "--allow-reorder",
        action="store_true",
        help="Allow paragraph, section, or data-item reorderings when checking --expect",
    )
    p.add_argument(
        "--fail-on-caveats",
        action="store_true",
        help="Exit 1 if the diff report has any completeness, parse, or input caveats",
    )
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p)
    _add_output_arg(p)
    p.set_defaults(func=_cmd_diff)


def _build_diff_expectation(args: argparse.Namespace) -> Any | None:
    """Return a ``DiffExpectation`` when any ``--expect`` guardrail flag is set."""
    expect = list(getattr(args, "expect", None) or [])
    paragraphs = list(getattr(args, "expect_paragraph", None) or [])
    data_items = list(getattr(args, "expect_data", None) or [])
    files = list(getattr(args, "expect_file", None) or [])
    allow_add = bool(getattr(args, "allow_add", False))
    allow_remove = bool(getattr(args, "allow_remove", False))
    allow_reorder = bool(getattr(args, "allow_reorder", False))
    fail_on_caveats = bool(getattr(args, "fail_on_caveats", False))
    if not (
        expect
        or paragraphs
        or data_items
        or files
        or allow_add
        or allow_remove
        or allow_reorder
        or fail_on_caveats
    ):
        return None
    from ...analysis.diff_expect import expectation_from_cli

    try:
        return expectation_from_cli(
            expect=expect,
            expect_paragraphs=paragraphs,
            expect_data=data_items,
            expect_files=files,
            allow_add=allow_add,
            allow_remove=allow_remove,
            allow_reorder=allow_reorder,
            fail_on_caveats=fail_on_caveats,
        )
    except ValueError as exc:
        _fail(str(exc))


def _stamp_diff_origin(
    change: dict[str, Any], side: str, side_args: argparse.Namespace
) -> None:
    """Give a diff change's ``<side>_location`` an ``<side>_origin``.

    With --copybook-path each side's locations count lines of its own
    copybook-expanded text; like every other report (``_emit_report``), say
    which file and line each one really is, from that side's source map.
    """
    location = change.get(f"{side}_location")
    source_map = getattr(side_args, "_expansion_source_map", None) or {}
    if isinstance(location, dict) and isinstance(location.get("line"), int):
        origin = source_map.get(location["line"])
        if origin is not None:
            change[f"{side}_origin"] = {"file": origin[0], "line": origin[1]}


def _cmd_diff(args: argparse.Namespace) -> None:
    """Diff two program versions structurally.

    Takes two positionals rather than the usual single ``file``, so it cannot
    share ``_build_analyzer_parser``. Each side is parsed through the same
    helper the single-file subcommands use, by swapping ``args.file`` -- so
    both sides honour --source-format, --dialect, --copybook-path and
    --define identically. Parsing them under different options would make the
    diff meaningless.
    """
    from ...analysis.ast_diff import ProgramDiffer
    from ...analysis.caveats import merge_caveats

    if not 0.0 <= args.rename_threshold <= 1.0:
        print(
            f"Error: --rename-threshold must be between 0.0 and 1.0, "
            f"got {args.rename_threshold}",
            file=sys.stderr,
        )
        sys.exit(2)

    expectation = _build_diff_expectation(args)

    old_args = argparse.Namespace(**{**vars(args), "file": args.old})
    new_args = argparse.Namespace(**{**vars(args), "file": args.new})
    old_ast, _ = _parse_or_fail(old_args)
    new_ast, _ = _parse_or_fail(new_args)

    report = ProgramDiffer(rename_threshold=args.rename_threshold).diff(
        old_ast, new_ast
    )

    # What each side's parse lost, which the differ cannot see.
    report.caveats = merge_caveats(
        report.caveats,
        [f"old: {c}" for c in getattr(old_args, "_parse_caveats", None) or []],
        [f"new: {c}" for c in getattr(new_args, "_parse_caveats", None) or []],
    )

    expect_report = None
    if expectation is not None:
        from ...analysis.diff_expect import check_diff_expectations

        expect_report = check_diff_expectations(report, expectation)

    if args.output_format == "text":
        text = report.to_text()
        if expect_report is not None:
            text = f"{text}\n\n{expect_report.to_text()}"
        _text_out(text, getattr(args, "output", None))
    else:
        data = report.to_dict()
        for change in data.get("changes", []):
            _stamp_diff_origin(change, "old", old_args)
            _stamp_diff_origin(change, "new", new_args)
        payload: dict[str, Any] = {"old_file": args.old, "new_file": args.new, **data}
        if expect_report is not None:
            payload["expectation"] = expect_report.to_dict()
        _json_out(payload, args.compact, getattr(args, "output", None))

    if expect_report is not None and not expect_report.passed:
        sys.exit(FINDINGS)


# -- Subcommand: codebase-graph -----------------------------------------------


def _build_codebase_graph_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "codebase-graph",
        help="Build the cross-program CALL (and CICS LINK/XCTL) graph and "
        "copybook dependency graph for a whole source tree",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze codebase-graph ./src\n"
            "  lu cobol analyze codebase-graph ./src --copybook-path ./copybooks\n"
            "  lu cobol analyze codebase-graph ./src --format mermaid -o graph.mmd\n"
            "  lu cobol analyze codebase-graph a.cbl b.cbl --format dot"
        ),
    )
    p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="Directories to walk, or any number of COBOL source files",
    )
    p.add_argument(
        "--format",
        choices=["json", "dot", "mermaid"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    p.add_argument(
        "--extension",
        action="append",
        dest="extensions",
        metavar="EXT",
        help="Source extension to walk for, repeatable (default: .cbl, .cob, .cobol)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the batch parse (default: chosen by size)",
    )
    p.add_argument(
        "--jcl",
        action="append",
        default=[],
        metavar="PATH",
        help="JCL file or directory to attach job, step, and dataset nodes "
        "and executes/reads_dataset/writes_dataset edges (repeatable)",
    )
    p.add_argument(
        "--proc-path",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory searched for cataloged JCL procedures and INCLUDE "
        "members when --jcl is used (repeatable)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_debug_lines_arg(p)
    _add_cache_args(p)
    p.set_defaults(func=_cmd_codebase_graph)


def _walk_program_files(root: str, extensions: tuple[str, ...]) -> list[str]:
    """Every COBOL source file under *root* matching *extensions* (a member
    with no division header and no PROGRAM-ID is a copybook, left out), and
    every member saved with no suffix that holds a PROGRAM-ID (a PDS
    download: ``src/PAYROLL``)."""
    from lucille.core.discovery import fill_exclusions, path_excluded

    from ...preprocess.path_resolver import may_be_program, sniff_member

    wanted = {(ext if ext.startswith(".") else f".{ext}").lower() for ext in extensions}
    found: list[str] = []
    excluded = fill_exclusions()
    for dirpath, dirnames, filenames in os.walk(Path(root)):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not path_excluded(Path(dirpath) / name, excluded)
        )
        for filename in sorted(filenames):
            path = str(Path(dirpath) / filename)
            if path_excluded(Path(path), excluded):
                continue
            suffix = Path(filename).suffix.lower()
            if suffix in wanted and may_be_program(path):
                found.append(path)
            elif (
                not suffix
                and not filename.startswith(".")
                and sniff_member(path) == "program"
            ):
                found.append(path)
    return found


_STORED_GRAPH_PARTS_LOADER: Callable[..., dict[str, Any]] | None = None


def get_stored_graph_parts_loader() -> Callable[..., dict[str, Any]] | None:
    """Return the currently registered stored graph parts loader."""
    return _STORED_GRAPH_PARTS_LOADER


def set_stored_graph_parts_loader(
    loader: Callable[..., dict[str, Any]] | None,
) -> None:
    """Register a higher-layer provider of stored graph parts (e.g. ``lu init``)."""
    global _STORED_GRAPH_PARTS_LOADER
    _STORED_GRAPH_PARTS_LOADER = loader


def _stored_graph_parts(
    args: argparse.Namespace, directory: str | None
) -> dict[str, Any]:
    """Current ``GraphPart``s from ``lu init`` / ``lu scan`` facts, if any."""
    if getattr(args, "no_disk_cache", False) or getattr(args, "debug_lines", False):
        return {}
    explicit_cache = getattr(args, "cache_dir", None)
    if explicit_cache is not None and not os.path.isdir(explicit_cache):
        return {}
    loader = getattr(args, "_stored_graph_parts", None) or _STORED_GRAPH_PARTS_LOADER
    if loader is None:
        return {}
    cache_dir = Path(explicit_cache) if explicit_cache else None
    copybook_paths = list(args.copybook_path or [])
    config = getattr(args, "_project_config", None)
    config_explicit = bool(getattr(args, "_config_explicit", False))
    cwd_root = Path.cwd().resolve()
    parts: dict[str, Any] = loader(
        cwd_root,
        copybook_paths,
        cache_dir=cache_dir,
        config=config,
        config_explicit=config_explicit,
    )
    if not parts and directory is not None:
        dir_root = Path(directory).resolve()
        if dir_root != cwd_root:
            parts = loader(
                dir_root,
                copybook_paths,
                cache_dir=cache_dir,
                config=config,
                config_explicit=config_explicit,
            )
    return dict(parts)


def _build_from_stored(
    builder: Any, files: list[str], stored: dict[str, Any]
) -> Any | None:
    """Assemble a graph from *stored* parts, parsing only stale/missing files."""
    from lucille.cobol.analysis.codebase import (
        _file_stamp,
        _part_from_cache,
        _respelled,
    )

    cache = builder._cache(builder.cache_dir) if builder.cache_dir else None
    parts: dict[str, Any] = {}
    for path in files:
        held = stored.get(str(Path(path).resolve()))
        if held is not None:
            parts[path] = _respelled(held, path)
        elif cache is not None:
            cached = _part_from_cache(cache.get(path), path)
            if cached is not None:
                parts[path] = cached
    if not parts:
        return None
    builder.begin_build()
    stale = [path for path in files if path not in parts]
    for chunk in builder._chunks(stale):
        own = {p: _file_stamp(p) for p in chunk} if cache is not None else {}
        for result in builder._parse_chunk(chunk):
            builder._reported_failures = set()
            part = builder.absorb(result)
            parts[part.path] = part
            if cache is not None:
                builder._store_part(cache, part, own.get(part.path))
    for path in stale:
        if path not in parts:
            builder._reported_failures = set()
            parts[path] = builder.absorb_missing(path)
    return builder.assemble(parts[path] for path in files)


def _build_graph(args: argparse.Namespace) -> Any:
    """Build a CodebaseGraph from the paths given on the command line.

    Directory arguments are walked, each of them; anything else is treated
    as an explicit file list. Mixing the two is rejected rather than silently
    resolved, since "walk this and also that one file" has no obvious
    right answer and guessing one would hide a typo.
    """
    from ...analysis.codebase import (
        DEFAULT_PROGRAM_EXTENSIONS,
        CodebaseGraphBuilder,
    )

    # The same guard batch and scan apply: without it parse_files' own
    # ValueError escaped as a traceback.
    if args.workers is not None and args.workers < 1:
        _fail("--workers must be >= 1")

    builder = CodebaseGraphBuilder(
        copybook_paths=list(args.copybook_path or []),
        workers=args.workers,
        debug_lines=bool(getattr(args, "debug_lines", False)),
        cache_dir=_cache_dir(args),
        jcl_paths=list(getattr(args, "jcl", None) or []),
        proc_paths=list(getattr(args, "proc_path", None) or []),
    )

    directories = [p for p in args.paths if os.path.isdir(p)]
    if directories and len(directories) != len(args.paths):
        print(
            "Error: give directories to walk or a list of files, not both",
            file=sys.stderr,
        )
        sys.exit(2)

    if directories:
        extensions = (
            tuple(args.extensions) if args.extensions else DEFAULT_PROGRAM_EXTENSIONS
        )
        # A checkout often keeps its programs in several folders: walk each.
        raw_files = [
            path
            for directory in dict.fromkeys(directories)
            for path in _walk_program_files(directory, extensions)
        ]
    else:
        # Anything that is not a directory is treated as a source file. A path
        # that does not exist is recorded in `errors` and `unresolved` (never as
        # a program), and the command then exits 2, so a mistyped name surfaces
        # instead of quietly shrinking the graph (#325).
        raw_files = list(args.paths)

    files = builder._normalize_paths(raw_files)
    stored = _stored_graph_parts(
        args, directories[0] if len(directories) == 1 else None
    )
    if stored:
        graph = _build_from_stored(builder, files, stored)
        if graph is not None:
            return graph

    return builder.build(files)


def _exit_on_graph_errors(graph: Any) -> None:
    """Exit 2, like ``batch``, when any input file failed: missing, unreadable
    or parsed with errors (#325). The output was already written."""
    if not graph.errors:
        return
    for error in graph.errors:
        if error.get("error") == "no such file or directory":
            print(f"error: no such file or directory: {error['path']}", file=sys.stderr)
    print(
        f"warning: {len(graph.errors)} file(s) failed (see the JSON output's "
        "errors); the graph is incomplete",
        file=sys.stderr,
    )
    sys.exit(2)


def _cmd_codebase_graph(args: argparse.Namespace) -> None:
    graph = _build_graph(args)

    if args.output_format == "dot":
        _verbatim_out(graph.to_dot(), getattr(args, "output", None))
    elif args.output_format == "mermaid":
        _verbatim_out(graph.to_mermaid(), getattr(args, "output", None))
    else:
        _json_out(graph.to_dict(), args.compact, getattr(args, "output", None))
    _exit_on_graph_errors(graph)


# -- Subcommand: copybook-impact ----------------------------------------------


def _build_copybook_impact_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "copybook-impact",
        help="Answer 'can I safely change this copybook?': every program that "
        "COPYs it, directly or through a nesting chain",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze copybook-impact CUSTREC ./src "
            "--copybook-path ./copybooks\n"
            "  lu cobol analyze copybook-impact CUSTREC.CPY prog1.cbl prog2.cbl"
        ),
    )
    p.add_argument("member", help="Copybook member name, file name or path")
    p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="Directories to walk, or any number of COBOL source files",
    )
    p.add_argument(
        "--extension",
        action="append",
        dest="extensions",
        metavar="EXT",
        help="Source extension to walk for, repeatable (default: .cbl, .cob, .cobol)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the batch parse (default: chosen by size)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_debug_lines_arg(p)
    _add_cache_args(p)
    p.set_defaults(func=_cmd_copybook_impact)


def _cmd_copybook_impact(args: argparse.Namespace) -> None:
    from ...analysis.codebase import CopybookImpactAnalyzer

    graph = _build_graph(args)
    report = CopybookImpactAnalyzer(graph).analyze(args.member)

    _json_out(report.to_dict(), args.compact, getattr(args, "output", None))
    _exit_on_graph_errors(graph)


# -- Subcommand: call-check ---------------------------------------------------


def _build_call_check_parser(subparsers: Subparsers) -> None:
    from ...analysis.call_interface import SEVERITIES

    p = subparsers.add_parser(
        "call-check",
        help="Check every CALL against the interface of the program it reaches, "
        "across files: argument count, BY VALUE/REFERENCE, byte lengths, "
        "usages and RETURNING",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol check calls ./src\n"
            "  lu cobol check calls ./src --copybook-path ./copybooks "
            "--fail-on error\n"
            "  lu cobol check calls CALLER.cbl SUBPGM.cbl --format text\n"
            "\n"
            "Exit codes:\n"
            "  0  the run completed (findings or not)\n"
            "  1  --fail-on was given and a finding at or above it was reported\n"
            "  2  a file was missing or failed to parse; the report is incomplete"
        ),
    )
    p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="Directories to walk, or any number of COBOL source files",
    )
    p.add_argument(
        "--extension",
        action="append",
        dest="extensions",
        metavar="EXT",
        help="Source extension to walk for, repeatable (default: .cbl, .cob, .cobol)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the batch parse (default: chosen by size)",
    )
    p.add_argument(
        "--min-severity",
        choices=list(SEVERITIES),
        default="info",
        help="Drop findings below this severity from the output (default: info)",
    )
    p.add_argument(
        "--fail-on",
        choices=list(FAIL_ON_CHOICES),
        default=NEVER,
        help="Exit 1 when a finding at or above this severity was reported "
        "(default: never)",
    )
    p.add_argument(
        "--format",
        choices=["json", "text", "sarif"],
        default="json",
        dest="output_format",
        help="json (default), one 'file:line: severity: [kind] message' "
        "line per finding plus a summary, or a SARIF 2.1.0 log (GitHub code "
        "scanning, IDE problem panes)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_debug_lines_arg(p)
    p.set_defaults(func=_cmd_call_check)


def _program_files(args: argparse.Namespace) -> list[str]:
    """The source files named on the command line: the files given, or every
    program under the one directory given (the codebase-graph rule)."""
    from ...analysis.codebase import DEFAULT_PROGRAM_EXTENSIONS
    from ...preprocess.path_resolver import may_be_program

    directories = [p for p in args.paths if os.path.isdir(p)]
    if directories and len(directories) != len(args.paths):
        _fail("give directories to walk or a list of files, not both")
    if not directories:
        missing = [p for p in args.paths if not os.path.exists(p)]
        for path in missing:
            print(f"error: no such file or directory: {path}", file=sys.stderr)
        if missing:
            sys.exit(2)
        return list(args.paths)
    extensions = tuple(args.extensions or DEFAULT_PROGRAM_EXTENSIONS)
    wanted = {(e if e.startswith(".") else f".{e}").lower() for e in extensions}
    found: list[str] = []
    for directory in dict.fromkeys(directories):
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames.sort()
            for filename in sorted(filenames):
                path = os.path.join(dirpath, filename)
                if os.path.splitext(filename)[1].lower() in wanted and may_be_program(
                    path
                ):
                    found.append(path)
    # overlapping folders (src and src/nested) list a file once
    seen: set[str] = set()
    unique = []
    for path in found:
        key = os.path.normcase(os.path.realpath(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _cmd_call_check(args: argparse.Namespace) -> None:
    from ...analysis.call_interface import CallInterfaceChecker

    if args.workers is not None and args.workers < 1:
        _fail("--workers must be >= 1")
    files = _program_files(args)
    report = CallInterfaceChecker(
        copybook_paths=list(args.copybook_path or []),
        workers=args.workers,
        debug_lines=bool(getattr(args, "debug_lines", False)),
    ).check_files(files)

    report.findings = [
        f for f in report.findings if _severity_at_least(f.severity, args.min_severity)
    ]
    # Like lint: --fail-on judges the findings shown, not those filtered out.
    if args.output_format == "text":
        _text_out(report.to_text(), getattr(args, "output", None))
    elif args.output_format == "sarif":
        from ...analysis.sarif import (
            call_check_notifications,
            call_check_results,
            sarif_log,
        )

        _json_out(
            sarif_log(call_check_results(report), call_check_notifications(report)),
            args.compact,
            getattr(args, "output", None),
        )
    else:
        _json_out(report.to_dict(), args.compact, getattr(args, "output", None))

    if report.errors:
        print(
            f"warning: {len(report.errors)} file(s) failed to parse cleanly; "
            "the report is incomplete",
            file=sys.stderr,
        )
    fail_on = getattr(args, "fail_on", NEVER)
    if exit_for((f.severity for f in report.findings), fail_on) == FINDINGS:
        sys.exit(FINDINGS)
    if report.errors:
        sys.exit(2)


# -- Subcommand: unused -------------------------------------------------------


def _build_unused_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "unused",
        help="What nothing uses: copybooks no program COPYs and programs "
        "nothing calls or runs, across a codebase; --inside: dead paragraphs "
        "and unused data items of one program",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze unused ./src --copybook-path ./copybooks --jcl ./jcl\n"
            "  lu cobol analyze unused ./src --copybook-path ./copybooks --format text\n"
            "\n"
            "  lu cobol analyze unused PROG.cbl --inside\n"
            "\n"
            "--inside looks inside one program instead: unreachable paragraphs "
            "and sections, data items never referenced and duplicate "
            "paragraphs. It takes one FILE and that report's flags "
            "(`lu cobol analyze unused --inside --help`)."
        ),
    )
    p.add_argument(
        "--inside",
        action="store_true",
        help="Inside one program: unreachable paragraphs, data items never "
        "referenced and duplicate paragraphs (one FILE)",
    )
    p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="Directories to walk, or any number of COBOL source files",
    )
    p.add_argument(
        "--jcl",
        action="append",
        default=None,
        metavar="PATH",
        help="JCL file or folder whose steps start programs (repeatable; needs "
        "lucille.jcl)",
    )
    p.add_argument(
        "--proc-path",
        action="append",
        default=None,
        metavar="DIR",
        help="Folder of cataloged PROCs, to expand EXEC PROC= steps in --jcl",
    )
    p.add_argument(
        "--extension",
        action="append",
        dest="extensions",
        metavar="EXT",
        help="Source extension to walk for, repeatable (default: .cbl, .cob, .cobol)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the batch parse (default: chosen by size)",
    )
    p.add_argument(
        "--format",
        dest="unused_format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_debug_lines_arg(p)
    _add_cache_args(p)
    p.set_defaults(func=_cmd_unused)


def _cmd_unused(args: argparse.Namespace) -> None:
    from ...analysis.unused_code import UnusedCodeAnalyzer, jcl_runs_from_files

    graph = _build_graph(args)
    runs: dict[str, list[str]] | None = None
    jcl_files = 0
    if args.jcl:
        runs, jcl_files, problems = jcl_runs_from_files(
            args.jcl, list(args.proc_path or [])
        )
        for problem in problems:
            print(f"warning: {problem}", file=sys.stderr)
    report = UnusedCodeAnalyzer(
        graph, list(args.copybook_path or []), runs, jcl_files
    ).analyze()
    if args.unused_format == "text":
        _text_out(report.to_text(), getattr(args, "output", None))
    else:
        _json_out(report.to_dict(), args.compact, getattr(args, "output", None))
    _exit_on_graph_errors(graph)
