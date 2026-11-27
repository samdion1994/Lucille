"""JCL MCP tools: INCLUDE statements, DB2 utility steps and link decks."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace
from lucille.workspace.agent.link_decks import parse_deck, parse_decks
from lucille.workspace.agent.sort_layout import map_sort, parse_sort_control, read_back
from lucille.workspace.agent.tools.jcl_datasets import _sql_statements, _sql_tables
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    program,
    tools_for,
    write,
)

# -- #795: sort_layout ----------------------------------------------------------

FIELDS = [
    ("CUST-ID", 0, 8),
    ("CUST-NAME", 8, 20),
    ("CUST-STATE", 28, 2),
    ("CUST-BAL", 30, 10),
]


# -- #790: DB2 delimited identifiers -----------------------------------------


def test_continued_include_statements_issue_790():
    deck = (
        " INCLUDE SYSLIB(MODA,\n"
        "               MODB)\n"
        " INCLUDE SYSLIB(MODC),\n"
        "         OBJLIB(MODD)\n"
        " NAME MAINLM(R)\n"
    )
    (only,) = parse_decks(deck, "a.lnk")
    assert only.load_module == "MAINLM"
    assert [(i["member"], i["library"]) for i in only.includes] == [
        ("MODA", "SYSLIB"),
        ("MODB", "SYSLIB"),
        ("MODC", "SYSLIB"),
        ("MODD", "OBJLIB"),
    ]


def test_one_load_module_per_name_statement_issue_790():
    deck = (
        " INCLUDE SYSLIB(SUB1)\n ENTRY PGM1\n NAME PGM1(R)\n"
        " INCLUDE SYSLIB(SUB2)\n ENTRY PGM2\n NAME PGM2(R)\n"
    )
    decks = parse_decks(deck, "a.lnk")
    assert [
        (d.load_module, d.entry, [i["member"] for i in d.includes]) for d in decks
    ] == [
        ("PGM1", "PGM1", ["SUB1"]),
        ("PGM2", "PGM2", ["SUB2"]),
    ]


def test_statements_after_last_name_use_the_file_stem_issue_790():
    decks = parse_decks(" NAME A(R)\n INCLUDE SYSLIB(X)\n", "link/tail.lnk")
    assert [d.load_module for d in decks] == ["A", "TAIL"]


def test_outfil_is_named_in_not_mapped_issue_795():
    control = parse_sort_control(
        [
            "  SORT FIELDS=COPY",
            "  OUTFIL FNAMES=OUT1,INCLUDE=(29,2,CH,EQ,C'NY'),BUILD=(1,8,29,2)",
        ]
    )
    answer = map_sort(control, FIELDS, 40)
    assert answer["not_mapped"] == [
        "OUTFIL FNAMES=OUT1: INCLUDE=(29,2,CH,EQ,C'NY')",
        "OUTFIL FNAMES=OUT1: BUILD=(1,8,29,2)",
    ]
    rows = read_back(control, FIELDS, FIELDS[:1])
    assert rows is not None and "not mapped" in rows[0]["gets"]


def test_field_to_field_comparison_issue_795():
    control = parse_sort_control(
        ["  SORT FIELDS=(1,8,CH,A)", "  INCLUDE COND=(1,8,CH,EQ,9,8,CH)"]
    )
    (test,) = map_sort(control, FIELDS, 40)["record_tests"]
    assert test["test"].startswith("EQ bytes 9-16 (")


def test_quoted_constant_keeps_comma_and_parenthesis_issue_795():
    control = parse_sort_control(
        [
            "  SORT FIELDS=(1,8,CH,A)",
            "  INCLUDE COND=((29,2,CH,EQ,C'N,'),OR,(31,1,CH,EQ,C'(X)'))",
        ]
    )
    tests = map_sort(control, FIELDS, 40)["record_tests"]
    assert [t["test"] for t in tests] == ["EQ C'N,'", "EQ C'(X)'"]


def test_unreadable_condition_goes_to_not_mapped_issue_795():
    control = parse_sort_control(
        ["  SORT FIELDS=(1,8,CH,A)", "  INCLUDE COND=(1,8,SS,EQ,C'A',XX,2)"]
    )
    answer = map_sort(control, FIELDS, 40)
    assert "record_tests" not in answer
    assert answer["not_mapped"] == ["INCLUDE COND=(1,8,SS,EQ,C'A',XX,2)"]


SQL_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT CODE FROM APP.TYPES
           END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           {sql}
           GOBACK.
"""


LOAD_JOB = """\
//LOADJOB  JOB (A),'X'
//CREATE   EXEC PGM=IKJEFT01
//SYSTSIN  DD DSN=APP.CNTL(TIAD),DISP=SHR
//SYSIN    DD DSN=APP.CNTL(DDL),DISP=SHR
//UNLOAD   EXEC PGM=IKJEFT01
//SYSREC00 DD DSN=APP.TYPES.UNLOAD,DISP=(NEW,CATLG)
//SYSIN    DD *
  SELECT CODE, 'A;B' FROM APP.TYPES -- every row
   ORDER BY CODE;
/*
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DSNTIAUL) PLAN(DSNTIAUL) PARMS('SQL')
/*
"""


DECK = """\
 INCLUDE  SYSLMOD(SUBPGM)
 INCLUDE SYSLIB(MAINPGM,HELPER)
 ENTRY MAINPGM
 NAME MAINPGM(R)
"""


class TestDb2UtilitySteps:
    def test_dsntiad_ddl_and_a_dsntiaul_unload(self, tmp_path: Path) -> None:
        write(tmp_path, "jcl/LOADJOB.jcl", LOAD_JOB)
        write(tmp_path, "ctl/TIAD.ctl", "  DSN SYSTEM(DB2P)\n  RUN PROGRAM(DSNTIAD)\n")
        write(
            tmp_path,
            "ctl/DDL.ctl",
            "/* the table */\n"
            "  CREATE TABLE APP.TYPES (CODE CHAR(2) NOT NULL);\n"
            "  INSERT INTO APP.TYPES VALUES ('01');\n",
        )
        answer = tools_for(tmp_path).dataset_users("APP.TYPES")["answer"]
        assert answer["jobs_by_effect"]["change_it"]["jobs"] == {
            "LOADJOB": [
                "CREATE: DSNTIAD CREATE TABLE",
                "CREATE: DSNTIAD INSERT",
                "UNLOAD: DSNTIAUL SELECT (read) to APP.TYPES.UNLOAD",
            ]
        }
        (unload,) = [u for u in answer["uses"] if u["step"] == "UNLOAD"]
        assert unload["access"] == "read"
        assert unload["copied_to"] == ["APP.TYPES.UNLOAD"]
        assert unload["sql"] == "SELECT CODE, 'A;B' FROM APP.TYPES ORDER BY CODE"
        (create,) = [u for u in answer["uses"] if u["access"] == "create table"]
        assert create["sql_location"] == {"file": "ctl/DDL.ctl", "line": 2}
        assert create["runs_as"] == (
            "IKJEFT01 RUN PROGRAM(DSNTIAD) (SYSTSIN member TIAD)"
        )

    def test_sql_statement_tables(self) -> None:
        cards = [(1, "INSERT INTO A.T SELECT X FROM B.S JOIN C.U ON 1=1;")]
        ((line, _, blanked),) = _sql_statements(cards)
        assert line == 1
        assert _sql_tables(blanked) == [
            ("A.T", "insert"),
            ("B.S", "read"),
            ("C.U", "read"),
        ]
        assert _sql_tables("CREATE UNIQUE INDEX A.X ON A.T (C)") == [
            ("A.T", "create index")
        ]
        assert _sql_tables("DELETE FROM A.T WHERE 1=1") == [("A.T", "delete")]


class TestLinkDecks:
    def test_parse_deck(self) -> None:
        deck = parse_deck(DECK, "link/main.lnk")
        assert deck.load_module == "MAINPGM"
        assert deck.entry == "MAINPGM"
        assert [i["member"] for i in deck.includes] == ["SUBPGM", "MAINPGM", "HELPER"]

    def test_callers_and_brief_name_the_binding(self, tmp_path: Path) -> None:
        sub = SQL_PROGRAM.format(name="SUBPGM", sql="CONTINUE.")
        main = SQL_PROGRAM.format(name="MAINPGM", sql="CONTINUE.")
        write(tmp_path, "cbl/SUBPGM.cbl", sub)
        write(tmp_path, "cbl/MAINPGM.cbl", main)
        write(tmp_path, "link/main.lnk", DECK)
        tools = tools_for(tmp_path)
        callers = tools.callers_of(None, "SUBPGM")["answer"]
        assert callers["link_edited_into"] == [
            {"load_module": "MAINPGM", "deck": "link/main.lnk", "line": 1}
        ]
        assert "link-edit deck binds it into MAINPGM" in callers["note"]
        brief = tools.program_brief("cbl/MAINPGM.cbl")["answer"]
        assert brief["link_edit"] == [
            {
                "deck": "link/main.lnk",
                "load_module": "MAINPGM",
                "entry": "MAINPGM",
                "includes": [
                    "SUBPGM (from SYSLMOD) at line 1",
                    "MAINPGM (from SYSLIB) at line 2",
                    "HELPER (from SYSLIB) at line 2",
                ],
            }
        ]

    def test_dangling_deck_symlink_does_not_fail_the_brief(
        self, tmp_path: Path
    ) -> None:
        # #84: a stale .lnk symlink anywhere under the root.
        write(
            tmp_path,
            "cbl/MAINPGM.cbl",
            SQL_PROGRAM.format(name="MAINPGM", sql="CONTINUE."),
        )
        (tmp_path / "link").mkdir()
        try:
            (tmp_path / "link" / "old.lnk").symlink_to(tmp_path / "nonexistent")
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        brief = tools_for(tmp_path).program_brief("cbl/MAINPGM.cbl")["answer"]
        assert "link_edit" not in brief

    def test_a_deck_edited_in_place_is_seen(self, tmp_path: Path) -> None:
        from lucille.workspace.agent.link_decks import bound_into

        write(tmp_path, "link/main.lnk", " INCLUDE SYSLIB(MODA)\n NAME MAIN(R)\n")
        deck = tmp_path / "link" / "main.lnk"
        workspace = Workspace(tmp_path)
        assert [b["load_module"] for b in bound_into(workspace, "MODA")] == ["MAIN"]
        deck.write_text(" INCLUDE SYSLIB(MODBB)\n NAME MAIN(R)\n")
        assert bound_into(workspace, "MODA") == []
        assert [b["load_module"] for b in bound_into(workspace, "MODBB")] == ["MAIN"]

    def test_a_deck_outside_the_root_is_not_read(self, tmp_path: Path) -> None:
        from lucille.workspace.agent.link_decks import link_decks

        outside = tmp_path / "outside.lnk"
        outside.write_text(" INCLUDE SYSLIB(SECRETX)\n NAME SECRET(R)\n")
        root = tmp_path / "root"
        (root / "link").mkdir(parents=True)
        try:
            (root / "link" / "outside.lnk").symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        assert link_decks(Workspace(root)) == []


JOB = """\
//NIGHTLY  JOB (A),'X'
//FIRST    EXEC PGM=IEFBR14
//SECOND   EXEC PGM=REPORT,COND=(0,NE)
"""


class TestJobFlowRunOrder:
    def test_the_flow_counts_and_orders_its_steps(self, tmp_path: Path) -> None:
        write(tmp_path, "cbl/REPORT.cbl", program("REPORT"))
        write(tmp_path, "jcl/NIGHTLY.jcl", JOB)
        tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
        (flow,) = tools.jobs_running("REPORT")["answer"]["jobs"]
        assert flow["step_count"] == 2
        assert flow["run_order"] == (
            "FIRST (IEFBR14) -> SECOND (REPORT, runs only if every earlier "
            "step's return code is 0)"
        )
