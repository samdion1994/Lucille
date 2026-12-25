"""Single-program analyzer subcommands."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.config import ConfigError, find_config
from lucille.core.wrappers import Wrapper, load_wrappers

from ...parser import parse_cobol
from .._common import (
    _DIALECT_MAP,
    _add_compact_arg,
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_min_clone_statements_arg,
    _add_output_arg,
    _add_profiling_args,
    _add_program_arg,
    _add_source_format_args,
    _emit_report,
    _fail,
    _get_error_recovery,
    _json_out,
    _parse_defines,
    _parse_or_fail,
    _parse_result_or_fail,
    _read_source,
    _source_format_kwargs,
    _text_out,
    _with_parse_caveats,
)
from .._help import Subparsers


def _cmd_analyze(args: argparse.Namespace) -> None:
    from ...analysis.caveats import input_caveats, merge_caveats
    from ...analysis.value_tracker import DynamicCallAnalyzer

    ast, prof = _parse_or_fail(args)

    analyzer = DynamicCallAnalyzer()
    analyzer.analyze(ast)

    # Collect dynamic call information
    calls = []
    for stmt in ast.find_all_by_type("CallStatement"):
        entry: dict[str, Any] = {
            "called_program": stmt.called_program,
            "is_dynamic": stmt.is_dynamic,
        }
        if stmt.is_dynamic:
            entry["possible_values"] = stmt.possible_values
            # DynamicCallAnalyzer marks a value set it could not fully
            # resolve (an untracked identifier MOVE source, ...) so the
            # list must not be presented as exhaustive.
            if stmt.get_metadata("possible_values_incomplete"):
                entry["possible_values_incomplete"] = True
        calls.append(entry)

    incomplete = [
        f"{c['called_program']}" for c in calls if c.get("possible_values_incomplete")
    ]
    caveats = merge_caveats(
        input_caveats(ast),
        (
            [
                f"{len(incomplete)} dynamic CALL(s) whose possible_values may be "
                f"incomplete: {', '.join(incomplete)}"
            ]
            if incomplete
            else []
        ),
    )
    _emit_report({"calls": calls, "caveats": caveats}, args, prof, ast)


# -- Subcommand: unused-variables ---------------------------------------------


def _build_unused_variables_parser(
    subparsers: Subparsers,
) -> None:
    p = subparsers.add_parser(
        "unused-variables",
        help="Detect DATA DIVISION items never referenced in PROCEDURE DIVISION",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze unused-variables program.cbl\n"
            "  lu cobol analyze unused-variables program.cbl --copybook-path ./copybooks "
            "--exclude-copybook-variables"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p)
    _add_output_arg(p)
    _add_profiling_args(p)
    _add_program_arg(p)
    p.add_argument(
        "--exclude-copybook-variables",
        action="store_true",
        help=(
            "Exclude unused items that originated from an expanded COPY "
            "statement. Only takes effect together with --copybook-path "
            "(copybook origin is determined by diffing declared items "
            "against an unexpanded parse of the same source); a no-op "
            "otherwise, with a warning on stderr."
        ),
    )
    p.set_defaults(func=_cmd_unused_variables)


def _parse_without_copybook_expansion(args: argparse.Namespace) -> Any:
    """Parse *args.file* the same way ``_do_parse`` does, but never
    expanding COPY statements.

    Used by ``_cmd_unused_variables`` to determine which declared data
    items came from a copybook: ``expand_copybooks``'s own
    ``preserve_source_locations`` line-tracking is not implemented (see
    ``UnusedVariableAnalyzer``'s docstring), so provenance is instead
    determined by set-difference -- names declared in the expanded AST but
    not in this unexpanded one must have come from an expanded COPY.
    """
    source = _read_source(args.file, getattr(args, "encoding", None))
    dialect = _DIALECT_MAP[args.dialect]
    error_recovery = _get_error_recovery(args)
    defines = _parse_defines(getattr(args, "define", []))

    if defines:
        from ...preprocess import preprocess_conditional_compilation

        # Its warnings are dropped: the expanded parse already printed the
        # same ones for this file (_do_parse).
        source = preprocess_conditional_compilation(
            source,
            defines,
            warnings=[],
            keep_source_format_directives=True,
            fixed_format=_source_format_kwargs(args)["preprocess_fixed"],
        )

    parse_kwargs: dict[str, Any] = {
        "dialect": dialect,
        "error_recovery": error_recovery,
        **_source_format_kwargs(args),
    }
    return parse_cobol(source, filename=args.file, **parse_kwargs)


def _copybook_item_names(args: argparse.Namespace, ast: Any) -> set[str] | None:
    """Names of the data items in *ast* that came from a COPY, or None.

    Worked out by parsing the file again without copybook expansion and
    subtracting its own declarations; None without ``--copybook-path`` or
    when that second parse fails (with a warning).
    """
    from ...analysis.unused_variables import collect_declared_items

    if not getattr(args, "copybook_path", []):
        return None
    unexpanded_result = _parse_without_copybook_expansion(args)
    if unexpanded_result.ast is None:
        print(
            f"warning: {args.file} could not be parsed without copybook "
            "expansion; copybook-origin detection disabled",
            file=sys.stderr,
        )
        return None
    # `ast` is already narrowed when --program named a unit; narrow the
    # unexpanded parse the same way, or another unit's own declaration of a
    # name would subtract from this one's set.
    local_root = unexpanded_result.ast
    wanted = getattr(args, "program", None)
    if wanted:
        local_root = local_root.find_program_unit(wanted) or local_root
    local_names = {item.name.upper() for item in collect_declared_items(local_root)}
    expanded_names = {item.name.upper() for item in collect_declared_items(ast)}
    return expanded_names - local_names


def _cmd_unused_variables(args: argparse.Namespace) -> None:
    from ...analysis.unused_variables import UnusedVariableAnalyzer

    result, prof = _parse_result_or_fail(args)
    ast = result.ast

    exclude_copybook = getattr(args, "exclude_copybook_variables", False)
    copybook_item_names = _copybook_item_names(args, ast)
    if not getattr(args, "copybook_path", []) and exclude_copybook:
        print(
            "warning: --exclude-copybook-variables has no effect without "
            "--copybook-path",
            file=sys.stderr,
        )

    analyzer = UnusedVariableAnalyzer()
    report = analyzer.analyze(
        ast,
        include_copybook_variables=not exclude_copybook,
        copybook_item_names=copybook_item_names,
    )

    # Locations count lines of the copybook-expanded text; _emit_report
    # stamps where each item really is, the way lint does.
    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: program-flow -------------------------------------------------


def _build_program_flow_parser(
    subparsers: Subparsers,
) -> None:
    p = subparsers.add_parser(
        "program-flow",
        help="Display program control flow graph (paragraphs, PERFORM, GO TO, CALL)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze program-flow program.cbl\n"
            "  lu cobol analyze program-flow program.cbl --format mermaid"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    p.add_argument(
        "--format",
        choices=["json", "mermaid", "dot"],
        default="json",
        metavar="FORMAT",
        help="Output format: json (default), mermaid (Mermaid flowchart), or dot (Graphviz DOT)",
    )
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p)
    _add_output_arg(p)
    _add_profiling_args(p)
    _add_program_arg(p)
    p.set_defaults(func=_cmd_program_flow)


def _cmd_program_flow(args: argparse.Namespace) -> None:
    from ...analysis.program_flow import ProgramFlowAnalyzer

    ast, prof = _parse_or_fail(args)

    analyzer = ProgramFlowAnalyzer()
    report = analyzer.analyze(ast)

    fmt = getattr(args, "format", "json")
    output_path = getattr(args, "output", None)

    if prof is not None and fmt != "json":
        # Text flowchart formats have nowhere to embed the profiling dict;
        # dropping it silently would make --profile look like a no-op.
        print(
            "warning: --profile metrics are only included in --format json "
            "output; ignoring for --format " + fmt,
            file=sys.stderr,
        )

    if fmt == "mermaid":
        from ...generators.flowchart import FlowchartOptions, MermaidFlowchartGenerator

        gen = MermaidFlowchartGenerator()
        _text_out(gen.generate(report, FlowchartOptions()), output_path)
    elif fmt == "dot":
        from ...generators.flowchart import DotFlowchartGenerator, FlowchartOptions

        gen = DotFlowchartGenerator()  # type: ignore[assignment]
        _text_out(gen.generate(report, FlowchartOptions()), output_path)
    else:
        _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: recursion-check -----------------------------------------------


def _cmd_recursion_check(args: argparse.Namespace) -> None:
    from ...analysis.recursion_risk import RecursionRiskAnalyzer

    ast, prof = _parse_or_fail(args)

    report = RecursionRiskAnalyzer().analyze(ast)

    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: health ---------------------------------------------------------


def _cmd_health(args: argparse.Namespace) -> None:
    from ...analysis.technical_debt import TechnicalDebtAnalyzer

    result, prof = _parse_result_or_fail(args)
    ast = result.ast

    from ...portfolio import unexpanded_members

    # A partial AST is a quiet one: a file that mostly failed to parse used
    # to grade "A". With the error count the grade is withheld (#397); a
    # COPY member not found keeps the grade with a caveat naming it (#897).
    report = TechnicalDebtAnalyzer().analyze(
        ast,
        parse_error_count=len(result.errors),
        unexpanded_copybooks=unexpanded_members(result),
    )

    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: redundancy ---------------------------------------------------


def _build_redundancy_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "redundancy",
        help=(
            "Report dead code, unused variables and duplicate-paragraph "
            "clone groups, with a structural digest per paragraph"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze unused --inside program.cbl\n"
            "  lu cobol analyze unused --inside program.cbl --min-clone-statements 5"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_program_arg(p)
    _add_define_args(p)
    _add_output_arg(p)
    _add_profiling_args(p)
    _add_min_clone_statements_arg(p)
    p.set_defaults(func=_cmd_redundancy)


def _cmd_redundancy(args: argparse.Namespace) -> None:
    from ...analysis.redundancy import RedundancyAnalyzer

    ast, prof = _parse_or_fail(args)

    report = RedundancyAnalyzer().analyze(
        ast,
        min_clone_statements=max(1, args.min_clone_statements),
        copybook_item_names=_copybook_item_names(args, ast),
    )

    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: language-env -------------------------------------------------


def _add_lookup_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--lookup",
        action="store_true",
        help="Describe LE services and intrinsic functions by NAME instead of "
        "reading a file: the call signature of each (no NAME: the catalogue; "
        "--kind service|function narrows it)",
    )


def _cmd_language_env(args: argparse.Namespace) -> None:
    from ...analysis.language_env_analyzer import LanguageEnvironmentAnalyzer
    from ...analysis.value_tracker import DynamicCallAnalyzer

    ast, _prof = _parse_or_fail(args)

    # Populate possible_values on dynamic CALLs before LE analysis
    DynamicCallAnalyzer().analyze(ast)

    analyzer = LanguageEnvironmentAnalyzer()
    report = analyzer.analyze(ast)

    _emit_report(report.to_dict(), args, ast=ast)


# -- Subcommand: ims-dli ------------------------------------------------------


def _declared_wrappers(args: argparse.Namespace) -> dict[str, Wrapper]:
    """The wrapper programs of the config nearest the program file
    (``[wrappers]`` in ``lucille.toml``); the config nearest the current
    directory is read only when the program has none above it, never
    because the program's own config declares no wrapper."""
    file = getattr(args, "file", None)
    try:
        near = Path(file).resolve().parent if file else None
        if near is not None and find_config(near) is not None:
            return load_wrappers(near)
        return load_wrappers()
    except ConfigError as exc:
        _fail(str(exc))


def _cmd_ims_dli(args: argparse.Namespace) -> None:
    from ...analysis.ims_segment_analyzer import IMSSegmentAnalyzer

    ast, _prof = _parse_or_fail(args)
    report = IMSSegmentAnalyzer(_declared_wrappers(args)).report(ast)
    output = report.to_dict()

    psb_report = None
    psb_path = getattr(args, "psb", None)
    if psb_path:
        # The PSB says which database each PCB is a view of and what the
        # program may do there; joined to the calls, it replaces guessing a
        # database from the PCB mask's name.
        from ...analysis.caveats import merge_caveats
        from ...analysis.ims_psb_check import check_against_psb
        from .definition_members import _load_psb

        psb = _load_psb(psb_path, ast.program_name)
        psb_report = check_against_psb(ast, psb, report.calls)
        for entry, pcb in zip(output["dli_calls"], psb_report.call_pcbs, strict=True):
            entry["psb_pcb"] = pcb
        output["psb"] = {"file": psb_path, **psb_report.to_dict()}
        # What the PSB check could not settle is a gap in this report too.
        output["caveats"] = merge_caveats(output["caveats"], psb_report.caveats)

    dbd_paths = getattr(args, "dbd", None) or []
    if dbd_paths:
        from ...analysis.caveats import merge_caveats
        from ...analysis.ims_dbd_check import check_against_dbds
        from .definition_members import _load_dbds

        dbds = _load_dbds(dbd_paths)
        dbd_report = check_against_dbds(
            ast, dbds, psb_report=psb_report, calls=report.calls
        )
        output["dbd"] = {"files": list(dbd_paths), **dbd_report.to_dict()}
        output["caveats"] = merge_caveats(output["caveats"], dbd_report.caveats)

    _emit_report(output, args, ast=ast)


def _add_ims_dli_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--psb",
        metavar="FILE",
        help="The program's PSBGEN member: map each PCB parameter to its PCB "
        "(database, PROCOPT, sensitive segments) and report calls the PSB does "
        "not allow (a segment with no SENSEG, a function the PROCOPT lacks)",
    )
    p.add_argument(
        "--dbd",
        action="append",
        default=[],
        metavar="FILE",
        help="IMS DBDGEN member(s) to validate DL/I segments, multi-SSA "
        "hierarchy paths, and qualified SSA search fields and comparison "
        "values against (repeatable)",
    )


# -- Subcommand: dclgen-check -------------------------------------------------


def _cmd_dclgen_check(args: argparse.Namespace) -> None:
    from ...analysis.dclgen_check import DclgenChecker

    ddl_paths = getattr(args, "ddl", None) or []
    ddl = None
    if ddl_paths:
        from .definition_members import _load_ddl

        ddl = _load_ddl(ddl_paths)
    ast, prof = _parse_or_fail(args)
    report = DclgenChecker(ddl=ddl).check(ast)
    _emit_report(report.to_dict(), args, prof, ast)


def _add_ddl_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--ddl",
        action="append",
        default=[],
        metavar="FILE",
        help="DB2 DDL (CREATE TABLE) to check against instead of the program's "
        "DCLGEN DECLARE TABLE copy, which may be stale; also reports where the "
        "two disagree (repeatable)",
    )


# -- Subcommand: data-items ---------------------------------------------------


def _add_record_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--record",
        action="append",
        metavar="NAME",
        help="Only this record or group and the items under it (repeatable). "
        "A large program declares thousands of items; naming the record "
        "keeps the answer to the one layout asked about",
    )


def _items_under(
    items: list[dict[str, Any]], wanted: list[str], file: str
) -> list[dict[str, Any]]:
    """The items named in *wanted* (upper-cased) and everything under them,
    in the order given; a name nothing declares is a usage error."""
    # A group is not always listed before its items: find the roots first.
    named = [i for i in items if str(i.get("name") or "").upper() in wanted]
    found = {str(i["name"]).upper() for i in named}
    roots = [str(i.get("qualified_name") or "") for i in named]
    kept = [
        item
        for item in items
        if any(
            str(item.get("qualified_name") or "") == root
            or str(item.get("qualified_name") or "").startswith(root + ".")
            for root in roots
        )
    ]
    missing = [name for name in wanted if name not in found]
    if missing:
        _fail(f"{file}: no data item named {', '.join(missing)}")
    return kept


def _cmd_data_items(args: argparse.Namespace) -> None:
    from ...analysis.caveats import input_caveats, merge_caveats
    from ...layout.offsets import compute_program_data_items

    args._wrap_copybook_fragment = True
    ast, prof = _parse_or_fail(args)
    if ast.data_division is None:
        # Nothing to lay out: say so rather than print `"items": []` and
        # exit 0, which reads as "this file declares no data".
        _fail(f"{args.file}: no DATA DIVISION found; no data items to report")

    output = compute_program_data_items(ast)
    wanted = [name.upper() for name in getattr(args, "record", None) or []]
    if wanted:
        output["items"] = _items_under(output["items"], wanted, args.file)
    made = [
        f"{name}: a made-up 01 record holding the copybook's items (it has no "
        "01 of its own), as gen-data lays them out; byte offsets count from "
        "the copybook's first item, not from the record that copies it, and "
        "SYNC slack is computed from that made-up record's start, so it can "
        "differ in the copying record"
        for name in getattr(args, "_fragment_records", [])
    ]
    output["caveats"] = merge_caveats(
        input_caveats(ast), made, output.get("unresolved")
    )

    _emit_report(output, args, prof, ast)


# -- Subcommand: program-signature --------------------------------------------


def _cmd_program_signature(args: argparse.Namespace) -> None:
    """Report the calling interface of every program unit in the file.

    Unlike the other analyzer subcommands, this one defaults to reporting
    *every* unit rather than the outermost: the question it answers is "what
    may a caller call in this file, and with what", and a caller may target a
    contained program as readily as the outermost one. Reporting only the
    outermost would hide the other entry points from exactly the consumer
    that needs them.

    ``--program`` still narrows, via the shared parse path, for a caller that
    knows which unit it means.
    """
    from ...analysis.program_signature import extract_signatures

    ast, prof = _parse_or_fail(args)

    signatures = [s.to_dict() for s in extract_signatures(ast)]
    # Each signature keeps its own caveats; the top-level list gathers them,
    # naming the unit when the file has more than one.
    several = len(signatures) > 1
    caveats: list[str] = []
    for signature in signatures:
        for caveat in signature["caveats"]:
            text = f"{signature['program_id']}: {caveat}" if several else caveat
            if text not in caveats:
                caveats.append(text)
    _emit_report(
        {"signatures": signatures, "caveats": caveats},
        args,
        prof,
        ast,
    )


# -- Subcommand: xref ---------------------------------------------------------


def _cmd_xref(args: argparse.Namespace) -> None:
    from ...analysis.xref import XrefAnalyzer

    result, prof = _parse_result_or_fail(args)
    ast = result.ast

    report = XrefAnalyzer().analyze(ast)
    # A COPY member the parser could not expand leaves every field it
    # declares looking undeclared; the parse warning that says so belongs
    # next to the ``undefined`` list it explains. (One the report already
    # names, "COPY X was not expanded", is not repeated.)
    for warning in getattr(result, "warnings", None) or []:
        text = str(warning)
        if "COPY" in text.upper() and "was not expanded" not in text:
            report.caveats.append(f"parse warning: {text}")

    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: business-rules -------------------------------------------------


def _build_business_rules_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "business-rules",
        help="Extract the program's business rules: decisions (IF / EVALUATE / "
        "SEARCH as decision tables), validations and calculations, with the "
        "data each one reads and writes",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze business-rules program.cbl\n"
            "  lu cobol analyze business-rules program.cbl --format text\n"
            "  lu cobol analyze business-rules program.cbl --include-technical"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    p.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        dest="output_format",
        help="Output format (default: json)",
    )
    p.add_argument(
        "--include-technical",
        action="store_true",
        help="Also report technical rules (file status, EOF, SQLCODE / "
        "EIBRESP checks, ...), which are counted but left out by default",
    )
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_program_arg(p)
    _add_define_args(p)
    _add_output_arg(p)
    _add_profiling_args(p)
    p.set_defaults(func=_cmd_business_rules)


def _cmd_business_rules(args: argparse.Namespace) -> None:
    from ...analysis.business_rules import BusinessRuleExtractor

    ast, prof = _parse_or_fail(args)

    report = BusinessRuleExtractor(
        include_technical=getattr(args, "include_technical", False)
    ).analyze(ast)

    if getattr(args, "output_format", "json") == "text":
        if prof is not None:
            print(
                "warning: --profile metrics are only included in --format json "
                "output; ignoring for --format text",
                file=sys.stderr,
            )
        report.caveats = _with_parse_caveats({"caveats": report.caveats}, args)[
            "caveats"
        ]
        _text_out(report.to_text(), getattr(args, "output", None))
        return

    _emit_report(report.to_dict(), args, prof, ast)


# -- Subcommand: le-info ------------------------------------------------------


def _build_le_info_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "le-info",
        help=(
            "Show the call signature of IBM Language Environment services and "
            "COBOL intrinsic functions"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol analyze language-env --lookup                # the whole catalogue\n"
            "  lu cobol analyze language-env --lookup CEEDAYS        # one service\n"
            "  lu cobol analyze language-env --lookup NUMVAL-C       # one intrinsic function\n"
            "  lu cobol analyze language-env --lookup --kind service # every catalogued service\n"
        ),
    )
    p.add_argument(
        "name",
        nargs="*",
        help=(
            "Service or function name to describe (case-insensitive). "
            "Omit for the whole catalogue."
        ),
    )
    p.add_argument(
        "--kind",
        choices=["service", "function", "all"],
        default="all",
        help=(
            "Restrict the answer to LE callable services or to intrinsic "
            "functions (default: all)"
        ),
    )
    _add_compact_arg(p)
    _add_output_arg(p)
    p.set_defaults(func=_cmd_le_info)


def _cmd_le_info(args: argparse.Namespace) -> None:
    """Emit the LE/intrinsic call-signature catalogue as JSON.

    Unlike every other subcommand this one reads no source file -- it is the
    static knowledge behind an editor tooltip ("what does this CALL need?"),
    which is why it is a catalogue dump rather than an analysis. The output
    therefore carries no ``source_file`` identification header.
    """
    from ...dialects.le_signatures import (
        catalog_to_dict,
        intrinsic_signature,
        le_service_signature,
        services_without_signature,
    )

    catalog = catalog_to_dict()

    if not args.name:
        output: dict[str, Any] = {
            "catalog_version": catalog["catalog_version"],
            "reference": catalog["reference"],
        }
        if args.kind in ("service", "all"):
            output["services"] = catalog["services"]
            output["services_without_signature"] = catalog["services_without_signature"]
        if args.kind in ("function", "all"):
            output["functions"] = catalog["functions"]
        output["caveats"] = []
        _json_out(output, args.compact, args.output)
        return

    uncatalogued = {entry["name"]: entry for entry in services_without_signature()}
    entries: list[dict[str, Any]] = []
    unknown: list[str] = []
    for raw_name in args.name:
        name = raw_name.strip().upper()
        service = le_service_signature(name) if args.kind != "function" else None
        function = intrinsic_signature(name) if args.kind != "service" else None
        if service is not None:
            entries.append(service.to_dict())
        elif function is not None:
            entries.append(function.to_dict())
        elif args.kind != "function" and name in uncatalogued:
            # Known to the dialect, but no signature to report. Said out loud
            # rather than dropped: "we don't have this one" and "that is not
            # an LE service" are different answers.
            entries.append(
                {
                    "name": name,
                    "kind": "service",
                    "category": uncatalogued[name]["category"],
                    "summary": None,
                    "parameters": None,
                    "notes": ["No call signature is catalogued for this service."],
                }
            )
        else:
            unknown.append(raw_name)

    if unknown and not entries:
        _fail(_unknown_le_names(unknown))
    output = {
        "catalog_version": catalog["catalog_version"],
        "reference": catalog["reference"],
        "entries": entries,
    }
    if unknown:
        # Several names, some unknown: the known ones are still answered (a
        # sweep handing over every name it found lost them all to one bad
        # one) and the rest are listed, not dropped.
        output["unknown"] = [name.strip().upper() for name in unknown]
        print(f"warning: {_unknown_le_names(unknown)}", file=sys.stderr)
    output["caveats"] = (
        [f"{len(unknown)} name(s) not in the catalogue (see unknown)"]
        if unknown
        else []
    )
    _json_out(output, args.compact, args.output)


def _unknown_le_names(names: list[str]) -> str:
    """The message for names the LE / intrinsic catalogue does not know,
    saying when one is a COBOL reserved word (``PIC``), which a scan of the
    source picked up rather than a service a program calls."""
    from ...lexer import CobolLexer

    shown = ", ".join(repr(name) for name in names)
    label = "Unknown name" if len(names) == 1 else "Unknown names"
    reserved = [n for n in names if n.strip().upper() in CobolLexer.KEYWORDS]
    hint = ""
    if reserved:
        words = ", ".join(n.strip().upper() for n in reserved)
        hint = (
            f" ({words}: a COBOL reserved word, not an LE service or intrinsic "
            "function)"
        )
    return (
        f"{label}: {shown}{hint}. Run `lu cobol analyze language-env --lookup` with no arguments "
        "to list everything the catalogue knows."
    )


# -- Shared analyzer subcommand builder ---------------------------------------


def _build_analyzer_parser(
    subparsers: Subparsers,
    name: str,
    help: str,
    func: Any,
    *,
    profiling: bool = False,
    examples: str,
    extra_args: Callable[[argparse.ArgumentParser], None] | None = None,
) -> None:
    """Build a standard analyzer subcommand.

    Shared by the analyzer subcommands whose argument set is identical:
    a ``file`` positional plus the common compact/free-form/dialect/
    error-recovery/copybook/define/output flags. ``profiling=True`` also adds
    the profiling flags. ``examples`` is a "lu cobol <name> ..." example
    block (one or two lines, no leading "Example(s):" label) shown in --help.
    """
    label = "Example:" if "\n" not in examples else "Examples:"
    p = subparsers.add_parser(
        name,
        help=help,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"{label}\n{examples}",
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_program_arg(p)
    _add_define_args(p)
    _add_output_arg(p)
    if profiling:
        _add_profiling_args(p)
    if extra_args is not None:
        extra_args(p)
    p.set_defaults(func=func)


# -- The standard analyzer subcommands ----------------------------------------


@dataclass(frozen=True)
class AnalyzerCommand:
    """One single-file analyzer subcommand with the standard flag set **A**.

    Either *analyzer* names ``(module in lucille.cobol.analysis, class,
    method)``: the handler parses the file, runs ``Class().method(ast)`` and
    emits the report's ``to_dict()``. Or *handler* is a ``_cmd_*`` function,
    for a subcommand that does more than that. *extra_args* adds the
    subcommand's own flags on top of the standard set.
    """

    help: str
    examples: str
    profiling: bool = False
    analyzer: tuple[str, str, str] | None = None
    handler: Callable[[argparse.Namespace], None] | None = None
    extra_args: Callable[[argparse.ArgumentParser], None] | None = None

    def run(self, args: argparse.Namespace) -> None:
        if self.handler is not None:
            self.handler(args)
            return
        assert self.analyzer is not None
        module_name, class_name, method = self.analyzer
        module = importlib.import_module(f"...analysis.{module_name}", __package__)
        ast, prof = _parse_or_fail(args)
        report = getattr(getattr(module, class_name)(), method)(ast)
        _emit_report(report.to_dict(), args, prof, ast)


#: Every subcommand built by ``_build_analyzer_parser``, by name.
#: ``_build_parser`` adds each one with ``_add_analyzer`` (in its own place
#: in the subcommand order).
ANALYZERS: dict[str, AnalyzerCommand] = {
    "analyze": AnalyzerCommand(
        help="Analyze dynamic CALL targets in COBOL source",
        handler=_cmd_analyze,
        profiling=True,
        examples="  lu cobol analyze dynamic-calls program.cbl",
    ),
    "dead-code": AnalyzerCommand(
        help="Detect unreachable paragraphs/sections (dead code)",
        analyzer=("dead_code", "DeadCodeAnalyzer", "analyze"),
        profiling=True,
        examples="  lu cobol analyze unused --inside program.cbl",
    ),
    "recursion-check": AnalyzerCommand(
        help="Detect PERFORM/GO TO cycles and self-recursive CALLs that risk an "
        "infinite loop",
        handler=_cmd_recursion_check,
        profiling=True,
        examples="  lu cobol lint --rule recursion-check program.cbl",
    ),
    "complexity": AnalyzerCommand(
        help="Compute per-paragraph cyclomatic complexity and maintainability metrics",
        analyzer=("complexity", "ComplexityAnalyzer", "analyze"),
        profiling=True,
        examples="  lu cobol analyze complexity program.cbl",
    ),
    "health": AnalyzerCommand(
        help="Compute a composite technical-debt score (complexity, redundancy, "
        "control-flow smells, size) with a top-offenders breakdown",
        handler=_cmd_health,
        profiling=True,
        examples="  lu cobol analyze program.cbl",
    ),
    "io-sequence": AnalyzerCommand(
        help="Validate file I/O operation ordering (OPEN/READ/WRITE/CLOSE lifecycle)",
        analyzer=("io_sequence", "IOSequenceAnalyzer", "analyze"),
        examples="  lu cobol analyze io-sequence program.cbl",
    ),
    "move-type-check": AnalyzerCommand(
        help="Check MOVE statement data category compatibility",
        analyzer=("move_type_checker", "MoveTypeChecker", "check"),
        examples="  lu cobol lint --rule move-type-check program.cbl",
    ),
    "linkage-check": AnalyzerCommand(
        help="Validate LINKAGE SECTION items against CALL/ENTRY USING clauses",
        analyzer=("linkage_checker", "LinkageChecker", "check"),
        examples="  lu cobol lint --rule linkage-check program.cbl",
    ),
    "language-env": AnalyzerCommand(
        help="Detect COBOL intrinsic functions and IBM Language Environment service calls",
        handler=_cmd_language_env,
        examples="  lu cobol analyze language-env program.cbl\n"
        "  lu cobol analyze language-env --lookup CEEDAYS\n"
        "  lu cobol analyze language-env --lookup          # the whole catalogue",
        extra_args=_add_lookup_arg,
    ),
    "ims-dli": AnalyzerCommand(
        help="Extract IMS DLI segment references from CBLTDLI/AIBTDLI/CEETDLI calls",
        handler=_cmd_ims_dli,
        examples="  lu cobol analyze ims-dli program.cbl\n"
        "  lu cobol analyze ims-dli program.cbl --psb PROGPSB.psb\n"
        "  lu cobol analyze ims-dli program.cbl --psb PROGPSB.psb --dbd CUSTDBD.dbd",
        extra_args=_add_ims_dli_args,
    ),
    "dclgen-check": AnalyzerCommand(
        help="Cross-check EXEC SQL host variables against the DCLGEN DECLARE TABLE "
        "columns they bind to (type, scale, precision, length, sign, null "
        "indicator)",
        handler=_cmd_dclgen_check,
        profiling=True,
        examples="  lu cobol check dclgen program.cbl\n"
        "  lu cobol check dclgen program.cbl --ddl tables.ddl",
        extra_args=_add_ddl_arg,
    ),
    "data-items": AnalyzerCommand(
        help="Compute byte offset, byte length, REDEFINES chains, and level-88 "
        "condition values for every data item in the program",
        handler=_cmd_data_items,
        profiling=True,
        examples="  lu cobol analyze data-items program.cbl\n"
        "  lu cobol analyze data-items program.cbl --record CUSTOMER-RECORD",
        extra_args=_add_record_arg,
    ),
    "program-signature": AnalyzerCommand(
        help="Report a program's calling interface: every entry point's USING "
        "operands joined to their LINKAGE declarations, with the direction "
        "the callee uses each one in",
        handler=_cmd_program_signature,
        profiling=True,
        examples="  lu cobol analyze signature SUBPGM.cbl\n"
        "  lu cobol analyze signature SUBPGM.cbl --copybook-path ./copybooks",
    ),
    "xref": AnalyzerCommand(
        help="Cross-reference listing: every symbol's definition and every "
        "reference to it, with the role each reference plays",
        handler=_cmd_xref,
        profiling=True,
        examples="  lu cobol analyze xref program.cbl",
    ),
    "sql-cics-check": AnalyzerCommand(
        help="Lint embedded SQL and CICS: unchecked SQLCODE, dynamic SQL built by "
        "concatenation, hardcoded credentials, CICS commands with no RESP or "
        "HANDLE CONDITION",
        analyzer=("sql_cics_lint", "SqlCicsAnalyzer", "analyze"),
        profiling=True,
        examples="  lu cobol lint --rule sql-cics-check program.cbl",
    ),
    "pii": AnalyzerCommand(
        help="Classify PII / sensitive data items and flag unmasked DISPLAY, "
        "WRITE/REWRITE, and EXEC CICS output exposures",
        analyzer=("pii", "PiiAnalyzer", "analyze"),
        profiling=True,
        examples="  lu cobol analyze pii program.cbl",
    ),
}


def _add_analyzer(subparsers: Subparsers, name: str) -> None:
    """Add the ANALYZERS entry *name* as a subcommand."""
    spec = ANALYZERS[name]
    _build_analyzer_parser(
        subparsers,
        name,
        spec.help,
        spec.handler if spec.handler is not None else spec.run,
        profiling=spec.profiling,
        examples=spec.examples,
        extra_args=spec.extra_args,
    )
