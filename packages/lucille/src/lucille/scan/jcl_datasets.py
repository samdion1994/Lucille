"""The dataset rows of JCL steps: what each DD statement's dataset is to the
step (``creates_dataset`` / ``depends_on_dataset`` by DISP -- no DISP is NEW,
z/OS's default, marked ``disp_defaulted``, with ``written_by`` in the detail of
a DD a utility writes whatever its DISP, rows for the datasets an IDCAMS step
names only in its control cards, ``reads_file`` for a control-card DD), and the
LandParty backend's DD dataset-name heuristic (``creates_file`` /
``accesses_file``)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan.model import (
    ACCESSES_FILE,
    CREATES_DATASET,
    CREATES_FILE,
    DEPENDS_ON_DATASET,
    EXTERNAL,
    NAMES_DATASET,
    READS_FILE,
    WRITES_FILE,
    Connection,
)

#: DDs whose dataset holds the control cards the step reads.
CONTROL_DDS = frozenset({"SYSIN", "SYSTSIN"})
#: The period a kept symbol gains as its delimiter where none is needed
#: (``LIB(&MEM.)``, ``&HLQ.`` at the end).
_SPARE_DELIMITER = re.compile(r"(&[A-Z0-9@#$]+)\.(?=[(),]|$)")


def symbol_text(value: str) -> str:
    """*value* with the delimiter period a kept symbol gained dropped where
    nothing follows it (``LIB(&MEM.)`` reads ``LIB(&MEM)``)."""
    return _SPARE_DELIMITER.sub(r"\1", value) if "&" in value else value


def _is_output(disposition: object) -> bool:
    return jcl_api.effective_disposition(disposition).status in jcl_api.WRITE_STATUSES


def _disp_text(disposition: object) -> str | None:
    if isinstance(disposition, list):
        return ",".join(str(part) for part in disposition)
    return None if disposition is None else str(disposition)


def utility_output_dds(step: Any) -> dict[str, str]:
    """DD name -> what writes it whatever its DISP (see
    :func:`lucille.jcl.api.utility_output_dds`)."""
    return jcl_api.utility_output_dds(step)


def _gdg_detail(defn: jcl_api.GdgDefinition) -> dict[str, Any]:
    return {"limit": defn.limit, "empty": defn.empty, "scratch": defn.scratch}


def _idcams_detail(
    base: dict[str, Any],
    name: str,
    command: str,
    use: str,
    over: dict[tuple[str, str], str],
    keys: dict[str, tuple[int, int, bool]],
    gdgs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    detail: dict[str, Any] = {**base, "command": command, "use": use}
    relate = over.get((name, command))
    if relate and "&" not in relate:
        detail["relate"] = relate
    if command == "IDCAMS DEFINE AIX" and name in keys:
        length, offset, unique = keys[name]
        detail["keys"] = [length, offset]
        detail["unique"] = unique
    if command == "IDCAMS DEFINE GDG" and name in gdgs:
        detail["gdg"] = gdgs[name]
    return detail


def idcams_named_rows(
    step: Any, source: str, source_kind: str, line: int | None, base: dict[str, Any]
) -> list[Connection]:
    """``names_dataset`` for each dataset an IDCAMS *step* names in its
    control cards and on no DD: ``DEFINE ... NAME(X)``, ``DELETE X``,
    ``REPRO INDATASET(X)`` / ``OUTDATASET(X)``. The detail carries the
    ``command`` (``IDCAMS DELETE``) and the ``use`` (``define``, ``delete``,
    ``read``, ``write``); a ``DEFINE AIX`` or ``DEFINE PATH`` (a row of its
    own) also ``relate``, what it stands over (``RELATE`` / ``PATHENTRY``),
    a ``DEFINE AIX`` its ``keys`` ``[length, offset]`` and whether they
    are ``unique``, and a ``DEFINE GDG`` its ``gdg`` attributes
    (``limit``, ``empty``, ``scratch``).
    A name with a symbol left in is skipped. A type
    of its own: the DD rows keep meaning a DD."""
    if (getattr(step, "program", None) or "").strip().upper() != "IDCAMS":
        return command_named_rows(step, source, source_kind, line, base)
    over = {
        (name.strip().upper(), f"IDCAMS DEFINE {kind}"): target.strip().upper()
        for kind, name, target in jcl_api.idcams_relations(step)
    }
    keys = {
        name.strip().upper(): (length, offset, unique)
        for name, length, offset, unique in jcl_api.idcams_aix_keys(step)
    }
    gdgs = {
        d.name.strip().upper(): _gdg_detail(d)
        for d in jcl_api.idcams_gdg_definitions(step)
    }
    uses = [*jcl_api.idcams_command_uses(step)]
    # A path is no dataset of its own (lineage leaves it out), but what it
    # reaches is how a reader of the path finds the base cluster.
    uses += [
        ("write", name, "SYSIN", command.removeprefix("IDCAMS "))
        for name, command in over
        if command.endswith(" PATH")
    ]
    # which REPRO feeds which: a REPRO copies its own source only
    _, repro_sources, repro_keys = jcl_api.idcams_repro_links(step)
    rows = []
    seen: set[tuple[str, str, str]] = set()
    for role, dsn, dd, verb in uses:
        name, command = dsn.strip().upper(), f"IDCAMS {verb}"
        if dd.upper() != "SYSIN" or not name or "&" in name:
            continue
        if (name, command, role) in seen:
            continue
        seen.add((name, command, role))
        failure_only = command.endswith(jcl_api.IDCAMS_ON_FAILURE)
        # the command as written (``IDCAMS DEFINE AIX``) finds its RELATE,
        # KEYS and GDG attributes; the branch is the failure_only flag
        command = command.removesuffix(jcl_api.IDCAMS_ON_FAILURE)
        use = "define" if " DEFINE" in command else role
        detail = _idcams_detail(base, name, command, use, over, keys, gdgs)
        if failure_only:
            detail["failure_only"] = True
        if (
            command in ("IDCAMS REPRO OUTDATASET", "IDCAMS ALTER NEWNAME")
            and name in repro_sources
        ):
            detail["written_from"] = repro_sources[name]
        elif (
            command == "IDCAMS REPRO INDATASET"
            or (command == "IDCAMS ALTER" and use == "delete")
        ) and name in repro_keys:
            detail["repro_keys"] = repro_keys[name]
        rows.append(
            Connection(
                source,
                source_kind,
                NAMES_DATASET,
                name,
                "dataset",
                0.8,
                line if line is not None else step.line_number or None,
                detail,
                resolution=EXTERNAL,
            )
        )
    return rows


def command_named_rows(
    step: Any, source: str, source_kind: str, line: int | None, base: dict[str, Any]
) -> list[Connection]:
    """``names_dataset`` for each dataset the control statements of a TSO
    batch, ADRDSSU, IEHPROGM, FTP or BPXBATCH step name themselves
    (``jcl_api.command_dataset_uses``): ``use`` ``read``, ``write`` or
    ``delete``, as IDCAMS's."""
    rows = []
    seen: set[tuple[str, str, str]] = set()
    for role, dsn, dd, verb in jcl_api.command_dataset_uses(step):
        name, command = dsn.strip().upper(), jcl_api.command_label(verb)
        if dd.upper() != "SYSIN" or not name or "&" in name:
            continue
        # IEHPROGM UNCATLG is stored as the delete it is to the catalog
        role = "delete" if role == "uncatalog" else role
        if (name, command, role) in seen:  # RENAME A B then B C: B both ways
            continue
        seen.add((name, command, role))
        rows.append(
            Connection(
                source,
                source_kind,
                NAMES_DATASET,
                name,
                "dataset",
                0.8,
                line if line is not None else step.line_number or None,
                {**base, "command": command, "use": role},
                resolution=EXTERNAL,
            )
        )
    return rows


def iehprogm_named_rows(
    step: Any, source: str, source_kind: str, line: int | None, base: dict[str, Any]
) -> list[Connection]:
    """``names_dataset`` for each GDG base an IEHPROGM ``BLDG`` statement defines."""
    if (getattr(step, "program", None) or "").strip().upper() != "IEHPROGM":
        return []
    rows = []
    seen: set[str] = set()
    for defn in jcl_api.iehprogm_gdg_indexes(step):
        name = defn.name.strip().upper()
        if not name or "&" in name or name in seen:
            continue
        seen.add(name)
        detail = {
            **base,
            "command": defn.command,
            "use": "define",
            "gdg": _gdg_detail(defn),
        }
        rows.append(
            Connection(
                source,
                source_kind,
                NAMES_DATASET,
                name,
                "dataset",
                0.8,
                line if line is not None else step.line_number or None,
                detail,
                resolution=EXTERNAL,
            )
        )
    return rows


_SINGLE_AMP_TEMP = re.compile(r"&[A-Z@#$][A-Z0-9@#$]{0,7}")


def _names_no_dataset(dd: Any, dsn: str) -> bool:
    return not dsn or dsn == "NULLFILE" or dsn.startswith("*.") or bool(dd.is_dummy)


def _disp_inherited(step: Any) -> bool:
    """True for an EXEC PROC step that did not expand: its DD overrides inherit
    the PROC DD's DISP rather than defaulting to NEW."""
    return bool(getattr(step, "procedure", None)) and not getattr(step, "program", None)


def dd_labels(step: Any, step_name: str) -> list[tuple[Any, str, str, str]]:
    """Each DD of *step* that names a dataset, as ``(dd, step, ddname, dsn)``:
    concatenation owner carried forward, ``PROCSTEP.DD`` split onto
    ``step = STEP.PROCSTEP`` and bare ``ddname``, ``dsn`` upper-cased with
    spare symbol delimiters dropped."""
    out: list[tuple[Any, str, str, str]] = []
    previous = ""
    for dd in jcl_api.dataset_dds(step):
        full_name = dd.name or previous
        previous = full_name
        procstep, _, ddname = full_name.rpartition(".")
        dsn = symbol_text((dd.dataset_name or "").strip().upper())
        if _SINGLE_AMP_TEMP.fullmatch(dsn) and not jcl_api.is_system_symbol_name(
            dsn[1:]
        ):
            # (`&SYSUID` is a system symbol the parser keeps, not a temporary)
            # ``DSN=&WORK`` with no symbol of that name: a temporary dataset,
            # as ``&&WORK`` (z/OS reads it so), never a cataloged name.
            dsn = "&" + dsn
        if _names_no_dataset(dd, dsn):
            continue
        eff_step = (
            f"{step_name}.{procstep}"
            if procstep and step_name
            else (procstep or step_name)
        )
        out.append((dd, eff_step, ddname, dsn))
    return out


def _dd_type_hints(dd: Any) -> dict[str, Any]:
    """Structural dataset-type hints coded on *dd* (DSORG, DSNTYPE, RECORG,
    AMP, SPACE directory blocks)."""
    hints: dict[str, Any] = {}
    dcb = getattr(dd, "dcb", None)
    dsorg = getattr(dcb, "dsorg", None) if dcb is not None else None
    if dsorg:
        hints["dsorg"] = str(dsorg).strip().upper()
    dsntype = getattr(dd, "dsntype", None)
    if dsntype:
        if isinstance(dsntype, (list, tuple)):
            hints["dsntype"] = ",".join(str(p).strip().upper() for p in dsntype if p)
        else:
            hints["dsntype"] = str(dsntype).strip("() ").upper()
    params = getattr(dd, "parameters", None) or {}
    if isinstance(params, dict):
        recorg = params.get("RECORG")
        if recorg:
            hints["recorg"] = str(recorg).strip().upper()
        if "AMP" in params:
            hints["amp"] = True
    space = getattr(dd, "space", None)
    directory = getattr(space, "directory", None) if space is not None else None
    if isinstance(directory, int) and directory > 0:
        hints["dir_blocks"] = directory
    return hints


def _dd_detail(
    dd: Any,
    base: dict[str, Any],
    eff_step: str,
    ddname: str,
    dsn: str,
    written: dict[str, str],
    inherited: bool,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        **base,
        "ddname": ddname,
        "disp": _disp_text(dd.disposition),
    }
    if eff_step:
        detail["step"] = eff_step
    if not dd.disposition:
        detail["disp_inherited" if inherited else "disp_defaulted"] = True
    if dsn.startswith("&&"):
        detail["temporary"] = True
    else:
        gdg = jcl_api.gdg_reference(dsn)
        if gdg is not None:
            detail["gdg_base"] = gdg.base
            detail["generation"] = gdg.generation
    if dd.coded_dataset_name:
        detail["coded_dataset_name"] = dd.coded_dataset_name
    if ddname.upper() in written:
        detail["written_by"] = written[ddname.upper()]
    detail.update(_dd_type_hints(dd))
    return detail


def dataset_connections(
    step: Any, source: str, source_kind: str, line: int | None, base: dict[str, Any]
) -> list[Connection]:
    """``creates_dataset`` / ``depends_on_dataset`` for each DD of *step* that
    names a dataset (SYSOUT, DUMMY, in-stream data and back references name
    none), including ``//PROCSTEP.DD`` overrides and their concatenations on an
    unexpanded EXEC PROC step (``detail["step"]`` becomes ``STEP.PROCSTEP``).
    No DISP is NEW (z/OS's default), marked ``disp_defaulted``, unless *step*
    is an unexpanded EXEC PROC whose DD overrides inherit the PROC DD's DISP
    (marked ``disp_inherited`` and kept ``depends_on_dataset``). *line*
    overrides the DD's own line (for expanded PROC steps)."""
    rows = []
    written = utility_output_dds(step)
    # an ICETOOL operator's outputs and the FROM DDs that feed them
    sources = jcl_api.utility_output_sources(step) if written else {}
    inherited = _disp_inherited(step)
    base_step = str(base.get("step") or "")
    for dd, eff_step, ddname, dsn in dd_labels(step, base_step):
        detail = _dd_detail(dd, base, eff_step, ddname, dsn, written, inherited)
        if "written_by" in detail and ddname.upper() in sources:
            detail["written_from"] = sources[ddname.upper()]
        kind = (
            CREATES_DATASET
            if not (inherited and not dd.disposition) and _is_output(dd.disposition)
            else DEPENDS_ON_DATASET
        )
        at = line if line is not None else dd.line_number or None
        rows.append(
            Connection(
                source,
                source_kind,
                kind,
                dsn,
                "dataset",
                0.8,
                at,
                detail,
                resolution=EXTERNAL,
            )
        )
        if ddname.upper() in CONTROL_DDS and not dsn.startswith("&&"):
            control = {
                "dd_name": ddname.upper(),
                "dataset_name": dsn,
                "step_name": detail.get("step"),
            }
            rows.append(
                Connection(
                    source,
                    source_kind,
                    READS_FILE,
                    dsn,
                    "dataset",
                    0.8,
                    at,
                    control,
                    resolution=EXTERNAL,
                )
            )
    named = {**base, "step": base.get("step", getattr(step, "name", None))}
    rows.extend(idcams_named_rows(step, source, source_kind, line, named))
    rows.extend(iehprogm_named_rows(step, source, source_kind, line, named))
    return rows


_INPUT_PATTERNS = ("INPUT", "SYSIN", "IN.")
_OUTPUT_PATTERNS = ("OUTPUT", "SYSOUT", "OUT.", "PRINT")
_TEMP_PATTERNS = ("TEMP", "TMP", "&&")


def dataset_file_type(dataset_name: str) -> str:
    """The backend's ``determine_dataset_relationship_type``: a file type
    guessed from substrings of a dataset name, input patterns first, then
    output, then temporary; anything else is a general access."""
    name = dataset_name.upper()
    if not name:
        return ACCESSES_FILE
    if any(p in name for p in _INPUT_PATTERNS):
        return READS_FILE
    if any(p in name for p in _OUTPUT_PATTERNS):
        return WRITES_FILE
    if any(p in name for p in _TEMP_PATTERNS):
        return CREATES_FILE
    return ACCESSES_FILE


def heuristic_file_rows(
    steps: Iterable[Any], source: str, source_kind: str
) -> list[Connection]:
    """The backend's DD-statement name heuristic (``JCLResourceExtractor``):
    each DD dataset of the steps as coded, typed by ``dataset_file_type``.
    Only its ``creates_file`` and ``accesses_file`` outcomes are kept: the
    DD's DISP and the SYSIN rule already give better evidenced dataset and
    ``reads_file`` rows, so its ``reads_file`` / ``writes_file`` guesses
    would only repeat them. Steps inside IF/THEN/ELSE blocks count too."""
    rows: list[Connection] = []
    for step in jcl_api.iter_execution_steps(list(steps)):
        for dd in step.dd_statements:
            coded = dd.dataset_name
            if not coded:
                continue
            kind = dataset_file_type(coded)
            if kind not in (CREATES_FILE, ACCESSES_FILE):
                continue
            detail = {
                "extraction_method": "DD_statement_analysis",
                "dataset_name": coded,
                "dataset_type": "DATASET",
                "heuristic": True,
            }
            rows.append(
                Connection(
                    source,
                    source_kind,
                    kind,
                    coded.strip().upper(),
                    "dataset",
                    0.8,
                    dd.line_number or None,
                    detail,
                    resolution=EXTERNAL,
                )
            )
    return rows
