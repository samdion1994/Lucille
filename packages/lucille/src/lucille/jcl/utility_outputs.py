"""The DDs a utility step writes whatever their ``DISP`` says.

An existing dataset (a VSAM cluster, a preallocated file) is coded ``SHR``
or ``OLD`` and still loaded by a sort's ``SORTOUT`` or ``OUTFIL``, by
IEBGENER's ``SYSUT2`` or by an IDCAMS ``REPRO OUTFILE(dd)``. DISP alone
reads those DDs as reads; the JCL lineage and the scan ask this first.
"""

from __future__ import annotations

import re
from typing import Any

from .utils import split_source_lines

#: Program names of the sorts and of the copy utilities.
SORT_PROGRAMS = frozenset({"SORT", "DFSORT", "ICEMAN", "SORTD", "SYNCSORT"})
COPY_PROGRAMS = frozenset({"IEBGENER", "ICEGENER", "IEBUPDTE"})
TOOL_PROGRAMS = frozenset({"ICETOOL", "SYNCTOOL"})
#: The binder writes its load module to SYSLMOD; a compiler its object deck
#: to SYSLIN (and SYSPUNCH), whatever their DISP.
BINDER_PROGRAMS = frozenset({"IEWL", "HEWL", "IEWBLINK", "HEWLH096", "IEWLF440"})
COMPILER_PROGRAMS = frozenset(
    {"IGYCRCTL", "IKFCBL00", "IEL1CL", "IBMZPLI", "ASMA90", "IEV90", "CCNDRVR"}
)
#: DB2's precompilers write the DBRM member to DBRMLIB and the modified
#: source to SYSCIN, whatever their DISP (DBRMLIB is coded SHR as a rule).
PRECOMPILER_PROGRAMS = frozenset({"DSNHPC", "DSNHPSM"})
#: The DDs these programs always write.
_FIXED_OUTPUTS: dict[str, frozenset[str]] = {
    **{p: frozenset({"SYSUT2"}) for p in COPY_PROGRAMS},
    **{p: frozenset({"SYSLMOD"}) for p in BINDER_PROGRAMS},
    **{p: frozenset({"SYSLIN", "SYSPUNCH"}) for p in COMPILER_PROGRAMS},
    **{p: frozenset({"DBRMLIB", "SYSCIN"}) for p in PRECOMPILER_PROGRAMS},
}

#: IEBCOPY ``COPY OUTDD=dd`` (``O=dd``), ``COPYMOD`` too.
_IEBCOPY_OUT = re.compile(r"\b(?:OUTDD|O)\s*=\s*\(?\s*([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)
#: ICETOOL / SYNCTOOL ``TO(dd[,dd...])``.
_TOOL_TO = re.compile(r"\bTO\s*\(([^)]*)\)", re.I)
#: ICETOOL's other outputs: ``LIST(dd)`` (DISPLAY, OCCUR, DEFAULTS),
#: ``DISCARD(dd)`` (SELECT, SUBSET) and ``WRITE(dd)`` (COUNT).
_TOOL_OTHER_OUT = re.compile(r"\b(?:LIST|DISCARD|WRITE)\s*\(([^)]*)\)", re.I)
#: TSO ``RUN PROGRAM(DSNTIAUL)``: the DB2 sample unload writes ``SYSRECnn``
#: and ``SYSPUNCH``.
_RUN_DSNTIAUL = re.compile(r"\bRUN\s+PROG(?:RAM)?\s*\(\s*DSNTIAUL\s*\)", re.I)
_TIAUL_OUT = re.compile(r"SYSREC\d\d|SYSPUNCH")
#: ICETOOL ``USING(xxxx)``: the operator's DFSORT statements are in DD
#: ``xxxxCNTL``.
_TOOL_USING = re.compile(r"\bUSING\s*\(\s*([A-Z@#$][A-Z0-9@#$]{0,3})\s*\)", re.I)
#: DFSORT ``OUTFIL FNAMES=dd`` / ``FNAMES=(dd,dd)``.
_OUTFIL_FNAMES = re.compile(
    r"\bFNAMES\s*=\s*(\([^)]*\)|[A-Z@#$][A-Z0-9@#$]{0,7})", re.I
)
#: DFSORT ``OUTFIL FILES=nn`` / ``FILES=(nn,x)``: DD ``SORTOFnn``.
_OUTFIL_FILES = re.compile(r"\bFILES\s*=\s*(\([^)]*\)|[A-Z0-9@#$]{1,2})", re.I)
#: ADRDSSU ``OUTDDNAME(dd[,dd])`` / ``OUTDD(dd)`` / ``ODD(dd)``.
_DSS_OUT = re.compile(r"\b(?:OUTDDNAME|OUTDD|ODD)\s*\(([^)]*)\)", re.I)
_DDNAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}", re.I)
#: A quoted literal (``HEADER('TO(X)')``): report text, never a DD name.
_LITERAL = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"")
#: A comment statement: ``*`` in column 1 (ICETOOL, IEBCOPY, ADRDSSU) or a
#: ``/* ... */`` comment (ADRDSSU).
_COMMENT = re.compile(r"^\*[^\n]*$|/\*.*?\*/", re.M | re.S)
#: Both, in one pass: whichever starts first wins, so ``'/*'`` in a literal
#: opens no comment and a quote inside a comment opens no literal.
_LITERAL_OR_COMMENT = re.compile(
    f"(?P<literal>{_LITERAL.pattern})|(?:{_COMMENT.pattern})", re.M | re.S
)


def _blank_literals_and_comments(text: str) -> str:
    return _LITERAL_OR_COMMENT.sub(
        lambda m: "''" if m.group("literal") is not None else "", text
    )


def _named_dds(step: Any, dd: str, patterns: tuple[re.Pattern[str], ...]) -> set[str]:
    """The DD names *patterns* find in the in-stream data of *step*'s *dd*."""
    from .program_profiles.base import _concatenated_inline_data

    text = _concatenated_inline_data(step, dd) or ""
    text = _blank_literals_and_comments(text)
    found: set[str] = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            found.update(n.upper() for n in _DDNAME.findall(match.group(1)))
    return found


def utility_output_dds(step: Any) -> dict[str, str]:
    """DD name -> what writes it, for the DDs the utility *step* runs writes
    by its own rules: a sort's ``SORTOUT``, ``SORTOFnn`` and ``OUTFIL
    FNAMES=`` DDs, IEBGENER's and IEBUPDTE's ``SYSUT2``, IEBCOPY's
    ``OUTDD=`` (``SYSUT2`` with no control statements), a DB2 ``UNLOAD``'s
    ``SYSREC`` / ``PUNCHDDN``, ICETOOL's and SYNCTOOL's ``TO()``, ADRDSSU's
    ``OUTDDNAME()``, the binder's SYSLMOD, a compiler's SYSLIN / SYSPUNCH, DB2's
    precompiler's DBRMLIB / SYSCIN,
    the DD an IDCAMS ``REPRO OUTFILE(dd)`` names. Empty for a program that is none of these."""
    from .program_profiles.command_uses import command_dataset_uses
    from .program_profiles.idcams import idcams_command_uses
    from .program_profiles.sort import sort_output_ddnames
    from .sql_detector import TSO_BATCH_PROGRAMS

    program = (getattr(step, "program", None) or "").strip().upper()
    names = [(dd.name or "").upper() for dd in step.dd_statements]
    if program in SORT_PROGRAMS:
        outputs = sort_output_ddnames(step)
        return {n: program for n in names if n and n in outputs}
    fixed = _FIXED_OUTPUTS.get(program)
    if fixed is not None:
        return {n: program for n in names if n in fixed}
    if program == "IEBCOPY":
        outputs = _named_dds(step, "SYSIN", (_IEBCOPY_OUT,))
        if not outputs and _sysin_known(step) and not _has_statements(step, "SYSIN"):
            # no control statements: IEBCOPY copies SYSUT1 to SYSUT2
            outputs = {"SYSUT2"}
        return {n: program for n in names if n and n in outputs}
    if program == "DSNUTILB":
        unloads = _db2_unload_outputs(step)
        return {n: f"DSNUTILB {unloads[n]}" for n in names if n in unloads}
    if program in TOOL_PROGRAMS:
        outputs = _named_dds(
            step, "TOOLIN", (_TOOL_TO, _TOOL_OTHER_OUT)
        ) | _tool_using_outputs(step)
        return {n: program for n in names if n and n in outputs}
    if program == "ADRDSSU":
        outputs = _named_dds(step, "SYSIN", (_DSS_OUT,))
        return {n: program for n in names if n and n in outputs}
    if program == "IDCAMS":
        return {
            dd.upper(): f"IDCAMS {command}"
            for role, _, dd, command in idcams_command_uses(step)
            if role == "write" and dd.upper() != "SYSIN"
        }
    # TSO OCOPY OUTDD(dd), FTP GET ... //DD:dd
    written = {
        dd.upper(): command
        for role, _, dd, command in command_dataset_uses(step)
        if role == "write" and dd.upper() != "SYSIN"
    }
    if program in TSO_BATCH_PROGRAMS and _runs_dsntiaul(step):
        # its unloads beside what the step's other commands write
        written.update({n: "DSNTIAUL" for n in names if _TIAUL_OUT.fullmatch(n)})
    return written


#: A DB2 utility that unloads rows into its UNLDDN (SYSREC) and PUNCHDDN
#: (SYSPUNCH) datasets.
#: A statement may carry a label first (``UTIL1 UNLOAD TABLESPACE ...``).
_DB2_UNLOAD = re.compile(r"^\s*(?:[A-Z@#$][\w@#$]*\s+)?(UNLOAD|REORG)\b", re.I | re.M)
#: ``UNLDDN(DD)`` or ``UNLDDN DD``: Db2 takes the operand with or without
#: parentheses.
_DB2_UNLDDN = re.compile(r"\bUNLDDN\s*(?:\(\s*)?([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)
_DB2_PUNCHDDN = re.compile(r"\bPUNCHDDN\s*(?:\(\s*)?([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)


def _dd_part_known(step: Any, part: Any, seen: frozenset[str]) -> bool:
    if getattr(part, "is_dummy", False) or part.inline_data is not None:
        return True
    ref = getattr(part, "parameters", {}).get("DDNAME")
    if not isinstance(ref, str):
        return False
    target = ref.strip().upper()
    if not target or target in seen:
        return False
    return _dd_known(step, target, seen | {target})


def _dd_known(step: Any, dd_name: str, seen: frozenset[str]) -> bool:
    from .program_profiles.base import _concatenation

    parts = _concatenation(step, dd_name)
    if not parts:
        return False
    return all(_dd_part_known(step, part, seen) for part in parts)


def _sysin_known(step: Any) -> bool:
    """False when a part of *step*'s SYSIN has no text: a member whose text
    was not found, or a PATH file: its statements are unknown, not absent."""
    dd = step.get_dd("SYSIN")
    if dd is None or getattr(dd, "is_dummy", False):
        return True
    # in-stream (DD *) parts are known, empty or not; a member is known once
    # its text is attached, even an empty member ("" is not None). A part
    # with no text, a PATH file or an unread member, is unknown; DDNAME=
    # forward references resolve to their target DD's concatenation.
    return _dd_known(step, "SYSIN", frozenset({"SYSIN"}))


def _runs_dsntiaul(step: Any) -> bool:
    """True when *step*'s ``SYSTSIN`` runs the DB2 sample unload DSNTIAUL."""
    from .program_profiles.base import _concatenated_inline_data

    text = _blank_literals_and_comments(
        _concatenated_inline_data(step, "SYSTSIN") or ""
    )
    return bool(_RUN_DSNTIAUL.search(text))


def _has_statements(step: Any, dd: str) -> bool:
    """True when *step*'s *dd* holds a control statement (not only
    comments and blank lines)."""
    from .program_profiles.base import _concatenated_inline_data

    text = _blank_literals_and_comments(_concatenated_inline_data(step, dd) or "")
    return any(line.strip() for line in text.splitlines())


_DB2_UNLOAD_OPTION = re.compile(
    r"^UNLOAD\s+(?:CONTINUE|PAUSE|ONLY|EXTERNAL|NONE)\b", re.I
)


def _db2_unload_verbs(text: str) -> set[str]:
    """Utility verbs (``UNLOAD``/``REORG``) in *text*, skipping REORG options
    such as ``UNLOAD CONTINUE`` / ``UNLOAD PAUSE`` / ``UNLOAD ONLY``."""
    verbs: set[str] = set()
    for match in _DB2_UNLOAD.finditer(text):
        verb = match.group(1).upper()
        if verb == "UNLOAD":
            line_end = text.find("\n", match.start())
            rest = text[match.start(1) : len(text) if line_end < 0 else line_end]
            if _DB2_UNLOAD_OPTION.match(rest):
                continue
        verbs.add(verb)
    return verbs


def _db2_unload_outputs(step: Any) -> dict[str, str]:
    """DD name -> utility of the datasets a DSNUTILB ``UNLOAD`` or ``REORG``
    writes: its ``UNLDDN`` (``SYSREC`` by default) and ``PUNCHDDN``
    (``SYSPUNCH``)."""
    from .program_profiles.base import _concatenated_inline_data

    text = _blank_literals_and_comments(_concatenated_inline_data(step, "SYSIN") or "")
    verbs = _db2_unload_verbs(text)
    if not verbs:
        return {}
    verb = "UNLOAD" if "UNLOAD" in verbs else "REORG"
    unload = [m.group(1).upper() for m in _DB2_UNLDDN.finditer(text)] or ["SYSREC"]
    punch = [m.group(1).upper() for m in _DB2_PUNCHDDN.finditer(text)] or ["SYSPUNCH"]
    return dict.fromkeys([*unload, *punch], verb)


#: DFSORT control statement operations, so one coded in column 1 reads as
#: the operation (``parse_control_statements``).
_DFSORT_OPERATIONS = frozenset(
    {
        "ALTSEQ",
        "DEBUG",
        "END",
        "INCLUDE",
        "INREC",
        "JOINKEYS",
        "JOIN",
        "MERGE",
        "MODS",
        "OMIT",
        "OPTION",
        "OUTFIL",
        "OUTREC",
        "RECORD",
        "REFORMAT",
        "SORT",
        "SUM",
    }
)


def _outfil_operands(text: str) -> str:
    """The operand fields of *text*'s ``OUTFIL`` statements, one a line:
    remarks after the operands, comment statements and quoted literals
    are left out (a ``FNAMES=`` in a remark names no output)."""
    from .program_profiles._control import parse_control_statements

    # parsed as coded: the card columns and the column-72 continuation stay
    # where they are (the parser keeps quoted text together itself); the
    # literals are blanked in the operands found
    statements = parse_control_statements(text, _DFSORT_OPERATIONS)
    return "\n".join(
        _blank_literals_and_comments(s.operands)
        for s in statements
        if s.operation == "OUTFIL"
    )


def _tool_using_outputs(step: Any) -> set[str]:
    """The DDs the ``OUTFIL`` statements of each ICETOOL operator's
    ``USING(xxxx)`` DD ``xxxxCNTL`` write: ``FNAMES=dd`` and ``FILES=nn``
    (``SORTOFnn``)."""
    from .program_profiles.base import _concatenated_inline_data

    tool = _blank_literals_and_comments(_concatenated_inline_data(step, "TOOLIN") or "")
    found: set[str] = set()
    for prefix in {m.group(1).upper() for m in _TOOL_USING.finditer(tool)}:
        found |= _using_outputs(step, prefix)
    return found


def _using_outputs(step: Any, prefix: str) -> set[str]:
    """The DDs the ``OUTFIL`` statements of DD ``<prefix>CNTL`` write."""
    from .program_profiles.base import _concatenated_inline_data

    text = _outfil_operands(_concatenated_inline_data(step, f"{prefix}CNTL") or "")
    found: set[str] = set()
    for match in _OUTFIL_FNAMES.finditer(text):
        found.update(n.upper() for n in _DDNAME.findall(match.group(1)))
    for match in _OUTFIL_FILES.finditer(text):
        found.update(
            f"SORTOF{n.upper()}"
            for n in re.findall(r"[A-Z0-9@#$]{1,2}", match.group(1), re.I)
        )
    return found


#: ICETOOL / SYNCTOOL ``FROM(dd[,dd...])``: the operator's input DDs.
_TOOL_FROM = re.compile(r"\bFROM\s*\(([^)]*)\)", re.I)


#: A continuation hyphen: a blank (or a closing parenthesis) before it and
#: a blank or the end after it; what follows it on the line is a remark.
_TOOL_CONTINUED = re.compile(r"(?:^|(?<=[\s)]))-(?=\s|$)")


_TOOL_LITERAL = re.compile(r"'(?:[^']|'')*'")


def _mask_quotes(line: str) -> str:
    """Replace single-quoted literals with spaces of the same length."""
    return _TOOL_LITERAL.sub(lambda m: " " * len(m.group(0)), line)


def _tool_statements(text: str) -> list[str]:
    """ICETOOL operator statements of *text*, skipping ``*`` comment lines
    and joining lines whose operands end in ``-`` (dropping remarks after ``-``)."""
    statements: list[str] = []
    current = ""
    for line in split_source_lines(text):
        body = line.rstrip()
        if not body.strip() or body.lstrip().startswith("*"):
            continue
        hyphen = _TOOL_CONTINUED.search(_mask_quotes(body))
        if hyphen is not None:
            current += " " + body[: hyphen.start()]
            continue
        current += " " + body
        if current.strip():
            statements.append(current)
        current = ""
    if current.strip():
        statements.append(current)
    return statements


def _statement_outputs(step: Any, statement: str) -> set[str]:
    outputs: set[str] = set()
    for pattern in (_TOOL_TO, _TOOL_OTHER_OUT):
        for match in pattern.finditer(statement):
            outputs.update(n.upper() for n in _DDNAME.findall(match.group(1)))
    for match in _TOOL_USING.finditer(statement):
        outputs |= _using_outputs(step, match.group(1).upper())
    return outputs


def utility_output_sources(step: Any) -> dict[str, list[str]]:
    """Output DD -> the input DDs that feed it, for the utilities whose
    statements pair them: an IDCAMS ``REPRO`` copies its own source into its
    own ``OUTFILE`` (a ``#REPROn`` key stands for an ``INDATASET`` source,
    :func:`idcams_repro_links`), an IEBCOPY ``COPY OUTDD=`` takes the
    ``INDD=`` DDs of its own group, and each ICETOOL / SYNCTOOL operator copies its
    ``FROM(dd)`` into its ``TO(dd)``, ``LIST``, ``DISCARD``, ``WRITE`` and
    ``USING`` ``OUTFIL`` DDs, not into another operator's. A DD an operator
    with no ``FROM`` also writes is left out (its sources are unknown), as
    is every DD of another utility: those take all of the step's inputs.
    Operators run in order: one reading a DD an earlier operator wrote is
    fed by that operator's inputs as well."""
    from .program_profiles.base import _concatenated_inline_data

    program = (getattr(step, "program", None) or "").strip().upper()
    if program == "IDCAMS":
        return idcams_repro_links(step)[0]
    if program == "IEBCOPY":
        return _iebcopy_sources(step)
    unloads = _db2_unload_sources(step)
    if unloads:
        return unloads
    if program not in TOOL_PROGRAMS:
        return {}
    text = _blank_literals_and_comments(_concatenated_inline_data(step, "TOOLIN") or "")
    sources: dict[str, set[str]] = {}
    unknown: set[str] = set()
    for statement in _tool_statements(text):
        froms = {
            n.upper()
            for match in _TOOL_FROM.finditer(statement)
            for n in _DDNAME.findall(match.group(1))
        }
        # an operator reading what an earlier one wrote in this step reads
        # that one's inputs too (COPY FROM(A) TO(T), then FROM(T) TO(B))
        fed = set(froms)
        for dd in froms:
            fed |= sources.get(dd, set())
        blind = not froms or bool(froms & unknown)
        for out in _statement_outputs(step, statement):
            if blind:
                unknown.add(out)
            else:
                sources.setdefault(out, set()).update(fed)
    return {out: sorted(dds) for out, dds in sources.items() if out not in unknown}


def _iebcopy_sources(step: Any) -> dict[str, list[str]]:
    """Output DD -> its input DDs for IEBCOPY: a ``COPY OUTDD=`` statement
    starts a copy group, and the ``INDD=`` on it and on the statements after
    it (up to the next ``COPY``) are what the group copies. Statements are
    read whole (continuations joined), and ``INDD=(A,(B,R))`` names A and B
    (R there is B's replace option, but ``INDD=(A,R)`` names a DD R). An
    ``OUTDD`` with no ``INDD`` is left out (its sources are unknown)."""
    from .program_profiles._control import parse_control_statements
    from .program_profiles.base import _concatenated_inline_data
    from .program_profiles.iebgener import (
        _IEBCOPY_OPERATIONS,
        _first_names,
        _keyword_operands,
    )

    text = _blank_literals_and_comments(_concatenated_inline_data(step, "SYSIN") or "")
    groups: list[tuple[set[str], set[str]]] = []
    for statement in parse_control_statements(text, _IEBCOPY_OPERATIONS):
        pairs = _keyword_operands(statement.operands)
        outs = {
            n
            for key, value in pairs
            if key in ("OUTDD", "O")
            for n in _first_names(value)
        }
        if outs:
            groups.append((outs, set()))
        if groups:
            groups[-1][1].update(
                n
                for key, value in pairs
                if key in ("INDD", "I")
                for n in _first_names(value)
            )
    return _composed_copy_sources(groups)


def _composed_copy_sources(
    groups: list[tuple[set[str], set[str]]],
) -> dict[str, list[str]]:
    """*groups* (output DDs, input DDs; in statement order) as output DD ->
    every DD that fed it. Each group is composed when it runs: an input that
    an earlier group wrote brings what fed it so far (``OUTDD=T,INDD=A`` then
    ``OUTDD=B,INDD=T``: B is fed by A and T, and a later ``OUTDD=T,INDD=C``
    does not reach B). An output written more than once is fed by all its
    groups. An output with no known source in some group, or fed by one, is
    left out."""
    composed: dict[str, set[str]] = {}
    unknown: set[str] = set()
    for outs, ins in groups:
        feeds = set(ins)
        for dd in ins:
            feeds |= composed.get(dd, set())
        known = bool(ins) and not ins & unknown
        for out in outs:
            if known and out not in unknown:
                composed.setdefault(out, set()).update(feeds)
            else:
                unknown.add(out)
                composed.pop(out, None)
    return {out: sorted(dds) for out, dds in composed.items()}


def _apply_transfer_pair(
    key: str,
    srcs: list[tuple[str, str]],
    tgts: list[tuple[str, str]],
    dd_sources: dict[str, set[str]],
    dsn_sources: dict[str, set[str]],
    dsn_keys: dict[str, set[str]],
    written: dict[tuple[str, str], set[str]],
) -> None:
    if not srcs:
        return
    feeds = {name if kind == "dd" else key for kind, name in srcs}
    for src in srcs:
        feeds |= written.get(src, set())
    for kind, name in srcs:
        if kind == "dsn":
            dsn_keys.setdefault(name, set()).add(key)
    for kind, name in tgts:
        into = dd_sources if kind == "dd" else dsn_sources
        into.setdefault(name, set()).update(feeds)
        written.setdefault((kind, name), set()).update(feeds)


def idcams_repro_links(
    step: Any,
) -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, list[str]]]:
    """How an IDCAMS *step*'s ``REPRO`` and ``ALTER ... NEWNAME(...)``
    commands pair their sources and targets: ``(dd_sources, dataset_sources,
    dataset_keys)``.

    *dd_sources*: an ``OUTFILE`` DD -> what feeds it, the ``INFILE`` DD of its
    own REPRO or a ``#REPROn`` key for an ``INDATASET`` source (n counts the
    step's REPROs from 1). *dataset_sources*: the same for an ``OUTDATASET``
    or ``ALTER ... NEWNAME`` target (``#ALTERn`` keys for renames).
    *dataset_keys*: an ``INDATASET`` or renamed ``ALTER`` entry name -> the
    ``#REPROn`` / ``#ALTERn`` keys that read it. A target whose REPRO names no
    source is left out (every input of the step may feed it), and so is one
    another IDCAMS command writes too (``PRINT ... OUTFILE``), whose sources
    are unknown."""
    from .program_profiles.idcams import idcams_transfer_pairs

    dd_sources: dict[str, set[str]] = {}
    dsn_sources: dict[str, set[str]] = {}
    dsn_keys: dict[str, set[str]] = {}
    #: what an earlier REPRO/ALTER of the step wrote each target from: a later
    #: command reading it (``INFILE(T)`` after ``OUTFILE(T)``, or ``ALTER``)
    #: is fed by those sources too
    written: dict[tuple[str, str], set[str]] = {}
    counts: dict[str, int] = {}
    for kind_tag, srcs, tgts in idcams_transfer_pairs(step):
        counts[kind_tag] = counts.get(kind_tag, 0) + 1
        key = f"#{kind_tag}{counts[kind_tag]}"
        _apply_transfer_pair(
            key, srcs, tgts, dd_sources, dsn_sources, dsn_keys, written
        )
    for kind, name in _unknown_repro_targets(step):
        (dd_sources if kind == "dd" else dsn_sources).pop(name, None)
    return (
        {k: sorted(v) for k, v in dd_sources.items()},
        {k: sorted(v) for k, v in dsn_sources.items()},
        {k: sorted(v) for k, v in dsn_keys.items()},
    )


def _unknown_repro_targets(step: Any) -> set[tuple[str, str]]:
    """Targets of an IDCAMS *step* whose sources are unknown: what another
    command writes (``PRINT ... OUTFILE``), and what a REPRO or ALTER writes
    from one of those (``PRINT C->T`` then ``REPRO T->B``: C may feed B)."""
    from .program_profiles.idcams import idcams_other_targets, idcams_transfer_pairs

    unknown = set(idcams_other_targets(step))
    pairs = [(srcs, tgts) for _, srcs, tgts in idcams_transfer_pairs(step)]
    grew = True
    while grew:
        grew = False
        for srcs, tgts in pairs:
            if any(src in unknown for src in srcs) and not set(tgts) <= unknown:
                unknown |= set(tgts)
                grew = True
    return unknown


def _db2_unload_sources(step: Any) -> dict[str, list[str]]:
    """A DB2 unload's output DD -> ``#TABLE:name`` keys of the tables
    unloaded into it (``DSNUTILB UNLOAD``, a ``DSNTIAUL`` SELECT)."""
    from .db2_tables import db2_step_tables

    sources: dict[str, set[str]] = {}
    for use in db2_step_tables(step):
        if use.access == "read" and use.dd:
            sources.setdefault(use.dd, set()).add(f"#TABLE:{use.table}")
    return {dd: sorted(keys) for dd, keys in sources.items()}
