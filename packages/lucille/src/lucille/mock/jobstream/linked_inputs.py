"""Scan-backed key-linked synthetic inputs and layout resolution for `lu mock app`.

Uses :mod:`lucille.scan.api`'s shared ``testdata`` planner and builder so
``lu mock app init`` generates cross-file key-linked datasets natively when
``--data`` is omitted, resolves each outside dataset's reading COBOL 01 record
for layout-aware EBCDIC/``COMP-3`` conversion, and subsets linked real datasets
referentially when ``--subset N`` is given.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core.source_io import read_source
from lucille.mock.jobstream.real_data import publish_together, subset_linked_inputs
from lucille.mock.jobstream.runner import _expanded
from lucille.mock.jobstream.signs import MAINFRAME, to_mainframe
from lucille.scan import api as scan_api

logger = logging.getLogger(__name__)

#: `AppInput.generate` value when `write_linked_inputs` wrote key-linked data.
LINKED = "linked"


def _fd_for_dd(ast: Any, ddname: str) -> str | None:
    from lucille.mock.analysis.dependencies import ddname_of_assign, select_assigns

    wanted = ddname.upper()
    for file_name, assign in select_assigns(ast).items():
        if ddname_of_assign(assign) == wanted:
            return file_name
    return None


def resolve_reader_record(
    source: Path, ddname: str, copybook_paths: list[Path]
) -> tuple[Any | None, tuple[int, int] | None]:
    """Return ``(record_01, key_span)`` for the FD assigned to *ddname* in
    *source*, or ``(None, None)`` when it cannot be resolved unambiguously.
    ``key_span`` is the (offset, length) of the file's ``RECORD KEY`` in
    that record, None for a file with no key: ``--mask-pii`` leaves those
    bytes as they are, so a masked file still matches the files that look
    its records up."""
    from lucille.cobol import parse_cobol

    try:
        text = read_source(source)
        expanded = _expanded(text, source, [str(p) for p in copybook_paths])
        ast = parse_cobol(expanded, filename=source.name).ast
    except Exception:  # noqa: BLE001 - unparseable program falls back to text mode
        logger.debug("cannot parse %s for reader layout", source, exc_info=True)
        return None, None
    if ast is None:
        return None, None
    fd = _fd_for_dd(ast, ddname)
    if fd is None:
        return None, None
    index = cobol_api.ProgramLayoutIndex.build(ast)
    records = list(index.records_for_file(fd))
    if len(records) != 1:
        return None, None
    return records[0], _primary_key_span(index, fd)


def _primary_key_span(index: Any, fd: str) -> tuple[int, int] | None:
    from lucille.mock.splicer.real_files import key_range

    facts = index.file_facts(fd)
    name = getattr(facts, "record_key", None) if facts is not None else None
    return key_range(index, fd, str(name)) if name else None


def _scan_plan(root: Path) -> scan_api.TestdataPlan | None:
    """Run an in-process scan of *root* into a scratch DB and load its
    testdata plan; returns ``None`` on scan/DB failure."""
    with tempfile.TemporaryDirectory(prefix="lucille-mock-scan-") as tmp:
        db_path = Path(tmp) / "scan.db"
        try:
            scan_api.scan_repository(root, db_path, store_results=True)
            # Closed before the folder goes: Windows cannot delete an
            # open database, and `with connect()` only ends a transaction.
            with contextlib.closing(sqlite3.connect(db_path)) as con:
                return scan_api.load_testdata_plan(con, root)
        except Exception:  # noqa: BLE001 - scan failure degrades gracefully to scenarios
            logger.debug("scan_plan failed for %s", root, exc_info=True)
            return None


def _linked_datasets(plan: scan_api.TestdataPlan, pending: set[str]) -> set[str]:
    """The datasets of the links with both ends in *pending*. A link to a
    dataset that already has its file (real data, a file the user wrote)
    is left out: generated keys would not be the keys that file holds, so
    the dataset keeps its per-program scenario records instead."""
    names: set[str] = set()
    for link in plan.links:
        ends = {link.source.dataset.upper(), link.target.dataset.upper()}
        if ends <= pending:
            names |= ends
    return names


def _linked_bytes(table: scan_api.TestdataTable, *, signs: str) -> bytes:
    raw = table.raw
    if signs == MAINFRAME:
        raw = to_mainframe(raw, list(table.data.fields), line_sequential=False)
    return raw


def write_linked_inputs(
    app: Any,
    inputs: Path,
    *,
    mask_pii: bool = False,
) -> list[str]:
    """Generate key-linked synthetic files for outside datasets that share
    cross-file key links in the repository scan. Returns the datasets written."""
    # In any case of the name, as real ingestion and the scenarios look:
    # `app.acct` is the user's file for APP.ACCT on a case-sensitive disk.
    present = (
        {path.name.upper() for path in inputs.iterdir() if path.is_file()}
        if inputs.is_dir()
        else set()
    )
    pending = {
        entry.dataset.upper(): entry
        for entry in app.inputs
        if entry.generate == "layout" and entry.dataset.upper() not in present
    }
    if len(pending) < 2:
        return []
    plan = _scan_plan(app.root)
    if plan is None or not plan.links:
        return []
    linked = _linked_datasets(plan, set(pending))
    if len(linked) < 2:
        return []
    result = scan_api.build_testdata(
        plan,
        app.rows,
        app.seed or 1,
        mask_pii=mask_pii,
        charset=cobol_api.Charset.ASCII,
    )
    written: list[str] = []
    contents: dict[Path, bytes] = {}
    for table in result.tables:
        ds = table.layout.dataset.upper()
        if ds not in linked or not table.raw:
            continue
        contents[inputs / pending[ds].dataset] = _linked_bytes(table, signs=app.signs)
        written.append(ds)
    missing = sorted(linked - set(written))
    if missing:
        # A file whose partner was not built holds keys no file answers:
        # the set is not published, and the scenarios fill these in.
        app.notes.append(
            "key-linked datasets were not generated, since no records could "
            f"be built for {', '.join(missing)}: {', '.join(sorted(written))} "
            "would hold keys no file answers"
        )
        return []
    # the files agree only as a set: all are written, or none
    publish_together(contents)
    for ds in written:
        pending[ds].generate = LINKED
    if written:
        app.notes.append(
            f"generated {len(written)} key-linked dataset(s) via scan: "
            + ", ".join(sorted(written))
        )
    return sorted(written)


def link_spans(
    root: Path, among: set[str] | None = None
) -> dict[str, list[tuple[int, int]]]:
    """Dataset (upper case) -> the (offset, length) of every field a key
    link of the repository scan reads or is read by. `--mask-pii` leaves
    those bytes alone: a masked `CUSTOMER-SSN` in one file would no longer
    find its record in another. *among*: the datasets (upper case) with a
    real file; a link with an end outside them joins nothing real, so its
    fields are masked. Empty when the scan fails."""
    plan = _scan_plan(root)
    spans: dict[str, list[tuple[int, int]]] = {}
    for link in plan.links if plan is not None else []:
        ends = (link.source, link.target)
        if among is not None and any(e.dataset.upper() not in among for e in ends):
            continue
        for end in ends:
            spans.setdefault(end.dataset.upper(), []).append((end.offset, end.length))
    return spans


def apply_real_subset(
    app: Any,
    inputs: Path,
    limit: int,
    only: set[str] | None = None,
    framing: dict[str, bool] | None = None,
) -> None:
    """Referentially subset real files in *inputs* to at most *limit* anchor
    records using discovered scan key links. *only*: the datasets (upper
    case) this run brought in; no other file of the folder is cut."""
    plan = _scan_plan(app.root)
    if plan is None:
        # No links known is not "no links": cutting now could drop a record
        # another file looks up.
        app.notes.append(
            f"--subset {limit} was skipped: the repository scan that finds the "
            "key links between files failed, so no file was cut"
        )
        return
    links = list(plan.links)
    lrecls: dict[str, int] = {}
    for layout in plan.layouts:
        # a READ INTO record shorter than the file: the file's own length
        length = max(layout.length, layout.lrecl or 0)
        if length > 0:
            lrecls[layout.dataset.upper()] = length
    for entry in app.inputs:
        if entry.lrecl and entry.dataset.upper() not in lrecls:
            lrecls[entry.dataset.upper()] = entry.lrecl
    changed = subset_linked_inputs(
        inputs, links, lrecls, limit, only=only, framing=framing
    )
    if changed:
        summary = ", ".join(
            f"{ds} ({old}->{new})" for ds, (old, new) in sorted(changed.items())
        )
        app.notes.append(f"subsetted real inputs (limit={limit}): {summary}")
