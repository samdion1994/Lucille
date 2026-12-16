"""CodeRabbit's review of PR 142 (bug hunt 1209b fixes): the `lu mock`
points."""

from __future__ import annotations

import time
from pathlib import Path

from lucille.mock.dsl.generator.ims import _end_reply_condition
from lucille.mock.dsl.generator.state import _QUALIFIED, _written
from lucille.mock.jobstream.app import _control_like
from lucille.mock.jobstream.app_diff import _changed_programs
from lucille.mock.jobstream.runner import JobRun
from lucille.mock.runtime.cics_session import _protected
from lucille.mock.runtime.db2_sqlite import _db2_like, like_pattern_vars
from lucille.mock.splicer.broker_splice import broker_dispatch_lines
from lucille.mock.splicer.real_files import variable_records


def test_like_keeps_db2_semantics() -> None:
    assert _db2_like("a%", "ann") == 1
    assert _db2_like("A%", "ann") == 0  # case as written
    assert _db2_like("_n%", "ann") == 1
    assert _db2_like("%n", "ann") == 1
    assert _db2_like("a!%", "a%", "!") == 1
    assert _db2_like("a!%", "ab", "!") == 0
    assert _db2_like("%", "") == 1 and _db2_like("_", "") == 0
    assert _db2_like("a%  ", "ann") == 0  # a padded pattern wants the blanks
    assert _db2_like(None, "x") is None


def test_like_with_many_wildcards_is_fast() -> None:
    started = time.monotonic()
    assert _db2_like("%a" * 24 + "b", "a" * 29) == 0
    assert time.monotonic() - started < 0.5


def test_like_pattern_host_variables_are_found() -> None:
    sql = "SELECT 1 FROM T WHERE NAME LIKE :WS-NAME AND X = :WS-X AND Y LIKE 'A%'"
    assert like_pattern_vars(sql) == frozenset({"WS-NAME"})


def test_a_like_pattern_is_sent_with_its_trailing_blanks() -> None:
    lines = broker_dispatch_lines(
        "SQL", "SELECT ...", in_fields=["WS-NAME", "WS-X"], untrimmed={"WS-NAME"}
    )
    text = "\n".join(lines)
    assert "FUNCTION SUBSTITUTE(WS-NAME" in text  # no TRIM TRAILING
    assert "FUNCTION TRIM(WS-X TRAILING)" in text
    assert '"|" DELIMITED BY SIZE' in text  # the closing bar keeps the blanks


def test_lf_bytes_inside_fixed_records_are_data() -> None:
    assert variable_records(b"A\nBCCDDE", 4) == [b"A\nBC", b"CDDE"]
    assert variable_records(b"AB\nCD\n", 4) == [b"AB", b"CD"]


def test_control_folders_count_only_below_the_application(tmp_path: Path) -> None:
    root = tmp_path / "control" / "project"
    assert _control_like(root / "ctl" / "REPROCT.ctl", root)
    assert not _control_like(root / "scripts" / "REPROCT", root)


def test_a_changed_copybook_maps_to_no_program() -> None:
    assert _changed_programs(["src/PAY.cbl"]) == {"PAY"}
    assert _changed_programs(["copybooks/PAY.cpy"]) is None
    # a README changed with PAY: PAY must still have run
    assert _changed_programs(["src/PAY.cbl", "README.md"]) == {"PAY"}


def test_every_arithmetic_receiver_is_recorded() -> None:
    add = type("AddStatement", (), {})()
    add.targets, add.target, add.givings, add.giving = (
        ["WS-A", "WS-B"],
        "WS-A",
        [],
        None,
    )
    assert _written(add) == ["WS-A", "WS-B"]
    add.givings, add.giving = ["WS-C"], "WS-C"
    assert _written(add) == ["WS-C"]
    assert _QUALIFIED.search("CNT OF A") and not _QUALIFIED.search("CNT")


def test_a_space_attribute_unprotects() -> None:
    assert not _protected(["PROT"], " ")  # DFHBMUNP in the mock DFHBMSCA
    assert _protected(["PROT"], "\x00")  # LOW-VALUES keeps the map's


def test_a_site_local_tally_ends_after_its_own_first_call() -> None:
    def condition(tally: str) -> str:
        return _end_reply_condition(
            None,  # type: ignore[arg-type]
            "UT-FUNC",
            ['"GNP "'],
            (),
            {},
            ["GN  ", "GNP "],
            tally,
            None,  # type: ignore[arg-type]
        )

    assert condition("UT-SITE-TALLY").startswith("UT-SITE-TALLY > 1 AND")
    assert condition("UT-TALLY-1").startswith("UT-TALLY-1 > 2 AND")


def _job() -> JobRun:
    from lucille.mock.jobstream.gdg import GdgGenerations

    job = object.__new__(JobRun)
    job.gdg_previous, job.gdg_previous_layout, job.gdg_unavailable = {}, {}, {}
    job.gdg, job.gdg_previous_unsplit = GdgGenerations(), set()
    return job


def test_a_utility_reading_generation_zero_keeps_its_records() -> None:
    job = _job()
    job.gdg_previous["G.H"] = [b"A", b"B"]
    job.gdg_previous_layout["G.H"] = (True, None)
    assert job.previous_generation("G.H(0)", "G.H", None, False) == b"A\nB\n"
    job.gdg_previous_layout["G.H"] = (False, 3)
    assert job.previous_generation("G.H(0)", "G.H", None, False) == b"A  B  "


def test_an_unavailable_generation_zero_is_reported() -> None:
    job = _job()
    job.gdg_unavailable["G.H"] = "the GDG had no generation when the job started"
    gap = job.previous_generation_gap("G.H(0)", "G.H")
    assert gap is not None and "no generation" in gap
    assert job.previous_generation_gap("G.H(+1)", "G.H") is None


def test_a_request_too_long_for_the_buffer_stops_the_run() -> None:
    # CodeRabbit on PR 142: a 4096-byte request cut short bound the later
    # inputs as NULL and answered without an error.
    from lucille.mock.splicer.broker_splice import broker_dispatch_lines

    lines = broker_dispatch_lines(
        "SQL", "SELECT 1", in_fields=["WS-A", "WS-B"], out_fields=[]
    )
    strings = sum(1 for line in lines if line.strip() == "END-STRING")
    overflows = sum(1 for line in lines if "ON OVERFLOW" in line)
    assert strings == overflows > 0
    stop = lines.index("               STOP RUN")
    display = next(i for i, x in enumerate(lines) if "TRIM(UT-BROKER-REQ" in x)
    assert stop < display


def test_an_old_generation_keeps_its_own_layout_for_a_utility() -> None:
    # CodeRabbit round 3: copying (0) took the new generation's framing.
    job = _job()
    job.layouts, job.lrecls = {"PROD.G": False}, {"PROD.G": 4}
    job.gdg_previous["PROD.G"] = [b"AA", b"BB"]
    job.gdg_previous_layout["PROD.G"] = (True, None)
    assert job._layout_of("PROD.G(0)") == (True, None)
    assert job._layout_of("PROD.G(+1)") == (False, 4)


def test_one_function_ending_two_ways_on_one_pcb_is_not_gated() -> None:
    # round 3: alternative GN loops (until GB, until GE) on one PCB
    from lucille.mock.dsl.generator.ims import _overlapping

    replies = {("GB",): ['"GN"'], ("GE",): ['"GN"']}
    assert _overlapping(replies, {"GN": {"DBPCB"}})
    assert not _overlapping(replies, {"GN": {"IOPCB", "DBPCB"}})
    assert not _overlapping({("GB",): ['"GN"'], ("GE",): ['"GNP"']}, {})
