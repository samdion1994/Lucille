"""Names that resolve to the system rather than to a file in the repository.

The lists follow the LandParty backend: ``relationship_enums.py`` for the
interface routines a program CALLs, ``config/system_programs.yaml`` for the
utilities a job step runs.
"""

from __future__ import annotations

_IMS = "CBLTDLI AIBTDLI CEETDLI PLITDLI ASMTDLI PASTDLI CTDLI DFSPC010 DFSPC020"
_CICS = "DFHEI1 DFHEI0 DFHECI DFHPC DFHPCP DFHMIRS"
_MQ = """
    CSQBCALL CSQCCALL CSQICALL MQCONN MQCONNX MQDISC MQOPEN MQCLOSE MQGET MQPUT
    MQPUT1 MQINQ MQSET MQBEGIN MQCMIT MQBACK MQSTAT MQSUB MQSUBRQ MQCB MQCTL
    MQCRTMH MQDLTMH MQSETMP MQINQMP MQDLTMP MQBUFMH MQMHBUF
"""
_DB2 = "DSNHLI DSNALI DSNELI DSNTIAR"

#: CALL targets that are an interface to a subsystem, with that subsystem.
SYSTEM_CALLS: dict[str, str] = {
    name: system
    for system, names in (("IMS", _IMS), ("CICS", _CICS), ("MQ", _MQ), ("DB2", _DB2))
    for name in names.split()
}

#: Programs a job step runs that IBM or a vendor ships.
SYSTEM_PROGRAMS = frozenset(
    """
    IEFBR14 IEBGENER IEBCOPY IEBUPDTE IEBCOMPR IEBPTPCH IEBISAM IEBDG IEBIMAGE
    IEBEDIT SORT SYNCSORT DFSORT ICETOOL ICEMAN IDCAMS AMS IGYCRCTL IGYWCL IGYWC
    IGYWCLG IGYCSQL IKJEFT01 IKJEFT1A IKJEFT1B IEWL HEWL IEWBLINK HEWLKED ASMA90
    ASMLANGX IBMZPLI IBMZPLG DFSRRC00 DFSMPR DSNUTILB DSNTEP2 DSNTEP4 DSNTIAD
    DSNHPC IEFACTRT IFASMFDP IFASMFDL GIMSMP SMPAPP IEBUPDAT IEWBIND CEEMOUT
    CEESTART SDSF ISFAFD ISPSTART ISRSUPC ISRSUPP CA7MSGA CA7SCH CTMAPPL CTMSUB
    CSQUTIL CSQUCVX ADRDSSU ADRPGM CBLTDLI DFSMDA DFSPRP
    IRXJCL IRXEXEC BPXBATCH BPXBATSL BPXBATA2 IGGCSI00
    """.split()
)

#: TSO/E external functions and the host-environment packages a REXX exec
#: calls (``CALL OUTTRAP``, ``SYSDSN(...)``, ``ISFCALLS('ON')``).
REXX_SYSTEM_ROUTINES = frozenset(
    """
    GETMSG LISTDSI MSG MVSVAR OUTTRAP PROMPT SETLANG STORAGE SYSCPUS SYSDSN
    SYSVAR TRAPMSG ISFCALLS SYSCALLS BPXWDYN BPXWUNIX RXSOCKET DSNREXX
    """.split()
)

#: The DB2 catalog schemas: their tables are the system's, never a DDL's.
DB2_CATALOG_SCHEMAS = frozenset({"SYSIBM", "SYSCAT", "SYSSTAT", "SYSTOOLS"})

#: Entry names the IMS and Language Environment conventions give many
#: programs at once (``ENTRY 'DLITCBL'``): never a name of one program.
STANDARD_ENTRIES = frozenset({"DLITCBL", "DLITPLI", "DLITASM", "CEESTART", "PLISTART"})

#: Copybooks the DB2 precompiler supplies (EXEC SQL INCLUDE SQLCA).
PRECOMPILER_COPYBOOKS = frozenset({"SQLCA", "SQLDA"})


#: Name prefixes IBM reserves for its products, with the subsystem: a program
#: the repository does not define and that carries one is IBM's (DFHCSDUP,
#: DFHSIP, EYU9XDUT, DSNTIAUL, DFSURGU0, CSQUTIL, IEBGENER, ...).
SYSTEM_PREFIXES: tuple[tuple[str, str], ...] = (
    *((p, "CICS") for p in ("DFH", "EYU")),
    ("DSN", "DB2"),
    ("DFS", "IMS"),
    ("CSQ", "MQ"),
    ("CMQ", "MQ"),
    *(
        (p, "UTILITY")
        for p in """
        IEB IEH IEF IDC IKJ IGY IEW IRX BPX ASMA CEE EQA IGG HEW IKF
        """.split()
    ),
)

#: Vendor programs a job step runs that no prefix covers: z/OS FTP and the
#: Workload Simulator (WSim).
SYSTEM_NAMED = frozenset(
    {"FTP", "ITPENTER", "ITPLL", "ITPSTL", "ITPCOMP", "ITPCMP", "ITPLSGEN"}
)


def system_prefix(program: str) -> tuple[str, str] | None:
    """The reserved prefix *program* carries and its subsystem, or None."""
    for prefix, system in SYSTEM_PREFIXES:
        if program.startswith(prefix):
            return prefix, system
    return None


def listed_system_type(program: str) -> str | None:
    """The subsystem of *program* when the lists name it, else None."""
    if program in SYSTEM_CALLS:
        return SYSTEM_CALLS[program]
    if program in SYSTEM_PROGRAMS or program in SYSTEM_NAMED:
        return "UTILITY"
    return None


def system_type(program: str) -> str | None:
    """The subsystem *program* belongs to (``IMS``, ``CICS``, ``MQ``, ``DB2``,
    ``UTILITY``), or None for an application program. Callers ask only for a
    name the repository does not define, so a reserved prefix decides when
    no list names it."""
    if listed := listed_system_type(program):
        return listed
    found = system_prefix(program)
    return found[1] if found else None


def copybook_system_type(name: str) -> str | None:
    """The product that ships copybook *name* (``DB2`` for SQLCA, ``CICS`` for
    DFHAID, ``MQ`` for CMQV), or None for an application copybook. Callers
    ask only for a name no scanned copybook has."""
    if name in PRECOMPILER_COPYBOOKS:
        return "DB2"
    found = system_prefix(name)
    return found[1] if found else None


def proc_system_type(name: str) -> str | None:
    """The product that ships cataloged PROC *name* (``CICS`` for DFHLS2WS),
    or None. Callers ask only for a name no scanned PROC member has."""
    found = system_prefix(name)
    return found[1] if found else None


def table_system_type(table: str) -> str | None:
    """``DB2`` for a DB2 catalog table (``SYSIBM.SYSDUMMY1``), else None."""
    schema, dot, _ = table.partition(".")
    return "DB2" if dot and schema in DB2_CATALOG_SCHEMAS else None
