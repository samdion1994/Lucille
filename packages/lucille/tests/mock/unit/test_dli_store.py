"""`DliDatabase` / `DliPcb` (`lucille.mock.runtime.dli_store`): a DL/I
database in memory, read and changed through a PCB as IMS would."""

from pathlib import Path

import pytest

from lucille.defs.api import parse_dbd
from lucille.mock.runtime.dli_store import (
    DliDatabase,
    DliPcb,
    DliSegmentType,
    SsaError,
    parse_ssa,
)

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"


def _database() -> DliDatabase:
    report = parse_dbd((EXAMPLE / "dbd" / "ACCTDB.dbd").read_text())
    database = DliDatabase.from_dbd(report.databases[0])
    lines = (EXAMPLE / "data" / "acctdb.txt").read_bytes().split(b"\n")
    assert database.load_segments(lines) == []
    return database


def _account(number: str) -> bytes:
    return b"ACCOUNT (ACCTNO  = " + number.encode() + b")"


TRANS = b"TRANS    "


def test_a_qualified_get_unique_finds_the_root_and_fills_the_mask():
    pcb = DliPcb(_database(), "G")

    result = pcb.call("GU", b"", [_account("100002")])

    assert result.status == "  "
    assert result.io_area[:18] == b"100002BOB KOWALSKI"
    mask = pcb.mask(46)
    assert mask[:8] == b"ACCTDB  "
    assert mask[8:12] == b"01  "
    assert mask[20:28] == b"ACCOUNT "
    assert int.from_bytes(mask[28:32], "big") == 6
    assert mask[36:46] == b"100002    "
    assert pcb.call("GU", b"", [_account("100009")]).status == "GE"


def test_get_next_walks_the_hierarchy_with_its_status_codes():
    pcb = DliPcb(_database())
    seen = []
    result = pcb.call("GN", b"", [])
    while result.status in ("  ", "GA", "GK"):
        seen.append((pcb.segment_name, result.status, pcb.level))
        result = pcb.call("GN", b"", [])

    assert result.status == "GB"
    assert seen == [
        ("ACCOUNT", "  ", 1),
        ("TRANS", "  ", 2),
        ("TRANS", "  ", 2),
        ("ACCOUNT", "GA", 1),
        ("TRANS", "  ", 2),
        ("ACCOUNT", "GA", 1),
    ]


def test_get_next_within_parent_stops_at_the_end_of_the_parent():
    pcb = DliPcb(_database())
    assert pcb.call("GNP", b"", [TRANS]).status == "GP"
    pcb.call("GU", b"", [_account("100001")])

    sequence = []
    result = pcb.call("GNP", b"", [TRANS])
    while result.status == "  ":
        sequence.append(result.io_area[:4])
        result = pcb.call("GNP", b"", [TRANS])

    assert sequence == [b"0001", b"0002"]
    assert result.status == "GE"
    assert pcb.key_feedback == b"1000010002"


def test_a_qualified_get_next_on_a_child_crosses_parents():
    pcb = DliPcb(_database())
    ssa = b"TRANS   (MEMO    = OPENING BALANCE  )"

    first = pcb.call("GN", b"", [ssa])
    second = pcb.call("GN", b"", [ssa])

    assert first.status == second.status == "  "
    assert pcb.key_feedback == b"1000020001"
    assert pcb.call("GN", b"", [ssa]).status == "GB"


def test_hold_then_replace_and_what_replace_refuses():
    database = _database()
    pcb = DliPcb(database, "A")
    held = pcb.call("GHU", b"", [_account("100003")])
    changed = held.io_area.replace(b"CAROL NGUYEN", b"CAROL NG    ")

    assert pcb.call("REPL", changed, []).status == "  "
    assert pcb.call("REPL", changed, []).status == "DJ"  # no hold any more
    pcb.call("GHU", b"", [_account("100003")])
    assert pcb.call("REPL", b"100004" + changed[6:], []).status == "DA"
    pcb.call("GU", b"", [_account("100003")])
    assert pcb.call("REPL", changed, []).status == "DJ"  # GU holds nothing
    assert b"CAROL NG    " in b"".join(database.dump())


def test_insert_under_the_parent_the_ssas_or_the_position_name():
    database = _database()
    pcb = DliPcb(database, "A")
    segment = b"0003" + b"2026-01-15" + b"000000100" + b"DEPOSIT"

    assert pcb.call("ISRT", segment, [_account("100002"), TRANS]).status == "  "
    assert pcb.key_feedback == b"1000020003"
    assert pcb.call("ISRT", segment, [_account("100002"), TRANS]).status == "II"
    assert pcb.call("ISRT", segment, [_account("100009"), TRANS]).status == "GE"
    pcb.call("GU", b"", [_account("100003")])
    assert pcb.call("ISRT", segment, [TRANS]).status == "  "  # by position
    root = b"100000" + b"ZOE".ljust(30) + b" " * 21
    assert pcb.call("ISRT", root, [b"ACCOUNT "]).status == "  "
    assert database.roots[0].data[:6] == b"100000"  # roots stay in key order
    assert pcb.call("ISRT", root, [_account("100000")]).status == "AJ"
    assert DliPcb(database, "G").call("ISRT", root, [b"ACCOUNT "]).status == "AM"


def test_delete_takes_the_dependents_and_get_next_goes_on_after_them():
    database = _database()
    pcb = DliPcb(database, "A")
    pcb.call("GHU", b"", [_account("100001")])

    assert pcb.call("DLET", b"100001", []).status == "  "
    after = pcb.call("GN", b"", [])

    assert after.io_area[:6] == b"100002"
    assert [line[:14] for line in database.dump()][0] == b"ACCOUNT 100002"
    assert len(database.dump()) == 3


def test_operators_connectors_and_command_codes():
    pcb = DliPcb(_database())
    either = b"ACCOUNT (ACCTNO  = 100001+ACCTNO  = 100003)"
    both = b"ACCOUNT (ACCTNO  >=100002&BALANCE <=000004250)"

    assert pcb.call("GU", b"", [either]).io_area[:6] == b"100001"
    assert pcb.call("GN", b"", [either]).io_area[:6] == b"100003"
    assert pcb.call("GU", b"", [both]).io_area[:6] == b"100002"
    assert pcb.call("GU", b"", [b"ACCOUNT *L "]).io_area[:6] == b"100003"
    assert pcb.call("GU", b"", [b"ACCOUNT *F "]).io_area[:6] == b"100001"
    pcb.call("GU", b"", [_account("100001")])
    last = pcb.call("GNP", b"", [b"TRANS   *L "])
    assert last.io_area[:4] == b"0002"
    path = pcb.call("GU", b"", [b"ACCOUNT *D ", TRANS])
    assert (path.status, path.problem) == ("AJ", "GU: a path call (D) is not emulated")
    other = pcb.call("GU", b"", [b"ACCOUNT *Q "])
    assert other.problem == "GU: command code Q is not emulated"


def test_bad_ssas_answer_as_ims_does():
    pcb = DliPcb(_database())

    assert pcb.call("GU", b"", [b"NOSUCH   "]).status == "AC"
    assert pcb.call("GU", b"", [b"ACCOUNT (NOFIELD = 100001)"]).status == "AK"
    assert pcb.call("GU", b"", [b"ACCOUNT (ACCTNO  ?=100001)"]).status == "AJ"
    assert pcb.call("GU", b"", [b"ACCOUNT (ACCTNO  = 1000"]).status == "AJ"
    assert pcb.call("GU", b"", [b"ACCOUNT (ACCTNO  = 100001]"]).status == "AJ"
    assert pcb.call("GU", b"", [b"ACCOUNTX"]).status == "AC"
    assert pcb.call("GU", b"", [TRANS, b"ACCOUNT "]).status == "AC"
    assert pcb.call("XXXX", b"", []).status == "AD"
    with pytest.raises(SsaError):
        parse_ssa(b"ACCOUNT -", pcb.database)


def test_a_pcb_sees_only_its_sensitive_segments():
    pcb = DliPcb(_database(), "G", ["ACCOUNT"])

    roots = []
    result = pcb.call("GN", b"", [])
    while result.status in ("  ", "GA", "GK"):
        roots.append(pcb.segment_name)
        result = pcb.call("GN", b"", [])

    assert roots == ["ACCOUNT"] * 3
    assert pcb.call("GU", b"", [_account("100001"), TRANS]).status == "AC"


def test_numeric_fields_compare_by_value():
    kinds = [
        DliSegmentType(
            "ROOT",
            None,
            8,
            1,
            (0, 2, True),
            {"KEY": (0, 2, "C"), "AMT": (2, 3, "P"), "BIN": (5, 2, "H")},
        )
    ]
    database = DliDatabase("NUMDB", kinds)
    database.load_segments(
        [b"ROOT    A1\x00\x10\x0c\x00\x05", b"ROOT    B2\x00\x02\x0d\xff\xfe"]
    )
    pcb = DliPcb(database)

    negative = pcb.call("GU", b"", [b"ROOT    (AMT     < \x00\x00\x0c)"])
    small = pcb.call("GU", b"", [b"ROOT    (BIN     < \x00\x00)"])

    assert negative.io_area[:2] == b"B2"
    assert small.io_area[:2] == b"B2"


def test_what_loading_refuses():
    database = _database()

    problems = database.load_segments(
        [
            b"TRANS   0009",
            b"NOSUCH  x",
            b"ACCOUNT " + b"9" * 70,
            b"ACCOUNT 100001",
        ]
    )

    assert problems == [
        "line 1: TRANS comes before any ACCOUNT",
        "line 2: 'NOSUCH' is no segment of ACCTDB",
        "line 3: ACCOUNT holds 70 bytes, more than its 60",
        "line 4: a second ACCOUNT with the same key",
    ]


def test_a_snapshot_brings_the_segments_back():
    database = _database()
    original = database.dump()
    before = database.snapshot()
    pcb = DliPcb(database, "A")
    held = pcb.call("GHU", b"", [_account("100001")]).io_area
    assert pcb.call("DLET", held, []).status == "  "
    assert len(database.dump()) == 3  # the account and its two TRANS are gone

    database.restore(before)

    assert database.dump() == original


def test_command_code_l_applies_at_its_own_level():
    pcb = DliPcb(_database())

    # The last account (100003) has no transactions: nothing is found.
    assert pcb.call("GU", b"", [b"ACCOUNT *L ", TRANS]).status == "GE"
    # Without L on the account, the search moves on to an account that has.
    found = pcb.call("GU", b"", [b"ACCOUNT  ", b"TRANS   *L "])
    assert (found.status, found.io_area[:4]) == ("  ", b"0002")
    assert pcb.key_feedback[:6] == b"100001"


def test_unsupported_command_codes_never_change_the_database():
    database = _database()
    pcb = DliPcb(database, "A")
    before = len(database.all_segments())

    result = pcb.call("ISRT", b"0009" + b" " * 36, [_account("100001"), b"TRANS   *D "])

    assert (result.status, result.problem) == (
        "AJ",
        "ISRT: a path call (D) is not emulated",
    )
    assert len(database.all_segments()) == before


def test_processing_options_of_the_pcb_and_of_each_segment():
    insert_only = DliPcb(_database(), "I")
    assert insert_only.call("GU", b"", [_account("100001")]).status == "AM"

    database = _database()
    pcb = DliPcb(database, "A", segment_options={"ACCOUNT": "G"})
    held = pcb.call("GHU", b"", [_account("100001")])
    assert held.status == "  "
    assert pcb.call("REPL", held.io_area, []).status == "AM"
    trans = pcb.call("GHU", b"", [_account("100001"), TRANS]).io_area
    assert pcb.call("DLET", trans, []).status == "  "  # TRANS inherits A


def test_a_negative_zoned_digit_compares_below_zero():
    kinds = [
        DliSegmentType(
            "ROOT", None, 5, 1, (0, 2, True), {"KEY": (0, 2, "C"), "AMT": (2, 3, "Z")}
        )
    ]
    database = DliDatabase("ZONEDDB", kinds)
    database.load_segments([b"ROOT    A1001", b"ROOT    B200q"])
    pcb = DliPcb(database)

    assert pcb.call("GU", b"", [b"ROOT    (AMT     < 000)"]).io_area[:2] == b"B2"


def test_a_second_backout_still_restores_the_first_snapshot():
    database = _database()
    saved = database.snapshot()
    pcb = DliPcb(database, "A")
    for name in (b"FIRST", b"SECOND"):
        held = pcb.call("GHU", b"", [_account("100001")]).io_area
        pcb.call("REPL", held[:6] + name.ljust(30) + held[36:], [])
        database.restore(saved)
        pcb.reset()

    again = pcb.call("GU", b"", [_account("100001")])
    assert again.io_area[6:18] == b"ALICE MARTIN"


def test_get_next_resumes_when_another_pcb_deletes_the_resume_point():
    database = _database()
    first, second = DliPcb(database, "A"), DliPcb(database, "A")
    held = first.call("GHU", b"", [_account("100001")]).io_area
    assert first.call("DLET", held, []).status == "  "
    held = second.call("GHU", b"", [_account("100002")]).io_area
    assert second.call("DLET", held, []).status == "  "

    result = first.call("GN", b"", [b"ACCOUNT  "])
    assert (result.status, result.io_area[:6]) == ("  ", b"100003")


def test_an_unqualified_get_through_an_insert_only_pcb_is_refused():
    result = DliPcb(_database(), "I").call("GU", b"", [])

    assert result.status == "AM"
    # A segment override that can read keeps the unqualified call working.
    mixed = DliPcb(_database(), "I", segment_options={"TRANS": "G"})
    assert mixed.call("GU", b"", []).status == "  "
    assert mixed.segment_name == "TRANS"


def _three_levels() -> DliDatabase:
    kinds = [
        DliSegmentType("ROOT", None, 2, 1, (0, 2, True), {"KEY": (0, 2, "C")}),
        DliSegmentType("CHILD", "ROOT", 2, 2, (0, 2, True), {"KEY": (0, 2, "C")}),
        DliSegmentType("GRAND", "CHILD", 2, 3, (0, 2, True), {"KEY": (0, 2, "C")}),
    ]
    database = DliDatabase("TREEDB", kinds)
    rows = [b"ROOT    R1", b"CHILD   C1", b"GRAND   G1"]
    rows += [b"ROOT    R2", b"CHILD   C2", b"GRAND   G2"]
    assert database.load_segments(rows) == []
    return database


def test_command_code_l_within_parent_stays_under_the_parentage():
    pcb = DliPcb(_three_levels())
    pcb.call("GU", b"", [b"ROOT    (KEY     = R2)"])

    found = pcb.call("GNP", b"", [b"CHILD   *L ", b"GRAND    "])

    assert (found.status, found.io_area) == ("  ", b"G2")


def test_a_delete_through_another_pcb_drops_the_hold_on_that_segment():
    database = _database()
    first, second = DliPcb(database, "A"), DliPcb(database, "A")
    held = first.call("GHU", b"", [_account("100001")]).io_area
    second_held = second.call("GHU", b"", [_account("100001")]).io_area
    assert second.call("DLET", second_held, []).status == "  "

    assert first.call("REPL", held, []).status == "DJ"
    assert first.call("DLET", held, []).status == "DJ"
    result = first.call("GN", b"", [b"ACCOUNT  "])
    assert (result.status, result.io_area[:6]) == ("  ", b"100002")
