"""EXEC CICS LINK/XCTL/LOAD PROGRAM(...) names a called program (#48)."""

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType

SRC = """PGM      CSECT
         EXEC  CICS LINK PROGRAM('SUBP1') COMMAREA(CA)
         EXEC  CICS XCTL PROGRAM(PGMNAME)
         EXEC  CICS LOAD PROGRAM(WORKNAME) SET(R5)
         EXEC  CICS READ FILE('CUSTF') INTO(REC) RIDFLD(K)
PGMNAME  DC    CL8'SUBP2'
WORKNAME DS    CL8
         END
"""


def _deps():
    result = parse_hlasm(SRC)
    assert result.success
    return result.ast.get_dependencies()


def test_link_and_xctl_programs_are_subprogram_calls():
    calls = [d for d in _deps() if d.dep_type is DependencyType.SUBPROGRAM_CALL]
    assert [(d.target, d.command, d.resolved_from) for d in calls] == [
        ("SUBP1", "EXEC CICS LINK", None),
        ("SUBP2", "EXEC CICS XCTL", "PGMNAME"),
    ]


def test_cics_dependencies_are_kept():
    cics = [d.command for d in _deps() if d.dep_type is DependencyType.CICS]
    assert cics == [
        "EXEC CICS LINK",
        "EXEC CICS XCTL",
        "EXEC CICS LOAD",
        "EXEC CICS READ",
    ]
