"""Definitions that sit beside the code: CICS CSD and BMS maps, DB2 DDL, IMS DBD, PSB, ACBGEN and MFS.

None of these are COBOL (or PL/I, or assembler), but an application cannot be
understood without them: the CSD ties a transaction id to its program and a CICS file to its
dataset, BMS maps are the screens, DDL gives a table its columns and keys,
DBD / PSB give an IMS database its segments and a program its access, MFS
formats and messages are the IMS screens and how they become messages, and
ACBGEN control statements say which of them are built into the ACB library.
``link_ims`` checks PSBs, DBDs and ACBGEN statements against each other.

    from lucille.defs import detect_definition_kind, parse_definitions

    kind = detect_definition_kind(text)  # "CSD" | "BMS" | "DDL" | "DBD" | "PSB" | "ACB" | "MFS" | None
    report = parse_definitions(text, kind)     # the matching *Definitions object
    report.to_dict()

Every parser is fault tolerant: what it cannot read goes to ``warnings`` (with
a line number) and statements it does not model are counted, never guessed.

The package stands alone beside ``lucille.jcl``, ``lucille.pl1`` and ``lucille.asm``:
it imports nothing from them, only ``lucille.core``. Other packages reach it
through ``lucille.defs`` or ``lucille.defs.api`` (``.importlinter``). It was
``lucille.cobol.definitions`` until it moved out of the COBOL package.
"""

from __future__ import annotations

import re
from typing import Literal

from lucille import __version__  # one version for the whole package

from .bms import DEFAULT_SIZE, BmsDefinitions, BmsField, BmsMap, BmsMapset, parse_bms
from .csd import CsdDefinitions, CsdResource, _resource_type, parse_csd
from .ddl import SYSTEM_DEFAULT, DdlColumn, DdlDefinitions, DdlTable, parse_ddl
from .ims import (
    AcbDefinitions,
    AcbStatement,
    DbdDefinitions,
    ImsDatabase,
    ImsDataset,
    ImsField,
    ImsFinding,
    ImsLinks,
    ImsSegment,
    ProgramCommunicationBlock,
    ProgramSpecificationBlock,
    PsbDefinitions,
    SensitiveField,
    SensitiveSegment,
    VirtualField,
    link_ims,
    parse_acb,
    parse_dbd,
    parse_psb,
)
from .ims_gen import (
    ImsApplicationDefinition,
    ImsTransactionDefinition,
    looks_like_ims_system_definition,
    parse_ims_applications,
    parse_ims_transactions,
)
from .mfs import MfsDefinitions, MfsField, MfsFormat, MfsMessage, MfsPage, parse_mfs
from .mfs_messages import (
    MfsDeviceField,
    MfsDeviceFormat,
    MfsMessageDefinitions,
    MfsMessageField,
    MfsMessageLayout,
    MfsSegment,
    parse_mfs_messages,
)

DefinitionKind = Literal["CSD", "BMS", "DDL", "DBD", "PSB", "ACB", "MFS"]
Definitions = (
    CsdDefinitions
    | BmsDefinitions
    | DdlDefinitions
    | DbdDefinitions
    | PsbDefinitions
    | AcbDefinitions
    | MfsDefinitions
)

#: Every kind, in the order ``detect_definition_kind`` tries them.
DEFINITION_KINDS: tuple[DefinitionKind, ...] = (
    "BMS",
    "MFS",
    "PSB",
    "DBD",
    "ACB",
    "CSD",
    "DDL",
)

_BMS = re.compile(r"^(?!\*|\.\*)\S*[ \t]+DFHMSD[ \t]", re.MULTILINE)
#: An MFS format or message: ``name FMT`` or ``name MSG TYPE=``.
#: Requires an assembler label (so SQL ``-- FMT``, macro comments ``.* FMT``
#: and COBOL ``01 FMT`` do not match).
_MFS = re.compile(
    r"^[A-Za-z@#$][A-Za-z0-9@#$]{0,7}[ \t]+(?:FMT(?:[ \t\r]|$)|MSG[ \t]+TYPE=)",
    re.MULTILINE,
)
_PSB = re.compile(r"^(?!\*|\.\*)\S*[ \t]+PSBGEN\b", re.MULTILINE)
#: A DBD statement (its NAME= may be on a continuation record).
_DBD = re.compile(r"^(?!\*|\.\*)\S*[ \t]+DBD[ \t]+[A-Z]+=", re.MULTILINE)
#: A GSAM DBD, which has no SEGM statement.
_GSAM_DBD = re.compile(
    r"^(?!\*|\.\*)\S*[ \t]+DBD[ \t]+\S*ACCESS=\(?GSAM\b", re.MULTILINE
)
#: An ACBGEN control statement (column 1 or later): BUILD / DELETE PSB= or DBD=.
_ACB = re.compile(r"^[ \t]*(?:BUILD|DELETE)[ \t]+(?:PSB|DBD)=", re.MULTILINE)
_SEGM = re.compile(r"^(?!\*|\.\*)\S*[ \t]+SEGM[ \t]", re.MULTILINE)
#: DFHCSDUP ``DEFINE type(`` or ``USERDEFINE type(``: the full word in any case
#: (``Define Transaction(``, as CICS GenApp writes it), the ``DEF`` abbreviation
#: in upper case only. The type must be a CSD resource type, so IDCAMS
#: ``DEFINE GDG(`` and Python ``def program(`` are not CSD.
_CSD_DEFINE = re.compile(
    r"^[ \t]*(?:DEF|(?i:(?:user)?define))[ \t]+([A-Za-z0-9]+)[ \t]*\(", re.MULTILINE
)
_CSD_MACRO = re.compile(
    r"^(?!\*|\.\*)\S*[ \t]+DFH(?:PCT|PPT|FCT)[ \t]+TYPE=", re.MULTILINE
)
#: A JCL statement (``//name JOB|EXEC|DD|PROC``): a job, even one whose in-stream
#: data holds DEFINE or CREATE statements, is not a definition member.
_JCL = re.compile(r"^//\S*[ \t]+(?:JOB|EXEC|DD|PROC)\b", re.MULTILINE)
_DDL = re.compile(
    r"^[ \t]*CREATE[ \t]+(?:OR[ \t]+REPLACE[ \t]+)?"
    r"(?:UNIQUE[ \t]+(?:WHERE[ \t]+NOT[ \t]+NULL[ \t]+)?|"
    r"GLOBAL[ \t]+TEMPORARY[ \t]+|AUXILIARY[ \t]+|LOB[ \t]+|PUBLIC[ \t]+)?"
    r"(?:TABLE|INDEX|VIEW|ALIAS|SYNONYM|TABLESPACE)\b",
    re.MULTILINE | re.IGNORECASE,
)
_COBOL = re.compile(
    r"\b(?:IDENTIFICATION|ID)\s+DIVISION\b|\bEXEC\s+SQL\b", re.IGNORECASE
)


def _is_gsam_dbd(sample: str) -> bool:
    """True when a DBD statement of *sample* (continuations joined) says ACCESS=GSAM."""
    from ._asm import first_name, read_statements

    return any(
        stmt.operation == "DBD" and first_name(stmt.keyword("ACCESS")) == "GSAM"
        for stmt in read_statements(sample)
    )


def detect_definition_kind(source: str) -> DefinitionKind | None:
    """Which definition *source* holds, from its content; None when it is none of them.

    A COBOL program (an IDENTIFICATION DIVISION or EXEC SQL) is never DDL,
    even when it embeds ``CREATE TABLE``, and a JCL job (records starting
    ``//``) is none of them, even when its in-stream data runs IDCAMS
    ``DEFINE``, DFHCSDUP or DSNTEP2 ``CREATE``.
    """
    sample = source[:200_000]
    if _JCL.search(sample):
        return None
    if _BMS.search(sample):
        return "BMS"
    if _MFS.search(sample):
        return "MFS"
    if _PSB.search(sample):
        return "PSB"
    if _DBD.search(sample) and (_SEGM.search(sample) or _is_gsam_dbd(sample)):
        return "DBD"
    if _GSAM_DBD.search(sample):
        return "DBD"
    if _ACB.search(sample):
        return "ACB"
    if _CSD_MACRO.search(sample) or any(
        _resource_type(m.group(1).upper()) for m in _CSD_DEFINE.finditer(sample)
    ):
        return "CSD"
    if _DDL.search(sample) and not _COBOL.search(sample):
        return "DDL"
    return None


def parse_definitions(
    source: str, kind: DefinitionKind | None = None
) -> Definitions | None:
    """Parse *source* as *kind* (detected when omitted); None when no kind applies."""
    resolved = kind or detect_definition_kind(source)
    if resolved == "BMS":
        return parse_bms(source)
    if resolved == "PSB":
        return parse_psb(source)
    if resolved == "DBD":
        return parse_dbd(source)
    if resolved == "ACB":
        return parse_acb(source)
    if resolved == "MFS":
        return parse_mfs(source)
    if resolved == "CSD":
        return parse_csd(source)
    if resolved == "DDL":
        return parse_ddl(source)
    return None


__all__ = [
    "DEFAULT_SIZE",
    "DEFINITION_KINDS",
    "__version__",
    "SYSTEM_DEFAULT",
    "AcbDefinitions",
    "AcbStatement",
    "BmsDefinitions",
    "BmsField",
    "BmsMap",
    "BmsMapset",
    "CsdDefinitions",
    "CsdResource",
    "DbdDefinitions",
    "DdlColumn",
    "DdlDefinitions",
    "DdlTable",
    "DefinitionKind",
    "Definitions",
    "ImsDatabase",
    "ImsDataset",
    "ImsField",
    "ImsFinding",
    "ImsLinks",
    "ImsSegment",
    "ImsApplicationDefinition",
    "ImsTransactionDefinition",
    "MfsDefinitions",
    "MfsDeviceField",
    "MfsDeviceFormat",
    "MfsField",
    "MfsFormat",
    "MfsMessage",
    "MfsMessageDefinitions",
    "MfsMessageField",
    "MfsMessageLayout",
    "MfsPage",
    "MfsSegment",
    "ProgramCommunicationBlock",
    "ProgramSpecificationBlock",
    "PsbDefinitions",
    "SensitiveField",
    "SensitiveSegment",
    "VirtualField",
    "detect_definition_kind",
    "link_ims",
    "parse_acb",
    "parse_bms",
    "parse_csd",
    "parse_dbd",
    "parse_ddl",
    "parse_definitions",
    "looks_like_ims_system_definition",
    "parse_ims_applications",
    "parse_ims_transactions",
    "parse_mfs",
    "parse_mfs_messages",
    "parse_psb",
]
