"""M5 (2026-12-15): DFSORT key formats, SUM, INREC, OUTFIL, JOINKEYS,
IEBGENER control statements and relative GDG generations."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from lucille.mock.jobstream.gdg import GdgGenerations, Generation, split_generation
from lucille.mock.jobstream.sort_tasks import (
    check_sort,
    generate_records,
    iebgener_plan,
    join_plan,
    join_records,
    main_task,
    outfil_names,
    outfil_plan,
    sort_outputs,
)
from lucille.mock.jobstream.utilities import (
    UtilityGap,
    control_statements,
    sort_data,
)


def _records(data: bytes, width: int) -> list[bytes]:
    return [data[i : i + width] for i in range(0, len(data), width)]


def test_pd_and_fi_keys_order_negative_numbers_first():
    rows = b"\x00\x12\x3cA" + b"\x00\x12\x3dB" + b"\x00\x05\x0fC"
    out = sort_data(rows, control_statements([" SORT FIELDS=(1,3,PD,D)"]), 4)
    assert [r[3:] for r in _records(out, 4)] == [b"A", b"C", b"B"]
    fi = struct.pack(">h", 5) + b"P" + struct.pack(">h", -5) + b"N"
    out = sort_data(fi, control_statements([" SORT FIELDS=(1,2,FI,A)"]), 3)
    assert [r[2:] for r in _records(out, 3)] == [b"N", b"P"]


def test_a_pd_key_that_is_not_packed_is_a_gap():
    with pytest.raises(UtilityGap, match="not packed decimal"):
        sort_data(b"ABC", control_statements([" SORT FIELDS=(1,3,PD,A)"]), 3)


def test_fl_keys_of_four_bytes_and_a_bad_length():
    rows = struct.pack(">f", 2.0) + b"B" + struct.pack(">f", -1.0) + b"A"
    out = sort_data(rows, control_statements([" SORT FIELDS=(1,4,FL,A)"]), 5)
    assert [r[4:] for r in _records(out, 5)] == [b"A", b"B"]
    with pytest.raises(UtilityGap, match="FL sort key of 3 bytes"):
        sort_data(b"abcd", control_statements([" SORT FIELDS=(1,3,FL,A)"]), 4)


def test_free_form_keys_read_digits_and_signs():
    rows = b"(5)X" + b" 3 Y" + b"$1,Z"
    out = sort_data(rows, control_statements([" SORT FIELDS=(1,3,SFF,A)"]), 4)
    assert [r[3:] for r in _records(out, 4)] == [b"X", b"Z", b"Y"]


def test_include_compares_a_pd_field_with_a_number():
    rows = b"\x01\x0cA" + b"\x02\x0cB"
    statements = control_statements([" OPTION COPY", " INCLUDE COND=(1,2,PD,GT,15)"])
    assert sort_data(rows, statements, 3) == b"\x02\x0cB"


def test_sum_needs_none_and_a_key():
    with pytest.raises(UtilityGap, match="only FIELDS=NONE"):
        check_sort(
            control_statements([" SORT FIELDS=(1,1,CH,A)", " SUM FIELDS=(2,2,ZD)"])
        )
    with pytest.raises(UtilityGap, match="no sort key"):
        check_sort(control_statements([" SORT FIELDS=COPY", " SUM FIELDS=NONE"]))
    with pytest.raises(UtilityGap, match="more than one SUM"):
        check_sort(
            control_statements(
                [" SORT FIELDS=(1,1,CH,A)", " SUM FIELDS=NONE", " SUM FIELDS=NONE"]
            )
        )


def test_inrec_and_sum_on_line_records():
    data = b"B1\nA1\nA2\n"
    statements = control_statements(
        [" INREC FIELDS=(1,1)", " SORT FIELDS=(1,1,CH,A)", " SUM FIELDS=NONE"]
    )
    assert sort_data(data, statements, None) == b"A\nB\n"


def test_outfil_include_omit_save_build_and_files():
    data = b"A1B2C3"
    statements = control_statements(
        [
            " SORT FIELDS=(1,1,CH,D)",
            " OUTFIL FNAMES=(X,Y),INCLUDE=(1,1,CH,EQ,C'A'),BUILD=(2,1)",
            " OUTFIL FILES=1,OMIT=(1,1,CH,NE,C'B')",
            " OUTFIL FNAMES=REST,SAVE",
        ]
    )
    assert outfil_names(statements) == ["X", "Y", "SORTOF1", "REST"]
    out = sort_outputs(data, statements, 2, {"X": 3, "Y": None, "REST": 2})
    assert out["X"] == b"1  "
    assert out["Y"] == b"1"
    assert out["SORTOF1"] == b"B2"
    assert out["REST"] == b"C3"


def test_outfil_on_line_records_and_with_outrec():
    data = b"B\nA\n"
    statements = control_statements(
        [" SORT FIELDS=(1,1,CH,A)", " OUTREC FIELDS=(1,1,C'!')", " OUTFIL FNAMES=O"]
    )
    assert sort_outputs(data, statements, None, {"O": None})["O"] == b"A!\nB!\n"


@pytest.mark.parametrize(
    ("card", "message"),
    [
        (" OUTFIL FNAMES=O,SPLIT", "is not emulated"),
        (" OUTFIL FNAMES=O,SAVE,INCLUDE=(1,1,CH,EQ,C'A')", "SAVE and INCLUDE"),
        (
            " OUTFIL FNAMES=O,INCLUDE=(1,1,CH,EQ,C'A'),OMIT=(1,1,CH,EQ,C'B')",
            "both INCLUDE= and OMIT=",
        ),
        (" OUTFIL FNAMES=O,INCLUDE=((1,1,CH,EQ,C'A'))", "nested"),
    ],
)
def test_outfil_gaps(card: str, message: str):
    with pytest.raises(UtilityGap, match=message):
        outfil_plan(control_statements([" SORT FIELDS=COPY", card]))


def _join(cards: list[str]):
    statements = control_statements(cards)
    plan = join_plan(statements)
    assert plan is not None
    return plan, statements


def test_joinkeys_inner_unpaired_only_and_indicator():
    f1 = b"1A" + b"2B" + b"4D"
    f2 = b"1x" + b"3y" + b"4z" + b"4w"
    plan, statements = _join(
        [
            " JOINKEYS F1=IN1,FIELDS=(1,1,A),SORTED",
            " JOINKEYS F2=IN2,FIELDS=(1,1,A)",
            " REFORMAT FIELDS=(F1:1,2,F2:2,1,?)",
            " SORT FIELDS=COPY",
        ]
    )
    assert plan.ddnames == {"F1": "IN1", "F2": "IN2"}
    assert main_task(statements) == [("SORT", "FIELDS=COPY")]
    assert join_records(plan, f1, f2, (2, 2)) == b"1AxB4DzB4DwB"
    plan.unpaired = {"F1", "F2"}
    assert join_records(plan, f1, f2, (2, 2)) == b"1AxB2B 1  y24DzB4DwB"
    plan.only = True
    assert join_records(plan, f1, f2, (2, 2)) == b"2B 1  y2"


def test_join_statement_sets_unpaired_sides():
    plan, _ = _join(
        [
            " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
            " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
            " JOIN UNPAIRED,F1",
            " REFORMAT FIELDS=(F1:1,1)",
        ]
    )
    assert plan.unpaired == {"F1"} and not plan.only
    plan, _ = _join(
        [
            " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
            " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
            " JOIN UNPAIRED",
            " REFORMAT FIELDS=(F1:1,1)",
        ]
    )
    assert plan.unpaired == {"F1", "F2"}


@pytest.mark.parametrize(
    ("cards", "message"),
    [
        ([" JOINKEYS FILE=F1,FIELDS=(1,1,A)"], "one statement for F1 and one for F2"),
        (
            [" JOINKEYS FILE=F1,FIELDS=(1,1,D)", " JOINKEYS FILE=F2,FIELDS=(1,1,A)"],
            "descending",
        ),
        (
            [" JOINKEYS FILE=F1,FIELDS=(1,1,A)", " JOINKEYS FILE=F2,FIELDS=(1,2,A)"],
            "differ in length",
        ),
        (
            [" JOINKEYS FILE=F1,FIELDS=(1,1,A)", " JOINKEYS FILE=F2,FIELDS=(1,1,A)"],
            "without REFORMAT",
        ),
        ([" JOINKEYS FILE=F1"], "names no file or no FIELDS"),
        ([" JOINKEYS FILE=F1,FIELDS=(1,1,A),TYPE=V"], "is not emulated"),
        ([" JOINKEYS FILE=F1,FIELDS=(1,X,A)"], "is not emulated"),
        (
            [
                " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
                " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
                " JOIN PAIRED",
            ],
            "JOIN PAIRED",
        ),
        (
            [
                " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
                " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
                " JOIN UNPAIRED,F3",
            ],
            "is not emulated",
        ),
        (
            [
                " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
                " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
                " REFORMAT FIELDS=(F3:1,1)",
            ],
            "REFORMAT item",
        ),
        (
            [
                " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
                " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
                " REFORMAT FIELDS=(F1:A,1)",
            ],
            "REFORMAT item",
        ),
        (
            [
                " JOINKEYS FILE=F1,FIELDS=(1,1,A)",
                " JOINKEYS FILE=F2,FIELDS=(1,1,A)",
                " REFORMAT BUILD=(F1:1,1)",
            ],
            "is not emulated",
        ),
    ],
)
def test_joinkeys_gaps(cards: list[str], message: str):
    with pytest.raises(UtilityGap, match=message):
        join_plan(control_statements(cards))


def test_no_joinkeys_is_no_plan():
    assert join_plan(control_statements([" SORT FIELDS=COPY"])) is None


def test_iebgener_fields_literals_and_defaults():
    fields = iebgener_plan(
        [
            "  GENERATE MAXFLDS=3,MAXLITS=2",
            "  RECORD FIELD=(2,3,,1),FIELD=(2,'X,',,4),FIELD=(1)",
        ]
    )
    assert fields is not None
    assert generate_records(fields, b"ABCDWXYZ", 4, 6) == b"AD X, WZ X, "
    assert iebgener_plan(["  GENERATE MAXFLDS=1"]) is None
    assert iebgener_plan([]) is None


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (["  RECORD FIELD=(2,1,PZ,1)"], "is not emulated"),
        (["  RECORD FIELD=(2,1,,1)", "  RECORD FIELD=(2,1,,1)"], "more than one"),
        (["  EXITS INHDR=X"], "EXITS statement"),
        (["  RECORD IDENT=(1,'A',1)"], "is not emulated"),
        (["  RECORD FIELD=(2,ABC,,1)"], "is not emulated"),
    ],
)
def test_iebgener_gaps(lines: list[str], message: str):
    with pytest.raises(UtilityGap, match=message):
        iebgener_plan(lines)


def test_split_generation_and_generation_framing():
    assert split_generation("a.b(-2)") == ("A.B", -2)
    assert split_generation("A.B") is None
    kept = Generation([b"AB", b"C"], (False, 2))
    assert kept.framed(False, None) == b"ABC "
    assert kept.framed(True, None) == b"AB\nC\n"
    assert kept.framed(False, 3) == b"AB C  "
    assert Generation([b"A"]).framed(False, None) == b"A\n"
    assert Generation([b"A", b"B"], (False, None)).framed(False, None) == b"AB"
    assert Generation.unsplit(b"XYZ").framed(True, 2) == b"XYZ"


def test_gdg_generations_roll_newest_first(tmp_path: Path):
    gdg = GdgGenerations()
    older = tmp_path / "old"
    older.write_bytes(b"OLD")
    assert gdg.note_given("H.G(-1)", older) == ("H.G", -1)
    assert gdg.note_given("H.G(+1)", older) is None
    assert gdg.note_given("OTHER", older) is None
    gdg.note_written("H.G", 1, Generation([b"N1"], (False, 2)))
    gdg.note_written("H.G", 2, Generation([b"N2"], (False, 2)))
    assert gdg.given_file("H.G", -1) == older
    assert gdg.given_file("H.G", -5) is None
    assert gdg.carry_files("H.G", b"CUR") == {
        "H.G(0)": b"N2",
        "H.G(-1)": b"N1",
        "H.G(-2)": b"CUR",
        "H.G(-3)": b"OLD",
    }
    assert list(gdg.carry_files("H.G", None)) == ["H.G(0)", "H.G(-1)", "H.G(-2)"]


def test_check_sort_reads_outfil_and_joinkeys_too():
    with pytest.raises(UtilityGap, match="OUTFIL"):
        check_sort(control_statements([" SORT FIELDS=COPY", " OUTFIL FNAMES=O,SPLIT"]))
    with pytest.raises(UtilityGap, match="JOINKEYS"):
        check_sort(
            control_statements(
                [" SORT FIELDS=COPY", " JOINKEYS FILE=F1,FIELDS=(1,1,A)"]
            )
        )


def test_carve_gives_a_pass_tagged_event_to_its_pass_route_only():
    from lucille.mock.jobstream.carve import (
        extract_carved_routes,
        shared_event_paragraphs,
    )
    from lucille.mock.jobstream.path_report import pass_routes
    from lucille.mock.runtime.broker import RecordedEvent

    names = ["E", "R", "A", "R", "B", "R", "A"]
    assert pass_routes(names) == [("R", "A"), ("R", "B"), ("R", "A")]
    assert pass_routes(["X", "Y"]) == []
    trace = {"path": [{"paragraph": n} for n in names]}
    events = [
        RecordedEvent(seq=1, category="SQL", key="K", paragraph="R", pass_id=2),
        RecordedEvent(seq=2, category="SQL", key="K", paragraph="R", pass_id=9),
    ]
    _, carved = extract_carved_routes(trace, events)
    assert [[e.seq for e in r.events] for r in carved] == [[2], [1, 2]]
    assert shared_event_paragraphs(carved) == ["R"]


def test_carve_entry_thru_reads_copybook_paragraphs(tmp_path: Path):
    from lucille.mock.jobstream.carve import CarvedRoute, entry_thru

    books = tmp_path / "cpy"
    books.mkdir()
    (books / "TAIL.cpy").write_text(
        "       LATE-PARA.\n           CONTINUE.\n", encoding="utf-8"
    )
    program = tmp_path / "P.cbl"
    program.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           CONTINUE.\n"
        "       COPY TAIL.\n",
        encoding="utf-8",
    )
    route = CarvedRoute(1, 1, ("LATE-PARA",), "LATE-PARA")
    _, notes = entry_thru(program, "MAIN-PARA", [route])
    assert notes and "does not reach LATE-PARA" in notes[0]
    thru, notes = entry_thru(program, "MAIN-PARA", [route], [str(books)])
    assert (thru, notes) == ("LATE-PARA", [])


def test_exact_line_map_starts_a_span_right_after_another_replacement() -> None:
    """Two replaced statements back to back (a WRITE, then a READ whose NOT
    AT END body is re-emitted live): each re-emitted line keeps its own
    source line, and a line the splicer rewrote is left out (CI caught
    ACCTPRG's coverage moving from 98/109 to 97/108)."""
    from lucille.mock.report.coverage import build_normalized_line_map

    p = "      *> "
    normalized = [
        "     PERFORM X UNTIL WS-EOF",  # 1
        "     WRITE R",  # 2
        "     READ F",  # 3
        "         NOT AT END",  # 4
        "             MOVE A TO B",  # 5
        "     END-READ",  # 6
    ]
    instrumented = [
        "     PERFORM X UNTIL UT-EARLY-EXIT = 'Y' OR WS-EOF",
        p + "    WRITE R",
        "           MOVE SPACES TO UT-MOCK-STATUS",
        p + "    READ F",
        p + "        NOT AT END",
        p + "            MOVE A TO B",
        p + "    END-READ",
        "           EVALUATE TRUE",
        "             MOVE A TO B",
        "           END-EVALUATE",
    ]
    origins: list[int | None] = [1, 2, 2, 3, 4, 5, 6, 3, 3, 3]
    mapped = build_normalized_line_map(instrumented, normalized, line_origins=origins)
    assert 1 not in mapped  # the rewritten UNTIL is not the user's line
    assert mapped[3] == 2  # the WRITE's replacement
    assert mapped[8] == 3  # the READ's replacement
    assert mapped[9] == 5  # the re-emitted NOT AT END body


@pytest.mark.parametrize(
    "sql",
    [
        "COUNT(*) + QTY",
        "SUM(BAL)",
        "CHAR(DATE('2024-02-28') + 1 DAY, ISO)",
    ],
)
def test_sql_contract_reads_no_column_out_of_a_function_or_format(sql: str) -> None:
    """`COUNT(*)` once backtracked to a column `COUN`, and `ISO` (a
    datetime format) read as a column: every USE REAL SQL repro refused."""
    from lucille.mock.analysis.mock_contracts import _expr_column_refs

    assert {col for _, col in _expr_column_refs(sql)} <= {"QTY", "BAL"}
