"""Field-lineage subcommands: lineage, field-impact, widen-check."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FAIL_ON_CHOICES, FINDINGS, NEVER, exit_for
from lucille.core.lines import split_source_lines

from ...preprocess.path_resolver import sniff_member
from .._common import (
    _add_cache_args,
    _add_compact_arg,
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_output_arg,
    _add_program_arg,
    _add_source_format_args,
    _cache_dir,
    _defined_symbol_pairs,
    _fail,
    _json_out,
    _parse_or_fail,
    _severity_at_least,
    _source_format_kwargs,
    _text_out,
    _with_parse_caveats,
)
from .._help import Subparsers

# -- Subcommand: lineage ------------------------------------------------------


def _add_direction_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--direction",
        choices=["forward", "backward"],
        default="forward",
        help="forward: what the value feeds; backward: where it comes from "
        "(default: forward)",
    )


def _build_lineage_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "lineage",
        help="Field-level data lineage inside one program: every MOVE, "
        "computation, READ INTO / WRITE FROM, CALL argument and SQL host "
        "variable as a value flow, and which file / table / CALL fields "
        "reach which",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze lineage program.cbl --copybook-path ./copybooks\n"
            "  lu cobol analyze lineage program.cbl --format text\n"
            "  lu cobol analyze lineage program.cbl --field WS-AMOUNT "
            "--direction backward\n\n"
            "For forward multi-step / JCL dataset impact across programs, use "
            "'lu cobol analyze reach'."
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    p.add_argument(
        "--field",
        default=None,
        metavar="NAME",
        help="Report only what this data item feeds (or, with --direction "
        "backward, is fed by) inside the program",
    )
    _add_direction_args(p)
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_program_arg(p)
    _add_define_args(p)
    _add_output_arg(p)
    p.add_argument(
        "--summary-limit",
        type=_summary_limit,
        default=None,
        metavar="N",
        help="Most port-to-port flows the summary lists (default: 10000; "
        "'all' for no limit, 0 for none)",
    )
    p.set_defaults(func=_cmd_lineage)


def _summary_limit(value: str) -> int | str:
    if value.strip().lower() == "all":
        return "all"
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a number or 'all', got {value!r}"
        ) from None
    if limit < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return limit


def _cmd_lineage(args: argparse.Namespace) -> None:
    from ...analysis.field_lineage import FieldFlowAnalyzer, apply_source_map

    ast, _prof = _parse_or_fail(args)
    limit = getattr(args, "summary_limit", None)
    analyzer = (
        FieldFlowAnalyzer()
        if limit is None
        else FieldFlowAnalyzer(summary_limit=None if limit == "all" else limit)
    )
    report = apply_source_map(
        analyzer.analyze(ast), getattr(args, "_expansion_source_map", None)
    )
    text = getattr(args, "output_format", "json") == "text"
    if args.field:
        from ...analysis.lineage_graph import LineageGraph

        result = LineageGraph([report]).impact(
            args.field, program=report.program_id, direction=args.direction
        )
        if text:
            result.caveats = _with_parse_caveats({"caveats": result.caveats}, args)[
                "caveats"
            ]
            _text_out(result.to_text(), getattr(args, "output", None))
        else:
            _json_out(
                _with_parse_caveats(result.to_dict(), args),
                args.compact,
                getattr(args, "output", None),
            )
        return
    if text:
        report.caveats = _with_parse_caveats({"caveats": report.caveats}, args)[
            "caveats"
        ]
        _text_out(report.to_text(), getattr(args, "output", None))
        return
    _json_out(
        _with_parse_caveats(report.to_dict(), args),
        args.compact,
        getattr(args, "output", None),
    )


# -- Subcommand: field-impact -------------------------------------------------

_COBOL_EXTENSIONS = (".cbl", ".cob", ".cobol")


def _build_field_impact_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "field-impact",
        help="Field-level impact across programs: every program, table and "
        "dataset field a value reaches (or comes from), joined through "
        "JCL datasets, CALL arguments and DB2 columns",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exactly one of FIELD, --table or --dataset names the start.\n\n"
            "Examples:\n"
            "  lu cobol analyze reach --all-paths HV-TRAN-AMOUNT ./cobol --program CHKCLR "
            "--copybook-path ./copybook\n"
            "  lu cobol analyze reach --all-paths --table TRANSACTION_HIST.AMOUNT ./cobol "
            "--direction backward\n"
            "  lu cobol analyze reach --all-paths --dataset BANK.PROD.TRAN.DAILY ./cobol "
            "--jcl ./jcl --proc-path ./proc --format text\n\n"
            "Exit status: 0 when the start was found (hits or not); 1 when no "
            "source produced a report, the start matches nothing (the report "
            "is still printed), or the arguments are wrong.\n\n"
            "For statement-order forward multi-step / JCL lineage (respecting "
            "overwrites and byte intervals), use 'lu cobol analyze reach'."
        ),
    )
    p.add_argument(
        "targets",
        nargs="+",
        metavar="[FIELD] PATH",
        help="The data item to start from (omit it with --table / --dataset), "
        "then COBOL source files or directories to walk",
    )
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="PROGRAM-ID that owns FIELD (default: every program with a field "
        "of that name)",
    )
    p.add_argument("--table", default=None, metavar="TABLE.COLUMN")
    p.add_argument("--dataset", default=None, metavar="DSN")
    _add_direction_args(p)
    p.add_argument(
        "--depth",
        type=int,
        default=None,
        metavar="N",
        help="Joins between programs a path may cross (default: unlimited)",
    )
    _add_binding_args(p)
    p.add_argument(
        "--key-relationships",
        action="store_true",
        help="Also report candidate key relationships: values from one "
        "dataset or table used to look up records in another",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the parse (default: chosen by size)",
    )
    _add_cache_args(p)
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_source_format_args(p)
    _add_define_args(p)
    # What ``lu scan`` runs to fill its database: each program's report is
    # stored in --cache-dir and no question is answered (no graph is built,
    # no stored report is read back).
    p.add_argument("--store-only", action="store_true", help=argparse.SUPPRESS)
    # ``[cobol.project] extensions`` fills it: the program suffixes a folder
    # argument expands to (the scan reads the same ones).
    p.set_defaults(func=_cmd_field_impact, extensions=None)


def _add_binding_args(p: argparse.ArgumentParser) -> None:
    """``--jcl`` / ``--proc-path`` / ``--bindings``: how programs' DDs are
    bound to datasets, for the commands built on ``LineageGraph``."""
    p.add_argument(
        "--jcl",
        action="append",
        default=[],
        metavar="PATH",
        help="JCL file or directory whose DD statements bind programs to "
        "datasets (repeatable; needs lu jcl installed)",
    )
    p.add_argument(
        "--proc-path",
        action="append",
        default=None,
        metavar="DIR",
        help="Folder of cataloged PROCs (NAME.prc / NAME.jcl), or a JCLLIB "
        "base, used to expand EXEC PROC= steps in --jcl (repeatable, searched "
        "in order)",
    )
    p.add_argument(
        "--bindings",
        default=None,
        metavar="FILE.json",
        help='Bindings computed elsewhere: {"bindings": [{"program", "ddname", '
        '"dataset", "job"?, "step"?}], "passthroughs": [...]}',
    )


def _lineage_options(args: argparse.Namespace) -> Any:
    """The ``ScanOptions`` every lineage report of this run is made under."""
    from ...portfolio import ScanOptions

    source_format = _source_format_kwargs(args)
    return ScanOptions(
        analyzers=("lineage",),
        copybook_paths=tuple(args.copybook_path or []),
        free_form=bool(source_format["free_form"]),
        preprocess_fixed=source_format["preprocess_fixed"],
        debug_lines=bool(source_format.get("debug_lines", False)),
        defined_symbols=_defined_symbol_pairs(args),
        abend_programs=tuple(getattr(args, "abend_programs", None) or ()),
        cache_dir=_cache_dir(args),
    )


def _store_lineage_reports(args: argparse.Namespace, targets: list[str]) -> None:
    """``--store-only``: store the lineage report of every program under
    *targets* that has no current one in the cache; read none back."""
    from ..._stored_lineage import store_lineage_from_facts
    from ...analysis.lineage_graph import reports_from_scan
    from ...portfolio import store_reports

    options = _lineage_options(args)
    if not options.cache_dir:
        _fail("--store-only needs a cache (--cache-dir)")
    files = _cobol_files(targets, getattr(args, "extensions", None))
    # What a scan already derived is stored from its facts, not re-parsed;
    # store_reports then scans only what the facts do not cover.
    covered = store_lineage_from_facts(files, options)
    if files and len(covered) == len(files):
        return
    held, scan = store_reports(
        [f for f in files if os.path.abspath(f) not in covered],
        options,
        workers=args.workers,
    )
    reports, problems = reports_from_scan(scan)
    if held or reports or covered:
        return
    # nothing stored and nothing held: fail as a full run would
    for problem in problems:
        print(problem, file=sys.stderr)
    _fail("no COBOL program under the given paths produced a lineage report")


def _lineage_reports(
    args: argparse.Namespace, targets: list[str]
) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """Every lineage report under *targets*, the problems (files that
    produced none) and the unresolved-copybook caveat (``None`` when every
    COPY expanded); exits when there is no report at all."""
    from ...analysis.lineage_graph import reports_from_scan
    from ...portfolio import scan_files

    files = _cobol_files(targets, getattr(args, "extensions", None))
    scan = scan_files(files, _lineage_options(args), workers=args.workers)
    reports, problems = reports_from_scan(scan)
    # Statements a parse dropped hide flows no lineage report can see.
    args._scan_parse_caveats = [
        f"{os.path.basename(f.path)}: {caveat}"
        for f in scan.files
        for caveat in f.parse_caveats
    ]
    if not reports:
        for problem in problems:
            print(problem, file=sys.stderr)
        _fail("no COBOL program under the given paths produced a lineage report")
    return reports, problems, _unresolved_copybook_caveat(scan)


def _unresolved_copybook_caveat(scan: Any) -> str | None:
    """One caveat naming the program files whose copybooks did not all
    expand, or ``None``.

    A field declared in a member that was not expanded is invisible to the
    lineage graph, so field-impact and widen-check silently covered fewer
    programs (GenApp: 2 of the 21 that COPY LGCMAREA) with ``problems: []``.
    The MCP ``impact_of_change`` tool already says this; so does the CLI now.
    """
    files: list[str] = []
    members: list[str] = []
    for file_scan in scan.files:
        if file_scan.error is not None:
            continue  # already a problem of its own
        names = list(getattr(file_scan, "unexpanded_copybooks", None) or [])
        if not names and file_scan.copybook_error is None:
            continue
        files.append(os.path.basename(file_scan.path))
        for name in names:
            if name not in members:
                members.append(name)
    if not files:
        return None

    def _shown(items: list[str], limit: int) -> str:
        head = ", ".join(items[:limit])
        return head + (f", and {len(items) - limit} more" if len(items) > limit else "")

    named = f" (members: {_shown(members, 8)})" if members else ""
    return (
        f"copybooks not expanded in {len(files)} program file(s): "
        f"{_shown(files, 5)}{named}; field flows in those members are missing, "
        "so programs that use the field only through them are not reported -- "
        "pass --copybook-path DIR for the folders that hold them"
    )


def _missing_field_hint(copybook_caveat: str | None) -> str:
    """The "no such field" error's tail when copybooks went unexpanded: the
    field may well be declared in one of them."""
    if copybook_caveat is None:
        return ""
    return (
        "; it may be declared in a copybook that was not expanded -- " + copybook_caveat
    )


def _cobol_files(paths: list[str], extensions: list[str] | None = None) -> list[str]:
    """*paths*, each folder expanded to its COBOL programs: the default
    suffixes plus *extensions* (``[cobol.project] extensions``)."""
    from lucille.core.discovery import fill_exclusions, path_excluded

    excluded = fill_exclusions()
    suffixes = _COBOL_EXTENSIONS + tuple(
        (e if e.startswith(".") else f".{e}").lower() for e in extensions or ()
    )
    files: list[str] = []
    for raw in paths:
        if path_excluded(Path(raw), excluded):
            continue
        if os.path.isdir(raw):
            for root, dirs, names in os.walk(raw):
                dirs[:] = sorted(
                    d for d in dirs if not path_excluded(Path(root) / d, excluded)
                )
                files += [
                    os.path.join(root, n)
                    for n in sorted(names)
                    if not path_excluded(Path(root) / n, excluded)
                    and (
                        n.lower().endswith(suffixes)
                        or (
                            "." not in n
                            and sniff_member(os.path.join(root, n)) == "program"
                        )
                    )
                ]
        else:
            files.append(raw)
    return files


def _json_rows(value: Any, key: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        _fail(f'--bindings: "{key}" must be a list of objects')
    for index, row in enumerate(value):
        if not isinstance(row, dict):
            _fail(f'--bindings: "{key}"[{index}] is not an object: {row!r}')
    return value


def _binding_rows(value: Any) -> list[dict[str, Any]]:
    """The usable ``--bindings`` rows. A row with no ``program`` or no
    ``dataset`` binds nothing (``lu jcl analyze programs --bindings`` writes such
    rows for SYSOUT / DUMMY DDs and ``EXEC proc`` steps) and is skipped; a
    row that is not a binding at all is an error naming it."""
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(_json_rows(value, "bindings")):
        for field in ("program", "ddname", "dataset", "job", "step"):
            if row.get(field) is not None and not isinstance(row[field], str):
                _fail(
                    f'--bindings: "bindings"[{index}]: "{field}" must be a '
                    f"string: {row!r}"
                )
        if not row.get("ddname"):
            _fail(f'--bindings: "bindings"[{index}] has no "ddname": {row!r}')
        if row.get("program") and row.get("dataset"):
            rows.append(row)
    return rows


def _passthrough_rows(value: Any) -> list[dict[str, Any]]:
    rows = _json_rows(value, "passthroughs")
    for index, row in enumerate(rows):
        for field in ("input", "output"):
            if not isinstance(row.get(field), str) or not row[field]:
                _fail(
                    f'--bindings: "passthroughs"[{index}] needs a string '
                    f'"{field}": {row!r}'
                )
        ranges = row.get("aggregate_ranges") or []
        if not isinstance(ranges, list) or not all(
            isinstance(r, list)
            and len(r) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) for n in r)
            for r in ranges
        ):
            _fail(
                f'--bindings: "passthroughs"[{index}]: "aggregate_ranges" must '
                f"be a list of [offset, length] pairs: {row!r}"
            )
    return rows


def _load_bindings(
    args: argparse.Namespace,
) -> tuple[list[Any], list[Any], list[str], list[str]]:
    """Bindings, pass-throughs, problems (files not read) and caveats (JCL
    steps whose flow could not be read)."""
    bindings: list[Any] = []
    passthroughs: list[Any] = []
    problems: list[str] = []
    caveats: list[str] = []
    if args.bindings:
        try:
            with open(args.bindings, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            _fail(f"--bindings could not be read: {exc}")
        if not isinstance(data, dict):
            _fail("--bindings must hold a JSON object")
        bindings += _binding_rows(data.get("bindings"))
        passthroughs += _passthrough_rows(data.get("passthroughs"))
    if args.jcl:
        from ...analysis.lineage_jcl import bindings_from_jobs, load_jobs

        jobs, problems = load_jobs(args.jcl, proc_path=args.proc_path)
        found, carried = bindings_from_jobs(jobs, caveats)
        bindings += found
        passthroughs += carried
    return bindings, passthroughs, problems, caveats


def _check_field_impact_limits(args: argparse.Namespace) -> None:
    if args.workers is not None and args.workers < 1:
        _fail("--workers must be >= 1")
    if args.depth is not None and args.depth < 0:
        _fail("--depth must be >= 0")


def _emit_field_impact_output(
    args: argparse.Namespace,
    result: Any,
    graph: Any,
    relationships: list[Any],
    all_problems: list[str],
) -> None:
    """Format and print field-impact output in text or JSON format."""
    if args.output_format == "text":
        text = result.to_text()
        if relationships:
            text += "\nKey relationships:\n" + "".join(
                f"  {k.source} -> {k.key}  ({k.program} line {k.line})\n"
                for k in relationships
            )
        if graph.unjoined:
            text += "\nUnjoined:\n" + "".join(f"  - {u}\n" for u in graph.unjoined)
        if all_problems:
            text += "\nProblems:\n" + "".join(f"  - {p}\n" for p in all_problems)
        _text_out(text, getattr(args, "output", None))
        return
    output = result.to_dict()
    output["graph"] = graph.to_dict()
    output["problems"] = all_problems
    if args.key_relationships:
        output["key_relationships"] = [k.to_dict() for k in relationships]
    _json_out(output, args.compact, getattr(args, "output", None))


def _cmd_field_impact(args: argparse.Namespace) -> None:
    from ...analysis.lineage_graph import LineageGraph

    starts = sum(bool(x) for x in (args.table, args.dataset))
    if starts > 1:
        _fail("give at most one of --table and --dataset")
    targets = list(args.targets)
    field_name = None if starts else targets.pop(0)
    if not targets:
        _fail("no COBOL sources given")
    _check_field_impact_limits(args)

    if getattr(args, "store_only", False):
        _store_lineage_reports(args, targets)
        return
    reports, problems, copybook_caveat = _lineage_reports(args, targets)
    bindings, passthroughs, jcl_problems, jcl_caveats = _load_bindings(args)
    graph = LineageGraph(reports, bindings, passthroughs, join_caveats=jcl_caveats)

    if args.table:
        result = graph.impact_table(args.table, args.direction, args.depth)
    elif args.dataset:
        result = graph.impact_dataset(args.dataset, args.direction, args.depth)
    else:
        assert field_name is not None
        result = graph.impact(field_name, args.program, args.direction, args.depth)
    if copybook_caveat is not None:
        result.caveats.insert(0, copybook_caveat)
    result.caveats.extend(getattr(args, "_scan_parse_caveats", None) or [])

    relationships = graph.key_relationships() if args.key_relationships else []
    _emit_field_impact_output(
        args, result, graph, relationships, problems + jcl_problems
    )
    if not result.start_found:
        # The report above says so too; the exit code is for scripts.
        _fail(
            f"{', '.join(result.start)}: no such field in any report"
            + _missing_field_hint(copybook_caveat)
        )


# -- Subcommand: widen-check --------------------------------------------------


def _build_widen_check_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "widen-check",
        help="What a PICTURE change to one field breaks across programs: "
        "every receiver that truncates the new value, and every record, "
        "file, dataset, CALL and REDEFINES whose layout must change with it",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol check widen CUST-ID --to '9(9)' ./cobol "
            "--copybook-path ./copybook\n"
            "  lu cobol check widen WS-AMT --to 'S9(11)V99' --usage COMP-3 "
            "./cobol --program PAYCALC --jcl ./jcl --format text\n\n"
            "A narrowing (--to smaller than today) is checked the other way: "
            "every field that feeds FIELD with more than the new PICTURE holds."
            "\n\nExit status:\n"
            "  0  checked (findings or not)\n"
            "  1  --fail-on was given and a finding at or above it was reported\n"
            "  2  no source produced a report, FIELD matches nothing, or the "
            "arguments are wrong"
        ),
    )
    p.add_argument("field", metavar="FIELD", help="The data item to change")
    p.add_argument(
        "targets",
        nargs="+",
        metavar="PATH",
        help="COBOL source files or directories to walk",
    )
    p.add_argument(
        "--to",
        required=True,
        dest="new_picture",
        metavar="PIC",
        help="The new PICTURE, e.g. '9(9)' or 'PIC S9(7)V99'",
    )
    p.add_argument(
        "--usage",
        default=None,
        dest="new_usage",
        metavar="USAGE",
        help="The new USAGE (default: the field keeps its own)",
    )
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="PROGRAM-ID that owns FIELD (default: every program with a field "
        "of that name)",
    )
    p.add_argument(
        "--depth",
        type=int,
        default=None,
        metavar="N",
        help="Joins between programs a value path may cross (default: unlimited)",
    )
    _add_binding_args(p)
    p.add_argument(
        "--min-severity",
        choices=["error", "warning", "info"],
        default="info",
        help="Report only findings at or above this severity (default: info)",
    )
    p.add_argument(
        "--fail-on",
        choices=list(FAIL_ON_CHOICES),
        default=NEVER,
        help="Exit 1 when a reported finding is at or above this severity "
        "(default: never)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Worker processes for the parse (default: chosen by size)",
    )
    _add_cache_args(p)
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_source_format_args(p)
    _add_define_args(p)
    p.set_defaults(func=_cmd_widen_check, extensions=None)


def _cmd_widen_check(args: argparse.Namespace) -> None:
    from ...analysis.field_widening import (
        FieldWideningAnalyzer,
        normalize_picture,
        picture_problem,
    )
    from ...analysis.lineage_graph import LineageGraph

    targets = list(args.targets)
    field_name = args.field
    if args.workers is not None and args.workers < 1:
        _fail("--workers must be >= 1")
    if args.depth is not None and args.depth < 0:
        _fail("--depth must be >= 0")
    bad_picture = picture_problem(normalize_picture(args.new_picture))
    if bad_picture is not None:
        _fail(f"--to: {bad_picture}")
    reports, problems, copybook_caveat = _lineage_reports(args, targets)
    bindings, passthroughs, jcl_problems, jcl_caveats = _load_bindings(args)
    graph = LineageGraph(reports, bindings, passthroughs, join_caveats=jcl_caveats)
    report = FieldWideningAnalyzer(graph).analyze(
        field_name,
        args.new_picture,
        program=args.program,
        new_usage=args.new_usage,
        depth=args.depth,
    )
    if copybook_caveat is not None:
        report.caveats.insert(0, copybook_caveat)
    report.caveats.extend(getattr(args, "_scan_parse_caveats", None) or [])
    report.findings = [
        f for f in report.findings if _severity_at_least(f.severity, args.min_severity)
    ]
    all_problems = problems + jcl_problems
    if args.output_format == "text":
        text = report.to_text()
        if all_problems:
            text += "Problems:\n" + "".join(f"  - {p}\n" for p in all_problems)
        _text_out(text, getattr(args, "output", None))
    else:
        output = report.to_dict()
        output["problems"] = all_problems
        _json_out(output, args.compact, getattr(args, "output", None))
    if not report.start_found:
        _fail(
            f"{field_name.upper()}: no such field in any report"
            + _missing_field_hint(copybook_caveat)
        )
    if not report.starts:
        _fail(f"{field_name.upper()}: nothing to check (see caveats)")
    if exit_for((f.severity for f in report.findings), args.fail_on) == FINDINGS:
        sys.exit(FINDINGS)


# -- Subcommand: reach --------------------------------------------------------


def _build_reach_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "reach",
        help="Which output fields a change to one field would change, "
        "following statement order (PERFORMs, overwrites, clears) and "
        "joining job steps through JCL datasets byte by byte",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "reach follows the program in the order it runs: a value "
            "overwritten before the WRITE, or moved only by a paragraph never "
            "performed, does not count. Decisions that read the value are "
            "listed, and what they control counts as reached. --all-paths "
            "lists every place the value could ever flow instead, whatever "
            "the order, and takes that report's flags (--table, --direction, "
            "--depth; `lu cobol analyze reach --all-paths --help`).\n\n"
            "Examples:\n"
            "  lu cobol analyze reach IN-BAL src/ --program PAYEDIT\n"
            "  lu cobol analyze reach IN-BAL src/ --program PAYEDIT --jcl jcl/ "
            "--format text\n"
            "  lu cobol analyze reach IN-BAL src/ --dataset PROD.CUST.MASTER "
            "--jcl jcl/\n"
            "  lu cobol analyze reach CUST-ID src/ --all-paths\n\n"
            "Exit status: 0 when the start was found; 1 when it was not, or "
            "the arguments are wrong."
        ),
    )
    p.add_argument("field", metavar="FIELD", help="The data item that changes")
    p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="COBOL source files or directories to walk",
    )
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="PROGRAM-ID that owns FIELD (default: every program declaring it)",
    )
    p.add_argument(
        "--dataset",
        default=None,
        metavar="DSN",
        help="Start in every program a job step binds to this input dataset "
        "(FIELD is a field of its record): every job reading it is followed",
    )
    p.add_argument(
        "--all-paths",
        action="store_true",
        help="Every program, table and dataset field the value could reach "
        "(or come from), whatever the statement order",
    )
    _add_binding_args(p)
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    _add_compact_arg(p)
    _add_copybook_args(p)
    _add_output_arg(p)
    _add_dialect_arg(p)
    _add_encoding_arg(p)
    _add_error_recovery_arg(p)
    _add_source_format_args(p)
    _add_define_args(p)
    _add_cache_args(p)
    p.set_defaults(func=_cmd_reach, extensions=None)


def _origin_of(
    path: str, source_map: dict[int, tuple[str, int]] | None
) -> Callable[[int], tuple[str, int] | None]:
    """Line of the parsed text -> (file as the user would type it, line)."""

    def shown(file: str) -> str:
        try:
            rel = os.path.relpath(file)
        except ValueError:  # pragma: no cover - another drive on Windows
            return file
        return file if rel.startswith("..") else rel

    if not source_map:
        here = shown(path)
        return lambda line: (here, line)

    def origin(line: int) -> tuple[str, int] | None:
        found = source_map.get(line)
        return (shown(found[0]), found[1]) if found else None

    return origin


_PROGRAM_ID_LINE = re.compile(
    r"\bPROGRAM-ID\s*\.?\s*['\"]?([A-Z0-9][A-Z0-9-]*)", re.IGNORECASE
)


def _spelled_program_id(path: str) -> str | None:
    """The PROGRAM-ID *path* spells on its first PROGRAM-ID line that is
    not a comment, upper case, read without parsing; None when it spells
    none (or cannot be read)."""
    from lucille.core.source_io import read_source

    from ..._source_text.columns import is_fixed_comment_line

    try:
        text = read_source(path)
    except (OSError, UnicodeError):
        return None
    if "PROGRAM-ID" not in text.upper():
        return None
    for line in split_source_lines(text):
        if is_fixed_comment_line(line) or line.lstrip().startswith("*>"):
            continue
        found = _PROGRAM_ID_LINE.search(line)
        if found:
            return found.group(1).upper()
    return None


class _ReachPrograms(Mapping[str, Any]):
    """PROGRAM-ID -> AST over the files given to ``reach``, each file
    parsed when a program it may hold is first asked for.

    ``reach`` follows a value from a start through the job steps it
    reaches: in a checkout of thousands of programs that is a handful, and
    parsing the rest is most of the time the command takes. The files are
    read once for the PROGRAM-ID they spell; a name is looked up among the
    files that spell it or carry it as file stem, and the parser's own
    PROGRAM-ID decides, as when every file is parsed. A file that spells
    none is parsed at once. Problems and parse caveats are those of the
    files parsed: the others take no part in the answer.
    """

    #: `reach_across_jobs` reads it one program at a time, uncopied.
    loads_on_demand = True

    def __init__(self, args: argparse.Namespace, files: list[str], lazy: bool) -> None:
        self._args = args
        self.asts: dict[str, Any] = {}
        self.origins: dict[str, Any] = {}
        #: (PROGRAM-ID the file holds, or None when it did not parse; text)
        self._problems: list[tuple[str | None, str]] = []
        self._lost: list[tuple[str, str]] = []
        self._lazy = lazy
        self._asked: set[str] = set()
        self._files: dict[str, list[str]] = {}
        self._order = {path: number for number, path in enumerate(files)}
        self._parsed: set[str] = set()
        for path in files:
            spelled = _spelled_program_id(path) if lazy else None
            if spelled is None:
                self._parse(path)
                continue
            stem = os.path.splitext(os.path.basename(path))[0].upper()
            for name in dict.fromkeys((spelled, stem)):
                self._files.setdefault(name, []).append(path)

    def _parse(self, path: str) -> None:
        from ...analysis.caveats import parse_caveats
        from .._common import _UNEXPANDED_COPY, _do_parse

        self._parsed.add(path)
        one = argparse.Namespace(**vars(self._args))
        one.file = path
        result, _prof = _do_parse(one)
        if result.ast is None:
            self._problems.append((None, f"{path}: not parsed"))
            return
        name = (result.ast.program_name or os.path.basename(path)).upper()
        # What the parse lost (a dropped statement, a COPY not expanded)
        # hides flows no analysis of the tree can see.
        self._lost += [
            (name, f"{os.path.basename(path)}: {caveat}")
            for caveat in parse_caveats(
                len(result.errors), getattr(result, "warnings", None)
            )
        ]
        members = [
            m.group(1)
            for m in map(_UNEXPANDED_COPY.match, map(str, result.warnings or []))
            if m
        ]
        if members:
            self._lost.append(
                (
                    name,
                    f"{os.path.basename(path)}: copybooks not expanded "
                    f"({', '.join(dict.fromkeys(members))}); flows through their "
                    "fields are missing -- pass --copybook-path DIR",
                )
            )
        if name in self.asts:
            self._problems.append(
                (name, f"{path}: PROGRAM-ID {name} already read; skipped")
            )
            return
        self.asts[name] = result.ast
        self.origins[name] = _origin_of(
            path, getattr(result, "expansion_source_map", None)
        )

    def _related(self, name: str | None) -> bool:
        """Whether a problem with program *name* (None: a file that did not
        parse, which may be a program the flow asked for and did not find)
        can touch the answer."""
        if not self._lazy:
            return True
        if name is None:
            return bool(self._asked - set(self.asts))
        return name in self._asked

    @property
    def problems(self) -> list[str]:
        """Problems of the files the flow asked for (all of them when every
        file was parsed)."""
        return [text for name, text in self._problems if self._related(name)]

    @property
    def lost(self) -> list[str]:
        return [text for name, text in self._lost if self._related(name)]

    def __getitem__(self, name: str) -> Any:
        key = name.upper()
        self._asked.add(key)
        for path in self._files.pop(key, []):
            if path not in self._parsed:
                self._parse(path)
        return self.asts[key]

    def __iter__(self) -> Iterator[str]:
        return iter(dict.fromkeys([*self.asts, *self._files]))

    def __len__(self) -> int:
        return len(set(self.asts) | set(self._files))


def _related_jcl_problems(problems: list[str], report: Any) -> list[str]:
    """The JCL problems (``FILE: what``) of members that name a dataset or
    a program of *report*'s flow, and one line counting the rest: a member
    that names none of them cannot add a step to this answer, and in a
    large checkout such lines bury it."""
    from lucille.core.source_io import read_source

    names = {r.program.upper() for r in report.runs}
    names |= {d for d in (*report.datasets, report.dataset or "") if d and "/" not in d}
    kept: list[str] = []
    others = 0
    for problem in problems:
        path = problem.partition(": ")[0]
        try:
            text = read_source(path).upper() if os.path.isfile(path) else None
        except (OSError, UnicodeError):
            text = None
        if text is None or any(name in text for name in names):
            kept.append(problem)
        else:
            others += 1
    if others:
        kept.append(
            f"{others} other JCL member{'s' if others > 1 else ''} with problems "
            "left out: they name no dataset or program of this answer "
            "(`lu jcl lint` lists them)"
        )
    return kept


class _KeptPrograms:
    """The programs of the files given to ``reach`` when no program or
    dataset names where the flow starts: every program FIELD can be found
    in is a start. Which ones those are, each file's PROGRAM-ID and what
    its parse lost come from the rows kept per file
    (:class:`~._reach_files.ReachFiles`), so only the programs the flow
    gets to are parsed, and the answer says about the others what it says
    when every file is parsed."""

    def __init__(self, args: argparse.Namespace, files: list[str]) -> None:
        from ...analysis.value_reach import may_start
        from ...analysis.value_reach_jobs import LazyPrograms
        from ._reach_files import ReachFiles

        self._reader = ReachFiles(args)
        self._path_of: dict[str, str] = {}
        self.origins: dict[str, Any] = {}
        self.declaring: set[str] = set()
        self.problems: list[str] = []
        self.lost: list[str] = []
        for path in files:
            row = self._reader.read(path)
            if row is None:
                self.problems.append(f"{path}: not parsed")
                continue
            self.lost += row["lost"]
            name = row["name"]
            if name in self._path_of:
                self.problems.append(f"{path}: PROGRAM-ID {name} already read; skipped")
                continue
            self._path_of[name] = path
            if may_start(row["names"], args.field):
                self.declaring.add(name)
        self.programs = LazyPrograms(self._path_of, self._load)

    def _load(self, name: str) -> Any:
        found = self._reader.tree(self._path_of[name])
        if found is None:
            return None
        self.origins[name] = found[1]
        return found[0]


def _cmd_reach(args: argparse.Namespace) -> None:
    from ...analysis.lineage_graph import DatasetBinding, Passthrough
    from ...analysis.value_reach_jobs import reach_across_jobs

    files = _cobol_files(args.paths, args.extensions)
    if not files:
        _fail("no COBOL sources given")
    # With a start (a program or a dataset) the flow names the programs it
    # needs; without one every program declaring FIELD is a start.
    lazy = bool(args.program or args.dataset)
    source: Any = (
        _ReachPrograms(args, files, lazy=True) if lazy else _KeptPrograms(args, files)
    )
    asts = source if lazy else source.programs
    bindings, passthroughs, jcl_problems, jcl_caveats = _load_bindings(args)
    # A --bindings file gives rows; the flow reads bindings.
    bindings = [
        DatasetBinding.from_dict(b) if isinstance(b, dict) else b for b in bindings
    ]
    passthroughs = [
        Passthrough.from_dict(p) if isinstance(p, dict) else p for p in passthroughs
    ]
    report = reach_across_jobs(
        asts,
        args.field,
        program=args.program,
        bindings=bindings,
        passthroughs=passthroughs,
        join_caveats=jcl_caveats,
        origins=source.origins,
        dataset=args.dataset,
        declaring=None if lazy else source.declaring,
    )
    report.caveats[:0] = source.lost
    if lazy:
        jcl_problems = _related_jcl_problems(jcl_problems, report)
    all_problems = source.problems + jcl_problems
    if args.output_format == "text":
        _text_out(report.to_text(all_problems), getattr(args, "output", None))
    else:
        output = report.to_dict()
        output["problems"] = all_problems
        _json_out(output, args.compact, getattr(args, "output", None))
    if not report.start_found:
        _fail(f"{args.field}: no such field in the programs given")
