"""The defs subcommand: CICS CSD, BMS maps, DB2 DDL and IMS DBD/PSB/ACBGEN as JSON.

``--link`` reads several IMS members (DBDs, PSBs, ACBGEN statements) and
prints :func:`lucille.defs.link_ims`'s cross-check instead of one report.

The loaders ``check dclgen --ddl`` and ``analyze ims-dli --psb`` read their
members through stay in lucille.cobol (``cli/commands/definition_members.py``).
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import TYPE_CHECKING, Any

from lucille.cobol.api import Subparsers
from lucille.cobol.api import add_compact_arg as _add_compact_arg
from lucille.cobol.api import add_output_arg as _add_output_arg
from lucille.cobol.api import cli_fail as _fail
from lucille.cobol.api import json_out as _json_out
from lucille.cobol.api import read_cli_source as _read_source
from lucille.core.lines import blank_jcl_records

if TYPE_CHECKING:
    from lucille.defs.api import DefinitionKind

#: ``--kind`` choices, lower case as typed; upper case is accepted too.
_KINDS = ("csd", "bms", "ddl", "dbd", "psb", "acb", "mfs")
#: The kinds ``--link`` cross-checks.
_IMS_KINDS = ("DBD", "PSB", "ACB")

# -- Subcommand: defs ---------------------------------------------------------


def _build_defs_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "defs",
        help="Parse a definition member (CICS CSD, BMS map, DB2 DDL, IMS DBD, "
        "PSB, ACBGEN or MFS) to JSON: transactions and files, screens, tables, "
        "segments, PCBs; --link cross-checks IMS PSBs, DBDs and ACBGEN",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "The kind is detected from the content; --kind overrides it.\n\n"
            "Examples:\n"
            "  lu defs BANKCSD.csd\n"
            "  lu defs ACCTSET.bms\n"
            "  lu defs BANKDDL.ddl --kind ddl\n"
            "  lu defs CUSTPSB.psb --strict\n"
            "  lu defs ACBGEN.acb --kind acb\n"
            "  lu defs PHONEMFS.mfs\n"
            "  lu defs --link *.dbd *.psb ACBGEN.acb --strict\n"
            "See also: dclgen-check --ddl FILE, ims-dli --psb FILE"
        ),
    )
    p.add_argument(
        "file",
        nargs="+",
        help="Path to the definition member (several with --link)",
    )
    p.add_argument(
        "--kind",
        type=str.lower,
        choices=_KINDS,
        help="Read the file as this kind instead of detecting it (needed for "
        "a member the detection cannot place, e.g. DDL inside other text)",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when the parser reported any warning (a statement it could "
        "not read or that was out of place), or with --link any finding, as a "
        "CI gate",
    )
    p.add_argument(
        "--link",
        action="store_true",
        help="Read every FILE as an IMS member (DBD, PSB or ACBGEN control "
        "statements) and cross-check them: PCB DBDs, SENSEG/SENFLD against the "
        "DBD, KEYLEN, PROCSEQ indexes, logical and index DBD sources, and what "
        "each ACBGEN BUILD builds",
    )
    _add_compact_arg(p)
    _add_output_arg(p)
    p.set_defaults(func=_cmd_defs)


def _cmd_defs(args: argparse.Namespace) -> None:
    """Parse one definition member and print its report.

    Like ``jcl``, this reads a language other than COBOL, so none of the
    COBOL parse flags apply. Every report carries ``kind`` and ``warnings``
    (one ``{"line", "message"}`` per statement the parser could not read),
    so a member that only partly parsed says so in its own output.
    """
    from lucille.defs.api import detect_definition_kind, parse_definitions

    files = args.file if isinstance(args.file, list) else [args.file]
    if getattr(args, "link", False):
        _cmd_link(args, files)
        return
    if len(files) > 1:
        _fail(
            f"defs reads one member at a time ({len(files)} given); pass --link "
            "to cross-check several IMS members"
        )
    path = files[0]
    source = _read_source(path)
    kind: DefinitionKind | None = (
        args.kind.upper() if getattr(args, "kind", None) else None
    )
    if kind is None:
        kind = detect_definition_kind(source)
        if kind is None:
            _fail(
                f"{path}: not a definition member this command recognises "
                "(no DFHMSD, MFS FMT/MSG, PSBGEN, DBD/SEGM, ACBGEN BUILD, DFHCSDUP DEFINE or "
                "CREATE TABLE found; a JCL job or a COBOL program is neither). "
                f"Pass --kind {{{','.join(_KINDS)}}} to read it as one anyway"
            )
    if kind in _IMS_KINDS:
        # A gen job: its JCL records are not statements (--link does the same).
        source = blank_jcl_records(source)
    report = parse_definitions(source, kind)
    assert report is not None  # a kind was given, so a parser ran
    payload: dict[str, Any] = report.to_dict()
    warnings = payload.get("warnings") or []
    # The same top-level "caveats" every report carries: here, what the
    # warnings mean for the report.
    payload["caveats"] = _warning_caveats(warnings)
    _json_out(
        {"source_file": path, **payload},
        args.compact,
        getattr(args, "output", None),
    )
    if args.strict and payload.get("warnings"):
        sys.exit(1)


#: The warnings ``parse_csd`` gives a DELETE or REMOVE it does not apply.
_UNAPPLIED = re.compile(r"^(?:DELETE|REMOVE)\b.* is not applied: ")


def _warning_caveats(warnings: list[dict[str, Any]]) -> list[str]:
    """The caveats of a report's *warnings*. A DELETE or REMOVE the CSD
    reader does not apply leaves what it deletes listed, the opposite of a
    statement not read, whose definitions are missing (#496)."""
    unapplied = sum(1 for w in warnings if _UNAPPLIED.match(str(w.get("message"))))
    other = len(warnings) - unapplied
    caveats = []
    if unapplied:
        caveats.append(
            f"{unapplied} DELETE or REMOVE statement(s) not applied (see "
            "warnings): what they delete or remove is still listed"
        )
    if other:
        caveats.append(
            f"{other} statement(s) not read or out of place (see warnings); "
            "what they define is not in this report"
        )
    return caveats


def _ims_reports(path: str, source: str, forced: DefinitionKind | None) -> list[Any]:
    """The IMS reports of one ``--link`` member.

    With ``--kind``, the member is read as that kind. Otherwise it is read by
    the DBD, PSB and ACBGEN parsers alike, and each that finds something is
    kept: one member may hold several gen sources, or be a gen job (JCL
    around the SYSIN of DBDGEN, PSBGEN or ACBGEN steps), which the detector
    calls JCL. JCL records (``//``, ``/*``) are blanked first, so a ``//*``
    comment never reads as a statement.
    """
    from lucille.defs.api import (
        detect_definition_kind,
        parse_acb,
        parse_dbd,
        parse_definitions,
        parse_psb,
    )

    text = blank_jcl_records(source)
    if forced is not None:
        return [parse_definitions(text, forced)]
    dbd, psb, acb = parse_dbd(text), parse_psb(text), parse_acb(text)
    # An ACBGEN member whose every statement was refused still has its warnings.
    found = (
        (dbd, dbd.databases),
        (psb, psb.psbs),
        (acb, acb.statements or acb.warnings),
    )
    reports = [report for report, items in found if items]
    if reports:
        return reports
    kind = detect_definition_kind(source)
    if kind in _IMS_KINDS:  # an IMS member that defines nothing
        return [parse_definitions(source, kind)]
    found_text = f"a {kind} member" if kind else "no IMS member"
    _fail(
        f"{path}: --link reads IMS DBD, PSB and ACBGEN members; this is "
        f"{found_text}. --kind dbd|psb|acb reads every file given as that kind"
    )


def _cmd_link(args: argparse.Namespace, files: list[str]) -> None:
    """Cross-check IMS members (``defs --link``) and print the result."""
    from lucille.defs.api import link_ims

    forced: DefinitionKind | None = (
        args.kind.upper() if getattr(args, "kind", None) else None
    )
    if forced is not None and forced not in _IMS_KINDS:
        _fail(
            f"--link reads IMS DBD, PSB and ACBGEN members; --kind {forced.lower()} "
            "is not one (use --kind dbd, psb or acb, or leave it out)"
        )
    members: list[Any] = []
    warnings: list[dict[str, Any]] = []
    for path in files:
        source = _read_source(path)
        for report in _ims_reports(path, source, forced):
            warnings.extend({"source_file": path, **w} for w in report.warnings)
            members.append((path, report))
    payload = link_ims(members).to_dict()
    findings = payload["findings"]
    payload["warnings"] = warnings
    caveats = []
    if warnings:
        caveats.append(
            f"{len(warnings)} statement(s) not read or out of place (see warnings)"
        )
    if any(f["code"] == "dbd-not-found" for f in findings):
        caveats.append(
            "some DBDs named are not among the files given; their checks were skipped"
        )
    payload["caveats"] = caveats
    _json_out(
        {"source_files": files, **payload},
        args.compact,
        getattr(args, "output", None),
    )
    if args.strict and (warnings or findings):
        sys.exit(1)
