"""Regression: EXEC CICS / EXEC SQL blocks keep their full command text.

A realistic CICS/DB2 program run through the public API. Before the fix the
operand field of an EXEC statement stopped at the first blank, so every
dependency below came back as a bare ``EXEC CICS`` / ``EXEC SQL`` with the
verb, statement type and SQL text lost -- which is exactly what the LegacyLens
backend reads as the dependency's operation and ``sql_text``.
"""

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType


def _cont(record: str) -> str:
    """Flag *record* as continued (non-blank in column 72)."""
    return record.ljust(71) + "X"


CICS_DB2_PROGRAM = "\n".join(
    [
        "ORDERPGM CSECT",
        "         USING *,R12",
        _cont("LINKIT   EXEC CICS LINK PROGRAM('PRICEPGM')"),
        _cont("               COMMAREA(CA)"),
        "               LENGTH(100)",
        "         EXEC SQL SELECT ORDER_ID INTO :OID FROM ORDERS",
        "         exec sql update orders set note = 'A  B' where id = :oid",
        "         EXEC DLI GU USING PCB(1)",
        "         EXEC CICS RETURN",
        "         MVC   OUT,IN       comment after an ordinary statement",
        "         CALL  'AUDITLOG',(OID),VL",
        "         END   ORDERPGM",
    ]
)


@pytest.mark.integration
class TestExecBlocksEndToEnd:
    @pytest.fixture(scope="class")
    def deps(self):
        result = parse_hlasm(CICS_DB2_PROGRAM, filename="ORDERPGM.ASM")
        assert result.success, result.errors
        return result.ast.get_dependencies()

    def test_dependency_order_and_commands(self, deps):
        assert [(d.dep_type, d.command, d.location.line) for d in deps] == [
            (DependencyType.CICS, "EXEC CICS LINK", 3),
            # The program LINK passes control to (#48).
            (DependencyType.SUBPROGRAM_CALL, "EXEC CICS LINK", 3),
            (DependencyType.DB2_SQL, "EXEC SQL SELECT", 6),
            (DependencyType.DB2_SQL, "EXEC SQL UPDATE", 7),
            (DependencyType.IMS, "EXEC DLI GU", 8),
            (DependencyType.CICS, "EXEC CICS RETURN", 9),
            (DependencyType.SUBPROGRAM_CALL, "CALL", 11),
        ]

    def test_continued_cics_keeps_every_record(self, deps):
        assert deps[0].raw_operands == (
            "CICS LINK PROGRAM('PRICEPGM') COMMAREA(CA) LENGTH(100)"
        )

    def test_sql_text_is_whole_statement(self, deps):
        assert deps[2].raw_operands == "SQL SELECT ORDER_ID INTO :OID FROM ORDERS"
        # Blanks inside a quoted literal survive verbatim.
        assert deps[3].raw_operands == (
            "sql update orders set note = 'A  B' where id = :oid"
        )

    def test_exec_dli_is_an_ims_dependency(self, deps):
        dli = [d for d in deps if d.command.startswith("EXEC DLI")]
        assert [(d.dep_type, d.target) for d in dli] == [(DependencyType.IMS, "DLI")]

    def test_ordinary_statement_still_splits_comment(self):
        result = parse_hlasm(CICS_DB2_PROGRAM)
        mvc = [s for s in result.ast.children if getattr(s, "opcode", "") == "MVC"]
        assert mvc[0].operands == "OUT,IN"

    def test_label_on_exec_is_kept(self):
        result = parse_hlasm(CICS_DB2_PROGRAM)
        execs = result.ast.find_all_by_type("MACRO_STATEMENT")
        assert execs[0].label == "LINKIT"

    def test_to_dict_carries_full_command(self, deps):
        # The shape the backend adapter reads: ``command`` becomes the
        # operation / statement_type, ``raw_operands`` the sql_text.
        d = deps[2].to_dict()
        assert d["command"] == "EXEC SQL SELECT"
        assert d["raw_operands"].startswith("SQL SELECT ORDER_ID")
