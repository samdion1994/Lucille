"""#266: an INREC / OUTREC this cannot read (IFTHEN=, OVERLAY=, FINDREP=,
or FIELDS= / BUILD= with an edit) still changes the record: positions after
it are not named as input fields, and the output is not read back as if it
were unchanged."""

import pytest

from lucille.workspace.agent.sort_layout import map_sort, parse_sort_control, read_back

FIELDS = [("A", 0, 10), ("B", 10, 5), ("C", 15, 5)]

UNREAD_INREC = [
    " INREC OVERLAY=(1:16,5)",
    " INREC IFTHEN=(WHEN=INIT,BUILD=(11,5,1,10,16,5))",
    " INREC FINDREP=(IN=C'A',OUT=C'B')",
    " INREC FIELDS=(1,5,ZD,EDIT=(IIT),6,15)",
]


@pytest.mark.parametrize("inrec", UNREAD_INREC)
def test_keys_after_an_unread_inrec_are_positions_only(inrec: str) -> None:
    control = parse_sort_control([inrec, " SORT FIELDS=(1,5,CH,A)"])
    answer = map_sort(control, FIELDS, 20)
    assert answer["sort_keys"] == [
        {"positions": "1-5", "format": "CH", "order": "ascending"}
    ]
    assert "INREC" in answer["positions_note"]
    assert "input_not_copied" not in answer
    assert answer["not_mapped"]


def test_sum_after_an_unread_inrec_is_positions_only() -> None:
    control = parse_sort_control(
        [" INREC OVERLAY=(1:16,5)", " SORT FIELDS=(1,5,CH,A)", " SUM FIELDS=(11,5,ZD)"]
    )
    answer = map_sort(control, FIELDS, 20)
    assert answer["sum_fields"] == [{"positions": "11-15", "format": "ZD"}]


def test_include_still_reads_the_input_record() -> None:
    control = parse_sort_control(
        [
            " INCLUDE COND=(11,5,CH,EQ,C'X')",
            " INREC OVERLAY=(1:16,5)",
            " SORT FIELDS=(1,5,CH,A)",
        ]
    )
    answer = map_sort(control, FIELDS, 20)
    assert answer["record_tests"][0]["fields"] == "B"


def test_outrec_reading_an_unread_inrec_names_no_input_field() -> None:
    control = parse_sort_control(
        [
            " INREC OVERLAY=(1:16,5)",
            " SORT FIELDS=(1,5,CH,A)",
            " OUTREC FIELDS=(1,5)",
        ]
    )
    answer = map_sort(control, FIELDS, 20)
    assert answer["outrec_layout"] == [
        {"positions": "1-5", "from": "1-5 of the INREC output"}
    ]


@pytest.mark.parametrize(
    "outrec",
    [
        " OUTREC OVERLAY=(11:C'XXXXX')",
        " OUTREC IFTHEN=(WHEN=(1,1,CH,EQ,C'A'),OVERLAY=(2:C'B'))",
        " OUTREC FINDREP=(IN=C'A',OUT=C'B')",
    ],
)
def test_an_unread_outrec_is_read_back_as_not_mapped(outrec: str) -> None:
    control = parse_sort_control([" SORT FIELDS=(1,5,CH,A)", outrec])
    rows = read_back(control, FIELDS, FIELDS)
    assert rows is not None
    assert [r["field"] for r in rows] == ["A", "B", "C"]
    assert all(r["gets"].startswith("not mapped: OUTREC") for r in rows)


def test_an_unread_outrec_after_a_read_inrec_is_not_the_inrec_mapping() -> None:
    control = parse_sort_control(
        [
            " INREC BUILD=(16,5,1,15)",
            " SORT FIELDS=(1,5,CH,A)",
            " OUTREC OVERLAY=(1:C'XXXXX')",
        ]
    )
    rows = read_back(control, FIELDS, FIELDS)
    assert rows is not None
    assert all(r["gets"].startswith("not mapped: OUTREC") for r in rows)
    # The keys are still read through the INREC that was read.
    keys = map_sort(control, FIELDS, 20)["sort_keys"]
    assert keys[0]["fields"] == "input 16-20: C"


def test_an_unread_inrec_alone_is_read_back_as_not_mapped() -> None:
    control = parse_sort_control([" INREC OVERLAY=(1:16,5)", " SORT FIELDS=(1,5,CH,A)"])
    rows = read_back(control, FIELDS, FIELDS)
    assert rows is not None
    assert all(r["gets"].startswith("not mapped: INREC") for r in rows)
