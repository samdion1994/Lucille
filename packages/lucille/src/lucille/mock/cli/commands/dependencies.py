"""`lucille mock dependencies`: what a program depends on, and what may stay real.

One entry per decidable thing (a CALLed program, a file, an EXEC SQL / CICS /
DLI statement, a console ACCEPT), folded from the boundary sites
`collect --boundaries` lists one by one, each saying whether `generate` can
keep it real (`--real SUB.cbl`, `--real-file FD`) and why not otherwise. The
floorplan's "Unit test with mocks" panel and its `generate` call are built
on this list (design/mock/2026-11-26-floorplan-mock-picker-design.md).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock.cli._args import add_copybook_path, add_format
from lucille.mock.cli._common import _apply_config_to_args, _check_input_files, _layout

#: `lucille mock dependencies --json`'s document version.
DEPENDENCIES_VERSION = 1


def _cmd_dependencies(args: argparse.Namespace) -> int:
    from lucille.core.output import emit
    from lucille.mock.cli.commands.collect import _parse_program

    source_path = Path(args.program)
    if args.json and not source_path.is_file():
        emit({"version": DEPENDENCIES_VERSION, "error": f"no such file: {source_path}"})
        return FINDINGS
    if not _check_input_files("lucille mock dependencies", source_path):
        return FINDINGS
    # The generate command repeats the copybook folders given here (generate
    # reads the project config itself): what the config adds is not one.
    given = _copybook_flags(args)
    _apply_config_to_args(args, source_path)
    try:
        ast, surface, origin_line, expanded = _parse_program(
            source_path, args.copybook_path
        )
    except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
        if args.json:
            emit({"version": DEPENDENCIES_VERSION, "error": str(exc)})
        else:
            print(f"lucille mock dependencies: {source_path}: {exc}")
        return FINDINGS
    document = dependencies_document(
        source_path, ast, surface, origin_line, args, given
    )
    document["problems"] = _copybook_problems(expanded)
    if args.json:
        emit(document)
    else:
        _print_text(document)
    # The list is still worth reading, but `generate` refuses the program
    # until its copybooks are found, so this is not a clean result.
    return FINDINGS if document["problems"] else OK


def _copybook_flags(args: argparse.Namespace) -> list[str]:
    """The --copybook-path / --extra-copybook-path flags as given."""
    flags: list[str] = []
    for flag, attribute in (
        ("--copybook-path", "copybook_path"),
        ("--extra-copybook-path", "extra_copybook_path"),
    ):
        for folder in getattr(args, attribute, None) or []:
            flags += [flag, str(folder)]
    return flags


def _copybook_problems(expanded: str) -> list[dict[str, str]]:
    """The unresolved COPY statements `generate` would refuse on."""
    from lucille.mock.analysis.refusal import check_unresolved_copybooks

    return [
        {"code": reason.code, "message": reason.message}
        for reason in check_unresolved_copybooks(expanded)
    ]


def dependencies_document(
    source_path: Path,
    ast: Any,
    surface: Any,
    origin_line: dict[int, int],
    args: argparse.Namespace,
    copybook_flags: list[str] | None = None,
) -> dict[str, Any]:
    """The `--json` document: the program's dependencies with the source a
    CALL can run for real resolved, the `generate` command keeping every
    real-able one real (with *copybook_flags*), and the sites no directive
    covers."""
    from lucille.mock.analysis.dependencies import as_json, group_dependencies
    from lucille.mock.dsl.generator import directive_snippet

    listed = group_dependencies(ast, surface, origin_line)
    own = (listed.program_id or source_path.stem).upper()
    entries: list[dict[str, Any]] = []
    real_programs: list[str] = []
    real_files: list[str] = []
    for dependency in listed.dependencies:
        real: dict[str, Any]
        if dependency.real_reason is not None:
            real = {"reason": dependency.real_reason}
        elif dependency.kind == "call":
            source = _call_source(dependency.name, own, source_path, args)
            if isinstance(source, Path):
                real = {"source": _relative(source, source_path.parent)}
                real_programs.append(real["source"])
            else:
                real = {"reason": source}
        elif dependency.kind == "file":
            real = {}
            real_files.append(dependency.name)
        else:
            real = {"reason": f"{dependency.kind} is always mocked"}
        if dependency.kind in ("sql", "cics", "dli"):
            snippet = directive_snippet(dependency.sites[0], surface)
            dependency.directive = snippet.splitlines()[0].strip() if snippet else None
        entry = as_json(dependency, real)
        entry["lines"] = [origin_line.get(line, line) for line in entry["lines"]]
        entries.append(entry)
    return {
        "version": DEPENDENCIES_VERSION,
        "program": source_path.as_posix(),
        "programId": listed.program_id or None,
        "dependencies": entries,
        "unsupported": [
            {
                "label": u.label,
                "line": origin_line.get(u.line, u.line),
                "paragraph": u.paragraph,
                "reason": u.reason,
            }
            for u in listed.unsupported
        ],
        "command": generate_command(
            source_path, real_programs, real_files, copybook_flags or []
        ),
    }


def generate_command(
    source_path: Path,
    real_programs: list[str],
    real_files: list[str],
    copybook_flags: list[str],
) -> list[str]:
    """The `lucille mock generate` argv (after `lucille`) that keeps
    *real_programs* (paths relative to the program's folder) and
    *real_files* real and mocks the rest, finding the copybooks with
    *copybook_flags* (`--copybook-path DIR`, ... as `dependencies` got them)."""
    argv = ["mock", "generate", source_path.as_posix(), *copybook_flags]
    for program in real_programs:
        argv += ["--real", _join(source_path.parent, program)]
    for file in real_files:
        argv += ["--real-file", file]
    return argv


def _join(folder: Path, relative: str) -> str:
    return (folder / relative).as_posix() if str(folder) != "." else relative


def _relative(path: Path, folder: Path) -> str:
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:  # another drive on Windows
        return path.as_posix()


def _call_source(
    name: str, own: str, source_path: Path, args: argparse.Namespace
) -> Path | str:
    """Where the CALLed program's source is (its folder first, then the
    project's source root), or why the call stays mocked."""
    from lucille.mock.dsl.generator import dli_interfaces
    from lucille.mock.project.discovery import _programs_by_stem, sibling_source

    config = getattr(args, "_config", None)
    if name in dli_interfaces(getattr(config, "ims_call_names", ()) or ()):
        return f"{name} is the IMS DL/I interface: the test run has no IMS"
    if not name:
        return "the CALL names no program"
    if name == own:
        return "the program calls itself"
    sibling = sibling_source(name, source_path)
    if sibling is not None:
        return sibling.resolve()
    layout = _layout(args)
    found = _programs_by_stem(str(layout.source_root)).get(name, ())
    if len(found) == 1:
        return found[0].resolve()
    if len(found) > 1:
        return (
            f"{len(found)} sources named {name} under {layout.source_root}: "
            f"pass --real with the one to run"
        )
    return (
        f"no {name}.cbl beside {source_path.name} or under {layout.source_root}: "
        f"a program with no source stays mocked"
    )


def _print_text(document: dict[str, Any]) -> None:
    entries = document["dependencies"]
    program = document["programId"] or Path(document["program"]).stem
    print(
        f"{program} ({document['program']}): {len(entries)} dependenc{'y' if len(entries) == 1 else 'ies'}"
    )
    folder = Path(document["program"]).parent
    for entry in entries:
        print(f"  {_entry_line(entry, folder)}")
    if document["unsupported"]:
        print(
            f"unsupported ({len(document['unsupported'])}, no MOCK directive covers these):"
        )
        for site in document["unsupported"]:
            print(
                f"  {site['label']} line {site['line']} ({site['paragraph']}): {site['reason']}"
            )
    for problem in document.get("problems", []):
        print(f"problem ({problem['code']}): {problem['message']}")
    real = [e for e in entries if not e["real"].get("reason")]
    print(
        "generate with every dependency that can be real kept real"
        if real
        else "generate (every dependency is mocked)"
    )
    print("  lucille " + " ".join(_quoted(arg) for arg in document["command"]))


def _entry_line(entry: dict[str, Any], folder: Path) -> str:
    kind = entry["kind"]
    lines = ", ".join(str(line) for line in entry["lines"][:6])
    if len(entry["lines"]) > 6:
        lines += ", ..."
    where = f"line{'s' if len(entry['lines']) > 1 else ''} {lines}"
    if kind == "call":
        what = f"CALL {entry['name']}" + (" (MQ)" if entry.get("mq") else "")
    elif kind == "dyncall":
        what = f"CALL {entry['name']} (dynamic" + (", MQ)" if entry.get("mq") else ")")
    elif kind == "file":
        dd = f" DD {entry['dd']}" if entry.get("dd") else ""
        ops = ", ".join(entry["operations"])
        what = f"FILE {entry['name']} {entry['organization']}{dd}: {ops}"
    elif kind == "accept":
        what = f"ACCEPT {entry['name']}"
    else:
        what = f"{kind.upper()} {entry['name']}"
    real = entry["real"]
    if real.get("reason"):
        tail = f"mocked: {real['reason']}"
    elif real.get("source"):
        # `source` is relative to the program's folder; --real reads the
        # path from where the command runs.
        tail = f"real with --real {_join(folder, real['source'])}"
    else:
        tail = f"real with --real-file {entry['name']}"
        if entry.get("partners"):
            # One OPEN / CLOSE names them all: real together or not at all.
            tail += f" (together with {', '.join(entry['partners'])})"
    return f"{entry['id']:<24} {what} [{where}] -- {tail}"


def _quoted(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg


def register_dependencies(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lucille mock dependencies` to the top-level parser."""
    parser = subparsers.add_parser(
        "dependencies",
        help=(
            "List what a program depends on (CALLs, files, SQL, CICS, DL/I, "
            "ACCEPT) and which of them generate can keep real"
        ),
        description=(
            "One line per dependency, grouped from the program's boundary "
            "statements: the CALLed program (with its source when found beside "
            "the program or under the project's source root), each file (its "
            "organization, DD name and operations), each EXEC SQL / CICS / DLI "
            "statement and each console ACCEPT. The last line is the `lucille "
            "mock generate` command that keeps every dependency that can be "
            "real (--real SUB.cbl, --real-file FD) real and mocks the rest."
        ),
    )
    parser.add_argument("program", help="The COBOL program (.cbl)")
    add_format(
        parser,
        "Emit the list as one JSON document (dependencies, unsupported sites, "
        "the generate command)",
    )
    add_copybook_path(parser, "directory to search for copybooks (repeatable)")
    parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    parser.set_defaults(func=_cmd_dependencies)
