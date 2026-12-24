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
  ``ALTER`` (in-place) U, ``REPRO`` source R and target C, ``PRINT`` /
  ``VERIFY`` / ``LISTCAT`` R. Library and control DDs (STEPLIB, SYSIN,
  ...) and ``&&`` temporaries are left out; PDS/PDSE member names
  (``LIB(MEMBER)``) are preserved.

Beside ``cells``, ``graph.crud["disp"]`` carries every job/PROC DD cross
reference ``[member index, store index, uses]`` where each use is
``[step, ddname, coded, effective, line]``, covering program steps as well as
utility steps (program-step-only pairs get an empty ``letters`` string in
``cells`` so impact does not count the job twice). Coded DISPs are normalized
(upper case, outer parentheses and spaces stripped, trailing commas dropped;
``""`` when omitted, while ``effective`` holds ``effective_disposition``'s
``status,normal,abnormal``). IDCAMS ``names_dataset`` control cards carry their
command (e.g. ``IDCAMS DELETE``) with empty ``ddname`` and ``effective``; the
same library/control DD, temporary, GDG and CSD filters apply.

``graph.crud["steps"]`` carries the per-step grouped view of every job/PROC:
each step names the program called (application program or utility such as
IDCAMS), the dataset DISP and combined CRUD letters on that step, and any
IBM z/OS DISP/CRUD risk highlight (``"red"`` or ``"yellow"`` with reasons).
Each dataset entry in ``graph.crud["stores"]`` also carries its inferred
``dataset_type`` (``PDS``, ``PDSE/Library``, ``Sequential/PS``, ``VSAM``,
``PDS member``, ``PDSE member``, or ``""`` when unknown) and ``member`` when
a specific PDS/PDSE member name is coded.

A store's ``ref`` is its card on the map (from the ``data`` links' names, a
dataset and a table of the same name each keeping its own), else empty. A
job row is named by its JCL member, as on the map.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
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
_IDCAMS = {"define": "C", "delete": "D", "read": "R", "write": "C", "update": "U"}
_SKIP_DDS = _CONTROL_DDS | _LIBRARY_DDS
#: A cataloged dataset with an explicit PDS/PDSE member name: ``LIB(MEM1)``.
_MEMBER_DSN = re.compile(r"^([^()]+)\(([A-Z@#$][A-Z0-9@#$]{0,7})\)$")
#: Qualifiers used only as a low-priority fallback when no structural type hint exists.
_VSAM_QUALIFIERS = frozenset({"VSAM", "KSDS", "ESDS", "RRDS", "LDS", "AIX"})
_PDS_QUALIFIERS = frozenset(
    {"PDS", "PROCLIB", "COPYLIB", "JCLLIB", "PARMLIB", "MACLIB", "LOADLIB", "SRCLIB"}
)
_SEQ_QUALIFIERS = frozenset({"FLAT", "SEQ", "PS"})
_VSAM_IDCAMS_CMDS = (
    "DEFINE CLUSTER",
    "DEFINE AIX",
    "DEFINE PATH",
    "BLDINDEX",
    "VERIFY",
)
_LAUNCHERS = frozenset({"IKJEFT01", "IKJEFT1A", "IKJEFT1B", "DFSRRC00", "BPXBATCH"})


def _dataset(name: str) -> str | None:
    """A dataset name as coded, its GDG generation kept (``BASE(+1)``,
    ``BASE(0)``, ``BASE.G0001V00``) as a PDS/PDSE member name is
    (``LIB(MEMBER)``). Returns None for a temporary (``&&``), unresolved
    symbol, blank name, or malformed parenthesised expression."""
    clean = name.strip().upper()
    ref = gdg_reference(clean)
    if ref is not None:
        if not ref.base or ref.base.startswith("&"):
            return None
        if ref.generation.startswith("G"):
            return f"{ref.base}.{ref.generation}"
        return f"{ref.base}({ref.generation})"
    if not clean or clean.startswith("&"):
        return None
    if "(" in clean or ")" in clean:
        match = _MEMBER_DSN.match(clean)
        if match is None or "&" in match.group(1):
            return None
        base = match.group(1).strip()
        return f"{base}({match.group(2)})" if base else None
    return clean


def _split_member(dsn: str) -> tuple[str, str]:
    """Return ``(base_dsn, member_name)``; ``member_name`` is ``""`` when none."""
    match = _MEMBER_DSN.match(dsn)
    return (match.group(1), match.group(2)) if match else (dsn, "")


def _split_generation(dsn: str) -> tuple[str, str]:
    """Return ``(gdg_base, generation)``; ``generation`` is ``""`` for a name
    that codes none."""
    ref = gdg_reference(dsn)
    return (ref.base, ref.generation) if ref is not None else (dsn, "")


def _base_name(dsn: str) -> str:
    """The dataset a name stands in: a member's library, a generation's GDG."""
    gdg_base, generation = _split_generation(dsn)
    return gdg_base if generation else _split_member(dsn)[0]


def _sql_letter(link: ScanLink) -> str:
    """A table's letter: a ``reads_table`` (a source table, even of an INSERT
    ... SELECT) is R; a ``writes_table`` takes the scan's ``write_verb`` (the
    verb that writes that table, nested ones included); for a scan without
    it, the statement's verb or the modifying verb in its text."""
    if link.type == "reads_table" or (
        link.type == "uses_view" and link.detail.get("table_type") != "writes_table"
    ):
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


def _dd_letter_parts(
    status: str | None,
    normal: str | None,
    written_by: str,
    link_type: str,
) -> str:
    """CRUD letters of a utility step's DD from its disposition and role."""
    letters = ""
    if not written_by and (status, normal) == ("MOD", "DELETE"):
        # (MOD,DELETE): the clean-up idiom, allocate if missing to delete it
        return "D"
    if written_by:
        letters = "C"
    elif link_type == "creates_dataset":
        letters = "U" if status == "MOD" else "C"
    if normal == "DELETE":  # deleted at step end (not only on failure)
        letters += "D"
    return letters or "R"


def _dd_letter(link: ScanLink) -> str:
    """A utility step's DD: what its DISP (or the utility) does to it."""
    raw = str(link.detail.get("disp") or "").strip()
    if raw or link.detail.get("disp_defaulted"):
        disp = effective_disposition(
            raw or None, temporary=bool(link.detail.get("temporary"))
        )
    else:
        disp = parse_disposition(raw)
    return _dd_letter_parts(
        disp.status,
        disp.normal,
        str(link.detail.get("written_by") or ""),
        link.type,
    )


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


def _cobol_dataset_letters(
    link: ScanLink, fd_modes: dict[tuple[int, str], set[str]]
) -> str:
    fd = str(link.detail.get("cobol_file_name") or "").upper()
    modes = fd_modes.get((link.source_id, fd), set())
    held = {c for m in modes for c in _mode_letters(m)}
    letters = "".join(c for c in LETTERS if c in held)
    if not letters:
        letters = "R" if link.type == "COBOL_DATASET_READS" else "C"
    return letters


def _is_db2_link(link: ScanLink) -> bool:
    return (
        link.target_kind == "table" and link.type in ("reads_table", "writes_table")
    ) or (link.target_kind == "view" and link.type == "uses_view")


def _program_access(
    link: ScanLink,
    cics: dict[str, str],
    fd_modes: dict[tuple[int, str], set[str]],
) -> tuple[tuple[str, str], str] | None:
    """The store and letters one program row stands for; None for others."""
    if link.resolution == "system":  # the DB2 catalog, IBM's own files
        return None
    if _is_db2_link(link):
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
        return (name, "dataset"), _cobol_dataset_letters(link, fd_modes)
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


# ---------- dataset type inference ----------


def _record_type(
    scores: dict[str, tuple[int, str]], base: str, priority: int, ds_type: str
) -> None:
    cur = scores.get(base)
    if cur is None or priority > cur[0]:
        scores[base] = (priority, ds_type)
    elif priority == cur[0] and ds_type == "PDSE/Library" and cur[1] == "PDS":
        scores[base] = (priority, ds_type)


def _dd_link_type(detail: dict[str, Any]) -> tuple[int, str] | None:
    dsntype = str(detail.get("dsntype") or "").upper()
    if dsntype.startswith("LIBRARY"):
        return (4, "PDSE/Library")
    if dsntype == "PDS":
        return (4, "PDS")
    recorg = str(detail.get("recorg") or "").upper()
    if recorg in ("KS", "ES", "RR", "LS") or detail.get("amp"):
        return (4, "VSAM")
    dsorg = str(detail.get("dsorg") or "").upper()
    if dsorg in ("VS", "VSAM"):
        return (4, "VSAM")
    if dsorg in ("PO", "POU") or int(detail.get("dir_blocks") or 0) > 0:
        return (4, "PDS")
    if dsorg in ("PS", "PSU") or dsntype in ("BASIC", "LARGE", "EXTREQ", "EXTPREF"):
        return (4, "Sequential/PS")
    if detail.get("definition") == "CSD":
        return (3, "VSAM")
    if detail.get("gdg") or detail.get("gdg_base"):
        return (3, "Sequential/PS")
    return None


def _idcams_link_type(detail: dict[str, Any]) -> tuple[int, str] | None:
    cmd = str(detail.get("command") or "").upper()
    if detail.get("relate") or any(k in cmd for k in _VSAM_IDCAMS_CMDS):
        return (4, "VSAM")
    if detail.get("gdg") or "DEFINE GDG" in cmd or "IEHPROGM BLDG" in cmd:
        return (3, "Sequential/PS")
    return None


def _cobol_fd_orgs(links: list[ScanLink]) -> dict[tuple[int, str], tuple[int, str]]:
    """(program id, FD name) -> (priority, dataset_type) from COBOL SELECT."""
    orgs: dict[tuple[int, str], tuple[int, str]] = {}
    for link in links:
        if link.type != "file_io_manifest":
            continue
        files = link.detail.get("files")
        if not isinstance(files, dict):
            continue
        for fd, entry in files.items():
            defn = entry.get("definition") if isinstance(entry, dict) else None
            if not isinstance(defn, dict):
                continue
            org = str(defn.get("organization") or "").upper()
            assign = str(defn.get("assignment_type") or "").upper()
            key = (link.source_id, str(fd).upper())
            if org in ("INDEXED", "RELATIVE") or assign == "AS":
                orgs[key] = (3, "VSAM")
            elif org in ("SEQUENTIAL", "LINE SEQUENTIAL"):
                orgs[key] = (2, "Sequential/PS")
    return orgs


def _name_fallback_type(base: str) -> str:
    parts = [p for p in base.upper().split(".") if p]
    if any(p in _VSAM_QUALIFIERS for p in parts):
        return "VSAM"
    if "PDSE" in parts:
        return "PDSE/Library"
    if any(p in _PDS_QUALIFIERS for p in parts):
        return "PDS"
    if any(p in _SEQ_QUALIFIERS for p in parts):
        return "Sequential/PS"
    return ""


def _iebcopy_steps(scan: ScanData) -> set[tuple[int, str]]:
    return {
        (link.source_id, str(link.detail.get("step") or ""))
        for link in scan.links
        if link.type == "executes" and link.target_name.upper() == "IEBCOPY"
    }


def _infer_dataset_types(scan: ScanData) -> dict[str, str]:
    """Base dataset name -> inferred dataset type from structural scan evidence."""
    scores: dict[str, tuple[int, str]] = {}
    fd_orgs = _cobol_fd_orgs(scan.links)
    iebcopy = _iebcopy_steps(scan)
    for link in scan.links:
        if link.target_kind != "dataset":
            continue
        name = _dataset(link.target_name)
        if name is None:
            continue
        base, member = _split_member(name)
        gdg_base, generation = _split_generation(name)
        if generation:
            base = gdg_base
            _record_type(scores, base, 3, "Sequential/PS")
        if member:
            _record_type(scores, base, 2, "PDS")
        if link.type == "names_dataset":
            hint = _idcams_link_type(link.detail)
        elif link.type in ("COBOL_DATASET_READS", "COBOL_DATASET_WRITES"):
            fd = str(link.detail.get("cobol_file_name") or "").upper()
            hint = fd_orgs.get((link.source_id, fd))
        else:
            hint = _dd_link_type(link.detail)
            if (
                hint is None
                and (
                    link.source_id,
                    str(link.detail.get("step") or ""),
                )
                in iebcopy
            ):
                hint = (3, "PDS")
        if hint is not None:
            _record_type(scores, base, hint[0], hint[1])
    return {base: ds_type for base, (_, ds_type) in scores.items()}


def _resolve_store_type(name: str, kind: str, inferred: dict[str, str]) -> str:
    """Dataset type string for a store (``""`` for tables / IMS segments)."""
    if kind != "dataset":
        return ""
    base, member = _split_member(name)
    gdg_base, generation = _split_generation(name)
    if generation:
        base, member = gdg_base, ""
    base_type = inferred.get(base) or _name_fallback_type(base)
    if member:
        return "PDSE member" if base_type == "PDSE/Library" else "PDS member"
    return base_type


# ---------- IBM z/OS DISP + CRUD risk assessment ----------


def _assess_shr_risk(
    normal: str, letters: str, dataset_type: str = ""
) -> tuple[list[str], list[str]]:
    if normal == "DELETE":
        return [
            "DISP=(SHR,DELETE) deletes the dataset under a shared ENQ; "
            "use DISP=(OLD,DELETE) or (MOD,DELETE)"
        ], []
    acts = ",".join(c for c in "CUD" if c in letters)
    if not acts:
        return [], []
    if dataset_type == "VSAM":
        # VSAM serializes by the cluster's SHAREOPTIONS, not by the ENQ
        return [], [
            f"{acts} with DISP=SHR on a VSAM cluster: safe only if the "
            "cluster's SHAREOPTIONS allow it (check the DEFINE CLUSTER)"
        ]
    if dataset_type in ("PDS member", "PDSE member"):
        # how compilers, the binder and DB2's precompiler write their member
        return [], [
            f"{acts} on a library member with DISP=SHR: the usual way a "
            "compiler, the binder or a precompiler writes its member, but "
            "a concurrent update of the same member is not prevented"
        ]
    return [
        f"Dangerous combination: {acts} with DISP=SHR risks concurrent "
        "write corruption or lost updates without exclusive ENQ"
    ], []


def _assess_new_risk(
    coded: str, normal: str, abnormal: str, letters: str
) -> tuple[list[str], list[str]]:
    has_c = "C" in letters
    has_r = "R" in letters
    has_u = "U" in letters
    has_d = "D" in letters
    red: list[str] = []
    yellow: list[str] = []
    if has_r and not has_c and not has_u:
        red.append(
            "Reading (R) a DISP=NEW dataset with no write in this step "
            "reads an empty newly allocated dataset"
        )
    elif (has_u or (has_d and normal != "DELETE")) and not has_c:
        red.append(
            "Updating or deleting records in a DISP=NEW dataset before "
            "writing to it fails on an empty dataset"
        )
    else:
        if not coded and has_c:
            yellow.append(
                "No DISP coded: z/OS defaults to (NEW,DELETE,DELETE), "
                "deleting written data at step end"
            )
        if normal == "CATLG" and abnormal == "CATLG" and has_c:
            yellow.append(
                "Abnormal DISP defaults to CATLG (NEW,CATLG,CATLG): an "
                "ABEND leaves a partial dataset cataloged (NOT CATLGD 2 on "
                "restart); code DISP=(NEW,CATLG,DELETE)"
            )
    return red, yellow


def _assess_mod_risk(
    normal: str, letters: str, dataset_type: str
) -> tuple[list[str], list[str]]:
    red: list[str] = []
    yellow: list[str] = []
    is_member = dataset_type in ("PDS member", "PDSE member")
    if is_member and ("C" in letters or "U" in letters):
        red.append(
            "DISP=MOD on a PDS/PDSE member cannot append to a member and "
            "can fail with ABEND SB14-0C / S013-14"
        )
    if letters == "R" and normal != "DELETE":
        yellow.append(
            "Read-only (R) with DISP=MOD holds an exclusive ENQ and "
            "allocates if missing; prefer DISP=SHR"
        )
    elif dataset_type == "VSAM" and letters and letters != "D":
        yellow.append(
            "For VSAM datasets, DISP=MOD is treated as DISP=OLD (does not "
            "append); prefer DISP=OLD or DISP=SHR"
        )
    elif "U" in letters and normal != "DELETE":
        yellow.append(
            "In-place update (U) with DISP=MOD: MOD is intended for "
            "sequential append (and risks duplicate records on restart); "
            "prefer DISP=OLD"
        )
    return red, yellow


def assess_disp_crud_risk(
    coded: str,
    status: str,
    normal: str,
    abnormal: str,
    letters: str,
    dataset_type: str = "",
) -> tuple[str, list[str]]:
    """Evaluate IBM z/OS JCL DISP + CRUD hazards for one DD use.

    Returns ``(level, reasons)`` where *level* is ``"red"``, ``"yellow"``,
    or ``""`` (no known issue).
    """
    red: list[str] = []
    yellow: list[str] = []
    if status == "SHR":
        red, yellow = _assess_shr_risk(normal, letters, dataset_type)
    elif status == "NEW":
        red, yellow = _assess_new_risk(coded, normal, abnormal, letters)
    elif status == "MOD":
        red, yellow = _assess_mod_risk(normal, letters, dataset_type)
    elif status == "OLD" and letters == "R" and normal != "DELETE":
        yellow.append(
            "Read-only (R) with DISP=OLD holds an exclusive ENQ, "
            "blocking concurrent readers; prefer DISP=SHR"
        )
    if red:
        return "red", red + yellow
    if yellow:
        return "yellow", yellow
    return "", []


# ---------- step-level grouped data ----------


@dataclass
class _StepInfo:
    name: str
    job: str = ""
    proc: str = ""
    program: str = ""
    program_ref: str = ""
    program_ids: list[int] = field(default_factory=list)
    order: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class _DdEntry:
    ddname: str
    coded: str
    effective: str
    status: str
    normal: str
    abnormal: str
    disp_defaulted: bool
    disp_inherited: bool
    written_by: str
    link_type: str
    line: int | None


@dataclass(frozen=True)
class _CmdEntry:
    command: str
    use: str
    is_gdg: bool
    line: int | None


@dataclass
class _StepStoreUses:
    dds: list[_DdEntry] = field(default_factory=list)
    cmds: list[_CmdEntry] = field(default_factory=list)


#: A job step as the program index knows it: (JCL file, job name, step).
_StepKey = tuple[str, str, str]


@dataclass
class _ProgCrudIndex:
    by_step_dd: dict[tuple[str, str, str, str, str], set[str]]
    by_step_store: dict[tuple[str, str, str, str], set[str]]
    by_prog_store: dict[tuple[int, str], set[str]]
    by_prog_other: dict[int, dict[tuple[str, str], set[str]]]
    #: Datasets a program names itself (a literal ASSIGN), with no JCL DD.
    by_prog_unbound: dict[int, dict[str, set[str]]]


def _index_program_crud(
    scan: ScanData,
    by_id: dict[int, ScanFile],
    cics: dict[str, str],
    fd_modes: dict[tuple[int, str], set[str]],
) -> _ProgCrudIndex:
    """Map program dataset accesses to the exact job/step/DD when scan recorded
    them, plus program-level fallbacks and non-dataset stores."""
    by_step_dd: dict[tuple[str, str, str, str, str], set[str]] = defaultdict(set)
    by_step_store: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    by_prog_store: dict[tuple[int, str], set[str]] = defaultdict(set)
    by_prog_other: dict[int, dict[tuple[str, str], set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    by_prog_unbound: dict[int, dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for link in scan.links:
        src = by_id.get(link.source_id)
        if src is None or src.kind != "program":
            continue
        found = _program_access(link, cics, fd_modes)
        if found is None:
            continue
        store, letters = found
        if store[1] != "dataset":
            by_prog_other[link.source_id][store].update(letters)
            continue
        by_prog_store[(link.source_id, store[0])].update(letters)
        jcl_file = str(link.detail.get("jcl_file") or "")
        job = str(link.detail.get("job") or "").upper()
        step = str(link.detail.get("step") or "")
        dd = str(link.detail.get("dd_name") or "").upper()
        if jcl_file and step:
            by_step_store[(jcl_file, job, step, store[0])].update(letters)
            if dd:
                by_step_dd[(jcl_file, job, step, dd, store[0])].update(letters)
        elif not jcl_file:
            by_prog_unbound[link.source_id][store[0]].update(letters)
    return _ProgCrudIndex(
        by_step_dd, by_step_store, by_prog_store, by_prog_other, by_prog_unbound
    )


def _step_key(link: ScanLink) -> tuple[int, str, str]:
    """A step of a job file: the file, the JOB it belongs to (a multi-job
    deck can repeat a step name in each job) and the step name."""
    return (
        link.source_id,
        link.source_name.strip().upper(),
        str(link.detail.get("step") or ""),
    )


def _record_step_exec(
    steps: dict[tuple[int, str, str], _StepInfo],
    link: ScanLink,
    by_id: dict[int, ScanFile],
    seq: int,
) -> None:
    key = _step_key(link)
    step_name = key[2]
    if not step_name:
        return
    info = steps.get(key)
    if info is None:
        info = _StepInfo(name=step_name, job=key[1], order=(link.line or 10**9, seq))
        steps[key] = info
    if not info.proc:
        info.proc = str(link.detail.get("proc") or "").upper()
    prog = link.target_name.strip().upper()
    target = by_id.get(link.target_id) if link.target_id is not None else None
    is_own = target is not None and target.kind == "program"
    if is_own and link.target_id is not None and link.target_id not in info.program_ids:
        info.program_ids.append(link.target_id)
    # Prefer the resolved / launched application program over a launcher wrapper
    if (
        not info.program
        or (info.program in _LAUNCHERS and prog not in _LAUNCHERS)
        or (is_own and not info.program_ref)
    ):
        info.program = prog
        if is_own and target is not None:
            info.program_ref = "f:" + target.path


def _collect_job_steps(
    scan: ScanData, by_id: dict[int, ScanFile]
) -> tuple[
    dict[tuple[int, str, str], _StepInfo],
    dict[tuple[int, str, str], dict[tuple[str, str], _StepStoreUses]],
]:
    steps: dict[tuple[int, str, str], _StepInfo] = {}
    uses: dict[tuple[int, str, str], dict[tuple[str, str], _StepStoreUses]] = (
        defaultdict(lambda: defaultdict(_StepStoreUses))
    )
    for seq, link in enumerate(scan.links):
        src = by_id.get(link.source_id)
        if src is None or src.kind not in ("job", "proc"):
            continue
        if link.type == "executes":
            _record_step_exec(steps, link, by_id, seq)
            continue
        store = _job_store(link)
        if store is None:
            continue
        key = _step_key(link)
        proc = str(link.detail.get("proc") or "").upper()
        if key not in steps:
            steps[key] = _StepInfo(
                name=key[2],
                job=key[1],
                proc=proc,
                program=proc,
                order=(link.line or 10**9, seq),
            )
        elif proc and not steps[key].proc:
            steps[key].proc = proc
        bucket = uses[key][store]
        if link.type == "names_dataset":
            cmd = str(link.detail.get("command") or "").strip().upper()
            use_kind = str(link.detail.get("use") or "read").strip().lower()
            if not cmd:
                cmd = f"IDCAMS {use_kind.upper()}"
            bucket.cmds.append(
                _CmdEntry(cmd, use_kind, bool(link.detail.get("gdg")), link.line)
            )
        else:
            bucket.dds.append(_dd_entry(link))
    return steps, uses


def _dd_entry(link: ScanLink) -> _DdEntry:
    """One DD's DISP. An override of an unexpanded PROC's DD that codes no
    DISP takes the PROC DD's, which the scan did not see: its effective DISP
    stays unknown (no NEW default, no NEW-status hazards)."""
    raw = link.detail.get("disp")
    coded = _disp_text(raw)
    inherited = not coded and bool(link.detail.get("disp_inherited"))
    if inherited:
        effective, status, normal, abnormal = "", "", "", ""
    else:
        eff = effective_disposition(raw, temporary=bool(link.detail.get("temporary")))
        effective = ",".join(eff)
        status, normal, abnormal = eff.status, eff.normal, eff.abnormal
    return _DdEntry(
        ddname=str(link.detail.get("ddname") or "").upper(),
        coded=coded,
        effective=effective,
        status=status,
        normal=normal,
        abnormal=abnormal,
        disp_defaulted=bool(link.detail.get("disp_defaulted")),
        disp_inherited=inherited,
        written_by=str(link.detail.get("written_by") or ""),
        link_type=link.type,
        line=link.line,
    )


def _dd_program_letters(
    job_path: str,
    info: _StepInfo,
    store_name: str,
    dd: _DdEntry,
    prog_crud: _ProgCrudIndex,
) -> set[str]:
    return set(
        prog_crud.by_step_dd.get(
            (job_path, info.job, info.name, dd.ddname, store_name), ()
        )
    )


def _step_program_letters(
    job_path: str,
    info: _StepInfo,
    store_name: str,
    bucket: _StepStoreUses,
    prog_crud: _ProgCrudIndex,
) -> set[str]:
    found: set[str] = set()
    for dd in bucket.dds:
        found |= _dd_program_letters(job_path, info, store_name, dd, prog_crud)
    if not found:
        found.update(
            prog_crud.by_step_store.get((job_path, info.job, info.name, store_name), ())
        )
    if not found:
        for pid in info.program_ids:
            found.update(prog_crud.by_prog_store.get((pid, store_name), ()))
    return found


def _dd_disp_letters(
    dd: _DdEntry, *, has_program: bool, prog_letters: set[str]
) -> set[str]:
    """What one DD's DISP (and utility role) adds to its step's letters."""
    if has_program:
        found: set[str] = set()
        if dd.normal == "DELETE":
            found.add("D")
        if not prog_letters and (
            dd.written_by or (dd.status == "NEW" and dd.link_type == "creates_dataset")
        ):
            found.add("C")
        return found
    has_disp = bool(dd.coded or dd.disp_defaulted or dd.disp_inherited)
    status = dd.status if has_disp else parse_disposition(dd.coded).status
    normal = dd.normal if has_disp else parse_disposition(dd.coded).normal
    return set(_dd_letter_parts(status, normal, dd.written_by, dd.link_type))


def _command_letters(bucket: _StepStoreUses) -> set[str]:
    found: set[str] = set()
    for cmd in bucket.cmds:
        if not cmd.is_gdg:
            found.update(_IDCAMS.get(cmd.use, "R"))
    return found


def _ordered(letters: set[str]) -> str:
    return "".join(c for c in LETTERS if c in letters)


def _step_dataset_letters(
    job_path: str,
    info: _StepInfo,
    store_name: str,
    bucket: _StepStoreUses,
    prog_crud: _ProgCrudIndex,
) -> str:
    found = _command_letters(bucket)
    has_program = bool(info.program_ids)
    prog_letters: set[str] = set()
    if has_program:
        prog_letters = _step_program_letters(
            job_path, info, store_name, bucket, prog_crud
        )
        found |= prog_letters
    for dd in bucket.dds:
        found |= _dd_disp_letters(
            dd, has_program=has_program, prog_letters=prog_letters
        )
    return _ordered(found)


def _dd_own_letters(
    job_path: str,
    info: _StepInfo,
    store_name: str,
    bucket: _StepStoreUses,
    dd: _DdEntry,
    prog_crud: _ProgCrudIndex,
    combined: str,
) -> str:
    """The letters one DD of the step stands for, for its DISP check: two
    DDs (an input FD and an output FD) can bind the same dataset with
    different DISPs. Falls back to the step's combined letters where the
    scan did not tie the program's access to this DD."""
    if info.program_ids:
        own = _dd_program_letters(job_path, info, store_name, dd, prog_crud)
        if not own:
            return combined
        return _ordered(own | _dd_disp_letters(dd, has_program=True, prog_letters=own))
    if bucket.cmds:
        return combined
    return _ordered(_dd_disp_letters(dd, has_program=False, prog_letters=set()))


def _step_cell_disps(
    bucket: _StepStoreUses,
) -> tuple[str, bool, list[dict[str, Any]]]:
    """Primary DISP text, whether any DISP was defaulted, and deduplicated detail rows."""
    seen_dd: set[tuple[str, str, int | None]] = set()
    disps: list[dict[str, Any]] = []
    primary_parts: list[str] = []
    disp_default = False
    for dd in sorted(bucket.dds, key=lambda d: (d.line or 0, d.ddname)):
        sig = (dd.ddname, dd.coded, dd.line)
        if sig in seen_dd:
            continue
        seen_dd.add(sig)
        row: dict[str, Any] = {
            "dd": dd.ddname,
            "coded": dd.coded,
            "effective": dd.effective,
            "line": dd.line,
        }
        if dd.disp_inherited:
            row["inherited"] = True
        disps.append(row)
        label = dd.coded or dd.effective
        if not dd.coded and not dd.disp_inherited:
            disp_default = True
        if label and label not in primary_parts:
            primary_parts.append(label)
    seen_cmd: set[tuple[str, int | None]] = set()
    for cmd in sorted(bucket.cmds, key=lambda c: (c.line or 0, c.command)):
        csig = (cmd.command, cmd.line)
        if csig in seen_cmd:
            continue
        seen_cmd.add(csig)
        disps.append(
            {"dd": "", "coded": cmd.command, "effective": "", "line": cmd.line}
        )
    return " / ".join(primary_parts), disp_default, disps


def _step_cell_risk(
    dd_letters: list[tuple[_DdEntry, str]], dataset_type: str
) -> tuple[str, list[str]]:
    """The worst DISP hazard of the step's DDs, each checked with its own
    letters; a DD whose DISP comes from an unexpanded PROC is not checked."""
    level = ""
    reasons: list[str] = []
    for dd, letters in dd_letters:
        if dd.disp_inherited:
            continue
        dd_level, dd_reasons = assess_disp_crud_risk(
            dd.coded,
            dd.status,
            dd.normal,
            dd.abnormal,
            letters,
            dataset_type,
        )
        if dd_level == "red":
            level = "red"
        elif dd_level == "yellow" and level != "red":
            level = "yellow"
        for r in dd_reasons:
            if r not in reasons:
                reasons.append(r)
    return level, reasons


def _plain_cell(store_idx: int, letters: set[str]) -> dict[str, Any]:
    """A step cell with no DD behind it: a table, a segment, or a dataset
    the program names itself."""
    return {
        "store": store_idx,
        "disp": "",
        "disp_default": False,
        "disps": [],
        "letters": _ordered(letters),
        "risk": "",
        "reasons": [],
    }


def _step_dd_cells(
    job_path: str,
    info: _StepInfo,
    store_map: dict[tuple[str, str], _StepStoreUses],
    s_index: dict[tuple[str, str], int],
    store_types: dict[tuple[str, str], str],
    prog_crud: _ProgCrudIndex,
) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for store in sorted(store_map, key=lambda s: s_index.get(s, 10**9)):
        if store not in s_index:
            continue
        bucket = store_map[store]
        letters = _step_dataset_letters(job_path, info, store[0], bucket, prog_crud)
        primary_disp, disp_default, disps = _step_cell_disps(bucket)
        per_dd = [
            (
                dd,
                _dd_own_letters(
                    job_path, info, store[0], bucket, dd, prog_crud, letters
                ),
            )
            for dd in bucket.dds
        ]
        risk, reasons = _step_cell_risk(per_dd, store_types.get(store, ""))
        cells.append(
            {
                "store": s_index[store],
                "disp": primary_disp,
                "disp_default": disp_default,
                "disps": disps,
                "letters": letters,
                "cmd_letters": _ordered(_command_letters(bucket)),
                "risk": risk,
                "reasons": reasons,
                "dds": _per_dd_entries(per_dd, store_types.get(store, "")),
            }
        )
    return cells


def _per_dd_entries(
    per_dd: list[tuple[_DdEntry, str]], dataset_type: str
) -> list[dict[str, Any]]:
    """One entry per DD of the cell (first line kept where a DD repeats):
    its DISP, its own letters and its own hazards, for a row per DD."""
    out: dict[str, dict[str, Any]] = {}
    for dd, letters in sorted(per_dd, key=lambda p: (p[0].line or 0, p[0].ddname)):
        level, reasons = _step_cell_risk([(dd, letters)], dataset_type)
        entry = out.get(dd.ddname)
        if entry is None:
            out[dd.ddname] = {
                "dd": dd.ddname,
                "disp": dd.coded or dd.effective,
                "coded": dd.coded,
                "effective": dd.effective,
                "disp_default": not dd.coded and not dd.disp_inherited,
                "inherited": dd.disp_inherited,
                "letters": letters,
                "risk": level,
                "reasons": reasons,
                "line": dd.line,
            }
            continue
        # a concatenation naming the dataset twice under one DD
        entry["letters"] = _ordered(set(entry["letters"]) | set(letters))
        if level == "red" or (level == "yellow" and not entry["risk"]):
            entry["risk"] = level
        entry["reasons"] += [r for r in reasons if r not in entry["reasons"]]
    return list(out.values())


def _step_program_cells(
    info: _StepInfo,
    seen: set[tuple[str, str]],
    s_index: dict[tuple[str, str], int],
    prog_crud: _ProgCrudIndex,
) -> list[dict[str, Any]]:
    """Tables, segments and DD-less datasets of every program the step runs,
    their letters combined across those programs."""
    extra: dict[tuple[str, str], set[str]] = defaultdict(set)
    for pid in info.program_ids:
        for store, letters in prog_crud.by_prog_other.get(pid, {}).items():
            extra[store] |= letters
        for name, letters in prog_crud.by_prog_unbound.get(pid, {}).items():
            extra[(name, "dataset")] |= letters
    return [
        _plain_cell(s_index[store], extra[store])
        for store in sorted(extra, key=lambda s: s_index.get(s, 10**9))
        if store not in seen and store in s_index
    ]


def _build_steps(
    scan: ScanData,
    by_id: dict[int, ScanFile],
    s_index: dict[tuple[str, str], int],
    store_types: dict[tuple[str, str], str],
    prog_crud: _ProgCrudIndex,
) -> list[tuple[str, dict[str, Any]]]:
    """``(job or PROC path, step entry)`` per step with cells, in source
    order; the caller adds the ``member`` index."""
    steps, uses = _collect_job_steps(scan, by_id)
    out: list[tuple[str, dict[str, Any]]] = []
    for key in sorted(steps, key=lambda k: (by_id[k[0]].path, steps[k].order)):
        info = steps[key]
        job_path = by_id[key[0]].path
        store_map = uses.get(key, {})
        cells = _step_dd_cells(
            job_path, info, store_map, s_index, store_types, prog_crud
        )
        seen = {store for store in store_map if store in s_index}
        cells.extend(_step_program_cells(info, seen, s_index, prog_crud))
        if cells:
            entry: dict[str, Any] = {
                "job": info.job,
                "step": info.name,
                "proc": info.proc,
                "program": info.program,
                "program_ref": info.program_ref,
                "cells": cells,
            }
            out.append((job_path, entry))
    return out


# ---------- map card references and matrix assembly ----------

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
    if _is_db2_link(link):
        # SQL a job step runs through a DB2 utility (DSNTEP4, DSNTIAUL SYSIN,
        # DSNUTILB LOAD/UNLOAD): the scan files it under the job
        if link.resolution != "system":
            matrix.add(
                path, (link.target_name.upper(), "table"), _sql_letter(link), link.line
            )
        return
    found = _job_access(link, utility)
    if found is not None:
        matrix.add(path, found[0], found[1], link.line)
    disp = _job_disp(link)
    if disp is not None:
        matrix.use(path, disp[0], disp[1])


def build_crud(graph: dict[str, Any], scan: ScanData) -> dict[str, Any]:
    """``graph.crud``: ``stores`` (``ref``, ``name``, ``kind``, ``dataset_type``
    and optional ``member``), ``members`` (``ref``, ``name``, ``kind``:
    program, job or proc), ``cells`` (``[member index, store index, letters,
    lines]``), ``disp`` (``[member index, store index, [[step, ddname, coded,
    effective, line]]]`` for job/PROC rows), and ``steps`` (grouped per-step
    program, DISP, CRUD, and risk entries), stores and members in name order."""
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
    inferred_types = _infer_dataset_types(scan)
    prog_crud = _index_program_crud(scan, by_id, cics, fd_modes)
    return _shape(graph, scan, by_id, matrix, inferred_types, prog_crud)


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


def _store_entry(
    name: str,
    kind: str,
    refs: dict[tuple[str, str], str],
    dataset_type: str,
) -> dict[str, Any]:
    base, member = _split_member(name) if kind == "dataset" else (name, "")
    gdg_base, generation = _split_generation(name) if kind == "dataset" else (name, "")
    if generation:
        base, member = gdg_base, ""
    ref = refs.get((name, kind)) or refs.get((name, ""), "")
    if not ref and (member or generation):
        ref = refs.get((base, kind)) or refs.get((base, ""), "")
    entry: dict[str, Any] = {
        "ref": ref,
        "name": name,
        "kind": kind,
        "dataset_type": dataset_type,
    }
    if member:
        entry["member"] = member
    if generation:
        # one GDG: impact walks every generation's writers and readers
        entry["gdg_base"] = gdg_base
        entry["generation"] = generation
    return entry


def _shape(
    graph: dict[str, Any],
    scan: ScanData,
    by_id: dict[int, ScanFile],
    matrix: _Matrix,
    inferred_types: dict[str, str],
    prog_crud: _ProgCrudIndex,
) -> dict[str, Any]:
    files = {f.path: f for f in by_id.values()}
    refs = _store_refs(graph)
    stores = sorted({store for _, store in matrix.cells})
    s_index = {s: i for i, s in enumerate(stores)}
    store_types = {
        (name, kind): _resolve_store_type(name, kind, inferred_types)
        for name, kind in stores
    }
    job_steps = _build_steps(scan, by_id, s_index, store_types, prog_crud)
    # A job whose steps only reach tables or segments (through the programs
    # they run) has no cell of its own, but its steps still belong to it.
    members = sorted(
        {m for m, _ in matrix.cells} | {path for path, _ in job_steps},
        key=lambda p: (_member_name(files[p]), p),
    )
    m_index = {m: i for i, m in enumerate(members)}
    steps = sorted(
        ({"member": m_index[path], **entry} for path, entry in job_steps),
        key=lambda e: e["member"],
    )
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
            _store_entry(name, kind, refs, store_types[(name, kind)])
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
        "steps": steps,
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
    if not rows and not cols:
        # a GDG by its base: every generation's column, each entry naming its
        # generation's store
        gens = [i for i, st in enumerate(stores) if st.get("gdg_base") == upper]
        if gens:
            return {
                "store": {
                    "ref": stores[gens[0]]["ref"],
                    "name": upper,
                    "kind": "dataset",
                    "generations": [stores[i]["name"] for i in gens],
                },
                "members": [
                    {
                        **_entry(members[mi], letters, lines, disp.get((mi, si))),
                        "store": stores[si]["name"],
                    }
                    for mi, si, letters, lines in crud.get("cells", [])
                    if si in gens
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
