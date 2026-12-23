"""External-name aliases: EXTERNAL('x') on a DCL and FETCH ... TITLE('x') (#16).

A CALL/FETCH of a local alias reports both names: the statement as written
keeps its local target (and gains ``external_name``), and a resolved twin with
the real program as target (and ``local_name``) follows it.
"""

import pytest

from lucille.pl1 import parse_pl1


def _parse(body: str):
    result = parse_pl1(f"M: PROC OPTIONS(MAIN);\n{body}\nEND M;\n")
    assert result.success, result.errors
    return result.ast


class TestExternalAlias:
    def test_issue_repro_reports_alias_and_real_program(self):
        ast = _parse(" DCL LOCALN ENTRY EXTERNAL('REALPGM');\n CALL LOCALN;")
        assert ast.dependencies == ["LOCALN", "REALPGM"]
        assert ast.call_targets == ["LOCALN", "REALPGM"]

    def test_written_call_and_resolved_twin(self):
        ast = _parse(" DCL LOCALN ENTRY EXTERNAL('REALPGM');\n CALL LOCALN(A, B);")
        written, twin = ast.calls
        assert written.target == "LOCALN"
        assert written.external_name == "REALPGM"
        assert written.local_name is None
        assert twin.target == "REALPGM"
        assert twin.local_name == "LOCALN"
        assert twin.external_name is None
        assert twin.arguments == ["A", "B"]
        assert twin.location == written.location
        assert twin.raw_statement == written.raw_statement

    def test_twin_keeps_nesting(self):
        ast = _parse(" DCL L ENTRY EXT('REAL');\n IF X = 1 THEN DO;\n  CALL L;\n END;")
        written, twin = ast.calls
        assert [n.type for n in twin.nesting] == ["IF", "DO"]
        assert twin.nesting == written.nesting

    def test_external_without_argument_keeps_declared_name(self):
        ast = _parse(" DCL SUBPGM ENTRY EXTERNAL;\n CALL SUBPGM;")
        assert ast.dependencies == ["SUBPGM"]
        assert len(ast.calls) == 1
        assert ast.calls[0].external_name is None

    def test_same_name_is_not_an_alias(self):
        ast = _parse(" DCL SUBPGM ENTRY EXTERNAL('subpgm');\n CALL SUBPGM;")
        assert ast.dependencies == ["SUBPGM"]
        assert len(ast.calls) == 1

    def test_attribute_order_abbreviations_and_descriptors(self):
        ast = _parse(
            " DECLARE A EXT('A#REAL') ENTRY(FIXED BIN(31), CHAR(8))"
            " OPTIONS(ASM),\n   B ENTRY EXTERNAL('B$REAL');\n CALL A; CALL B;"
        )
        assert ast.dependencies == ["A", "A#REAL", "B", "B$REAL"]

    def test_external_data_item_is_not_an_entry_alias(self):
        ast = _parse(" DCL CNT FIXED BIN EXTERNAL('XCNT');\n CALL CNT;")
        assert ast.dependencies == ["CNT"]

    def test_declaration_after_use_still_resolves(self):
        ast = _parse(" CALL LOCALN;\n DCL LOCALN ENTRY EXTERNAL('REALPGM');")
        assert ast.dependencies == ["LOCALN", "REALPGM"]

    def test_factored_declaration_is_resolved(self):
        ast = _parse(" DCL (A, B) ENTRY EXTERNAL('X');\n CALL A;")
        assert ast.dependencies == ["A", "X"]

    def test_quoted_call_is_never_resolved(self):
        ast = _parse(" DCL L ENTRY EXTERNAL('REAL');\n CALL 'L';")
        assert ast.dependencies == ["L"]

    def test_unaliased_output_is_unchanged(self):
        ast = _parse(" CALL SUBPGM;\n FETCH DYNMOD;")
        call = ast.calls[0].to_dict()
        fetch = ast.fetches[0].to_dict()
        for key in ("external_name", "local_name", "title"):
            assert key not in call
            assert key not in fetch

    def test_to_dict_carries_alias_keys(self):
        ast = _parse(" DCL L ENTRY EXTERNAL('REAL');\n CALL L;")
        written, twin = (c.to_dict() for c in ast.calls)
        assert written["external_name"] == "REAL"
        assert twin["target"] == "REAL"
        assert twin["local_name"] == "L"


class TestFetchTitle:
    def test_issue_repro_reports_alias_and_real_program(self):
        ast = _parse(" DCL D ENTRY;\n FETCH D TITLE('DYNPGM');\n CALL D;")
        assert ast.dependencies == ["D", "DYNPGM"]

    def test_fetch_records_title_and_twin(self):
        ast = _parse(" DCL D ENTRY;\n FETCH D TITLE('dynpgm');")
        written, twin = ast.fetches
        assert written.target == "D"
        assert written.title == "DYNPGM"
        assert written.external_name == "DYNPGM"
        assert twin.target == "DYNPGM"
        assert twin.local_name == "D"
        assert written.to_dict()["title"] == "DYNPGM"

    def test_call_of_fetched_entry_resolves_to_title(self):
        ast = _parse(" DCL D ENTRY;\n FETCH D TITLE('DYNPGM');\n CALL D;")
        assert [c.target for c in ast.calls] == ["D", "DYNPGM"]
        assert ast.calls[0].external_name == "DYNPGM"

    def test_title_wins_over_external(self):
        ast = _parse(
            " DCL D ENTRY EXTERNAL('LINKPGM');\n FETCH D TITLE('DYNPGM');\n CALL D;"
        )
        assert ast.fetches[1].target == "DYNPGM"
        assert ast.calls[1].target == "DYNPGM"

    def test_fetch_of_external_alias_without_title(self):
        ast = _parse(" DCL D ENTRY EXTERNAL('REALPGM');\n FETCH D;")
        assert [f.target for f in ast.fetches] == ["D", "REALPGM"]

    def test_title_variable_is_not_a_title(self):
        ast = _parse(" DCL D ENTRY;\n FETCH D TITLE(MODNAME);")
        assert ast.fetches[0].title is None
        assert ast.dependencies == ["D"]

    def test_title_after_set_option(self):
        ast = _parse(" DCL D ENTRY;\n FETCH D SET(P) TITLE('DYNPGM');")
        assert ast.fetches[0].title == "DYNPGM"

    def test_title_of_a_later_entry_is_not_taken(self):
        ast = _parse(" FETCH A, B TITLE('BREAL');")
        assert ast.fetches[0].target == "A"
        assert ast.fetches[0].title is None

    def test_plain_fetch_unchanged(self):
        ast = _parse(" FETCH DYNMOD;")
        assert len(ast.fetches) == 1
        assert ast.fetches[0].title is None
        assert ast.dependencies == ["DYNMOD"]


class TestRepeatedDeclarations:
    """The same local name declared twice keeps both real programs (carry-over
    from #16: the alias map used to be file-global, last declaration wins)."""

    def test_two_procedures_with_different_external_names(self):
        result = parse_pl1(
            "A: PROC;\n DCL L ENTRY EXTERNAL('REALA');\n CALL L;\nEND A;\n"
            "B: PROC;\n DCL L ENTRY EXTERNAL('REALB');\n CALL L;\nEND B;\n"
        )
        assert result.success, result.errors
        assert [c.target for c in result.ast.calls] == ["L", "REALA", "L", "REALB"]
        assert result.ast.dependencies == ["L", "REALA", "REALB"]

    def test_each_call_takes_the_title_of_the_fetch_before_it(self):
        ast = _parse(
            " FETCH L TITLE('DYNA');\n CALL L;\n FETCH L TITLE('DYNB');\n CALL L;"
        )
        assert [c.target for c in ast.calls] == ["L", "DYNA", "L", "DYNB"]
        assert [c.external_name for c in ast.calls[::2]] == ["DYNA", "DYNB"]

    def test_use_before_any_declaration_takes_the_first_one(self):
        ast = _parse(
            " CALL L;\n DCL L ENTRY EXTERNAL('REALA');\n CALL L;\n"
            " DCL L ENTRY EXTERNAL('REALB');\n CALL L;"
        )
        assert [c.target for c in ast.calls[1::2]] == ["REALA", "REALA", "REALB"]


class TestAliasScopes:
    """#22: EXTERNAL aliases are scoped to their block."""

    def test_outer_and_inner(self):
        src = (
            "P: PROC; DCL L ENTRY EXTERNAL('OUTER');\n"
            "  Q: PROC; DCL L ENTRY EXTERNAL('INNER'); CALL L; END Q;\n"
            "  CALL L;\nEND P;\n"
        )
        ast = parse_pl1(src).ast
        assert [(c.target, c.local_name) for c in ast.calls] == [
            ("L", None),
            ("INNER", "L"),
            ("L", None),
            ("OUTER", "L"),
        ]

    def test_begin_block(self):
        src = (
            "P: PROC; DCL L ENTRY EXTERNAL('OUTER');\n"
            "  BEGIN; DCL L ENTRY EXTERNAL('INNER'); CALL L; END;\n"
            "  CALL L;\nEND P;\n"
        )
        real = [c.target for c in parse_pl1(src).ast.calls if c.local_name]
        assert real == ["INNER", "OUTER"]

    def test_sibling_does_not_leak(self):
        src = (
            "P: PROC;\n"
            "  Q: PROC; DCL L ENTRY EXTERNAL('INNER'); CALL L; END Q;\n"
            "  R: PROC; CALL L; END R;\nEND P;\n"
        )
        ast = parse_pl1(src).ast
        assert [(c.target, c.local_name) for c in ast.calls] == [
            ("L", None),
            ("INNER", "L"),
            ("L", None),
        ]


FETCH_SRC = """ MAINP: PROC OPTIONS(MAIN);
   DCL SUBR ENTRY EXTERNAL;
   DCL NM CHAR(8) INIT('LOADMOD');
   IF NM = 'A' THEN DO;
     FETCH SUBR;
     CALL SUBR;
   END;
   ELSE DO;
     FETCH SUBR TITLE('OTHERMOD');
     CALL SUBR;
   END;
   FETCH SUBR TITLE(NM);
   CALL SUBR;
 END MAINP;
"""


class TestFetchTitlePerStatementIssue47:
    def test_fetch_without_static_title_does_not_borrow(self) -> None:
        ast = parse_pl1(FETCH_SRC).ast
        assert ast is not None
        fetches = [(f.location.line, f.target, f.external_name) for f in ast.fetches]
        assert fetches == [
            (5, "SUBR", None),
            (9, "SUBR", "OTHERMOD"),
            (9, "OTHERMOD", None),
            (12, "SUBR", None),
        ]

    def test_call_follows_nearest_preceding_fetch(self) -> None:
        ast = parse_pl1(FETCH_SRC).ast
        assert ast is not None
        calls = [(c.location.line, c.target, c.external_name) for c in ast.calls]
        assert calls == [
            (6, "SUBR", None),
            (10, "SUBR", "OTHERMOD"),
            (10, "OTHERMOD", None),
            (13, "SUBR", None),
        ]

    def test_call_before_any_fetch_takes_first_fetch_after(self) -> None:
        src = """ P: PROC OPTIONS(MAIN);
   DCL SUBR ENTRY;
   CALL SUBR;
   FETCH SUBR TITLE('REAL');
 END P;
"""
        ast = parse_pl1(src).ast
        assert ast is not None
        assert [(c.target, c.external_name) for c in ast.calls] == [
            ("SUBR", "REAL"),
            ("REAL", None),
        ]

    def test_untitled_fetch_still_resolves_through_external(self) -> None:
        src = """ P: PROC OPTIONS(MAIN);
   DCL SUBR ENTRY EXTERNAL('LNKNAME');
   FETCH SUBR;
   CALL SUBR;
 END P;
"""
        ast = parse_pl1(src).ast
        assert ast is not None
        assert ast.fetches[0].external_name == "LNKNAME"
        assert ast.calls[0].external_name == "LNKNAME"


def _deps(inner: str, use: str = "CALL X;", outer: str = "") -> list[str]:
    src = (
        " P: PROC OPTIONS(MAIN);\n"
        f" DCL X ENTRY EXT('REALX'){outer};\n"
        " Q: PROC;\n"
        f" {inner}\n"
        f" {use}\n"
        " END Q;\n"
        " END P;\n"
    )
    result = parse_pl1(src)
    assert result.success
    return result.ast.dependencies


@pytest.mark.parametrize("inner", ["DCL X ENTRY;", "DCL X ENTRY EXTERNAL;"])
def test_plain_inner_entry_shadows_outer_alias_issue_58(inner):
    assert _deps(inner) == ["X"]


def test_plain_inner_entry_shadows_outer_alias_function_reference_issue_58():
    deps = _deps("DCL X ENTRY RETURNS(FIXED);", "Y = X(1);", outer=" RETURNS(FIXED)")
    assert deps == ["X"]


def test_inner_entry_variable_still_shadowed_issue_58():
    assert _deps("DCL X ENTRY VARIABLE;") == []


def test_outer_alias_still_applies_without_redeclaration_issue_58():
    src = " P: PROC OPTIONS(MAIN);\n DCL X ENTRY EXT('REALX');\n CALL X;\n END P;\n"
    assert "REALX" in parse_pl1(src).ast.dependencies
