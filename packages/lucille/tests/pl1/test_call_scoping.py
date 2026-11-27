"""CALL targets honour block scoping: a known internal procedure, entry or entry variable is not an external program."""

from lucille.pl1 import parse_pl1

# #220: a procedure name hides a CALL only where the procedure is known.


def _ast(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


def test_sibling_procedure_in_package_does_not_hide_external_call_issue_220():
    src = (
        " PK: PACKAGE;\n"
        "  A: PROC;\n"
        "    CALL UTIL;\n"
        "  END A;\n"
        "  B: PROC;\n"
        "    CALL LOCAL;\n"
        "    UTIL: PROC; END UTIL;\n"
        "    LOCAL: PROC; END LOCAL;\n"
        "  END B;\n"
        " END PK;\n"
    )
    assert _ast(src).dependencies == ["UTIL"]


def test_sibling_procedure_in_main_does_not_hide_external_call_issue_220():
    src = (
        " M: PROC OPTIONS(MAIN);\n"
        "   CALL P1;\n"
        "   CALL P2;\n"
        "   P1: PROC;\n"
        "     CALL HELPER;\n"
        "     HELPER: PROC; END HELPER;\n"
        "   END P1;\n"
        "   P2: PROC;\n"
        "     CALL HELPER;\n"
        "   END P2;\n"
        " END M;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["HELPER"]
    assert [c.location.line for c in ast.calls] == [9]


def test_entry_label_is_known_where_its_procedure_is_issue_220():
    src = (
        " PK: PACKAGE;\n"
        "  A: PROC;\n"
        "    CALL ALT;\n"
        "    CALL DEEP;\n"
        "  END A;\n"
        "  B: PROC;\n"
        "    ALT: ENTRY;\n"
        "    INNER: PROC;\n"
        "      DEEP: ENTRY;\n"
        "    END INNER;\n"
        "  END B;\n"
        " END PK;\n"
    )
    assert _ast(src).dependencies == ["DEEP"]


def test_entry_variable_candidate_hidden_only_where_procedure_is_known_issue_220():
    src = (
        " M: PROC OPTIONS(MAIN);\n"
        "   P1: PROC;\n"
        "     DCL F ENTRY VARIABLE;\n"
        "     F = UTIL;\n"
        "     CALL F;\n"
        "   END P1;\n"
        "   P2: PROC;\n"
        "     DCL G ENTRY VARIABLE;\n"
        "     G = UTIL;\n"
        "     CALL G;\n"
        "     UTIL: PROC; END UTIL;\n"
        "   END P2;\n"
        " END M;\n"
    )
    ast = _ast(src)
    assert [(c.target, c.entry_variable) for c in ast.calls if c.entry_variable] == [
        ("UTIL", "F")
    ]


class TestQualifiedEntryVariables:
    """#21: CALL P->FN / X.Y is an entry variable, not a program."""

    def test_entry_variables(self):
        src = "M: PROC; DCL P PTR; DCL FN ENTRY BASED(P); CALL P->FN(A); CALL X.Y(1, 2); CALL REC.HANDLER; END M;"
        ast = parse_pl1(src).ast
        assert ast.dependencies == []
        got = [
            (c.target, c.arguments, c.is_dynamic, c.raw_statement) for c in ast.calls
        ]
        assert got == [
            ("P->FN", ["A"], True, "CALL P->FN(A)"),
            ("X.Y", ["1", "2"], True, "CALL X.Y(1, 2)"),
            ("REC.HANDLER", [], True, "CALL REC.HANDLER"),
        ]
        assert ast.calls[0].to_dict()["is_entry_variable"] is True


# -- #37: plain-name entry variables ----------------------------------------


def test_entry_variables_are_not_programs_issue_37():
    src = (
        "M: PROC OPTIONS(MAIN);\n"
        " DCL F ENTRY VARIABLE;\n"
        " DCL G ENTRY BASED(PG);\n"
        " DCL H ENTRY VARIABLE INIT(REALH);\n"
        " DCL REALX ENTRY EXTERNAL;\n"
        " F = REALX;\n"
        " CALL F(1);\n"
        " CALL G;\n"
        " CALL H;\n"
        " CALL WORKER(REALX);\n"
        " WORKER: PROC(EP);\n"
        "   DCL EP ENTRY;\n"
        "   CALL EP;\n"
        " END WORKER;\n"
        "END M;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["REALH", "REALX"]
    by_target = {c.target: c for c in ast.calls}
    for name in ("F", "G", "H", "EP"):
        assert by_target[name].is_entry_variable and by_target[name].is_dynamic
    assert by_target["REALX"].entry_variable == "F"
    assert by_target["REALH"].to_dict()["entry_variable"] == "H"


# -- #40: a block-local EXTERNAL declaration shadows an internal procedure --


def test_block_local_external_shadows_internal_procedure_issue_40():
    src = (
        " MAINP: PROC OPTIONS(MAIN);\n"
        "   CALL P;\n"
        "   P: PROC;\n"
        "     CALL WORK;\n"
        "   END P;\n"
        "   A: PROC;\n"
        "     DCL P ENTRY EXTERNAL('REALP');\n"
        "     CALL P;\n"
        "   END A;\n"
        " END MAINP;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["P", "REALP", "WORK"]
    assert [c.location.line for c in ast.calls if c.target == "P"] == [8]


class TestUndeclaredParameterCallIssue48:
    def test_called_parameter_is_entry_variable(self) -> None:
        src = """ M: PROC OPTIONS(MAIN);
   CALL DOIT(Q);
   DOIT: PROC(P);
     CALL P;
   END DOIT;
 END M;
"""
        ast = parse_pl1(src).ast
        assert ast is not None
        assert ast.dependencies == []
        assert [(c.target, c.is_dynamic, c.is_entry_variable) for c in ast.calls] == [
            ("P", True, True)
        ]

    def test_entry_statement_parameter_is_entry_variable(self) -> None:
        src = """ M: PROC OPTIONS(MAIN);
   E2: ENTRY(R);
   CALL R;
   CALL S;
 END M;
"""
        ast = parse_pl1(src).ast
        assert ast is not None
        assert ast.dependencies == ["S"]
        assert [(c.target, c.is_entry_variable) for c in ast.calls] == [
            ("R", True),
            ("S", False),
        ]

    def test_outer_call_of_same_name_is_still_a_dependency(self) -> None:
        src = """ M: PROC OPTIONS(MAIN);
   CALL P;
   DOIT: PROC(P);
     CALL P;
   END DOIT;
 END M;
"""
        ast = parse_pl1(src).ast
        assert ast is not None
        assert ast.dependencies == ["P"]
        assert [c.is_entry_variable for c in ast.calls] == [False, True]
