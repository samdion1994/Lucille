"""Routing block and language detection for ``lu init`` without COBOL programs."""

from __future__ import annotations

import posixpath
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: What init looked for, said when it finds none of it.
LOOKED_FOR = (
    "COBOL, JCL, PL/I, HLASM and definition members (CSD, BMS, DDL, DBD, "
    "PSB) by suffix, and members without one by their content"
)

_INVENTORY_ORDER: tuple[tuple[str, str, str], ...] = (
    ("jcl", "JCL", "member"),
    ("pl1", "PL/I", "program"),
    ("asm", "HLASM", "program"),
    ("defs", "definitions", "member"),
    ("cobol", "COBOL without a suffix", "member"),
)


@dataclass(frozen=True)
class Found:
    """The mainframe sources ``lu init`` found where there is no COBOL program."""

    #: Language (``jcl``, ``pl1``, ``asm``, ``defs``, ``cobol``) -> relative,
    #: ``/``-separated, sorted member paths (``Source.rel``).
    members: Mapping[str, list[str]]
    #: Relative folders of HLASM macro/COPY members (``asm`` kind ``copybook``).
    maclibs: list[str]

    def __bool__(self) -> bool:
        return any(self.members.values())


def found_languages(root: str) -> Found:
    """Discover non-COBOL (or extensionless COBOL) mainframe sources under *root*."""
    # Local import: lucille.scan.api pulls in the scanner eagerly, while
    # ask.py is imported on every ``lu ask --hook`` prompt.
    from lucille.scan.api import discover

    by_lang: dict[str, list[str]] = {}
    maclibs: set[str] = set()
    for src in discover(Path(root)):
        if src.language in ("jcl", "defs"):
            by_lang.setdefault(src.language, []).append(src.rel)
        elif src.language in ("pl1", "cobol") and src.kind == "program":
            by_lang.setdefault(src.language, []).append(src.rel)
        elif src.language == "asm":
            if src.kind == "program":
                by_lang.setdefault("asm", []).append(src.rel)
            elif src.kind == "copybook":
                maclibs.add(posixpath.dirname(src.rel) or ".")
    members = {lang: sorted(paths) for lang, paths in by_lang.items()}
    return Found(members=members, maclibs=sorted(maclibs))


def _member_dirs(members: list[str]) -> list[str]:
    return sorted({posixpath.dirname(rel) or "." for rel in members})


def _prose_dirs(members: list[str]) -> str:
    return ", ".join(f"`{d}/`" for d in _member_dirs(members))


def _sample_member(members: list[str], placeholder: str) -> str:
    dir0 = _member_dirs(members)[0]
    first = next(m for m in sorted(members) if (posixpath.dirname(m) or ".") == dir0)
    suffix = Path(first).suffix
    return shlex.quote(f"{dir0}/{placeholder}{suffix}")


def _inventory(found: Found) -> str:
    items: list[str] = []
    for key, label, noun in _INVENTORY_ORDER:
        count = len(found.members.get(key, ()))
        if count:
            unit = noun if count == 1 else f"{noun}s"
            items.append(f"{label} ({count} {unit})")
    if len(items) <= 1:
        return items[0] if items else ""
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _jcl_section(members: list[str], jcl_lines: str, proc_bases: list[str]) -> str:
    dirs = " ".join(shlex.quote(f"{d}/") for d in _member_dirs(members))
    proc = "".join(f" --proc-path {shlex.quote(b)}" for b in proc_bases)
    return (
        f"{jcl_lines}"
        "```\n"
        "  Is a job or PROC valid?\n"
        f"      lu jcl lint {dirs}{proc}\n"
        "```\n\n"
    )


def _pl1_section(members: list[str]) -> str:
    return (
        f"PL/I ({_prose_dirs(members)}):\n\n"
        "```\n"
        "  Which procedures, includes and calls does a program have?\n"
        f"      lu pl1 deps {_sample_member(members, 'PROGRAM')} --json\n"
        "```\n\n"
    )


def _asm_section(members: list[str], maclibs: list[str]) -> str:
    macro = f" --macro-path {shlex.quote(maclibs[0])}" if maclibs else ""
    return (
        f"HLASM ({_prose_dirs(members)}):\n\n"
        "```\n"
        "  Which macros, COPY members and calls does a program use?\n"
        f"      lu asm deps {_sample_member(members, 'PROGRAM')}{macro} --json\n"
        "```\n\n"
    )


def _defs_section(members: list[str]) -> str:
    return (
        f"Definitions (CSD, BMS, DDL, DBD, PSB) in {_prose_dirs(members)}:\n\n"
        "```\n"
        "  What does a member define (transactions, files, maps, tables, segments)?\n"
        f"      lu defs {_sample_member(members, 'MEMBER')} --json   "
        "(--link reads several together)\n"
        "```\n\n"
    )


def _cobol_section(members: list[str]) -> str:
    return (
        f"{len(members)} COBOL member(s) without a suffix ({_prose_dirs(members)}): "
        "`lu scan` reads them; `lu cobol` reads programs by suffix "
        "(.cbl, .cob, .cobol).\n\n"
    )


def languages_block(
    found: Found, jcl_lines: str, proc_bases: list[str] | None = None
) -> str:
    """The routing block body (no markers) for a checkout with *found*;
    *jcl_lines* is ``ask._jcl_lines(checkout)`` (empty without jobs)."""
    jcl = found.members.get("jcl") or []
    pl1 = found.members.get("pl1") or []
    asm = found.members.get("asm") or []
    defs = found.members.get("defs") or []
    cobol = found.members.get("cobol") or []

    ask_sentence = (
        ' `lu ask "QUESTION"` runs the command a plain question about a dataset needs.'
        if jcl or defs
        else ""
    )
    parts: list[str] = [
        "## Mainframe analysis: run lu first\n\n"
        f"This checkout has {_inventory(found)}, and no COBOL programs. "
        "Answer questions about them with `lu` before reading source by hand: "
        "the parsers resolve what the source names and cite file:line evidence. "
        "Read the source to check that evidence, not to redo the analysis."
        f"{ask_sentence}\n\n",
        "The whole checkout, every language together:\n\n"
        "```\n"
        "  What do the jobs, programs, datasets and tables connect to?\n"
        "      lu scan .                     (writes .lucille/lucille-connections.db)\n"
        "      lu entry-points --repo .\n"
        "      lu call-tree NAME --repo .    (a job, TRANSID or program)\n"
        "```\n\n",
    ]
    if jcl:
        parts.append(_jcl_section(jcl, jcl_lines, proc_bases or []))
    if pl1:
        parts.append(_pl1_section(pl1))
    if asm:
        parts.append(_asm_section(asm, found.maclibs))
    if defs:
        parts.append(_defs_section(defs))
    if cobol:
        parts.append(_cobol_section(cobol))

    edits = (
        " After editing a JCL member, `lu cobol check edits` lists the "
        "references the edit broke."
        if jcl
        else ""
    )
    parts.append(f"`lu <language> <command> --help` gives every flag.{edits}\n")
    return "".join(parts)
