"""Generate the datasets a COBOL program or a set of JCL jobs reads, with
records built from the record layouts (copybooks) that map each file.

The records come from lucille cobol's fixture generator, through `lucille
mock generate --real-files`: with `scenarios="all"` every scenario's records one
after another (both arms of each IF the program tests on its input, the
values either side of each comparison, the smallest and largest values the
PICTUREs allow, plus the happy path's random records); with `"happy"` only
the happy path's random records. Used by `lu mock datasets` and by `app
init` (the module's outside datasets).
"""

from __future__ import annotations

import contextlib
import io
import logging
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.source_io import read_source
from lucille.mock.jobstream.signs import MAINFRAME, NATIVE, to_mainframe

logger = logging.getLogger(__name__)

SCENARIO_MODES = ("all", "branches", "happy")


@dataclass
class ProgramFiles:
    """What one program reads, as generated."""

    program: str
    #: FD / SELECT name -> its records.
    records: dict[str, bytes] = field(default_factory=dict)
    #: FD / SELECT name -> the DD name its ASSIGN names (None: not a DD).
    ddnames: dict[str, str | None] = field(default_factory=dict)
    error: str | None = None

    def for_dd(self, ddname: str) -> bytes | None:
        """The records of the one file assigned to `ddname`, if any."""
        hits = [
            name
            for name, dd in self.ddnames.items()
            if dd == ddname.upper() and name in self.records
        ]
        return self.records[hits[0]] if len(hits) == 1 else None


def program_files(
    source: Path,
    command: Callable[[list[str]], int],
    *,
    copybook_paths: list[Path] | None = None,
    real_subprograms: list[Path] | None = None,
    rows: int = 10,
    seed: int = 0,
    scenarios: str = "all",
    signs: str = NATIVE,
) -> ProgramFiles:
    """Generate every sequential file `source` reads (see the module
    docstring). `command` is the lu mock CLI, run in-process. `signs`:
    how signed DISPLAY fields keep their sign in the records
    (`jobstream.signs`); the generator writes GnuCOBOL's form."""
    from lucille.mock.analysis.dependencies import ddname_of_assign
    from lucille.mock.jobstream.runner import _quiet

    if scenarios not in SCENARIO_MODES:
        raise ValueError(f"scenarios must be one of {SCENARIO_MODES}")
    out = ProgramFiles(source.stem.upper())
    parsed = _assigns_of(source, copybook_paths or [])
    if parsed is None:
        out.error = "the program does not parse"
        return out
    assigns, plans = parsed
    out.ddnames = {name: ddname_of_assign(a) for name, a in assigns.items()}
    with tempfile.TemporaryDirectory(prefix="lucille-mock-data-") as tmp:
        cut = Path(tmp) / f"{source.stem}.cut"
        argv = [
            "generate",
            str(source),
            "-o",
            str(cut),
            "--force",
            "--seed",
            str(seed),
            "--scenarios",
            scenarios,
            "--rows",
            str(rows),
            "--real-files",
        ]
        for path in copybook_paths or []:
            argv += ["--copybook-path", str(path)]
        for real in real_subprograms or []:
            argv += ["--real", str(real)]
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            code = _quiet(command, argv)
        if code != 0:
            last = [line for line in log.getvalue().splitlines() if line.strip()]
            out.error = last[-1] if last else f"lu mock generate exited {code}"
            return out
        found: dict[str, list[tuple[int, Path]]] = {}
        for path in (Path(tmp) / "data").rglob("*.dat"):
            head, _, rest = path.name.partition("-")
            name = rest[: -len(".dat")].upper()
            if head.isdigit() and name in out.ddnames:
                found.setdefault(name, []).append((int(head), path))
        for name, paths in found.items():
            out.records[name] = b"".join(p.read_bytes() for _, p in sorted(paths))
    if signs == MAINFRAME:
        for name in out.records.keys() & plans.keys():
            plan = plans[name]
            out.records[name] = to_mainframe(
                out.records[name], plan.specs, plan.line_sequential
            )
    return out


def _assigns_of(
    source: Path, copybook_paths: list[Path]
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """(FD name -> its ASSIGN, FD name -> its record layout plan) of
    `source`, or None when it does not parse."""
    from lucille.cobol import parse_cobol
    from lucille.mock.analysis.dependencies import select_assigns
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.real_file_suite import plan_real_files
    from lucille.mock.jobstream.runner import _expanded

    try:
        text = read_source(source)
        expanded = _expanded(text, source, [str(p) for p in copybook_paths])
        ast = parse_cobol(expanded, filename=source.name).ast
        if ast is None:
            return None
        plans, _ = plan_real_files(ast, analyze(ast), keyed=True)
    except Exception:  # noqa: BLE001 - reported as "does not parse"
        logger.debug("cannot parse %s", source, exc_info=True)
        return None
    return select_assigns(ast), {plan.file.upper(): plan for plan in plans}


def dd_open_modes(source: Path, copybook_paths: list[Path]) -> dict[str, set[str]]:
    """DD name -> every mode (INPUT, OUTPUT, I-O, EXTEND) the program OPENs
    the file assigned to it in (#505); empty when the source does not
    parse."""
    from lucille.cobol import parse_cobol
    from lucille.mock.analysis.dependencies import ddname_of_assign, select_assigns
    from lucille.mock.jobstream.runner import _expanded

    try:
        text = read_source(source)
        expanded = _expanded(text, source, [str(p) for p in copybook_paths])
        ast = parse_cobol(expanded, filename=source.name).ast
    except Exception:  # noqa: BLE001 - no modes: the DISP decides
        logger.debug("cannot parse %s", source, exc_info=True)
        return {}
    if ast is None:
        return {}
    ddnames = {name: ddname_of_assign(a) for name, a in select_assigns(ast).items()}
    out: dict[str, set[str]] = {}
    for statement in ast.find_all_by_type("IOOpenStatement"):
        for name, mode in (getattr(statement, "file_modes", None) or {}).items():
            dd = ddnames.get(str(name).upper())
            if dd and mode:
                out.setdefault(dd, set()).add(str(mode).upper())
    return out


@dataclass
class WrittenDataset:
    name: str  # the file written (a DSN, or a DD name for a program)
    how: str  # all | branches | happy (lu cobol scenarios) | lines
    size: int  # bytes
    source: str  # the program, or the step that reads it first


def write_program_datasets(
    source: Path,
    out_dir: Path,
    command: Callable[[list[str]], int],
    *,
    copybook_paths: list[Path] | None = None,
    rows: int = 10,
    seed: int = 0,
    scenarios: str = "all",
    force: bool = False,
) -> tuple[list[WrittenDataset], list[str]]:
    """Write each file `source` reads into `out_dir`, named by its DD.
    (written, notes)."""
    files = program_files(
        source,
        command,
        copybook_paths=copybook_paths,
        rows=rows,
        seed=seed,
        scenarios=scenarios,
    )
    if files.error:
        return [], [f"{source.name}: {files.error}"]
    written: list[WrittenDataset] = []
    notes: list[str] = []
    for name, data in sorted(files.records.items()):
        dd = files.ddnames.get(name) or name
        target = out_dir / dd
        if target.exists() and not force:
            notes.append(f"{target} exists (use --force to replace it)")
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(WrittenDataset(dd, scenarios, len(data), files.program))
    if not files.records:
        notes.append(f"{source.name}: reads no sequential file to generate")
    return written, notes


def reader_of(read_by: str) -> tuple[str, str] | None:
    """(program, DD) of an `app.toml` `read_by` entry, `JOB.STEP (PROG DD)`."""
    inside = read_by.rpartition("(")[2].rstrip(")").split()
    return (inside[0].upper(), inside[1].upper()) if len(inside) == 2 else None
