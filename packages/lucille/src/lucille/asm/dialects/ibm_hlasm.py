"""IBM HLASM dialect constants and configuration.

Defines IBM HLASM-specific opcodes, macro names, z/OS conventions, and
known entry points for external services (MQ, IMS, CICS, Db2).
"""

# MQI (Message Queue Interface) call entry points: every verb of the MQI,
# including MQSTAT and the message-handle / message-property calls.
IBM_MQI_CALLS: frozenset[str] = frozenset(
    {
        "MQCONN",
        "MQCONNX",
        "MQDISC",
        "MQOPEN",
        "MQCLOSE",
        "MQPUT",
        "MQPUT1",
        "MQGET",
        "MQINQ",
        "MQSET",
        "MQBEGIN",
        "MQCMIT",
        "MQBACK",
        "MQSUB",
        "MQSUBRQ",
        "MQCB",
        "MQCTL",
        "MQSTAT",
        "MQCRTMH",
        "MQDLTMH",
        "MQSETMP",
        "MQINQMP",
        "MQDLTMP",
        "MQBUFMH",
        "MQMHBUF",
    }
)

# IMS DL/I entry points: the language interfaces, the language-independent
# AIB interface (AIBTDLI) and the ODBA interface (AERTDLI).
IBM_IMS_ENTRY_POINTS: frozenset[str] = frozenset(
    {
        "CBLTDLI",
        "ASMTDLI",
        "PLITDLI",
        "CEETDLI",
        "CTDLI",
        "AIBTDLI",
        "AERTDLI",
    }
)

# Dynamic program-load macros that transfer control to a named module.
# Like CALL, these take an entry-point name that may be supplied literally
# (``EP=NAME``) or via the address of a storage field holding the name
# (``EPLOC=FIELD``), making the called program name "live in a variable".
HLASM_DYNAMIC_CALL_MACROS: frozenset[str] = frozenset(
    {
        "LINK",
        "LOAD",
        "XCTL",
        "ATTACH",
        # Extended forms: same EP=/EPLOC= operands.
        "LINKX",
        "XCTLX",
        "ATTACHX",
    }
)

# CICS keyword that begins CICS command blocks
CICS_KEYWORD: str = "CICS"

# Db2 keyword that begins SQL blocks
DB2_KEYWORD: str = "SQL"

# IMS keyword that begins command-level DL/I blocks (EXEC DLI GU ...)
DLI_KEYWORD: str = "DLI"

# HLASM assembler directives
HLASM_ASSEMBLER_DIRECTIVES: frozenset[str] = frozenset(
    {
        "CSECT",
        "DSECT",
        "RSECT",
        "COM",
        "LOCTR",
        "DXD",
        "USING",
        "DROP",
        "EQU",
        "ORG",
        "DC",
        "DS",
        "COPY",
        "MACRO",
        "MEND",
        "MEXIT",
        "START",
        "END",
        "ENTRY",
        "EXTRN",
        "WXTRN",
        "TITLE",
        "SPACE",
        "EJECT",
        "PRINT",
        "AMODE",
        "RMODE",
        "LTORG",
        "CNOP",
        "PUSH",
        "POP",
        "REPRO",
    }
)

# Common branch mnemonics (subset — used for linkage detection)
HLASM_BRANCH_MNEMONICS: frozenset[str] = frozenset(
    {
        "B",
        "BC",
        "BCR",
        "BALR",
        "BASR",
        "BAL",
        "BAS",
        "BR",
        "BEQ",
        "BNE",
        "BLT",
        "BLE",
        "BGT",
        "BGE",
        "BNZ",
        "BZ",
        "BP",
        "BM",
        "BO",
        "BNO",
    }
)

# Conditional-assembly instructions: they steer macro expansion and are never
# macro calls themselves.
HLASM_CONDITIONAL_ASSEMBLY_OPS: frozenset[str] = frozenset(
    {
        "AIF",
        "AIFB",
        "AGO",
        "AGOB",
        "ANOP",
        "ACTR",
        "AREAD",
        "AINSERT",
        "AEJECT",
        "ASPACE",
        "GBLA",
        "GBLB",
        "GBLC",
        "LCLA",
        "LCLB",
        "LCLC",
        "SETA",
        "SETB",
        "SETC",
        "SETAF",
        "SETCF",
        "MNOTE",
        "MHELP",
        "OPSYN",
    }
)

# Members the Db2 precompiler supplies itself: ``EXEC SQL INCLUDE SQLCA`` /
# ``SQLDA`` names no library member.
IBM_SQL_PRECOMPILER_INCLUDES: frozenset[str] = frozenset({"SQLCA", "SQLDA"})

# IBM-supplied macros (z/OS MVS, DFSMS, VSAM, CICS, Language Environment)
# that a site normally does not ship with its own source. When the macro
# library does not hold one, its call is recorded as a "system" macro and
# left as written instead of being expanded.
IBM_SYSTEM_MACROS: frozenset[str] = frozenset(
    {
        # MVS supervisor services
        "ABEND",
        "ATTACH",
        "ATTACHX",
        "CALL",
        "CHAP",
        "DELETE",
        "DEQ",
        "DETACH",
        "DOM",
        "ENQ",
        "ESPIE",
        "ESTAE",
        "ESTAEX",
        "EXTRACT",
        "FREEMAIN",
        "GETMAIN",
        "IDENTIFY",
        "LINK",
        "LINKX",
        "LOAD",
        "MODESET",
        "POST",
        "RESERVE",
        "RETURN",
        "SAVE",
        "SETRP",
        "SNAP",
        "SPIE",
        "STIMER",
        "STORAGE",
        "SYNCH",
        "SYNCHX",
        "TIME",
        "WAIT",
        "WTL",
        "WTO",
        "WTOR",
        "XCTL",
        "XCTLX",
        "YREGS",
        "ASMDREG",
        "CVT",
        "IHAPSA",
        "IHASDWA",
        "IKJTCB",
        # Data management (QSAM/BSAM/BPAM)
        "BLDL",
        "CHECK",
        "CLOSE",
        "DCB",
        "DCBD",
        "DCBE",
        "DEVTYPE",
        "FIND",
        "FREEBUF",
        "FREEPOOL",
        "GET",
        "GETBUF",
        "GETPOOL",
        "NOTE",
        "OPEN",
        "POINT",
        "PUT",
        "RDJFCB",
        "READ",
        "STOW",
        "TCLOSE",
        "TRKCALC",
        "WRITE",
        # VSAM
        "ACB",
        "ENDREQ",
        "ERASE",
        "EXLST",
        "GENCB",
        "MODCB",
        "RPL",
        "SHOWCB",
        "TESTCB",
        # CICS translator / LE
        "DFHEIENT",
        "DFHEIRET",
        "DFHEISTG",
        "DFHEIEND",
        "CEEENTRY",
        "CEETERM",
        "CEEPPA",
        "CEEDSA",
        "CEECAA",
    }
)

__all__ = [
    "HLASM_CONDITIONAL_ASSEMBLY_OPS",
    "IBM_SQL_PRECOMPILER_INCLUDES",
    "IBM_SYSTEM_MACROS",
    "IBM_MQI_CALLS",
    "IBM_IMS_ENTRY_POINTS",
    "HLASM_DYNAMIC_CALL_MACROS",
    "CICS_KEYWORD",
    "DB2_KEYWORD",
    "DLI_KEYWORD",
    "HLASM_ASSEMBLER_DIRECTIVES",
    "HLASM_BRANCH_MNEMONICS",
]
