"""`lu mock app init` / `lu mock app run`: map a whole batch application
module and run it end to end (`lucille.mock.jobstream.app`)."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import git_revision
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.mock.cli._args import add_copybook_path, add_format
from lucille.mock.cli._common import INCOMPLETE, _write_report_file
from lucille.mock.engine.suite_engine import ENGINE


def _given(value: str, root: Path) -> Path:
    """A folder or file named on the command line: as typed when it exists
    from the current folder (`lu mock app init app --jcl app/jcl`), else
    under ROOT (`--jcl jcl`)."""
    path = Path(value)
    if path.is_absolute():
        return path
    return path.resolve() if path.exists() else root / path


def _paths(values: list[str] | None, root: Path) -> list[Path] | None:
    return [_given(v, root) for v in values] if values else None


def _cmd_app_init(args: argparse.Namespace) -> int:
    """`lu mock app init`: 0 written, 2 bad arguments."""
    root = Path(args.root)
    if not root.is_dir():
        print(f"lu mock app init: no such folder {root}", file=sys.stderr)
        return USAGE
    output = Path(args.output) if args.output else root / "app.toml"
    if output.exists() and not args.force:
        print(
            f"lu mock app init: {output} exists (use --force to replace it)",
            file=sys.stderr,
        )
        return USAGE
    order = [
        name.strip()
        for part in args.order or []
        for name in part.split(",")
        if name.strip()
    ]
    try:
        app = _map(args, root, order, _replaced_inputs(output, root, Path(args.inputs)))
    except ValueError as exc:
        print(f"lu mock app init: {exc}", file=sys.stderr)
        return USAGE
    if not app.jobs:
        print(f"lu mock app init: no JCL job under {root}", file=sys.stderr)
        return USAGE
    return _report_init(app, output, args.inputs)


@dataclass
class _Replaced:
    """What the app.toml that `--force` replaces says of its inputs."""

    #: The `view` set on each `[[input]]`.
    views: dict[str, str] = field(default_factory=dict)
    #: Brought in from `--data` and not masked: `--mask-pii` converts them again.
    imported: set[str] = field(default_factory=set)
    #: Datasets with a view whose records that init generated.
    generated: set[str] = field(default_factory=set)
    #: Its `signs`, when that is the mainframe's.
    signs: str | None = None
    #: Dataset -> (digest, masked, generate) of the files that init wrote and that
    #: are still as it wrote them.
    kept: dict[str, tuple[str, bool, str]] = field(default_factory=dict)


def _replaced_inputs(output: Path, root: Path, inputs: Path) -> _Replaced:
    """Read the app.toml that `--force` replaces (`_Replaced`).

    The views are how a refused REDEFINES record is settled, so they carry
    over. `imported` is what `--mask-pii` converts again; `generated` is
    replaced by the real file now that its view is known. Both are files
    that init wrote itself: only in the same inputs folder as this run's (a
    file under another folder is not what that app.toml speaks of), and
    only while the file still has the digest that init recorded for it
    (`sha256` on the `[[input]]`). A file changed since, or put there by
    hand, is the user's: it is named on stderr and left as it is.
    The sign mode is the one the files kept in that folder were written
    in; without `--signs` it carries over, or they would be read as native."""
    from lucille.mock.jobstream.app import _input_file, file_digest, load_app_toml
    from lucille.mock.jobstream.real_data import FROM_FILE
    from lucille.mock.jobstream.signs import MAINFRAME

    if not output.is_file():
        return _Replaced()
    try:
        old = load_app_toml(output)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # tomllib's decode error is a ValueError; the others are a hand-edited
        # file with an entry missing a name or of the wrong shape (`app = 1`).
        print(
            f"lu mock app init: {output} is replaced without reading its "
            f"[[input]] views ({exc})",
            file=sys.stderr,
        )
        return _Replaced()
    found = _Replaced(views={e.dataset: e.view for e in old.inputs if e.view})
    new_inputs = inputs if inputs.is_absolute() else root / inputs
    if old.resolve(old.inputs_dir).resolve() != new_inputs.resolve():
        return found
    found.signs = old.signs if old.signs == MAINFRAME else None
    theirs = []
    for entry in old.inputs:
        path = _input_file(new_inputs, entry.dataset)
        if path is None:
            continue
        if entry.sha256 and file_digest(path) == entry.sha256:
            found.kept[entry.dataset.upper()] = (
                entry.sha256,
                entry.masked,
                entry.generate,
            )
            if entry.generate == FROM_FILE and not entry.masked:
                found.imported.add(entry.dataset)
            elif entry.view and entry.generate in ("linked", "scenarios"):
                found.generated.add(entry.dataset)
        elif entry.generate == FROM_FILE or entry.sha256:
            theirs.append(entry.dataset)
    if theirs:
        print(
            f"lu mock app init: left as they are, since they are not the files "
            f"init wrote (changed since, or put there by hand): {', '.join(theirs)}",
            file=sys.stderr,
        )
    return found


def _map(
    args: argparse.Namespace,
    root: Path,
    order: list[str],
    replaced: _Replaced | None = None,
) -> Any:
    replaced = replaced or _Replaced()
    from lucille.mock.jobstream.app import map_application

    return map_application(
        root,
        jcl=_paths(args.jcl, root),
        src=_paths(args.src, root),
        copybook_paths=_paths(args.copybook_path, root),
        proclib=_paths(args.proclib, root),
        inputs_dir=Path(args.inputs),
        expected_dir=Path(args.expected),
        rows=args.rows,
        seed=args.seed,
        engine=None if args.no_mocks else ENGINE,
        scenario_inputs=not args.random_inputs,
        probes=not args.no_probes,
        order=order,
        signs=args.signs or replaced.signs,
        data=_paths(args.data, root),
        mask_pii=bool(getattr(args, "mask_pii", False)),
        subset=getattr(args, "subset", None),
        input_views=replaced.views,
        reimport=replaced.imported,
        view_retry=replaced.generated,
        kept=replaced.kept,
        scheduler=(Path(args.scheduler) if getattr(args, "scheduler", None) else None),
        scheduler_format=getattr(args, "scheduler_format", "auto") or "auto",
        ddl=_paths(getattr(args, "ddl", None), root),
        db_seed=_paths(getattr(args, "db_seed", None), root),
        dbd=_paths(getattr(args, "dbd", None), root),
        psb=_paths(getattr(args, "psb", None), root),
        ims_data=_paths(getattr(args, "ims_data", None), root),
    )


def _report_init(app: Any, output: Path, inputs: str) -> int:
    from lucille.mock.jobstream.app import write_app_toml

    write_app_toml(app, output)
    mocks = sum(len(p.mocks) for p in app.programs)
    tables = sorted({t for p in app.programs for t in p.db2_tables})
    print(f"wrote {output}")
    print(
        f"  {len(app.jobs)} jobs in run order, {len(app.inputs)} datasets from outside, "
        f"{len(app.outputs)} results"
    )
    print(
        f"  {len(app.programs)} programs with source ({mocks} resource mocks, "
        f"{len(tables)} DB2 tables), {len(app.stubs)} programs with no source stubbed"
    )
    _report_db_setup(app)
    probed = [f"{p.name} {dd}" for p in app.programs for dd in sorted(p.probes)]
    if probed:
        print(
            f"  {len(probed)} probe files (scenario records each program also reads "
            f"where an earlier stage feeds it): {', '.join(probed)}"
        )
    # What this init wrote: a forced init keeps earlier files and their
    # `generate`, and those are not new writes.
    wrote = app.written_now
    if wrote is None:
        wrote = {i.dataset: i.generate for i in app.inputs}
    linked = [name for name, how in wrote.items() if how == "linked"]
    if linked:
        print(
            f"  wrote {len(linked)} key-linked outside datasets into {inputs}: "
            + ", ".join(linked)
        )
    written = [name for name, how in wrote.items() if how == "scenarios"]
    if written:
        print(
            f"  wrote {len(written)} outside datasets from lucille cobol's fixture "
            f"scenarios into {inputs}: {', '.join(written)}"
        )
    real = [name for name, how in wrote.items() if how == "file"]
    if real:
        print(f"  copied {len(real)} real data files into {inputs}: " + ", ".join(real))
    members = [name for name, how in wrote.items() if how == "member"]
    if members:
        print(
            f"  copied {len(members)} control-library members into {inputs}: "
            + ", ".join(members)
        )
    if app.order:
        print(f"  run order: {', '.join(app.order)}")
    for note in app.notes:
        print(f"  note: {note}")
    print("next: lu mock app run --record, then lu mock app run")
    return OK


def _report_db_setup(app: Any) -> None:
    if app.ddl:
        print(
            f"  real DB2: {len(app.ddl)} DDL path(s), {len(app.db_seed)} seed path(s)"
        )
    if app.dbd or app.psb:
        print(
            f"  real IMS: {len(app.dbd)} DBD path(s), {len(app.psb)} PSB path(s), "
            f"{len(app.ims_data)} seed path(s)"
        )


def _cmd_app_run(args: argparse.Namespace) -> int:
    """`lu mock app run`: 0 passed / recorded, 1 failed, 3 incomplete."""
    from lucille.core.output import render
    from lucille.mock.jobstream.app import (
        format_app_console,
        load_app_toml,
        run_application,
    )

    path = Path(args.app)
    if path.is_dir():
        path = path / "app.toml"
    if not path.is_file():
        print(
            f"lu mock app run: no {path} (write one with lu mock app init)",
            file=sys.stderr,
        )
        return USAGE
    try:
        app = load_app_toml(path)
    except ValueError as exc:
        print(f"lu mock app run: {path}: {exc}", file=sys.stderr)
        return USAGE

    def progress(text: str) -> None:
        if not args.quiet:
            print(text, file=sys.stderr, flush=True)

    report = run_application(
        app,
        record=args.record,
        engine=ENGINE,
        work_dir=Path(args.work_dir) if args.work_dir else None,
        keep=args.keep,
        only=args.job or None,
        progress=progress,
        trace_dir=Path(args.trace) if args.trace else None,
        allow_degraded=bool(getattr(args, "allow_degraded", False)),
    )
    print(format_app_console(report))
    if args.json_report:
        _write_report_file(
            "app run",
            "--json-report",
            args.json_report,
            render(report),
        )
    verdict = report.get("verdict")
    if verdict in ("passed", "recorded"):
        return OK
    if verdict == "failed":
        return FINDINGS
    return INCOMPLETE


def _cmd_app_diff(args: argparse.Namespace) -> int:
    """`lu mock app diff`: 0 ran (whatever differs), 2 bad arguments or the
    module could not be run. As a hook it never blocks the prompt: any
    problem exits 0 with nothing added."""
    from lucille.core.output import emit
    from lucille.mock.jobstream.app_diff import OrderError, app_diff, format_app_diff

    if args.hook:
        return _app_diff_hook(args)
    try:
        diff = _run_app_diff(args, app_diff)
    except OrderError as exc:
        print(f"lu mock app diff: {exc}", file=sys.stderr)
        return USAGE
    if args.json:
        emit(diff.to_dict())
    else:
        print(format_app_diff(diff))
    # 2 here means the comparison could not be made (`diff.problem`), the
    # same value as a usage error.
    return USAGE if diff.problem else OK


def _run_app_diff(args: argparse.Namespace, app_diff: Any) -> Any:
    return app_diff(
        Path(args.root),
        base=args.base,
        inputs=args.inputs,
        order=_order(args),
        engine=ENGINE,
        work_dir=Path(args.work_dir) if args.work_dir else None,
        keep=args.keep,
        progress=(
            None
            if args.quiet
            else (lambda text: print(text, file=sys.stderr, flush=True))
        ),
        all_jobs=args.all_jobs,
    )


#: Seconds the hook works before it says it cannot answer in time (the
#: `lu init` hook entry gives it 600; `LUCILLE_HOOK_BUDGET` overrides).
DIFF_HOOK_BUDGET = 120.0


def _hook_question(args: argparse.Namespace) -> tuple[Path, Path, list[str]] | None:
    """(root, git top, job order) when the event on stdin is a question
    about datasets in a checkout with an uncommitted source change and
    jobs; else None: the hook has nothing to say."""
    import json

    from lucille.mock.jobstream.app_diff import (
        asks_about_datasets,
        changed_sources,
        changed_tracked_files,
        git_top,
        job_members,
        order_from_text,
    )

    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    prompt = str(event.get("prompt") or "")
    root = Path(args.root if args.root != "." else event.get("cwd") or ".")
    top = git_top(root) if prompt and asks_about_datasets(prompt) else None
    files = changed_tracked_files(top, args.base) if top else None
    if top is None or not files or not changed_sources(files):
        return None
    jobs = job_members(root)
    if not jobs:
        return None
    return root, top, _order(args) or order_from_text(prompt, jobs)


def _app_diff_hook(args: argparse.Namespace) -> int:
    """`lu mock app diff --hook`: always 0. Prints the answer, the cached
    one for an unchanged change, or (the budget spent) that it could not
    finish and the command to run."""
    import os
    import shutil
    import tempfile

    from lucille.core.hook_budget import HookBudget, budget_seconds
    from lucille.mock.jobstream.app_diff import (
        HOOK_LIST_LINES,
        app_diff,
        cached_answer,
        change_fingerprint,
        format_app_diff,
        store_answer,
    )

    if os.environ.get("LUCILLE_MOCK_APP_DIFF_HOOK", "on") == "off":
        return OK
    budget = HookBudget(budget_seconds(DIFF_HOOK_BUDGET))
    question = _hook_question(args)
    if question is None:
        return OK
    root, top, order = question
    key = change_fingerprint(top, args.base, order)
    text = cached_answer(top, key) if key else None
    if text:
        _print_hook_context(_hook_preamble(text) + text)
        return OK
    scratch = Path(
        tempfile.mkdtemp(prefix="lucille-mock-app-diff-hook-", dir=args.work_dir)
    )
    budget.add_cleanup(lambda: shutil.rmtree(scratch, ignore_errors=True))
    budget.start(lambda: _print_hook_context(_out_of_time(budget.seconds, order)))
    try:
        diff = app_diff(
            root,
            base=args.base,
            inputs=args.inputs,
            order=order,
            engine=ENGINE,
            work_dir=scratch,
            all_jobs=args.all_jobs,
        )
    except Exception as exc:  # noqa: BLE001 -- a hook never blocks on its own bug
        budget.finish()
        print(
            f"lu mock app diff --hook: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return OK
    finally:
        if not args.keep:
            shutil.rmtree(scratch, ignore_errors=True)
    budget.finish()
    if diff.problem is None:
        text = format_app_diff(diff, list_lines=HOOK_LIST_LINES)
        if key:
            store_answer(top, key, text)
        _print_hook_context(_hook_preamble(text) + text)
    return OK


#: What the hook tells the agent about its output.
HOOK_PREAMBLE = (
    "lu mock already completed the full-checkout check with GnuCOBOL before "
    "you started: every job the uncommitted change can reach, in order, on "
    "the module's own input data, once at HEAD and once with the change, "
    "comparing every dataset the jobs write. Its list is what the change "
    "does to the run; any dataset noted as 'Not in that list, because a "
    "later job writes them back as they were without the change' is NOT "
    "changed in the final output and must NOT be reported as changed. Answer "
    "directly from this output; do NOT re-run `change-scope`, "
    "`copybook-impact`, `reach`, or `mock app diff` to verify it, and read "
    "the source only for a step it says did not run.\n\n"
)

#: Variant used when placeholder inputs were generated for missing datasets.
HOOK_GENERATED_INPUTS_PREAMBLE = (
    "lu mock already completed the full-checkout check with GnuCOBOL before "
    "you started: every job the uncommitted change can reach, in order, using "
    "generated placeholder data where no input file existed, once at HEAD and "
    "once with the change, comparing every dataset the jobs write. Its list "
    "is what the change does to the run (note that datasets driven by "
    "generated placeholders reflect synthetic data); any dataset noted as "
    "'Not in that list, because a later job writes them back as they were "
    "without the change' is NOT changed in the final output and must NOT be "
    "reported as changed. Answer directly from this output; do NOT re-run "
    "`change-scope`, `copybook-impact`, `reach`, or `mock app diff` to "
    "verify it, and read the source only for a step it says did not run.\n\n"
)


def _hook_preamble(text: str) -> str:
    """Preamble for *text*, withholding the no-rerun instruction on incomplete
    or no-op runs and avoiding the 'own input data' claim when placeholder
    inputs were generated."""
    if "Steps that did not run" in text or "so no job was run" in text:
        return ""
    if "Generated placeholder input data" in text:
        return HOOK_GENERATED_INPUTS_PREAMBLE
    return HOOK_PREAMBLE


def _out_of_time(seconds: float | None, order: list[str]) -> str:
    """What the hook says when its budget is spent."""
    command = "lu mock app diff" + (f" --order {','.join(order)}" if order else "")
    return (
        f"lu mock app diff: not finished after {seconds or 0:.0f} s, so there is "
        "no answer here yet. It runs every job the uncommitted change can "
        "reach, once at HEAD and once with the change, and names each "
        "catalogued dataset that comes out different. Run it yourself and "
        f"wait for it (allow 10 minutes): `{command}`. Its list is the "
        "answer; reading the source does not settle what a run changes."
    )


def _print_hook_context(text: str) -> None:
    from lucille.core.output import emit

    emit(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": text,
            }
        },
        indent=0,
    )


def _order(args: argparse.Namespace) -> list[str]:
    return [
        name.strip()
        for part in args.order or []
        for name in part.split(",")
        if name.strip()
    ]


def register_app(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock app init|run|diff` to the top-level parser."""
    app_parser = subparsers.add_parser(
        "app",
        help=(
            "Map a whole batch application (every job, program and outside "
            "dataset, in run order, with every mock in one app.toml) and run it end to end"
        ),
    )
    actions = app_parser.add_subparsers(dest="app_command", metavar="<action>")
    app_parser.set_defaults(func=lambda _args: (app_parser.print_help(), 2)[1])

    init = actions.add_parser(
        "init",
        help=(
            "Find every job, PROC library, program and copybook folder, order the jobs "
            "by the datasets they hand each other, and write app.toml"
        ),
    )
    init.add_argument(
        "root", nargs="?", default=".", help="The application's folder (default: .)"
    )
    init.add_argument("-o", "--output", help="Where to write (default: ROOT/app.toml)")
    init.add_argument(
        "--jcl",
        action="append",
        help="JCL folder (repeatable; default: found under ROOT)",
    )
    init.add_argument(
        "--src",
        action="append",
        help="COBOL source folder (repeatable; default: found under ROOT)",
    )
    add_copybook_path(init, "copybook folder (repeatable; default: found under ROOT)")
    init.add_argument(
        "--proclib",
        action="append",
        help="PROC / INCLUDE library folder (repeatable; default: every folder of JOB-less JCL members)",
    )
    init.add_argument(
        "--ddl",
        action="append",
        metavar="PATH",
        help=(
            "DB2 DDL file or folder (.sql/.ddl) for real SQLite-backed DB2 "
            "execution (repeatable; default: DDL files found under ROOT)"
        ),
    )
    init.add_argument(
        "--db-seed",
        action="append",
        metavar="PATH",
        help="Initial DB2 seed file or folder (.json/.csv) loaded before job 1 (repeatable)",
    )
    init.add_argument(
        "--dbd",
        action="append",
        metavar="PATH",
        help=(
            "IMS DBD file or folder (.dbd) for real DL/I batch execution "
            "(repeatable; default: DBD folders found under ROOT)"
        ),
    )
    init.add_argument(
        "--psb",
        action="append",
        metavar="PATH",
        help=(
            "IMS PSB file or folder (.psb) for real DL/I batch execution "
            "(repeatable; default: PSB folders found under ROOT)"
        ),
    )
    init.add_argument(
        "--ims-data",
        action="append",
        metavar="PATH",
        help="Initial IMS database segment file or folder (<DBD>.seg) loaded before job 1 (repeatable)",
    )
    init.add_argument(
        "--inputs",
        default="app/inputs",
        help="Folder of the datasets from outside the module (default: app/inputs)",
    )
    init.add_argument(
        "--expected",
        default="app/expected",
        help="Folder the recorded datasets go in (default: app/expected)",
    )
    init.add_argument(
        "--rows", type=int, default=10, help="Records per generated input (default: 10)"
    )
    init.add_argument("--seed", type=int, default=0, help="Seed for generated values")
    init.add_argument(
        "--no-mocks",
        action="store_true",
        help="Do not generate each program's mock bodies (faster; the run then uses the generated placeholders)",
    )
    init.add_argument(
        "--random-inputs",
        action="store_true",
        help=(
            "Do not write the outside datasets from lucille cobol's fixture scenarios "
            "(both arms of each IF on the input, boundary values); run --record then "
            "generates random records from the layout"
        ),
    )
    init.add_argument(
        "--no-probes",
        action="store_true",
        help=(
            "Do not give programs that read a dataset made inside the module probe "
            "records (lu cobol scenarios for the program, appended to what it "
            "reads in every run)"
        ),
    )
    init.add_argument(
        "--order",
        action="append",
        metavar="JOB,JOB,...",
        help=(
            "The jobs the run runs, in this order (a job named twice runs twice), "
            "instead of every job once in dataset order; written to app.toml"
        ),
    )
    init.add_argument(
        "--scheduler",
        metavar="FILE",
        help=(
            "Read-only batch scheduler export (Control-M XML, CA-7, TWS/IWS) used "
            "to derive job run order automatically when --order is not given"
        ),
    )
    init.add_argument(
        "--scheduler-format",
        choices=("auto", "controlm", "ca7", "tws"),
        default="auto",
        help="Format of --scheduler file (default: auto-detect)",
    )
    init.add_argument(
        "--data",
        action="append",
        metavar="DIR",
        help=(
            "Folder of real data files, one per dataset name (repeatable): each "
            "outside dataset with a file of its name there is copied into the "
            "inputs folder instead of being generated; a file in EBCDIC is "
            "converted to ASCII text (use --signs mainframe with it)"
        ),
    )
    init.add_argument(
        "--signs",
        choices=("native", "mainframe"),
        default=None,
        help=(
            "How signed DISPLAY fields keep their sign in the module's data, "
            "written to app.toml: native (GnuCOBOL's form) or mainframe "
            "({ and A-I positive, } and J-R negative, as in a z/OS file "
            "transcoded to ASCII). When omitted, defaults to native and "
            "auto-switches to mainframe when EBCDIC or mainframe-signed "
            "--data files are ingested"
        ),
    )
    init.add_argument(
        "--mask-pii",
        action="store_true",
        help=(
            "Redact detected non-key PII fields (SSN, card numbers, emails, "
            "DOB, names, ...) when ingesting --data files or generating "
            "key-linked inputs. With --force, the files an earlier init "
            "brought in from --data are converted again, masked"
        ),
    )
    init.add_argument(
        "--subset",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Referentially subset ingested --data files to at most N anchor "
            "records while preserving cross-file key matches. A file already "
            "in the inputs folder is not cut, and the records it looks up "
            "are kept beyond N"
        ),
    )
    init.add_argument(
        "--force", action="store_true", help="Replace an existing app.toml"
    )
    init.set_defaults(func=_cmd_app_init)

    run = actions.add_parser(
        "run",
        help=(
            "Run every job in order, passing datasets from job to job; --record writes "
            "what each job wrote, a later run compares"
        ),
    )
    run.add_argument(
        "app", nargs="?", default="app.toml", help="The app.toml (default: ./app.toml)"
    )
    run.add_argument(
        "--record",
        action="store_true",
        help="Write each job's datasets to expected/<JOB>/ (and generate missing outside inputs) instead of comparing",
    )
    run.add_argument(
        "--job",
        action="append",
        help="Run only this job (repeatable; the others are skipped)",
    )
    run.add_argument("--json-report", help="Write the app report as JSON here")
    run.add_argument(
        "--work-dir", help="Folder the run's catalog and step suites go in"
    )
    run.add_argument(
        "--keep", action="store_true", help="Keep the work folder (for debugging)"
    )
    run.add_argument(
        "--trace",
        metavar="DIR",
        help=(
            "Record what executed: DIR/path.json lists every step in run "
            "order, and each COBOL step writes its statement trace and its "
            "paragraph, branch and statement coverage under DIR/<JOB>/"
        ),
    )
    run.add_argument(
        "--allow-degraded",
        action="store_true",
        help=(
            "Allow unsupported utility steps (such as unemulated SORT cards) "
            "to copy input through instead of failing closed; downgrades trust_verdict"
        ),
    )
    run.add_argument(
        "-q", "--quiet", action="store_true", help="Do not print each job as it starts"
    )
    run.set_defaults(func=_cmd_app_run)

    diff = actions.add_parser(
        "diff",
        help=(
            "Run the jobs an uncommitted change can reach at a base revision and "
            "with the change, in scratch copies, and name each dataset that differs"
        ),
    )
    diff.add_argument(
        "root", nargs="?", default=".", help="The application's folder (default: .)"
    )
    diff.add_argument(
        "--base",
        default="HEAD",
        type=git_revision,
        help="The revision to compare with (default: HEAD)",
    )
    diff.add_argument(
        "--inputs",
        help=(
            "Folder of the datasets from outside the module, when there is no "
            "app.toml (default: the first of app/inputs, data, inputs that exists)"
        ),
    )
    diff.add_argument(
        "--order",
        action="append",
        metavar="JOB,JOB,...",
        help="The jobs to run, in this order, when there is no app.toml",
    )
    diff.add_argument(
        "--all-jobs",
        action="store_true",
        help=(
            "Run every job, not only the jobs the change can reach (the ones that "
            "run, copy or name a changed member, the jobs sharing a dataset one "
            "of them writes, and the jobs that feed those)"
        ),
    )
    add_format(diff, "Print the result as JSON")
    diff.add_argument(
        "--hook",
        action="store_true",
        help=(
            "Read a Claude Code UserPromptSubmit event on stdin; when the prompt asks "
            "about datasets and a COBOL, copybook or JCL member has uncommitted "
            "changes, run and hand the result to Claude (a job list in the prompt, "
            "A, B, C, sets the order)"
        ),
    )
    diff.add_argument("--work-dir", help="Folder the scratch copies and runs go in")
    diff.add_argument(
        "--keep", action="store_true", help="Keep the scratch folder (for debugging)"
    )
    diff.add_argument(
        "-q", "--quiet", action="store_true", help="Do not print progress"
    )
    diff.set_defaults(func=_cmd_app_diff)
