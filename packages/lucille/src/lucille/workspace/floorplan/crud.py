"""The CRUD matrix (``graph.crud``): which program or job creates, reads,
updates or deletes which dataset, DB2 table or IMS segment.

From the scan's connection rows, one letter per kind of access:

- COBOL files: the ``COBOL_DATASET_READS`` / ``_WRITES`` rows bind an FD to
  the dataset its job's DD names; the I/O statements the program runs on
  the FD (its ``file_io_manifest`` row) decide the letters (``READ`` R,
  ``WRITE`` C, ``REWRITE`` U, ``DELETE`` D); with none of those, the FD's
  ``OPEN`` mode does (``INPUT`` R, ``OUTPUT`` C, ``I-O`` R and U,
  ``EXTEND`` U).
- ``EXEC CICS`` file commands, through the CSD's ``DEFINE FILE ... DSNAME``
  to the dataset: ``READ`` / ``READNEXT`` / ``READPREV`` / ``STARTBR`` R,
  ``WRITE`` C, ``REWRITE`` U, ``DELETE`` D.
- ``EXEC SQL``: ``SELECT`` / ``DECLARE CURSOR`` / ``FETCH`` R, ``INSERT`` C,
  ``UPDATE`` / ``MERGE`` U, ``DELETE`` / ``TRUNCATE`` D; a table the
  statement only reads (``INSERT INTO H SELECT * FROM L``: L) is R.
- DL/I calls: ``GU`` / ``GN`` / ``GNP`` / ``GH*`` R, ``ISRT`` C, ``REPL`` U,
  ``DLET`` D.
- Jobs, only for what their utility steps do themselves (the DDs of a step
  that runs a program in the checkout are that program's work, in its row):
  a ``DISP=NEW`` or ``MOD`` DD C or U, a DD deleted at step end D (so
  ``(NEW,DELETE)`` is C and D; an abnormal-end DELETE is not counted), a DD a
  utility loads (``written_by``, such as IDCAMS ``REPRO OUTFILE``) C,
  any other DD R; IDCAMS control cards: ``DEFINE`` C, ``DELETE`` D,
  ``REPRO`` source R and target C. Library and control DDs (STEPLIB, SYSIN,
  ...), ``&&`` temporaries and library members (``LIB(MEMBER)``) are left
  out.

Beside ``cells``, ``graph.crud["disp"]`` carries every job/PROC DD cross
reference ``[member index, store index, uses]`` where each use is
``[step, ddname, coded, effective, line]``, covering program steps as well as
utility steps (program-step-only pairs get an empty ``letters`` string in
``cells`` so impact does not count the job twice). Coded DISPs are normalized
(upper case, outer parentheses and spaces stripped, trailing commas dropped;
``""`` when omitted, while ``effective`` holds ``effective_disposition``'s
``status,normal,abnormal``). IDCAMS ``names_dataset`` control cards carry their
command (e.g. ``IDCAMS DELETE``) with empty ``ddname`` and ``effective``; the
same library/control DD, temporary, library-member, GDG and CSD filters apply.

A store's ``ref`` is its card on the map (from the ``data`` links' names, a
dataset and a table of the same name each keeping its own), else empty. A
job row is named by its JCL member, as on the map.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any

from lucille.jcl.api import effective_disposition, gdg_reference, parse_disposition
from lucille.workspace.floorplan.batch import _CONTROL_DDS, _LIBRARY_DDS
from lucille.workspace.floorplan.datasets import cics_datasets
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink

#: The order letters are shown in.
LETTERS = "CRUD"
_FILE_MODES = {"INPUT": "R", "OUTPUT": "C", "I-O": "RU", "EXTEND": "U"}
_CICS = {
    "READ": "R",
    "READNEXT": "R",
    "READPREV": "R",
    "STARTBR": "R",
    "RESETBR": "R",
    "WRITE": "C",
    "REWRITE": "U",
    "DELETE": "D",
}
_SQL = {
    "SELECT": "R",
    "DECLARE": "R",
    "FETCH": "R",
    "INSERT": "C",
    "UPDATE": "U",
    "MERGE": "U",
    "DELETE": "D",
    "TRUNCATE": "D",
}
_LITERALS = re.compile(r"'[^']*'")
_MODIFYING = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE)\b")
_DLI_CATEGORY = {"read": "R", "write": "C", "update": "U", "delete": "D"}
_DLI = {"ISRT": "C", "REPL": "U", "DLET": "D"}
_IDCAMS = {"define": "C", "delete": "D", "read": "R", "write": "C"}
_SKIP_DDS = _CONTROL_DDS | _LIBRARY_DDS


def _dataset(name: str) -> str | None:
    """A dataset name without its GDG generation; None for a temporary
    (``&&``), a blank name or a library member (``LIB(MEMBER)``: a load
    module, a control card or a compile listing, no application data)."""
    clean = name.strip().upper()
    ref = gdg_reference(clean)
    if ref is not None:
        clean = ref.base
    if not clean or clean.startswith("&") or clean.endswith(")"):
        return None
    return clean


def _sql_letter(link: ScanLink) -> str:
    """A table's letter: a ``reads_table`` (a source table, even of an INSERT
    ... SELECT) is R; a ``writes_table`` takes the scan's ``write_verb`` (the
    verb that writes that table, nested ones included); for a scan without
    it, the statement's verb or the modifying verb in its text."""
    if link.type == "reads_table":
        return "R"
    stored = str(link.detail.get("write_verb") or "").upper()
    if stored in _SQL:
        return _SQL[stored]
    # a scan from before write_verb: the statement, then its text, literals out
    text = _LITERALS.sub("''", str(link.detail.get("sql_text") or "")).upper()
    verb = str(link.detail.get("statement_type") or "").split("_")[0].upper()
    if verb not in _SQL:
        verb = text.split(" ")[0]
    letter = _SQL.get(verb, "")
    if letter in ("", "R"):
        found = _MODIFYING.search(text)
        letter = _SQL[found.group(1)] if found else "U"
    return letter


def _dli_letter(link: ScanLink) -> str:
    code = str(link.detail.get("dli_function_code") or "").upper()
    if code in _DLI:
        return _DLI[code]
    if code.startswith("G"):
        return "R"
    return _DLI_CATEGORY.get(str(link.detail.get("dli_function_category")), "R")


def _dd_letter(link: ScanLink) -> str:
    """A utility step's DD: what its DISP (or the utility) does to it."""
    raw = str(link.detail.get("disp") or "").strip()
    if raw or link.detail.get("disp_defaulted"):
        disp = effective_disposition(
            raw or None, temporary=bool(link.detail.get("temporary"))
        )
    else:
        disp = parse_disposition(raw)
    letters = ""
    if not link.detail.get("written_by") and (disp.status, disp.normal) == (
        "MOD",
        "DELETE",
    ):
        # (MOD,DELETE): the clean-up idiom, allocate if missing to delete it
        return "D"
    if link.detail.get("written_by"):
        letters = "C"
    elif link.type == "creates_dataset":
        letters = "U" if disp.status == "MOD" else "C"
    if disp.normal == "DELETE":  # deleted at step end (not only on failure)
        letters += "D"
    return letters or "R"


_Use = tuple[str, str, str, str, int | None]


def _disp_text(raw: object) -> str:
    """Normalize a coded DISP: upper case, outer parentheses and blanks
    removed, trailing commas dropped. ``""`` when none was coded."""
    if not raw:
        return ""
    if isinstance(raw, (list, tuple)):
        parts = [str(p).strip().upper() for p in raw]
    else:
        text = str(raw).strip()
        if not text:
            return ""
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1]
        parts = [p.strip().upper() for p in text.split(",")]
    while parts and not parts[-1]:
        parts.pop()
    return ",".join(parts)


class _Matrix:
    def __init__(self) -> None:
        self.cells: dict[tuple[str, tuple[str, str]], set[str]] = defaultdict(set)
        self.lines: dict[tuple[str, tuple[str, str]], set[int]] = defaultdict(set)
        self.uses: dict[tuple[str, tuple[str, str]], list[_Use]] = defaultdict(list)

    def add(
        self, member: str, store: tuple[str, str], letters: str, line: int | None
    ) -> None:
        key = (member, store)
        self.cells[key].update(letters)
        if line:
            self.lines[key].add(line)

    def use(self, member: str, store: tuple[str, str], entry: _Use) -> None:
        key = (member, store)
        self.cells[key]
        self.uses[key].append(entry)
        if entry[4]:
            self.lines[key].add(entry[4])


def _fd_modes(links: list[ScanLink]) -> dict[tuple[int, str], set[str]]:
    """(program id, FD name) -> what the program does with it: the CRUD
    letters its READ / WRITE / REWRITE / DELETE statements give, else
    the OPEN modes it uses it in."""
    modes: dict[tuple[int, str], set[str]] = defaultdict(set)
    verbs: dict[tuple[int, str], set[str]] = defaultdict(set)
    sorted_: dict[tuple[int, str], set[str]] = defaultdict(set)
    for link in links:
        if link.type == "sorts_file":
            # SORT/MERGE GIVING creates the file, USING reads it: effects
            # no READ/WRITE statement shows
            for fd in link.detail.get("giving_files") or []:
                sorted_[(link.source_id, str(fd).upper())].add("C")
            for fd in link.detail.get("using_files") or []:
                sorted_[(link.source_id, str(fd).upper())].add("R")
        elif link.target_kind == "file" and link.type in ("reads_file", "writes_file"):
            ops = link.detail.get("operations") or []
            fd = str(link.detail.get("cobol_file_name") or link.target_name).upper()
            modes[(link.source_id, fd)].update(str(o).upper() for o in ops)
        elif link.type == "file_io_manifest":
            for fd, letters in _manifest_letters(link.detail).items():
                verbs[(link.source_id, fd)].update(letters)
    keys = set(modes) | set(verbs) | set(sorted_)
    return {
        key: (verbs[key] if verbs.get(key) else modes.get(key, set()))
        | sorted_.get(key, set())
        for key in keys
    }


#: The CRUD letter of each COBOL I/O statement on a file.
_FILE_VERBS = {"READ": "R", "WRITE": "C", "REWRITE": "U", "DELETE": "D"}


#: PL/I's own OPEN modes and I/O statements, beside COBOL's.
_PL1_MODES = {"UPDATE": "RU", "LOCATE": "C"}


def _mode_letters(mode: str) -> str:
    """The CRUD letters of one entry of a file's modes: an OPEN mode, an
    I/O verb (COBOL or PL/I), or a CRUD letter already; nothing for any
    other word (a verb name is never read as letters)."""
    mode = mode.upper()
    if mode in _FILE_MODES:
        return _FILE_MODES[mode]
    if mode in _FILE_VERBS:
        return _FILE_VERBS[mode]
    if mode in _PL1_MODES:
        return _PL1_MODES[mode]
    return mode if len(mode) == 1 and mode in LETTERS else ""


def _manifest_letters(detail: dict[str, Any]) -> dict[str, set[str]]:
    """FD name -> the letters of the I/O statements a ``file_io_manifest``
    row lists for it (an empty set: no READ, WRITE, REWRITE or DELETE)."""
    found: dict[str, set[str]] = {}
    files = detail.get("files")
    if not isinstance(files, dict):
        return found
    for fd, entry in files.items():
        ops = entry.get("operations") if isinstance(entry, dict) else None
        found[str(fd).upper()] = {
            _FILE_VERBS[verb]
            for op in ops or []
            if isinstance(op, dict)
            and (verb := str(op.get("verb") or "").upper()) in _FILE_VERBS
        }
    return found


def _utility_steps(scan: ScanData, kinds: dict[int, str]) -> set[tuple[int, str]]:
    """(job id, step name) of the steps that run no program in the checkout."""
    own: set[tuple[int, str]] = set()
    steps: set[tuple[int, str]] = set()
    for link in scan.links:
        if link.type != "executes" or kinds.get(link.source_id) not in ("job", "proc"):
            continue
        step = str(link.detail.get("step") or "")
        if not step:
            continue
        steps.add((link.source_id, step))
        if link.target_id is not None and kinds.get(link.target_id) == "program":
            own.add((link.source_id, step))
    return steps - own


def _program_access(
    link: ScanLink,
    cics: dict[str, str],
    fd_modes: dict[tuple[int, str], set[str]],
) -> tuple[tuple[str, str], str] | None:
    """The store and letters one program row stands for; None for others."""
    if link.resolution == "system":  # the DB2 catalog, IBM's own files
        return None
    if link.target_kind == "table" and link.type in ("reads_table", "writes_table"):
        return (link.target_name.upper(), "table"), _sql_letter(link)
    if link.target_kind == "ims_segment" and link.type == "uses_ims_segment":
        return (link.target_name.upper(), "ims_segment"), _dli_letter(link)
    if link.target_kind == "cics_file" and link.type in ("reads_file", "writes_file"):
        name = cics.get(link.target_name.upper())
        command = str(link.detail.get("cics_command") or "").upper()
        default = "R" if link.type == "reads_file" else "U"
        return ((name, "dataset"), _CICS.get(command, default)) if name else None
    if link.type in ("COBOL_DATASET_READS", "COBOL_DATASET_WRITES"):
        name = _dataset(link.target_name)
        if name is None:
            return None
        fd = str(link.detail.get("cobol_file_name") or "").upper()
        modes = fd_modes.get((link.source_id, fd), set())
        held = {c for m in modes for c in _mode_letters(m)}
        letters = "".join(c for c in LETTERS if c in held)
        if not letters:
            letters = "R" if link.type == "COBOL_DATASET_READS" else "C"
        return (name, "dataset"), letters
    return None


def _job_store(link: ScanLink) -> tuple[str, str] | None:
    """The dataset store a job/PROC link applies to, or None when skipped."""
    if link.target_kind != "dataset":
        return None
    name = _dataset(link.target_name)
    if name is None:
        return None
    if link.type == "names_dataset":
        return (name, "dataset")
    if link.type not in ("creates_dataset", "depends_on_dataset"):
        return None
    if link.detail.get("definition") == "CSD":
        return None
    dd = str(link.detail.get("ddname") or "").upper()
    if dd in _SKIP_DDS:
        return None
    return (name, "dataset")


def _job_access(
    link: ScanLink, utility: set[tuple[int, str]]
) -> tuple[tuple[str, str], str] | None:
    store = _job_store(link)
    if store is None:
        return None
    if link.type == "names_dataset":
        if link.detail.get("gdg"):
            return None  # a GDG definition catalogs a base, it creates no data
        return store, _IDCAMS.get(str(link.detail.get("use")), "R")
    step = str(link.detail.get("step") or "")
    if (link.source_id, step) not in utility:
        return None
    return store, _dd_letter(link)


def _job_disp(link: ScanLink) -> tuple[tuple[str, str], _Use] | None:
    """The dataset store and DISP (or IDCAMS control-card) use of a job/PROC link."""
    store = _job_store(link)
    if store is None:
        return None
    step = str(link.detail.get("step") or "")
    if link.type == "names_dataset":
        cmd = str(link.detail.get("command") or "").strip().upper()
        if not cmd:
            use = str(link.detail.get("use") or "USE").strip().upper()
            cmd = f"IDCAMS {use}"
        return store, (step, "", cmd, "", link.line)
    dd = str(link.detail.get("ddname") or "").upper()
    raw = link.detail.get("disp")
    coded = _disp_text(raw)
    effective = ",".join(effective_disposition(raw))
    return store, (step, dd, coded, effective, link.line)


#: The store kind a card holds: by outside part, or by the defining member.
_PART_KINDS = {
    "ext.datasets": "dataset",
    "ext.cics": "dataset",
    "ext.db2": "table",
    "ext.ims": "ims_segment",
}
_FILE_KINDS = {"ddl": "table", "dbd": "ims_segment", "psb": "ims_segment"}


def _card_kind(ref: str, file_kinds: dict[str, str]) -> str:
    if ref.startswith("f:"):
        return _FILE_KINDS.get(file_kinds.get(ref[2:], ""), "")
    part = ".".join(ref[2:].split(".")[:2])
    return _PART_KINDS.get(part, "")


def _store_refs(graph: dict[str, Any]) -> dict[tuple[str, str], str]:
    """(store name, kind) -> its card on the map, from the ``data`` links;
    kind "" where the card does not say (looked up for any kind)."""
    refs: dict[tuple[str, str], str] = {}
    cards = {"n:" + n["id"] for n in graph.get("nodes", []) if n.get("parent")}
    file_kinds = {str(f["p"]): str(f.get("kind", "")) for f in graph.get("files", [])}
    for link in graph.get("links", []):
        if link.get("k") != "data" or link.get("handoff"):
            continue  # a handoff ends at the reading member, not the store
        if not (link["b"].startswith("f:") or link["b"] in cards):
            continue  # a whole outside part, not the store's own card
        kind = _card_kind(link["b"], file_kinds)
        for name in link.get("names", []):
            clean = _dataset(str(name)) or str(name).upper()
            refs.setdefault((clean, kind), link["b"])
    for node in graph.get("nodes", []):
        if node.get("dataset"):
            refs[(str(node["dataset"]).upper(), "dataset")] = "n:" + node["id"]
    return refs


def _member_name(file: ScanFile) -> str:
    """A job by its JCL member, as the map names it (``graph._member_name``:
    many members share a JOB card name), anything else by its scan name."""
    if file.kind == "job":
        return PurePosixPath(file.path).stem.upper()
    return file.name


def _add_job(
    matrix: _Matrix,
    link: ScanLink,
    path: str,
    utility: set[tuple[int, str]],
) -> None:
    found = _job_access(link, utility)
    if found is not None:
        matrix.add(path, found[0], found[1], link.line)
    disp = _job_disp(link)
    if disp is not None:
        matrix.use(path, disp[0], disp[1])


def build_crud(graph: dict[str, Any], scan: ScanData) -> dict[str, Any]:
    """``graph.crud``: ``stores`` (``ref``, ``name``, ``kind``), ``members``
    (``ref``, ``name``, ``kind``: program or job), ``cells``
    (``[member index, store index, letters, lines]``), and ``disp``
    (``[member index, store index, [[step, ddname, coded, effective, line]]]``
    for job/PROC rows), stores and members in name order."""
    by_id: dict[int, ScanFile] = {f.id: f for f in scan.files}
    kinds = {f.id: f.kind for f in scan.files}
    cics = cics_datasets(scan, _dataset)
    fd_modes = _fd_modes(scan.links)
    utility = _utility_steps(scan, kinds)
    matrix = _Matrix()
    for link in scan.links:
        source = by_id.get(link.source_id)
        if source is None:
            continue
        if source.kind == "program":
            found = _program_access(link, cics, fd_modes)
            if found is not None:
                matrix.add(source.path, found[0], found[1], link.line)
        elif source.kind in ("job", "proc"):
            _add_job(matrix, link, source.path, utility)
    return _shape(graph, by_id, matrix)


def _dedupe_uses(entries: list[_Use]) -> list[list[Any]]:
    ordered = sorted(entries, key=lambda u: (u[4] or 0, u[0], u[1]))
    seen: set[tuple[str, str, str, int | None]] = set()
    out: list[list[Any]] = []
    for step, dd, coded, effective, line in ordered:
        sig = (step, dd, coded, line)
        if sig in seen:
            continue
        seen.add(sig)
        out.append([step, dd, coded, effective, line])
    return out


def _shape(
    graph: dict[str, Any], by_id: dict[int, ScanFile], matrix: _Matrix
) -> dict[str, Any]:
    files = {f.path: f for f in by_id.values()}
    refs = _store_refs(graph)
    stores = sorted({store for _, store in matrix.cells})
    members = sorted(
        {m for m, _ in matrix.cells}, key=lambda p: (_member_name(files[p]), p)
    )
    s_index = {s: i for i, s in enumerate(stores)}
    m_index = {m: i for i, m in enumerate(members)}
    cells = [
        [
            m_index[m],
            s_index[s],
            "".join(x for x in LETTERS if x in letters),
            sorted(matrix.lines[(m, s)])[:12],
        ]
        for (m, s), letters in sorted(
            matrix.cells.items(), key=lambda kv: (m_index[kv[0][0]], s_index[kv[0][1]])
        )
    ]
    disp = [
        [m_index[m], s_index[s], _dedupe_uses(entries)]
        for (m, s), entries in sorted(
            matrix.uses.items(), key=lambda kv: (m_index[kv[0][0]], s_index[kv[0][1]])
        )
    ]
    return {
        "stores": [
            {
                "ref": refs.get((name, kind)) or refs.get((name, ""), ""),
                "name": name,
                "kind": kind,
            }
            for name, kind in stores
        ],
        "members": [
            {
                "ref": "f:" + p,
                "name": _member_name(files[p]),
                "kind": files[p].kind
                if files[p].kind in ("program", "proc")
                else "job",
            }
            for p in members
        ],
        "cells": cells,
        "disp": disp,
    }


def _disp_map(crud: dict[str, Any]) -> dict[tuple[int, int], list[dict[str, Any]]]:
    out: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for m, s, uses in crud.get("disp", []):
        out[(m, s)] = [
            {
                "step": step,
                "ddname": ddname,
                "disp": coded,
                "effective": effective,
                "line": line,
            }
            for step, ddname, coded, effective, line in uses
        ]
    return out


def _entry(
    base: dict[str, Any],
    letters: str,
    lines: list[int],
    uses: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    row = {**base, "access": letters, "lines": lines}
    if uses is not None:
        row["disp"] = uses
    return row


def crud_of(graph: dict[str, Any], item: str) -> dict[str, Any]:
    """One row or column of ``graph.crud``: for a member (path, ``f:`` id
    or unique name) the stores it touches, for a store (name or card id)
    the members that touch it, each with its letters and lines (and ``disp``
    entries for job/PROC rows)."""
    crud = graph.get("crud") or {}
    members, stores = crud.get("members", []), crud.get("stores", [])
    disp = _disp_map(crud)
    wanted = item.strip().replace("\\", "/")
    if not wanted:
        return {"error": "name a member or store of the CRUD matrix"}
    upper = wanted.upper()

    def is_member(m: dict[str, Any]) -> bool:
        ref, name = str(m["ref"]), str(m["name"])
        return wanted in (ref, ref[2:]) or name.upper() == upper

    def is_store(s: dict[str, Any]) -> bool:
        return wanted == str(s["ref"]) or str(s["name"]).upper() == upper

    rows = [i for i, m in enumerate(members) if is_member(m)]
    if len(rows) == 1:
        [m] = rows
        return {
            "member": members[m],
            "stores": [
                _entry(stores[s], letters, lines, disp.get((mi, s)))
                for mi, s, letters, lines in crud.get("cells", [])
                if mi == m
            ],
        }
    cols = [i for i, s in enumerate(stores) if is_store(s)]
    if len(cols) == 1:
        [s] = cols
        return {
            "store": stores[s],
            "members": [
                _entry(members[mi], letters, lines, disp.get((mi, si)))
                for mi, si, letters, lines in crud.get("cells", [])
                if si == s
            ],
        }
    if len(rows) > 1 or len(cols) > 1:
        named = [
            f"{x['ref']} ({x.get('kind', '')})".replace(" ()", "")
            for x in [*(members[i] for i in rows), *(stores[i] for i in cols)]
        ]
        return {
            "error": f"more than one member or store named {item!r} in the CRUD "
            f"matrix: {', '.join(named)}; name one by its id"
        }
    return {"error": f"no member or store named {item!r} in the CRUD matrix"}
