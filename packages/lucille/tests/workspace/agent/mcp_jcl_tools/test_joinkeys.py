"""JCL MCP tools: JOINKEYS and in-stream data."""

from __future__ import annotations

from pathlib import Path

from lucille.workspace.agent import CobolTools
from lucille.workspace.agent.sort_layout import map_sort, parse_sort_control, read_back
from lucille.workspace.agent.tools.jcl_index import _jcllib_names
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    CARDRPT,
    DAILY,
    TRANREC,
    TRANRPT,
    tools_for_3,
    write,
)

# #252: a JOINKEYS application's positions are not the F1 layout's, and
# SUM FIELDS is reported rather than skipped.

F1 = [("CUST-ID", 0, 6), ("CUST-NAME", 6, 20), ("CUST-BAL", 26, 4)]


JOIN_DECK = [
    " JOINKEYS FILE=F1,FIELDS=(1,6,A)",
    " JOINKEYS FILE=F2,FIELDS=(1,6,A)",
    " REFORMAT FIELDS=(F2:7,10,F1:1,6)",
    " SORT FIELDS=(1,10,CH,A)",
    " OUTREC FIELDS=(11,6,1,10)",
]


JOINJOB = """\
//JOINJOB  JOB (ACCT),'BANK',CLASS=A
//JOINIT   EXEC PGM=SORT
//SORTJNF2 DD DSN=BANK.CARD.NAMES,DISP=SHR
//SORTJNF1 DD DSN=BANK.TRAN.MASTER,DISP=SHR
//SORTOUT  DD DSN=BANK.TRAN.SORTED,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
  JOINKEYS FILE=F1,FIELDS=(14,8,A)
  JOINKEYS FILE=F2,FIELDS=(1,8,A)
  REFORMAT FIELDS=(F1:14,8,F2:9,17)
  SORT FIELDS=(1,8,CH,A)
  OUTREC FIELDS=(1,25)
/*
//LOAD     EXEC PGM=IDCAMS
//INFILE   DD DSN=BANK.TRAN.SORTED,DISP=SHR
//OUTFILE  DD DSN=BANK.CARD.KSDS,DISP=SHR
//SYSIN    DD *
  REPRO INFILE(INFILE) OUTFILE(OUTFILE)
/*
//CARDS    EXEC PGM=CARDRPT
//CARDIN   DD DSN=BANK.CARD.KSDS,DISP=SHR
"""


def test_the_issue_252_repro_maps_no_position_onto_f1():
    control = parse_sort_control(JOIN_DECK)
    assert control.joined
    answer = map_sort(control, F1, 30)
    names = {name for name, _, _ in F1}
    for row in answer["sort_keys"] + answer["outrec_layout"]:
        assert not any(name in row.get("fields", "") for name in names), row
    assert answer["sort_keys"][0]["positions"] == "1-10"
    assert answer["sort_keys"][0]["order"] == "ascending"
    assert "input_not_copied" not in answer
    assert "joined record" in answer["positions_note"]


def test_join_statements_are_named_in_not_mapped_issue_252():
    control = parse_sort_control([*JOIN_DECK[:3], " JOIN UNPAIRED,F1", *JOIN_DECK[3:]])
    assert control.not_mapped == [
        "JOINKEYS FILE=F1,FIELDS=(1,6,A)",
        "JOINKEYS FILE=F2,FIELDS=(1,6,A)",
        "REFORMAT FIELDS=(F2:7,10,F1:1,6)",
        "JOIN UNPAIRED,F1",
    ]


def test_a_statement_continued_over_cards_is_named_whole_issue_252():
    control = parse_sort_control(
        [" JOINKEYS FILE=F1,", "   FIELDS=(1,6,A),SORTED", " SORT FIELDS=COPY"]
    )
    assert control.not_mapped[0] == "JOINKEYS FILE=F1, FIELDS=(1,6,A),SORTED"
    assert control.sort_verb == "SORT FIELDS=COPY"


def test_read_back_of_a_join_maps_nothing_issue_252():
    control = parse_sort_control(JOIN_DECK)
    rows = read_back(control, F1, [("OUT-ID", 0, 6), ("OUT-NAME", 6, 10)])
    assert rows is not None
    assert all(row["gets"].startswith("not mapped: a JOINKEYS") for row in rows)


def test_join_in_a_constant_is_not_a_join_issue_252():
    control = parse_sort_control([" INCLUDE COND=(1,5,CH,EQ,C'JOIN ')"])
    assert not control.joined
    assert control.not_mapped == []


def test_sum_fields_none_is_reported_issue_252():
    control = parse_sort_control([" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=NONE"])
    assert control.sum_none
    answer = map_sort(control, F1, 30)
    assert "equal sort keys" in answer["sum"]


def test_sum_fields_name_the_totalled_fields_issue_252():
    control = parse_sort_control(
        [" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=(27,4,ZD)", " OUTREC FIELDS=(1,30)"]
    )
    assert control.sums == [(27, 4, "ZD")]
    answer = map_sort(control, F1, 30)
    assert answer["sum_fields"] == [
        {"positions": "27-30", "fields": "CUST-BAL", "format": "ZD"}
    ]
    rows = read_back(control, F1, [("O-ID", 0, 6), ("O-BAL", 26, 4)])
    assert rows is not None
    assert rows[0]["gets"] == "CUST-ID"
    assert "SUM" in rows[1]["gets"] and "CUST-BAL" in rows[1]["gets"]


def test_sum_positions_after_inrec_are_inrec_output_positions_issue_252():
    control = parse_sort_control(
        [
            " INREC FIELDS=(27,4,1,6)",
            " SORT FIELDS=(5,6,CH,A)",
            " SUM FIELDS=(1,4),FORMAT=PD",
        ]
    )
    assert control.sums == [(1, 4, "PD")]
    answer = map_sort(control, F1, 30)
    assert answer["sum_fields"][0]["fields"] == "input 27-30: CUST-BAL"
    rows = read_back(control, F1, [("S-BAL", 0, 4), ("S-ID", 4, 6)])
    assert rows is not None
    assert "SUM" in rows[0]["gets"]
    assert rows[1]["gets"] == "CUST-ID"


def test_an_unreadable_sum_goes_to_not_mapped_issue_252():
    control = parse_sort_control([" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=(27,4)"])
    assert control.sums == []
    assert control.not_mapped == ["SUM FIELDS=(27,4)"]


def test_one_unread_sum_field_drops_the_whole_statement_issue_252():
    control = parse_sort_control(
        [" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=(27,4,ZD,31,4)"]
    )
    assert control.sums == []
    assert control.not_mapped == ["SUM FIELDS=(27,4,ZD,31,4)"]


def test_sum_with_no_reformat_still_marks_the_totals_issue_252():
    control = parse_sort_control([" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=(27,4,ZD)"])
    rows = read_back(control, F1, [("O-ID", 0, 6), ("O-BAL", 26, 4)])
    assert rows is not None
    assert rows[0]["gets"] == "CUST-ID"
    assert "SUM" in rows[1]["gets"] and "CUST-BAL" in rows[1]["gets"]


def test_no_reformat_and_no_sum_reads_nothing_back_issue_252():
    control = parse_sort_control([" SORT FIELDS=(1,6,CH,A)", " SUM FIELDS=NONE"])
    assert read_back(control, F1, [("O-ID", 0, 6)]) is None


def test_sum_in_a_copy_is_not_reported_as_summing_issue_252():
    control = parse_sort_control([" SORT FIELDS=COPY", " SUM FIELDS=NONE"])
    assert not control.sum_none
    answer = map_sort(control, F1, 30)
    assert "sum" not in answer
    assert answer["not_mapped"] == [
        "SUM with SORT FIELDS=COPY: a copy has no keys to sum by"
    ]


def test_join_inside_an_operand_is_not_a_join_issue_252():
    control = parse_sort_control(
        [" SORT FIELDS=(1,6,CH,A)", " OUTFIL FNAMES=JOIN ", " OUTREC FIELDS=(X#JOIN )"]
    )
    assert not control.joined


def test_an_unbalanced_join_statement_does_not_swallow_the_deck_issue_252():
    control = parse_sort_control(
        [" JOINKEYS FILE=F1,FIELDS=(1,6,A", " SORT FIELDS=(1,10,CH,A)"]
    )
    assert control.not_mapped[0] == "JOINKEYS FILE=F1,FIELDS=(1,6,A"


def test_read_back_through_inrec_and_outrec_names_the_input_fields_issue_252():
    control = parse_sort_control(
        [" INREC FIELDS=(27,4,1,6)", " SORT FIELDS=(5,6,CH,A)", " OUTREC FIELDS=(1,10)"]
    )
    rows = read_back(control, F1, [("O-BAL", 0, 4), ("O-ID", 4, 6)])
    assert rows is not None
    assert [r["gets"] for r in rows] == ["CUST-BAL", "CUST-ID"]


def test_jcl_job_names_no_sortjnf1_field_for_a_join_issue_252(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    write(shop, "cpy/TRANREC.cpy", TRANREC)
    write(shop, "cbl/TRANRPT.cbl", TRANRPT)
    write(shop, "cbl/CARDRPT.cbl", CARDRPT)
    write(shop, "jcl/DAILY.jcl", DAILY)
    write(shop, "jcl/JOINJOB.jcl", JOINJOB)
    (job,) = tools_for_3(shop).jcl_job("jcl/JOINJOB.jcl")["answer"]["jobs"]
    laid = job["steps"][0]["sort_layout"]
    assert laid["input"] == "BANK.TRAN.MASTER"
    assert laid["positions_note"].startswith("a JOINKEYS application")
    assert laid["sort_keys"] == [
        {"positions": "1-8", "format": "CH", "order": "ascending"}
    ]
    assert laid["outrec_layout"] == [{"positions": "1-25", "from": "1-25"}]
    assert "input_not_copied" not in laid
    assert "REFORMAT FIELDS=(F1:14,8,F2:9,17)" in laid["not_mapped"]
    rows = laid["output_read_as"]["fields"]
    assert rows and all(r["gets"].startswith("not mapped:") for r in rows)


def test_jobs_running_uses_the_live_jcllib_issue_749(tools: CobolTools) -> None:
    prod = tools.jobs_running("PRODPGM")["answer"]["steps"]
    assert [(s["job"], s["name"]) for s in prod] == [("JOBA", "STEP1.S1")]
    assert prod[0]["location"]["file"] == "MY.PROCLIB/RUNIT"
    assert tools.jobs_running("TESTPGM")["answer"]["steps"] == []


def test_dataset_users_follows_the_live_jcllib_issue_749(tools: CobolTools) -> None:
    assert tools.dataset_users("PROD.IN")["answer"]["jobs"] == ["JOBA"]
    assert tools.dataset_users("TEST.IN")["answer"]["use_count"] == 0


def test_comment_card_is_not_a_jcllib_issue_749() -> None:
    text = (
        "//JOBA JOB\n"
        "//*       JCLLIB ORDER=(TEST.PROCS)\n"
        "//PROCS   JCLLIB ORDER=(MY.PROCLIB)\n"
    )
    assert _jcllib_names(text) == ["MY.PROCLIB"]


def test_in_stream_job_jcllib_is_not_the_outer_jobs_issue_749() -> None:
    text = (
        "//OUTER JOB\n"
        "//SUBMIT EXEC PGM=IEBGENER\n"
        "//SYSUT1 DD DATA,DLM=@@\n"
        "//INNER JOB\n"
        "//LIB   JCLLIB ORDER=(INNER.PROCS)\n"
        "@@\n"
        "//SYSUT2 DD SYSOUT=(A,INTRDR)\n"
        "//LIB   JCLLIB ORDER=(OUTER.PROCS)\n"
    )
    assert _jcllib_names(text) == ["OUTER.PROCS"]


def test_commented_out_dd_data_starts_no_in_stream_data_issue_749() -> None:
    text = "//J JOB\n//*SYSUT1 DD DATA,DLM=@@\n//LIB JCLLIB ORDER=(A.PROCS)\n"
    assert _jcllib_names(text) == ["A.PROCS"]


def test_dd_star_data_ends_at_the_next_card_issue_749() -> None:
    text = (
        "//J JOB\n"
        "//S EXEC PGM=X\n"
        "//SYSIN DD *\n"
        "  CONTROL CARD\n"
        "//LIB JCLLIB ORDER=(A.PROCS)\n"
        "//SYSIN2 DD *\n"
        "  JCLLIB ORDER=(B.PROCS)\n"
        "/*\n"
    )
    assert _jcllib_names(text) == ["A.PROCS"]
