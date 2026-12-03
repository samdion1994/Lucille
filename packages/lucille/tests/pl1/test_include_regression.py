"""Regression: every member of a %INCLUDE list is extracted, quoted or not.

Before the fix ``%INCLUDE A, B;`` kept only ``A`` and ``%INCLUDE 'C';`` kept
nothing, so those copybooks never reached ``program.includes`` nor the
``dependencies`` list the LegacyLens backend turns into COPYBOOK edges.
"""

import json

import pytest

from lucille.pl1 import parse_pl1
from lucille.pl1.cli import main
from lucille.pl1.parser import PL1Parser

ORDERS = """\
 ORDERS: PROC OPTIONS(MAIN);
   %INCLUDE SYSLIB(ORDREC), CUSTREC /* customer layout */, 'PRICEREC';
   %copy auditrec, errrec;
   CALL PRICING;
   INNER: PROC;
     %INCLUDE INNERCPY;
   END INNER;
 END ORDERS;
"""

MEMBERS = ["ORDREC", "CUSTREC", "PRICEREC", "AUDITREC", "ERRREC", "INNERCPY"]


@pytest.fixture(scope="module")
def program():
    result = PL1Parser().parse(ORDERS, filename="ORDERS.pli")
    assert result.success, result.errors
    return result.ast


class TestIncludeListEndToEnd:
    def test_every_member_in_source_order(self, program):
        assert [i.member_name for i in program.includes] == MEMBERS

    def test_library_only_on_its_own_item(self, program):
        assert [i.library for i in program.includes] == [
            "SYSLIB",
            None,
            None,
            None,
            None,
            None,
        ]

    def test_members_of_one_statement_share_location_and_raw(self, program):
        first = program.includes[:3]
        assert {i.location.line for i in first} == {2}
        assert len({i.raw_statement for i in first}) == 1
        assert first[0].raw_statement.startswith("%INCLUDE SYSLIB(ORDREC)")

    def test_dependencies_cover_every_member(self, program):
        assert sorted(program.dependencies) == sorted(MEMBERS + ["PRICING"])

    def test_to_dict_lists_every_include(self, program):
        d = json.loads(program.to_json())
        assert [i["member_name"] for i in d["includes"]] == MEMBERS
        assert d["statistics"]["total_includes"] == len(MEMBERS)

    def test_include_parsing_does_not_swallow_next_statement(self, program):
        assert [c.target for c in program.calls] == ["PRICING"]


class TestIncludeListCli:
    def test_deps_subcommand(self, tmp_path, capsys):
        src = tmp_path / "ORDERS.pli"
        src.write_text(ORDERS)
        assert main(["deps", str(src)]) == 0
        out = json.loads(capsys.readouterr().out)
        assert set(MEMBERS) <= set(out["dependencies"])


@pytest.mark.parametrize(
    "stmt, expected",
    [
        ("%INCLUDE A, B;", [("A", None), ("B", None)]),
        ("%INCLUDE A,B,C;", [("A", None), ("B", None), ("C", None)]),
        ("%INCLUDE L1(A), L2(B);", [("A", "L1"), ("B", "L2")]),
        ("%INCLUDE 'q1';", [("Q1", None)]),
        ("%INCLUDE LIB('M1'), 'M2';", [("M1", "LIB"), ("M2", None)]),
        ("%COPY X, Y;", [("X", None), ("Y", None)]),
        ("%INCLUDE ONLY;", [("ONLY", None)]),
        (
            "%INCLUDE OPTIONS, ENTRY, SELECT;",
            [("OPTIONS", None), ("ENTRY", None), ("SELECT", None)],
        ),
        ("%INCLUDE SYSLIB(SELECT);", [("SELECT", "SYSLIB")]),
        ("%COPY SYSLIB(OPTIONS), ENTRY;", [("OPTIONS", "SYSLIB"), ("ENTRY", None)]),
        ("%INCLUDE SYSLIB();", []),
        ("%INCLUDE SYSLIB(123);", []),
        ("%INCLUDE A, LIB(), B;", [("A", None), ("B", None)]),
        ("%INCLUDE A, LIB(123), B;", [("A", None), ("B", None)]),
        ("%INCLUDE A, 123, B;", [("A", None), ("B", None)]),
        ("%INCLUDE A, , B;", [("A", None), ("B", None)]),
    ],
)
def test_include_forms(stmt, expected):
    src = f" P: PROC;\n   {stmt}\n END P;\n"
    prog = PL1Parser().parse(src).ast
    assert [(i.member_name, i.library) for i in prog.includes] == expected


@pytest.mark.parametrize(
    "stmt",
    [
        "%INCLUDE A, LIB(), B;",
        "%INCLUDE A, LIB(123), B;",
    ],
)
def test_malformed_lib_does_not_drop_subsequent_members(stmt):
    src = f" P: PROC;\n   {stmt}\n   CALL NEXT_PROC;\n END P;\n"
    prog = PL1Parser().parse(src).ast
    assert [i.member_name for i in prog.includes] == ["A", "B"]
    assert all(i.library is None for i in prog.includes)
    assert [c.target for c in prog.calls] == ["NEXT_PROC"]


def _calls(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


# -- #34: Librarian ++INCLUDE and Panvalet -INC ----------------------------


def test_source_manager_includes_issue_34():
    src = (
        " %INCLUDE SYSLIB(CPYA);\n++INCLUDE CPYI\n-INC CPYJ\n P: PROC; CALL X; END P;\n"
    )
    ast = _calls(src)
    assert ast.dependencies == ["CPYA", "CPYI", "CPYJ", "X"]
    kinds = {i.member_name: i.to_dict().get("kind") for i in ast.includes}
    assert kinds == {"CPYA": None, "CPYI": "librarian", "CPYJ": "panvalet"}


def test_source_manager_include_on_numbered_source_issue_34():
    lines = ["-INC CPYJ", " P: PROC; CALL X; END P;"]
    src = "\n".join(line.ljust(72) + f"{n:08d}" for n, line in enumerate(lines))
    assert _calls(src).dependencies == ["CPYJ", "X"]
