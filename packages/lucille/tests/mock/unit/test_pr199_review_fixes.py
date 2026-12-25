"""Regression tests for PR #199 code-review fixes."""

from __future__ import annotations

import json
import os
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.agent import MockyTools
from lucille.mock.analysis.loops import LoopGuard
from lucille.mock.analysis.mock_contracts import (
    _clean_body_lines,
    _statement_written_targets,
)
from lucille.mock.analysis.mock_surface import BoundarySite
from lucille.mock.dsl.generator._context import ProgramContext
from lucille.mock.dsl.generator.cics import _accept_loop_end_lines
from lucille.mock.dsl.parser import parse_cut_all_errors
from lucille.mock.jobstream.runner import JobRun
from lucille.mock.jobstream.sort_tasks import (
    JoinPlan,
    generate_records,
    iebgener_plan,
    join_plan,
    join_records,
)
from lucille.mock.jobstream.utilities import (
    UtilityGap,
    control_statements,
    outrec_width,
    sort_data,
)
from lucille.mock.model import MockCategory
from lucille.mock.report.branch_coverage import _perform_point, _phrase_point
from lucille.mock.report.coverage import (
    CoverageReport,
    _exact_normalized_map,
    map_coverage_to_original,
)
from lucille.mock.report.l4_oracle import _split_records, _spool_text
from lucille.mock.runner.jobs import RECORDED_MARK, _TailBuffer
from lucille.mock.runtime.binary_cache import (
    cache_is_private,
    lookup_binary,
    store_binary,
)
from lucille.mock.runtime.broker import (
    MAX_REQUEST_BYTES,
    REQ_END_PREFIX,
    REQ_PART_PREFIX,
    _ChunkAssembler,
)
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine, translate_db2_sql
from lucille.mock.splicer.broker_splice import _receive_chunked_response_lines
from lucille.mock.splicer.orchestrator import _Splice


def test_agent_mutate_list_only_omits_json_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "prog.cbl").write_text("", encoding="utf-8")
    tools = MockyTools(tmp_path)
    captured: dict[str, object] = {}

    def fake_run(
        command: str,
        argv: list[str],
        *,
        stdout_json: bool = False,
        report_flag: str | None = None,
        files: tuple[tuple[str, str], ...] = (),
    ) -> dict[str, object]:
        captured["command"] = command
        captured["argv"] = argv
        captured["report_flag"] = report_flag
        return {"exit_code": 0}

    monkeypatch.setattr(tools, "_run", fake_run)
    tools.mutate_tests("prog.cbl", list_only=True)
    assert "--list" in captured["argv"]  # type: ignore[operator]
    assert captured["report_flag"] is None


def test_agent_run_collects_per_suite_branch_coverage_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = MockyTools(tmp_path)

    def fake_start(full: list[str]) -> object:
        idx = full.index("--branch-coverage")
        base = Path(full[idx + 1])
        per_suite = base.with_name(f"{base.stem}.alpha.json")
        per_suite.write_text(json.dumps({"branches": 2}), encoding="utf-8")
        return object()

    def fake_wait(command: str, proc: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["lu"], 0, "", "")

    monkeypatch.setattr(tools, "_start", fake_start)
    monkeypatch.setattr(tools, "_wait", fake_wait)
    res = tools._run("run", ["run"], files=[("--branch-coverage", "branch_coverage")])
    assert res["branch_coverage"] == {"alpha": {"branches": 2}}


def test_exact_normalized_map_handles_preceding_comment_before_replacement() -> None:
    normalized = [
        "      *> user comment",
        "           READ F INTO REC",
        "               AT END",
        "                   MOVE 'Y' TO EOF",
        "           END-READ",
    ]
    instrumented = [
        "      *> user comment",
        "      *>            READ F INTO REC",
        "      *>                AT END",
        "      *>                    MOVE 'Y' TO EOF",
        "      *>            END-READ",
        "           MOVE 'Y' TO EOF",
    ]
    origins: list[int | None] = [1, 2, 3, 4, 5, 2]
    mapped = _exact_normalized_map(instrumented, normalized, origins)
    assert mapped[6] == 4


def test_map_coverage_to_original_uses_source_location_map() -> None:
    report = CoverageReport(
        covered_lines={1},
        uncovered_lines=set(),
        total_executable=1,
        total_covered=1,
    )
    mapped = map_coverage_to_original(
        report,
        ["           MOVE 1 TO A"],
        ["           MOVE 1 TO A"],
        ["      * hdr", "      * hdr2", "           MOVE 1 TO A"],
        line_origins=[1],
        source_location_map={1: ("<main>", 3)},
    )
    assert [(m.line, m.covered) for m in mapped] == [(3, True)]


def test_branch_coverage_phrase_same_line_and_empty_perform_not_measurable() -> None:
    same_line_stmt = SimpleNamespace(line=10)
    node = SimpleNamespace(
        statement_type="COMPUTE",
        on_size_error=[same_line_stmt],
        not_on_size_error=[same_line_stmt],
    )
    pt = _phrase_point(node, 10)
    assert pt is not None
    assert pt.not_measurable is not None

    perf = SimpleNamespace(
        until_condition="EOF = 'Y'",
        test_timing="BEFORE",
        inline_statements=[SimpleNamespace(line=None)],
    )
    perf_pt = _perform_point(perf, 20)
    assert perf_pt is not None
    assert perf_pt.not_measurable is not None


def test_l4_oracle_split_records_marker_aligned_and_lf_only() -> None:
    # 133 records of 80 bytes: divisible by both 133 and 80, but markers align at 80.
    rec0 = "__LUCILLE__:CASE:1:PASS".ljust(80)
    rec1 = "__LUCILLE__:CASE:2:PASS".ljust(80)
    other = " " * 80
    blob = rec0 + rec1 + other * 131
    lines = _split_records(blob).split("\n")
    assert len(lines) == 133
    assert lines[0] == "__LUCILLE__:CASE:1:PASS"
    assert lines[1] == "__LUCILLE__:CASE:2:PASS"

    spool = _spool_text(b"__LUCILLE__:FAIL:A\x0cB\n")
    assert spool is not None
    assert (
        spool.count("\n") == 2
    )  # trailing newline + original newline, not split on \x0c


def test_tail_buffer_detects_marker_across_chunks_and_eviction() -> None:
    buf = _TailBuffer(50, marker=RECORDED_MARK)
    half = len(RECORDED_MARK) // 2
    buf.append("prefix " + RECORDED_MARK[:half])
    buf.append(RECORDED_MARK[half:] + " recorded 1, skipped 0\n")
    buf.append("x" * 200)
    assert RECORDED_MARK not in buf.text()
    assert buf.saw_marker()


def test_chunk_assembler_bounds_empty_parts_and_overflowed_seqs() -> None:
    asm = _ChunkAssembler()
    for _ in range(MAX_REQUEST_BYTES + 10):
        asm.add_part(f"{REQ_PART_PREFIX}1|")
    req, err = asm.finish(f"{REQ_END_PREFIX}1|")
    assert req is None
    assert err is not None and err.status == "ERR"

    for seq in range(2, 600):
        asm.mark_overflow(seq)
    assert len(asm._overflowed) <= 256


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permissions only")
def test_binary_cache_store_strips_group_write_bits(tmp_path: Path) -> None:
    src = tmp_path / "prog"
    src.write_bytes(b"\x7fELF" + b"\x00" * 16)
    os.chmod(src, 0o775)
    cache = tmp_path / "cache"
    stored = store_binary("k" * 64, src, cache_dir=cache)
    assert stored is not None
    assert cache_is_private(cache, "k" * 64)
    dest = tmp_path / "out_prog"
    assert lookup_binary("k" * 64, dest, cache_dir=cache) is True
    assert dest.read_bytes() == src.read_bytes()


def test_broker_splice_chunked_response_checks_overflow() -> None:
    lines = _receive_chunked_response_lines()
    joined = "\n".join(lines)
    assert 'MOVE "N" TO UT-BROKER-OVF' in joined
    assert 'AND UT-BROKER-OVF = "N"' in joined
    assert 'MOVE "Y" TO UT-BROKER-OVF' in joined
    assert "MOVE 16 TO RETURN-CODE" in joined


def test_splice_same_line_insertions_preserve_order() -> None:
    s = object.__new__(_Splice)
    s.lines = ["LINE-1", "LINE-2"]
    s.spans = []
    s.insertions = [(1, ["INS-A"]), (1, ["INS-B"])]
    assert s.apply() == ["LINE-1", "INS-A", "INS-B", "LINE-2"]


def test_cics_accept_loop_end_skips_high_values_for_numeric_target() -> None:
    site = BoundarySite(
        category=MockCategory.ACCEPT,
        label="ACCEPT",
        keys=("WS-NUM",),
        match_text=None,
        paragraph_name="LOOP-PARA",
        line=10,
        nested=False,
        statement=None,
        accept_target="WS-NUM",
    )
    ctx = ProgramContext(
        lines=[],
        statement_starts=[],
        pictures={"WS-NUM": "9(4)"},
        looped=({"LOOP-PARA"}, {10}),
        guards=[
            LoopGuard(
                paragraphs=frozenset({"LOOP-PARA"}),
                statement_ids=frozenset(),
                words=frozenset({"WS-NUM"}),
            )
        ],
    )
    out = _accept_loop_end_lines(site, ctx, tally="UT-TALLY")
    assert all("HIGH-VALUES" not in ln for ln in out)
    assert any("TODO:" in ln for ln in out)


def test_parse_cut_all_errors_recovers_after_empty_provider_and_hook() -> None:
    cut = (
        'TESTSUITE "S"\n'
        'PROGRAM "P.cbl"\n'
        "PROVIDER EMPTY\n"
        'TESTCASE "AFTER-PROV"\n'
        "    PERFORM MAIN\n"
        'TESTCASE "SECOND"\n'
        "    PERFORM MAIN\n"
    )
    suite, errors = parse_cut_all_errors(cut)
    assert suite is None
    # Empty PROVIDER raises once; current_provider is cleared so subsequent
    # TESTCASE does not cascade with "inside PROVIDER" errors.
    assert any("PROVIDER" in str(e) for e in errors)
    assert not any("inside PROVIDER" in str(e) for e in errors)


def test_mock_contracts_free_format_col7_and_set_groups() -> None:
    cleaned = _clean_body_lines(
        [
            'MOVE "/tmp/out" TO WS-PATH',
            "MOVE '*' TO WS-FLAG",
            "* comment line",
        ]
    )
    assert cleaned == ['MOVE "/tmp/out" TO WS-PATH', "MOVE '*' TO WS-FLAG"]
    targets = _statement_written_targets(
        {
            "statement_type": "SET",
            "targets": ["A"],
            "groups": [{"targets": ["B", "C"]}],
        }
    )
    assert targets == ["A", "B", "C"]


def test_db2_order_by_case_and_subquery_and_duration_errors() -> None:
    engine = Db2SqliteEngine()
    engine.load_ddl("CREATE TABLE T (ID CHAR(4), VAL CHAR(4));")
    engine.seed_rows("T", [{"ID": "A", "VAL": "1"}, {"ID": "B", "VAL": "2"}])
    res = engine.execute_sql(
        "SELECT ID INTO :OUT FROM T "
        "ORDER BY CASE WHEN ID = 'A   ' THEN 1 ELSE NULL END ASC "
        "FETCH FIRST 1 ROW ONLY"
    )
    assert res.sqlcode == 0
    assert res.outputs["OUT"].strip() == "A"

    t = translate_db2_sql(
        "SELECT ID INTO :OUT FROM T "
        "ORDER BY (SELECT VAL FROM T ORDER BY VAL FETCH FIRST 1 ROW ONLY)",
        engine.schema_map,
    )
    assert t.sql.count("COLLATE EBCDIC") >= 2
    assert t.sql.count("NULLS LAST") >= 2


def test_jobstream_sort_tasks_and_gdg_fixes(tmp_path: Path) -> None:
    from lucille.mock.jobstream.gdg import GdgGenerations

    stmts = control_statements(
        [
            " JOINKEYS FILE=F1,FIELDS=(1,3,A)",
            " JOINKEYS FILE=F2,FIELDS=(1,3,A)",
            " REFORMAT FIELDS=(?,F1:1,3,F2:4,3,?)",
        ]
    )
    plan = join_plan(stmts)
    assert plan is not None
    # Line-framed inputs with trailing \n must not leak \n into keys or output
    joined = join_records(plan, b"A1 \n", b"A1 XYZ\n", (None, None))
    assert b"\n" not in joined
    assert joined == b"BA1 XYZB"

    # Repeated ? at the same index matches JoinPlan.width
    dup_plan = JoinPlan(
        keys={"F1": [(1, 2)], "F2": [(1, 2)]},
        reformat=[("F1", 1, 2)],
        indicator_at=[0, 0],
    )
    out = dup_plan.join([b"AB"], [b"AB"])
    assert len(out[0]) == dup_plan.width

    # IEBGENER strips \n on line-framed inputs and validates operands
    fields = iebgener_plan([" RECORD FIELD=(4,1,,1)"])
    assert fields is not None
    gen_out = generate_records(fields, b"AB\n", None, 4)
    assert gen_out == b"AB  "

    for bad in [
        [" RECORD FIELD=(4,1,,BAD)"],
        [" RECORD FIELD=(0,1,,1)"],
        [" RECORD"],
    ]:
        with pytest.raises(UtilityGap):
            iebgener_plan(bad)

    # FL NaN is rejected
    nan_rec = struct.pack(">f", float("nan")) + b"X"
    with pytest.raises(UtilityGap, match="NaN"):
        sort_data(nan_rec, control_statements([" SORT FIELDS=(1,4,FL,A)"]), 5)

    # outrec_width supports INREC
    assert outrec_width(control_statements([" INREC FIELDS=(1,4,C'XY')"]), "INREC") == 6

    # Unwritten (+1) reports an error in _input_file instead of falling back to (0)
    jr = object.__new__(JobRun)
    jr.gdg = GdgGenerations()
    jr.gdg_previous = {}
    jr.gdg_unavailable = {}
    jr.aliases = {}
    base_file = tmp_path / "MY.GDG"
    base_file.write_bytes(b"GEN0\n")
    jr.datasets = {"MY.GDG": base_file}
    jr.deleted = set()
    jr.steps_dir = tmp_path
    dd = SimpleNamespace(
        is_dummy=False,
        is_instream=False,
        sysout=None,
        dataset="MY.GDG(+1)",
    )
    target, err = jr._input_file("STEP2", "INDD", [dd], False)
    assert target is None
    assert err is not None and "was not written" in err
