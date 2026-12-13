"""The whole-scan pass joining COBOL files to the datasets JCL gives them.

The LandParty backend's ``CobolDatasetResolver``: a COBOL ``reads_file`` /
``writes_file`` row whose ASSIGN names a DD becomes a ``COBOL_DATASET_READS``
/ ``COBOL_DATASET_WRITES`` row to each dataset that DD names in the JCL steps
running the program (0.75, ``jcl_dd_lookup``); when no step runs it, in the
steps running a program that CALLs it, up to three calls up (0.6,
``jcl_via_call_chain``). An ASSIGN naming a dataset itself (two or more
qualifiers) is that dataset (0.85, ``literal_dsn``). Temporary datasets,
SYSOUT, DUMMY and in-stream data name no dataset. One row per program,
direction and dataset.

These rows are derived from other files' rows, so the pass reruns over the
whole scan, after resolution, every time.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from lucille.scan.model import (
    CALLS,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXTERNAL,
    READS_FILE,
    WRITES_FILE,
    Connection,
    ScannedFile,
)

_QUALIFIER = re.compile(r"^[A-Z@#$][A-Z0-9@#$-]{0,7}$")
_MAX_CALL_DEPTH = 3
_DIRECTIONS = {READS_FILE: COBOL_DATASET_READS, WRITES_FILE: COBOL_DATASET_WRITES}

#: (JCL file, job or PROC, step) -> ddname -> the dataset rows of that DD
#: (a multi-job deck's jobs may share step names).
_StepDds = dict[tuple[str, str, str], dict[str, list[Connection]]]
#: program file -> the (JCL file, step, job) running it.
_Runs = dict[str, list[tuple[str, str, str]]]


def literal_dsn(assign: str) -> str | None:
    """*assign* when it is a dataset name (two or more valid qualifiers)."""
    parts = assign.strip().strip("'\"").upper().split(".")
    if len(parts) >= 2 and all(_QUALIFIER.match(p) for p in parts):
        return ".".join(parts)
    return None


#: The sources of a JCL file's rows that are its steps (not an in-stream CSD
#: deck's transactions).
_STEPS = frozenset({"job", "proc"})


def _index_jcl(files: Iterable[ScannedFile]) -> tuple[_StepDds, _Runs]:
    dds: _StepDds = defaultdict(lambda: defaultdict(list))
    runs: _Runs = defaultdict(list)
    for f in files:
        if f.language != "jcl":
            continue
        for c in f.connections:
            step = str(c.detail.get("step") or "")
            if c.type == EXECUTES and c.target_path and c.source_kind in _STEPS:
                runs[c.target_path].append((f.path, step, c.source_name))
            elif c.type in (DEPENDS_ON_DATASET, CREATES_DATASET):
                ddname = str(c.detail.get("ddname") or "").upper()
                if ddname and not c.detail.get("temporary"):
                    dds[(f.path, c.source_name, step)][ddname].append(c)
    return dds, runs


def _callers(files: Iterable[ScannedFile]) -> dict[str, list[str]]:
    """program file -> the program files that CALL it."""
    out: dict[str, list[str]] = defaultdict(list)
    for f in files:
        for c in f.connections:
            if c.type == CALLS and c.target_path and c.target_path != f.path:
                if f.path not in out[c.target_path]:
                    out[c.target_path].append(f.path)
    return out


def _chain(
    path: str, runs: _Runs, callers: dict[str, list[str]]
) -> list[tuple[list[str], int]]:
    """The callers (breadth first, up to three calls up) that a step runs,
    each with the call path down to *path*."""
    found = []
    frontier = [[path]]
    seen = {path}
    for depth in range(1, _MAX_CALL_DEPTH + 1):
        nxt = []
        for trail in frontier:
            for caller in callers.get(trail[0], ()):
                if caller in seen:
                    continue
                seen.add(caller)
                if runs.get(caller):
                    found.append(([caller, *trail], depth))
                nxt.append([caller, *trail])
        if found:
            return found
        frontier = nxt
    return found


def _row(
    row: Connection, kind: str, dsn: str, confidence: float, detail: dict[str, Any]
) -> Connection:
    return Connection(
        row.source_name,
        row.source_kind,
        kind,
        dsn,
        "dataset",
        confidence,
        row.line,
        {"cobol_file_name": row.target_name, **detail},
        resolution=EXTERNAL,
        derived=True,
    )


def _lookup(
    row: Connection,
    kind: str,
    runs: list[tuple[str, str, str]],
    dds: _StepDds,
    extra: dict[str, Any],
) -> list[Connection]:
    ddname = str(row.detail.get("ddname") or "").upper()
    out = []
    for jcl_path, step, job in runs:
        for ds in dds.get((jcl_path, job, step), {}).get(ddname, ()):
            detail = {
                "dd_name": ddname,
                "dsn": ds.target_name,
                "dd_category": ds.type,
                "resolution_method": extra.get("method", "jcl_dd_lookup"),
                "jcl_file": jcl_path,
                "job": job,
                "step": step,
                **{k: v for k, v in extra.items() if k != "method"},
            }
            if "gdg_base" in ds.detail:
                detail["gdg_base"] = ds.detail["gdg_base"]
            if "generation" in ds.detail:
                detail["generation"] = ds.detail["generation"]
            for key in ("disp", "disp_defaulted", "scratch"):
                if ds.detail.get(key):
                    detail[key] = ds.detail[key]
            confidence = 0.6 if "call_path" in extra else 0.75
            out.append(_row(row, kind, ds.target_name, confidence, detail))
    return out


def _file_rows(
    f: ScannedFile,
    row: Connection,
    kind: str,
    index: tuple[_StepDds, _Runs],
    callers: dict[str, list[str]],
    names: dict[str, str],
) -> list[Connection]:
    dsn = literal_dsn(str(row.detail.get("assign_target") or ""))
    if dsn:
        detail = {"resolution_method": "literal_dsn", "dsn": dsn}
        return [_row(row, kind, dsn, 0.85, detail)]
    dds, runs = index
    out = _lookup(row, kind, runs.get(f.path, []), dds, {})
    if out:
        return out
    for trail, depth in _chain(f.path, runs, callers):
        extra = {
            "method": "jcl_via_call_chain",
            "call_path": [names.get(p, p) for p in trail],
            "call_depth": depth,
        }
        out.extend(_lookup(row, kind, runs[trail[0]], dds, extra))
    return out


def resolve_datasets(files: list[ScannedFile]) -> None:
    """Replace every file's derived rows with this scan's."""
    for f in files:
        f.connections = [c for c in f.connections if not c.derived]
    index = _index_jcl(files)
    callers = _callers(files)
    names = {f.path: f.name for f in files}
    for f in files:
        # PL/I and assembler file rows join the same way (the DD is the
        # file's TITLE or name, a DCB's DDNAME=): a WRITE to a DISP=SHR
        # dataset was stored as a read.
        # A REXX exec's EXECIO and ALLOCATE rows join the same way.
        if not (
            (f.language in ("cobol", "pl1", "asm") and f.kind == "program")
            or (f.language == "rexx" and f.kind == "exec")
        ):
            continue
        seen: set[tuple[str, str, str, str, str, str, str]] = set()
        derived = []
        for row in f.connections:
            kind = _DIRECTIONS.get(row.type)
            if kind is None or row.target_kind != "file":
                continue
            for new in _file_rows(f, row, kind, index, callers, names):
                key = (
                    new.source_name,
                    new.type,
                    new.target_name,
                    str(new.detail.get("jcl_file") or ""),
                    str(new.detail.get("job") or ""),
                    str(new.detail.get("step") or ""),
                    str(new.detail.get("dd_name") or ""),
                )
                if key not in seen:
                    seen.add(key)
                    derived.append(new)
        f.connections.extend(derived)
