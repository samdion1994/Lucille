"""JCL MCP tools: SORT control cards and layouts."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.workspace.agent.sort_layout import map_sort, parse_sort_control, read_back
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    CARDRPT,
    DAILY,
    TRANREC,
    TRANRPT,
    tools_for_3,
    write,
)

#: TRAN-ID 1-8, TRAN-AMT 9-13, TRAN-CARD 14-21, FILLER 22-25.
FIELDS_2 = [
    ("TRAN-ID", 0, 8),
    ("TRAN-AMT", 8, 5),
    ("TRAN-CARD", 13, 8),
    ("FILLER", 21, 4),
]


SORTJOB = """\
//SORTJOB  JOB (ACCT),'BANK',CLASS=A
//SORTIT   EXEC PGM=SORT
//SORTIN   DD DSN=BANK.TRAN.MASTER,DISP=SHR
//SORTOUT  DD DSN=BANK.TRAN.SORTED,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
  SORT FIELDS=(14,8,CH,A)
  OUTREC FIELDS=(1:14,8,9:1,13)
/*
//LOAD     EXEC PGM=IDCAMS,COND=(0,NE)
//SYSPRINT DD SYSOUT=*
//INFILE   DD DSN=BANK.TRAN.SORTED,DISP=SHR
//OUTFILE  DD DSN=BANK.CARD.KSDS,DISP=SHR
//SYSIN    DD *
  REPRO INFILE(INFILE) OUTFILE(OUTFILE)
/*
//CLEAN    EXEC PGM=IEFBR14,COND=(4,LT)
//OLDRPT   DD DSN=BANK.CARD.REPORT,DISP=(MOD,DELETE,DELETE)
//CARDS    EXEC PGM=CARDRPT
//CARDIN   DD DSN=BANK.CARD.KSDS,DISP=SHR
"""


@pytest.fixture
def shop_3(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    write(root, "cpy/TRANREC.cpy", TRANREC)
    write(root, "cbl/TRANRPT.cbl", TRANRPT)
    write(root, "cbl/CARDRPT.cbl", CARDRPT)
    write(root, "jcl/DAILY.jcl", DAILY)
    write(root, "jcl/SORTJOB.jcl", SORTJOB)
    return root


DB2PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2PROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL
             INCLUDE TRANREC
           END-EXEC.
       PROCEDURE DIVISION.
           GOBACK.
"""


class TestSortControl:
    def test_keys_outrec_and_what_is_left_out(self) -> None:
        control = parse_sort_control(
            [
                "SORT FIELDS=(14,8,CH,A,",
                "             1,8,CH,D)",
                "OUTREC FIELDS=(1:14,8,9:1,13)",
            ]
        )
        answer = map_sort(control, FIELDS_2, 25)
        assert answer["sort_keys"] == [
            {
                "positions": "14-21",
                "fields": "TRAN-CARD",
                "format": "CH",
                "order": "ascending",
            },
            {
                "positions": "1-8",
                "fields": "TRAN-ID",
                "format": "CH",
                "order": "descending",
            },
        ]
        assert answer["outrec_layout"] == [
            {"positions": "1-8", "from": "14-21", "fields": "TRAN-CARD"},
            {"positions": "9-21", "from": "1-13", "fields": "TRAN-ID, TRAN-AMT"},
        ]
        assert answer["outrec_length"] == 21
        assert answer["input_not_copied"] == [
            {"positions": "22-25", "fields": "FILLER"}
        ]

    def test_a_partial_field_and_a_literal(self) -> None:
        control = parse_sort_control(["OUTREC FIELDS=(1,10,C'XY',3X)"])
        answer = map_sort(control, FIELDS_2, 25)
        first, literal, spaces = answer["outrec_layout"]
        assert first["fields"] == "TRAN-ID, part of TRAN-AMT (its bytes 1-2 of 5)"
        assert literal == {"positions": "11-12", "literal": "C'XY'"}
        assert spaces == {"positions": "13-15", "literal": "3X"}

    def test_include_and_sort_keys_through_inrec(self) -> None:
        control = parse_sort_control(
            [
                "INCLUDE COND=(9,5,ZD,GT,+100)",
                "INREC FIELDS=(14,8,1,8)",
                "SORT FIELDS=(1,8,CH,A)",
            ]
        )
        answer = map_sort(control, FIELDS_2, 25)
        # INCLUDE runs before INREC: its positions are the input's.
        assert answer["record_tests"][0]["fields"] == "TRAN-AMT"
        assert answer["sort_keys"][0]["fields"] == "input 14-21: TRAN-CARD"
        assert answer["sort_keys_note"]

    def test_an_edit_mask_is_not_guessed(self) -> None:
        control = parse_sort_control(["OUTREC FIELDS=(1,8,9,5,ZD,EDIT=(TTT.TT))"])
        answer = map_sort(control, FIELDS_2, 25)
        assert "outrec_layout" not in answer
        assert answer["not_mapped"]

    def test_the_layout_the_output_is_read_through(self) -> None:
        control = parse_sort_control(["OUTREC FIELDS=(1:14,8,9:1,13)"])
        rows = read_back(control, FIELDS_2, [("OUT-KEY", 0, 8), ("OUT-REST", 8, 17)])
        assert rows == [
            {"field": "OUT-KEY", "positions": "1-8", "gets": "TRAN-CARD"},
            {
                "field": "OUT-REST",
                "positions": "9-25",
                "gets": "TRAN-ID, TRAN-AMT; bytes 22-25 past the output's end",
            },
        ]


class TestJclJobSortLayout:
    def test_a_sort_step_in_field_names(self, shop_3: Path) -> None:
        (job,) = tools_for_3(shop_3).jcl_job("jcl/SORTJOB.jcl")["answer"]["jobs"]
        laid = job["steps"][0]["sort_layout"]
        assert laid["input"] == "BANK.TRAN.MASTER"
        assert laid["input_layout"]["record"] == "TRAN-RECORD"
        assert laid["input_layout"]["how"].startswith(
            "READ TRAN-FILE INTO TRAN-RECORD in TRANRPT"
        )
        assert laid["sort_keys"][0]["fields"] == "TRAN-CARD"
        assert [r["fields"] for r in laid["outrec_layout"]] == [
            "TRAN-CARD",
            "TRAN-ID, TRAN-AMT",
        ]
        assert laid["input_not_copied"] == [{"positions": "22-25", "fields": "FILLER"}]
        # The sorted file is REPROed into the KSDS CARDRPT reads.
        read_as = laid["output_read_as"]
        assert (read_as["dataset"], read_as["record"]) == (
            "BANK.CARD.KSDS",
            "FD-CARD-REC",
        )
        assert read_as["fields"][0] == {
            "field": "FD-CARD-KEY",
            "positions": "1-8",
            "gets": "TRAN-CARD",
        }

    def test_run_order_and_utility_access(self, shop_3: Path) -> None:
        (job,) = tools_for_3(shop_3).jcl_job("jcl/SORTJOB.jcl")["answer"]["jobs"]
        assert job["run_order"] == (
            "SORTIT (SORT) -> LOAD (IDCAMS, runs only if every earlier step's "
            "return code is 0) -> CLEAN (IEFBR14, runs only if every earlier "
            "step's return code is at most 4) -> CARDS (CARDRPT)"
        )
        load, clean = job["steps"][1], job["steps"][2]
        outfile = next(d for d in load["dds"] if d["ddname"] == "OUTFILE")
        assert (outfile["access"], outfile["access_from"]) == ("write", "utility")
        (oldrpt,) = clean["dds"]
        assert oldrpt["access"] == "delete"

    def test_the_job_flow_of_a_program_has_it_too(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).jobs_running("CARDRPT")["answer"]
        (flow,) = answer["jobs"]
        assert flow["steps"][0]["sort_layout"]["sort_keys"][0]["fields"] == "TRAN-CARD"
        assert "OLDRPT=BANK.CARD.REPORT (delete)" in flow["steps"][2]["writes"]

    def test_a_utility_query_still_parses_no_program(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).jobs_running("SORT")["answer"]
        assert "sort_layout" not in answer["jobs"][0]["steps"][0]

    def test_no_reader_no_layout(self, shop_3: Path) -> None:
        (shop_3 / "jcl/DAILY.jcl").unlink()
        (job,) = tools_for_3(shop_3).jcl_job("jcl/SORTJOB.jcl")["answer"]["jobs"]
        laid = job["steps"][0]["sort_layout"]
        assert "sort_keys" not in laid and laid["note"]


class TestIncludeStatement:
    def test_copy_told_from_exec_sql_include(self, shop_3: Path) -> None:
        write(shop_3, "cbl/DB2PROG.cbl", DB2PROG)
        answer = tools_for_3(shop_3).impact_of_change("TRANREC")["answer"]
        kinds = {
            row["program"]: [s.get("statement") for s in row["copy_sites"]]
            for row in answer["copied_by"]
        }
        assert kinds == {"DB2PROG": ["EXEC SQL INCLUDE"], "TRANRPT": ["COPY"]}
        assert answer["brought_in_by"] == {
            "EXEC SQL INCLUDE": {"count": 1, "programs": ["DB2PROG"]},
            "COPY": {"count": 1, "programs": ["TRANRPT"]},
        }

    def test_one_kind_needs_no_summary(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).impact_of_change("TRANREC")["answer"]
        assert "brought_in_by" not in answer


# #221: SORT FIELDS reads its own FORMAT= only, and its keys token by token.


def test_a_later_statements_format_is_not_the_sorts_issue_221():
    control = parse_sort_control(
        [" SORT FIELDS=(1,10,CH,A)", " INCLUDE COND=(5,2,EQ,C'NY'),FORMAT=CH"]
    )
    assert control.sort_keys == [(1, 10, "CH", "A")]
    assert control.not_mapped == []


def test_a_later_format_does_not_drop_the_second_key_issue_221():
    control = parse_sort_control(
        [" SORT FIELDS=(1,10,CH,A,11,4,CH,D)", " OMIT COND=(5,2,EQ,C'NY'),FORMAT=CH"]
    )
    assert control.sort_keys == [(1, 10, "CH", "A"), (11, 4, "CH", "D")]
    assert control.not_mapped == []


def test_a_field_format_overrides_the_sorts_format_issue_221():
    control = parse_sort_control([" SORT FIELDS=(1,4,A,11,2,PD,D),FORMAT=CH"])
    assert control.sort_keys == [(1, 4, "CH", "A"), (11, 2, "PD", "D")]
    keys = map_sort(control, [("K", 0, 4), ("AMT", 10, 2)], 80)["sort_keys"]
    assert [(k["format"], k["order"]) for k in keys] == [
        ("CH", "ascending"),
        ("PD", "descending"),
    ]


def test_the_sorts_own_format_after_other_operands_issue_221():
    control = parse_sort_control(
        [" SORT FIELDS=(1,4,A,5,2,D),EQUALS,", "   FORMAT=ZD", " OUTREC FIELDS=(1,6)"]
    )
    assert control.sort_keys == [(1, 4, "ZD", "A"), (5, 2, "ZD", "D")]


def test_a_key_with_no_format_anywhere_goes_to_not_mapped_issue_221():
    control = parse_sort_control([" SORT FIELDS=(1,4,CH,A,5,2,D)"])
    assert control.sort_keys == [(1, 4, "CH", "A")]
    assert control.not_mapped == ["SORT: 5,2,D"]


def test_an_unread_order_goes_to_not_mapped_issue_221():
    control = parse_sort_control([" SORT FIELDS=(1,4,CH,E)"])
    assert control.sort_keys == []
    assert control.not_mapped == ["SORT: 1,4,CH,E"]


# #222: character constants in SYSIN keep the case they are coded in.


def test_lower_case_constants_are_reported_as_coded_issue_222():
    control = parse_sort_control(
        [" include cond=(5,2,ch,eq,c'ny')", " OUTREC FIELDS=(1,10,C'abc')"]
    )
    answer = map_sort(control, [("A", 0, 10)], 80)
    assert answer["record_tests"][0]["test"] == "EQ C'ny'"
    assert answer["outrec_layout"][1]["literal"] == "C'abc'"


def test_a_quote_inside_a_constant_does_not_flip_the_case_issue_222():
    control = parse_sort_control([" INCLUDE COND=(1,4,CH,EQ,C'it''s'),FORMAT=CH"])
    assert control.tests == [("INCLUDE", 1, 4, "EQ", "C'it''s'")]


def test_hex_constants_still_read_issue_222():
    control = parse_sort_control([" OUTREC FIELDS=(1,4,x'0a0b')"])
    assert control.outrec is not None
    assert control.outrec[1].literal == "X'0A0B'"
    assert control.outrec[1].length == 2
