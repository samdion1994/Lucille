"""The map's Datasets view: each dataset with the record layout that maps it,
and mock records generated from that layout.

A dataset gets its layout from the COBOL programs that read or write it: the
scan's ``COBOL_DATASET_READS`` / ``COBOL_DATASET_WRITES`` rows name the
program and the file (the FD) bound to the dataset, through the JCL DD or a
literal ASSIGN. The FD's 01 records, with every ``COPY`` expanded from the
repository's copybook folders, are the layout. Each layout carries:

- ``source``: the copybook the FD copies (its text, on the map as a member),
  or the FD's own lines when the records are written in the program;
- ``records``: per 01 record, its views (the record as declared, then one
  per ``REDEFINES``) with every field placed (offset, length, PICTURE,
  USAGE), as ``lu cobol generate decode --list-views`` reports them;
- ``sample``: a few generated rows (CSV), and ``command``: the ``lu cobol
  generate data`` command that generates more (``--view`` names a
  REDEFINES view to generate through).

``lu floorplan serve`` generates records on request through
:func:`generate` (CSV, an annotated hex dump, or the record file itself).
Programs are parsed only for this.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core import preprocessors
from lucille.core.lines import split_source_lines
from lucille.core.source_io import read_source
from lucille.jcl.api import gdg_reference
from lucille.scan.api import MockDataError as MockDataError
from lucille.workspace.floorplan import layout_cache, layout_workers
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    access_type,
    is_scratch,
    run_procs,
)

logger = logging.getLogger(__name__)

#: Rows in the sample a layout carries.
SAMPLE_ROWS = 5
#: Rows ``generate`` writes, at most.
MAX_ROWS = 10000
FORMATS = ("csv", "hex", "records")

_READS, _WRITES = "COBOL_DATASET_READS", "COBOL_DATASET_WRITES"
_JCL_READS, _JCL_WRITES = "depends_on_dataset", "creates_dataset"
_FD = re.compile(r"^\s*(?:FD|SD)\s+([A-Z0-9][A-Z0-9-]*)", re.IGNORECASE)
_END = re.compile(
    r"^\s*(?:FD|SD)\s|\bSECTION\s*\.|^\s*PROCEDURE\s+DIVISION", re.IGNORECASE
)
_COPY = re.compile(r"\bCOPY\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$-]*)", re.IGNORECASE)
_FREE_LEAD = re.compile(
    r"^\s*(?:FD|SD|COPY|\d{2}|WORKING-STORAGE|LOCAL-STORAGE|LINKAGE|FILE|"
    r"PROCEDURE|IDENTIFICATION|ID|DATA|ENVIRONMENT)\b",
    re.IGNORECASE,
)


def _code(line: str) -> str | None:
    """The code area of a fixed-format line (columns 8-72, whatever columns
    1-6 hold: sequence numbers or change tags), None for a comment line. A
    line with a blank sequence area or free-format COBOL lead is read whole,
    with inline ``*>`` comments stripped."""
    if line.lstrip().startswith("*>"):
        return None
    if len(line) > 6 and line[6] in "*/" and line[6:8] != "*>":
        return None
    if (
        len(line) > 6
        and line[:6].strip()
        and line[6] in " -Dd"
        and (line[:6].strip().isdigit() or not _FREE_LEAD.match(line))
    ):
        code = line[7:72]
    else:
        code = line
    return code.split("*>", 1)[0]


def fd_block(text: str, fd: str) -> tuple[int, list[str]]:
    """The 1-based first line of FD (or SD) *fd* in *text*, and its lines up
    to the next FD, section or the PROCEDURE DIVISION; (0, []) when absent."""
    lines = split_source_lines(text)
    for i, line in enumerate(lines):
        code = _code(line)
        found = _FD.match(code or "")
        if not found or found.group(1).upper() != fd.upper():
            continue
        block = [line]
        for rest in lines[i + 1 :]:
            if _END.search(_code(rest) or ""):
                break
            block.append(rest)
        return i + 1, block
    return 0, []


def fd_copies(block: list[str]) -> list[str]:
    """The members the lines of an FD copy, in order."""
    out: list[str] = []
    for line in block:
        for m in _COPY.finditer(_code(line) or ""):
            if m.group(1).upper() not in out:
                out.append(m.group(1).upper())
    return out


def program_records(
    path: Path, dirs: list[str], warnings: list[str] | None = None
) -> list[Any]:
    """The record roots of the program at *path*, ``COPY`` expanded from
    *dirs*; each FILE SECTION record carries its FD as ``fd_file_name``."""
    try:
        text = read_source(path)
        return list(
            cobol_api.parse_copybook_records(
                text, filename=path.name, copybook_paths=dirs, warnings=warnings
            )
        )
    except (OSError, cobol_api.CopybookLayoutError) as exc:
        raise MockDataError(f"{path.name}: {exc}") from exc


def of_fd(records: list[Any], fd: str) -> list[Any]:
    """The 01 records of FD (or SD) *fd*."""
    return [
        r
        for r in records
        if str(r.get_metadata("fd_file_name") or "").upper() == fd.upper()
    ]


def _generatable(record: Any) -> bool:
    options = cobol_api.DataGeneratorOptions()
    return bool(cobol_api.flatten_record(record, options, ignore_root_redefines=True))


def _field(placed: Any) -> dict[str, Any]:
    spec = placed.spec
    out: dict[str, Any] = {
        "n": spec.name,
        "q": spec.qualified_name,
        "lv": spec.level,
        "off": placed.offset,
        "len": placed.length,
        "cat": spec.category.value,
    }
    if spec.picture:
        out["pic"] = spec.picture
    if spec.usage and spec.usage.upper() != "DISPLAY":
        out["use"] = spec.usage
    if spec.subscripts:
        out["sub"] = list(spec.subscripts)
    if spec.is_filler:
        out["filler"] = True
    return out


def record_json(record: Any) -> dict[str, Any]:
    """*record*'s views with their fields placed (FILLER included, every
    occurrence expanded: every byte of the record)."""
    options = cobol_api.DataGeneratorOptions().for_record_image()
    views = cobol_api.build_record_views(record, options)
    out = []
    for view in views.views:
        out.append(
            {
                "name": view.name,
                "redefines": view.redefines,
                "offset": view.offset,
                "length": view.length,
                "fields": [_field(p) for p in view.fields],
                "more": 0,
            }
        )
    return {
        "name": record.name,
        "length": views.framing_length,
        "views": out,
        "redefines": len(out) - 1,
        "moreViews": 0,
        "caveats": list(views.caveats),
    }


def _sample(record: Any) -> str:
    options = cobol_api.DataGeneratorOptions(rows=SAMPLE_ROWS, seed=1)
    try:
        dataset = cobol_api.CopybookDataGenerator(options).generate_from_record(record)
        return str(dataset.to_csv())
    except Exception:  # a sample is a nicety; the layout stands without it
        logger.debug("cannot generate a sample for a record", exc_info=True)
        return ""


def gen_command(program: str, record: str, dirs: list[str], root: Path) -> str:
    """The ``lu cobol generate data`` command generating this record's
    data."""
    words = ["lu", "cobol", "generate", "data", program, "--record", record]
    words += ["-n", "100"]
    for d in dirs:
        words += ["--copybook-path", str(Path(d).relative_to(root))]
    return " ".join(shlex.quote(w) for w in words)


@dataclass
class _Dataset:
    name: str
    readers: list[str] = field(default_factory=list)
    writers: list[str] = field(default_factory=list)
    #: (program path, FD name) bound to it.
    files: list[tuple[str, str, str]] = field(default_factory=list)

    def add(self, where: list[str], path: str) -> None:
        if path not in where:
            where.append(path)


def cics_datasets(
    scan: ScanData, normalize: Callable[[str], str | None]
) -> dict[str, str]:
    """CICS file name -> the dataset its CSD definition (a CSD member, or a
    job's in-stream DFHCSDUP input) names."""
    out: dict[str, str] = {}
    for link in scan.links:
        if link.source_kind != "cics_file" or link.type != _JCL_READS:
            continue
        name = normalize(link.target_name)
        if name and link.detail.get("definition") == "CSD":
            out.setdefault(link.source_name.upper(), name)
    return out


def cics_dataset(link: ScanLink, files: dict[str, str]) -> str | None:
    """The dataset a program's ``EXEC CICS`` file command reaches, through
    the CICS file's definition; None for another link or an undefined file."""
    if link.target_kind != "cics_file" or link.type not in _CICS_OPS:
        return None
    return files.get(link.target_name.upper())


_CICS_OPS = {"reads_file": _READS, "writes_file": _WRITES}


def _skipped_procs(scan: ScanData, called: set[int] | None) -> set[int]:
    return run_procs(scan) if called is None else called


def _collect(
    scan: ScanData,
    by_id: dict[int, ScanFile],
    normalize: Callable[[str], str | None],
    *,
    called: set[int] | None = None,
) -> dict[str, _Dataset]:
    found: dict[str, _Dataset] = {}
    files = cics_datasets(scan, normalize)
    skip = _skipped_procs(scan, called)
    # A job step whose program's own link names the dataset is that program:
    # listing the job too counted one user twice.
    covered: set[tuple[str, str, str, bool]] = set()
    steps: list[tuple[str, str, str, bool, str]] = []
    for link in scan.links:
        kind = access_type(link)
        online = cics_dataset(link, files)
        if online is not None:  # EXEC CICS READ / WRITE ... FILE(name)
            _add_online(found, online, kind, by_id.get(link.source_id))
            continue
        if (
            kind not in (_READS, _WRITES, _JCL_READS, _JCL_WRITES)
            # a run PROC (its job carries the use), a CSD define (no open),
            # a scratch DD (dies at step end)
            or link.source_id in skip
            or link.detail.get("definition") == "CSD"
            or is_scratch(link)
        ):
            continue
        source = by_id.get(link.source_id)
        name = normalize(link.target_name)
        if source is None or not name:
            continue
        ds = found.setdefault(name, _Dataset(name))
        reads = kind in (_READS, _JCL_READS)
        step = str(link.detail.get("step") or "")
        if kind in (_JCL_READS, _JCL_WRITES) and source.kind == "job":
            # a pre-delete step; a utility that loads the dataset
            # (``written_by``) writes it whatever its disposition
            if (
                not reads
                and _deletes(link.detail)
                and not link.detail.get("written_by")
            ):
                continue
            steps.append((name, source.path, step, reads, source.path))
            continue
        if link.detail.get("jcl_file"):
            covered.add((name, str(link.detail["jcl_file"]), step, reads))
        ds.add(ds.readers if reads else ds.writers, source.path)
        if kind in (_READS, _WRITES):
            _bind_fd(ds, source.path, link.detail)
    for name, job, step, reads, path in steps:
        if (name, job, step, reads) not in covered:
            ds = found[name]
            ds.add(ds.readers if reads else ds.writers, path)
    return found


def _add_online(
    found: dict[str, _Dataset], name: str, kind: str, source: ScanFile | None
) -> None:
    """Note *source* as a reader or writer of CICS file dataset *name*."""
    if source is not None:
        ds = found.setdefault(name, _Dataset(name))
        ds.add(ds.readers if kind == "reads_file" else ds.writers, source.path)


def _deletes(detail: dict[str, Any]) -> bool:
    """A DD whose normal disposition is DELETE (``DISP=(MOD,DELETE)``, the
    pre-delete step): the step clears the dataset, it writes no records."""
    parts = str(detail.get("disp") or "").strip("()").upper().split(",")
    return len(parts) > 1 and parts[1].strip() == "DELETE"


def _bind_fd(ds: _Dataset, program: str, detail: dict[str, Any]) -> None:
    """Note the FD (and DD) through which *program* opens *ds*."""
    fd = str(detail.get("cobol_file_name") or "").upper()
    bound = (program, fd, str(detail.get("dd_name") or ""))
    if fd and bound not in ds.files:
        ds.files.append(bound)


def _include_dirs(scan: ScanData) -> dict[int, set[str]]:
    """Per program, the folders of the copybooks it copies, nested ones
    included."""
    by_id = {f.id: f for f in scan.files}
    copies: dict[int, set[int]] = {}
    for link in scan.links:
        target = by_id.get(link.target_id) if link.target_id else None
        if link.type == "includes" and target is not None:
            copies.setdefault(link.source_id, set()).add(target.id)
    out: dict[int, set[str]] = {}
    for start in copies:
        seen, todo = set(), list(copies[start])
        while todo:
            book = todo.pop()
            if book not in seen:
                seen.add(book)
                todo += copies.get(book, ())
        out[start] = {str(PurePosixPath(by_id[b].path).parent) for b in seen}
    return out


def _layout_key(program: str, fd: str, dd: str) -> str:
    return json.dumps([program, fd, dd], separators=(",", ":"))


class _Layouts:
    """FD layouts, each program parsed once."""

    def __init__(
        self,
        scan: ScanData,
        root: Path,
        progress: Callable[[str], None] | None = None,
        cached: dict[str, Any] | None = None,
    ) -> None:
        self.root = root
        self.progress = progress
        self.ids = {f.path: f.id for f in scan.files}
        self.dirs = _include_dirs(scan)
        self.records: dict[str, tuple[list[Any], list[str]] | None] = {}
        self.failed: set[str] = set()
        self.missing: set[tuple[str, str, str]] = set()
        self.cached: dict[str, Any] = cached if cached is not None else {}
        self.dirty = False
        self.hook_failed = False
        self.copybooks = {
            f.name.upper(): f.path for f in scan.files if f.kind == "copybook"
        }

    def _record(self, result: tuple[str, list[Any] | None, list[str], bool]) -> None:
        path, records, notes, failed = result
        self.hook_failed |= failed and records is not None
        self.records[path] = (records, notes) if records is not None else None
        if records is None:
            self.failed.add(path)
        if self.progress is not None and len(self.records) % 10 == 0:
            with cobol_api.copybook_lookups_paused():
                self.progress(f"dataset layouts: processed {len(self.records)} members")

    def prefetch(self, bindings: set[tuple[str, str, str]]) -> None:
        paths = sorted(
            {
                program
                for program, fd, dd in bindings
                if _layout_key(program, fd, dd) not in self.cached
            }
        )
        jobs = [(path, str(self.root), self.dirs_of(path)) for path in paths]
        for result in layout_workers.parse_jobs(jobs):
            self._record(result)

    def program(self, path: str) -> tuple[list[Any], list[str]] | None:
        """*path*'s records and the notes on COPYs left out, parsed once."""
        if path not in self.records:
            (result,) = layout_workers.parse_jobs(
                [(path, str(self.root), self.dirs_of(path))]
            )
            self._record(result)
        return self.records[path]

    def dirs_of(self, path: str) -> list[str]:
        rel = sorted(self.dirs.get(self.ids.get(path, -1), ()))
        return [str(self.root / d) for d in rel]

    def _source(self, program: str, fd: str) -> dict[str, Any]:
        text = read_source(self.root / program)
        line, block = fd_block(text, fd)
        member = next((m for m in fd_copies(block) if m in self.copybooks), None)
        if member is not None:
            book = self.copybooks[member]
            lines = split_source_lines(read_source(self.root / book))
            line, block = 1, lines
        source: dict[str, Any] = {"path": book if member else program, "line": line}
        if member:
            source["member"] = member
        source["text"] = "\n".join(block)
        source["more"] = 0
        return source

    def get(self, program: str, fd: str, dd: str) -> dict[str, Any] | None:
        key = _layout_key(program, fd, dd)
        if key in self.cached:
            result = self.cached[key]
            if result is None:
                self.missing.add((program, fd, dd))
            if result is None or isinstance(result, dict):
                return result
        parsed = self.program(program)
        records = of_fd(parsed[0], fd) if parsed else []
        if not parsed or not records:
            if parsed:
                self.missing.add((program, fd, dd))
                self.cached[key] = None
                self.dirty = True
            return None
        try:
            layout = self._layout(program, fd, dd, records, parsed[1])
        except Exception:  # a layout that cannot be read is left off the map
            logger.debug("cannot read the record layout of %s", program, exc_info=True)
            self.failed.add(program)
            return None
        if layout["sample"]["csv"]:
            self.cached[key] = layout
            self.dirty = True
        return layout

    def _layout(
        self, program: str, fd: str, dd: str, records: list[Any], notes: list[str]
    ) -> dict[str, Any]:
        source = self._source(program, fd)
        first = next((r for r in records if _generatable(r)), records[0])
        dirs = self.dirs_of(program)
        return {
            "program": program,
            "fd": fd,
            "dd": dd,
            "dirs": [str(Path(d).relative_to(self.root)) for d in dirs],
            "source": source,
            "records": [record_json(r) for r in records],
            "sample": {"record": first.name, "csv": _sample(first)},
            "command": gen_command(program, first.name, dirs, self.root),
            "notes": notes,
        }


def _unique(ds: _Dataset, layouts: _Layouts) -> list[dict[str, Any]]:
    """The layouts of *ds*'s FDs, each once (two programs copying one
    copybook show one layout), in the order :func:`_shown_first` gives."""
    found, seen = [], set()
    for program, fd, dd in ds.files:
        layout = layouts.get(program, fd, dd)
        if layout is None:
            continue
        same = (
            layout["source"]["path"],
            json.dumps(layout["records"], sort_keys=True),
            json.dumps(layout["notes"], sort_keys=True),
        )
        if same not in seen:
            seen.add(same)
            found.append(layout)
    return sorted(found, key=_shown_first)


def _shown_first(layout: dict[str, Any]) -> tuple[bool, int]:
    """The layout a dataset shows first: one a copybook holds (shared, so the
    record as the application defines it), then the one with the most
    fields, rather than an FD that reads the record as one or two blocks."""
    copybook = "member" in layout["source"]
    fields = sum(len(r["views"][0]["fields"]) for r in layout["records"] if r["views"])
    return (not copybook, -fields)


def _gdg_use_row(link: ScanLink, source: ScanFile) -> dict[str, Any] | None:
    if link.type == "names_dataset" and isinstance(link.detail.get("gdg"), dict):
        return {
            "member": source.path,
            "step": str(link.detail.get("step") or ""),
            "dd": "",
            "generation": "",
            "mode": "define",
            "line": link.line,
        }
    kind = access_type(link)
    if kind not in (_READS, _WRITES, _JCL_READS, _JCL_WRITES):
        return None
    if link.detail.get("definition") == "CSD":
        return None
    mode = "read" if kind in (_READS, _JCL_READS) else "write"
    gen = str(link.detail.get("generation") or "")
    if not gen:
        ref = gdg_reference(link.target_name)
        gen = ref.generation if ref is not None else ""
    dd = str(link.detail.get("ddname") or link.detail.get("dd_name") or "").upper()
    return {
        "member": source.path,
        "step": str(link.detail.get("step") or ""),
        "dd": dd,
        "generation": gen,
        "mode": mode,
        "line": link.line,
    }


def _gdg_uses(
    scan: ScanData,
    by_id: dict[int, ScanFile],
    normalize: Callable[[str], str | None],
    gdg: dict[str, dict[str, Any]],
    *,
    called: set[int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Generation-level uses for each GDG base in *gdg*, sorted by member and line."""
    skip = _skipped_procs(scan, called)
    raw: dict[str, list[dict[str, Any]]] = {}
    seen: dict[str, set[tuple[Any, ...]]] = {}
    for link in scan.links:
        source = by_id.get(link.source_id)
        name = normalize(link.target_name)
        if source is None or source.id in skip or not name or name not in gdg:
            continue
        row = _gdg_use_row(link, source)
        if row is None:
            continue
        sig = (
            row["member"],
            row["step"],
            row["dd"],
            row["generation"],
            row["mode"],
            row["line"],
        )
        bucket = seen.setdefault(name, set())
        if sig not in bucket:
            bucket.add(sig)
            raw.setdefault(name, []).append(row)
    return {
        name: sorted(
            items,
            key=lambda u: (u["member"], u["line"] or 0, u["step"], u["dd"]),
        )
        for name, items in raw.items()
    }


def _dataset_entries(
    collected: dict[str, _Dataset],
    layouts: _Layouts,
    defined: dict[str, list[str]],
    gdg: dict[str, dict[str, Any]] | None,
    gdg_uses: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    out = []
    for ds in sorted(collected.values(), key=lambda d: d.name):
        entry: dict[str, Any] = {
            "name": ds.name,
            "readers": ds.readers,
            "writers": ds.writers,
            "layouts": _unique(ds, layouts),
        }
        if ds.name in defined:
            entry["cics_files"] = sorted(defined[ds.name])
        if gdg and ds.name in gdg:
            entry["gdg"] = gdg[ds.name]
            entry["uses"] = gdg_uses.get(ds.name, [])
        out.append(entry)
    out.sort(key=lambda d: (not d["layouts"], d["name"]))
    return out


def build_datasets(
    scan: ScanData,
    root: Path,
    by_id: dict[int, ScanFile],
    normalize: Callable[[str], str | None],
    warnings: list[str],
    *,
    gdg: dict[str, dict[str, Any]] | None = None,
    progress: Callable[[str], None] | None = None,
    cache_path: Path | None = None,
) -> list[dict[str, Any]]:
    """The graph's ``datasets``: each dataset the programs and jobs read or
    write, with the layouts of the FDs bound to it (see the module
    docstring), a copybook's and the fullest first. Those with a layout come
    first. GDG entries also carry ``gdg`` and generation-level ``uses``."""
    called = run_procs(scan)
    collected = _collect(scan, by_id, normalize, called=called)
    gdg_uses = _gdg_uses(scan, by_id, normalize, gdg, called=called) if gdg else {}
    if gdg:
        for name in gdg:
            collected.setdefault(name, _Dataset(name))
    defined: dict[str, list[str]] = {}
    for file, dataset in cics_datasets(scan, normalize).items():
        defined.setdefault(dataset, []).append(file)
    layouts = _Layouts(scan, root, progress)
    dirs = {directory for found in layouts.dirs.values() for directory in found}
    bindings = {binding for ds in collected.values() for binding in ds.files}
    if cache_path is not None and bindings and progress is not None:
        progress("dataset layouts: checking cached inputs")
    key = (
        layout_cache.fingerprint(scan, root, dirs) if cache_path and bindings else None
    )
    if key is not None and cache_path is not None:
        layouts.cached = layout_cache.load(cache_path, key)
        reused = sum(_layout_key(*binding) in layouts.cached for binding in bindings)
        if reused and progress is not None:
            progress(f"dataset layouts: reusing {reused} cached file bindings")
    failures = preprocessors.failures()
    with cobol_api.cached_copybook_lookups():
        layouts.prefetch(bindings)
        out = _dataset_entries(collected, layouts, defined, gdg, gdg_uses)
    if (
        cache_path is not None
        and key is not None
        and layouts.dirty
        and not layouts.hook_failed
        and preprocessors.failures() == failures
        and layout_cache.fingerprint(scan, root, dirs) == key
    ):
        layout_cache.save(cache_path, key, layouts.cached)
    if layouts.failed:
        warnings.append(
            f"datasets: the record layouts of {len(layouts.failed)} program(s) "
            f"could not be read: {', '.join(sorted(layouts.failed)[:5])}"
        )
    if layouts.missing:
        programs = sorted({program for program, _, _ in layouts.missing})
        warnings.append(
            f"datasets: {len(layouts.missing)} file binding(s) have no record "
            f"layout: {', '.join(programs[:5])}"
        )
    return out


@dataclass
class MockRequest:
    """What ``/api/mockdata`` asks for."""

    program: str
    fd: str
    record: str
    rows: int = 10
    seed: int | None = None
    #: A REDEFINES view of the record to generate through (None: as declared).
    view: str | None = None
    format: str = "csv"
    charset: str = "ebcdic"


def generate(root: Path, request: MockRequest, dirs: list[str]) -> dict[str, Any]:
    """Records for *request*'s FD record, generated by lu cobol (COPY
    expanded from *dirs*): ``{"format", "seed", "text"}`` for CSV and hex,
    ``{"format", "seed", "base64", "length"}`` for the record file. With a
    ``view``, the record is generated through that REDEFINES overlay."""
    if request.format not in FORMATS:
        raise MockDataError(f"format is one of {', '.join(FORMATS)}")
    if not 1 <= request.rows <= MAX_ROWS:
        raise MockDataError(f"rows is 1 to {MAX_ROWS}")
    if request.charset not in ("ascii", "ebcdic"):
        raise MockDataError("charset is ascii or ebcdic")
    path = (root / request.program).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise MockDataError(f"{request.program} is not a member of this repository")
    try:
        return _generate(path, request, dirs)
    except MockDataError:
        raise
    except Exception as exc:  # reported to the page, never a dropped request
        raise MockDataError(f"{type(exc).__name__}: {exc}") from exc


def _generate(path: Path, request: MockRequest, dirs: list[str]) -> dict[str, Any]:
    records = of_fd(program_records(path, dirs), request.fd)
    wanted = request.record.upper()
    record = next((r for r in records if str(r.name).upper() == wanted), None)
    if record is None:
        raise MockDataError(f"FD {request.fd} has no record {request.record}")
    options = cobol_api.DataGeneratorOptions(rows=request.rows, seed=request.seed)
    if request.format != "csv":
        options = options.for_record_image()
    try:
        generator = cobol_api.CopybookDataGenerator(options)
        data = generator.generate_from_record(record, view=request.view)
    except cobol_api.CopybookLayoutError as exc:
        raise MockDataError(str(exc)) from exc
    encoding = cobol_api.EncodingOptions(charset=cobol_api.Charset(request.charset))
    out: dict[str, Any] = {"format": request.format, "seed": data.seed}
    if request.format == "csv":
        out["text"] = data.to_csv()
    elif request.format == "hex":
        out["text"] = data.to_hex_dump(encoding)
    else:
        raw = data.to_records(encoding)
        out["base64"] = base64.b64encode(raw).decode()
        out["length"] = len(raw)
    return out
