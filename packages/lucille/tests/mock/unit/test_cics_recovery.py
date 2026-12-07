"""What a CICS backout puts back (`lucille.mock.runtime.cics_recovery`)."""

from collections import deque

from lucille.defs.api import parse_csd
from lucille.mock.runtime.cics_recovery import Recoverable, UnitOfWork
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore

CSD = """\
DEFINE FILE(ACCTS) GROUP(G) DSNAME(A.KSDS) RECOVERY(ALL)
DEFINE FILE(CARDS) GROUP(G) DSNAME(C.KSDS) RECOVERY(BACKOUTONLY)
DEFINE FILE(USERS) GROUP(G) DSNAME(U.KSDS) RECOVERY(NONE)
DEFINE FILE(LOGS) GROUP(G) DSNAME(L.KSDS)
DEFINE TSMODEL(M1) GROUP(G) PREFIX(SAV+X) RECOVERY(YES)
DEFINE TSMODEL(M2) GROUP(G) PREFIX(TMP) RECOVERY(NO)
DEFINE TDQUEUE(AUDT) GROUP(G) RECOVSTATUS(LOGICAL)
DEFINE TDQUEUE(PRNT) GROUP(G) RECOVSTATUS(NO)
"""


def test_the_csd_says_what_is_recoverable() -> None:
    found = Recoverable()
    found.read_csd(parse_csd(CSD).resources)
    assert found.files == {"ACCTS", "CARDS"}
    assert found.td_queues == {"AUDT"}
    assert found.ts_queue("SAV1X") and found.ts_queue("SAVZXTRA")
    assert not found.ts_queue("SAV1") and not found.ts_queue("TMP1")


def test_a_backout_restores_the_order_of_records_under_one_alternate_key() -> None:
    store = VsamStore()
    spec = VsamFileSpec(
        "F",
        4,
        VsamKeySpec("PRIMARY", 0, 2),
        (VsamKeySpec("ALT", 2, 2, duplicates=True),),
    )
    store.define_file(spec)
    store.stage_records("F", [b"01AA", b"02AA"])
    store.open("F", "I-O")
    unit = UnitOfWork()
    unit.before_file(store, "F")
    store.delete("F", b"01")
    store.write("F", b"01AA")  # now after 02 under AA
    store.write("F", b"03BB")
    assert store.unload_records("F", key_name="ALT") == [b"02AA", b"01AA", b"03BB"]
    assert unit.backout(store, {}, {}) == ["file F"]
    assert store.unload_records("F", key_name="ALT") == [b"01AA", b"02AA"]
    # A second backout has nothing left to put back.
    assert unit.backout(store, {}, {}) == []


def test_queues_come_back_as_they_were_and_new_ones_go() -> None:
    ts: dict[str, list[str]] = {"SAV1": ["a"]}
    td: dict[str, deque[str]] = {}
    unit = UnitOfWork()
    unit.before_ts(ts, "SAV1")
    unit.before_td(td, "AUDT")
    ts["SAV1"].append("b")
    td["AUDT"] = deque(["x"])
    unit.before_ts(ts, "SAV1")  # the first copy is the one kept
    assert unit.backout(None, ts, td) == ["TS queue SAV1", "TD queue AUDT"]
    assert ts == {"SAV1": ["a"]} and td == {}


# -- CodeRabbit round 1 on PR 125 ---------------------------------------------


def test_a_later_definition_takes_recovery_away() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd(
            "DEFINE FILE(F) GROUP(A) DSNAME(OLD) RECOVERY(ALL)\n"
            "DEFINE TDQUEUE(Q) GROUP(A) RECOVSTATUS(LOGICAL)\n"
        ).resources
    )
    found.read_csd(
        parse_csd(
            "DEFINE FILE(F) GROUP(B) DSNAME(NEW) RECOVERY(NONE)\n"
            "DEFINE TDQUEUE(Q) GROUP(B) RECOVSTATUS(NO)\n"
        ).resources
    )
    assert found.files == set() and found.td_queues == set()


def test_the_most_specific_tsmodel_decides() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd(
            "DEFINE TSMODEL(M1) GROUP(G) PREFIX(SAV) RECOVERY(YES)\n"
            "DEFINE TSMODEL(M2) GROUP(G) PREFIX(SAVE) RECOVERY(NO)\n"
        ).resources
    )
    assert found.ts_queue("SAV1")
    assert not found.ts_queue("SAVE1")


def test_trailing_generic_characters_of_a_prefix_do_not_count() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd("DEFINE TSMODEL(M1) GROUP(G) PREFIX(SAV++) RECOVERY(YES)\n").resources
    )
    assert found.ts_queue("SAV") and found.ts_queue("SAVXY")


def test_xprefix_is_the_prefix_in_hexadecimal() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd(
            "DEFINE TSMODEL(M) GROUP(G) XPREFIX(E2C1E5) RECOVERY(YES)\n"
        ).resources
    )
    assert found.ts_queue("SAV1")
    assert not found.ts_queue("M1")


def test_a_redefined_tsmodel_drops_its_old_prefix() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd(
            "DEFINE TSMODEL(M) GROUP(G) PREFIX(SAV) RECOVERY(YES)\n"
            "DEFINE TSMODEL(M) GROUP(H) PREFIX(TMP) RECOVERY(NO)\n"
        ).resources
    )
    assert not found.ts_queue("SAV1")
    assert not found.ts_queue("TMP1")


def test_a_lower_case_xprefix_matches_as_prefix_does() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd(
            "DEFINE TSMODEL(M) GROUP(G) XPREFIX(818283) RECOVERY(YES)\n"
        ).resources
    )
    assert found.ts_queue("ABC1")


def test_an_xprefix_character_upper_case_would_double_is_kept() -> None:
    found = Recoverable()
    found.read_csd(
        parse_csd("DEFINE TSMODEL(M) GROUP(G) XPREFIX(59) RECOVERY(YES)\n").resources
    )
    assert not found.ts_queue("SS1")
