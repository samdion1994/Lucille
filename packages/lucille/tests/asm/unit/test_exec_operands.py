"""EXEC CICS / EXEC SQL keep their whole command text as operands.

The blank that ends an ordinary operand field (the rest of the record is a
comment) does not apply to EXEC blocks: their operands are blank-separated
words consumed by the CICS translator or the DB2 precompiler.  Cutting at the
first blank reduced ``EXEC CICS LINK PROGRAM('X')`` to ``CICS`` and lost the
command verb every CICS/DB2 dependency is named by.
"""

from lucille.asm import parse_hlasm, tokenize_hlasm
from lucille.asm.lexer import TokenType
from lucille.asm.models.dependencies import DependencyType


def _deps(source: str):
    result = parse_hlasm(source)
    assert result.success, result.errors
    return result.ast.get_dependencies()


def test_exec_cics_keeps_command_verb():
    deps = _deps(
        "MYPGM    CSECT\n"
        "         EXEC CICS LINK PROGRAM('SUBPGM') COMMAREA(CA)\n"
        "         END   MYPGM\n"
    )
    dep, call = deps
    assert dep.dep_type is DependencyType.CICS
    assert dep.command == "EXEC CICS LINK"
    assert dep.raw_operands == "CICS LINK PROGRAM('SUBPGM') COMMAREA(CA)"
    # The LINKed program is a call of its own (#48).
    assert (call.dep_type, call.target) == (DependencyType.SUBPROGRAM_CALL, "SUBPGM")


def test_exec_sql_keeps_statement_type():
    (dep,) = _deps(
        "MYPGM    CSECT\n"
        "         EXEC SQL SELECT A INTO :B FROM T\n"
        "         END   MYPGM\n"
    )
    assert dep.dep_type is DependencyType.DB2_SQL
    assert dep.command == "EXEC SQL SELECT"


def test_exec_continuation_records_join_with_a_blank():
    first = "         EXEC CICS SEND MAP('M')"
    first = first.ljust(71) + "X"
    source = "MYPGM    CSECT\n" + first + "\n" + "               MAPSET('MS')\n"
    operands = [t for t in tokenize_hlasm(source) if t.type is TokenType.OPERAND]
    assert operands[-1].value == "CICS SEND MAP('M') MAPSET('MS')"
    (dep,) = _deps(source)
    assert dep.command == "EXEC CICS SEND"


def test_ordinary_statement_still_ends_operands_at_first_blank():
    tokens = tokenize_hlasm("         MVC   A,B      copy the field\n")
    operand = [t for t in tokens if t.type is TokenType.OPERAND]
    comment = [t for t in tokens if t.type is TokenType.COMMENT]
    assert operand[0].value == "A,B"
    assert comment[0].value == "copy the field"


def test_exec_word_split_at_column_71_is_rejoined():
    # Records continue column 71 straight into column 16: a word or literal
    # that runs into column 71 carries on in the next record without a blank.
    first = "         EXEC  CICS LINK PROGRAM('PAYROLL') COMMAREA(WS-AREA)     LENGT"
    assert len(first) == 71
    source = "MYPGM    CSECT\n" + first + "X\n" + "               H(100)\n"
    dep, call = _deps(source)
    assert dep.raw_operands == (
        "CICS LINK PROGRAM('PAYROLL') COMMAREA(WS-AREA)     LENGTH(100)"
    )
    assert call.target == "PAYROLL"


def test_exec_verb_split_at_column_71_keeps_command():
    first = "         EXEC  CICS".ljust(67) + "RETU"
    assert len(first) == 71
    source = "MYPGM    CSECT\n" + first + "X\n" + "               RN\n"
    (dep,) = _deps(source)
    assert dep.command == "EXEC CICS RETURN"
    assert dep.raw_operands == "CICS" + " " * 48 + "RETURN"


def test_exec_sql_literal_split_at_column_71_is_rejoined():
    first = "         EXEC  SQL SELECT NAME INTO :NAME FROM CUST WHERE ID = 'ABCDEFG"
    assert len(first) == 71
    source = "MYPGM    CSECT\n" + first + "X\n" + "               HI' AND X = 1\n"
    (dep,) = _deps(source)
    assert dep.raw_operands == (
        "SQL SELECT NAME INTO :NAME FROM CUST WHERE ID = 'ABCDEFGHI' AND X = 1"
    )
