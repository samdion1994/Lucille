"""Targeted edge-case unit tests for refactored mock runtime/CLI/report/splicer helpers."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.cobol.api import parse_cobol
from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.cli.commands.debug import _launch_debug_session, _print_debug_checks
from lucille.mock.cli.commands.mutate import (
    _cmd_mutate_list,
    _mutation_exit_code,
    _print_mutant_progress,
)
from lucille.mock.debug.variable_map import (
    _COB_FLAG_NO_SIGN_NIBBLE,
    _COB_FLAG_SIGN_LEADING,
    _COB_FLAG_SIGN_SEPARATE,
    _COB_TYPE_NUMERIC_DISPLAY,
    _COB_TYPE_NUMERIC_PACKED,
    _UNDECODABLE,
    _item_layout,
)
from lucille.mock.engine.checks import StaticCheckResult, expand_real_files
from lucille.mock.engine.mainframe_export import wrap_long_display_lines
from lucille.mock.jobstream.conditions import ConditionError, if_true
from lucille.mock.jobstream.idcams import Idcams, VsamCluster
from lucille.mock.jobstream.runner import JobOptions, JobRun
from lucille.mock.jobstream.utilities import UtilityGap
from lucille.mock.model import (
    FileCheck,
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
    RealFile,
)
from lucille.mock.project.ai_mode import _rewrite_config
from lucille.mock.report.html_report import _call_graph_svg
from lucille.mock.report.journal import JournalError, parse_batch
from lucille.mock.report.test_report import _findings
from lucille.mock.splicer.captures import plan_captures
from lucille.mock.splicer.injector import _call_using_literals

# ---------------------------------------------------------------------------
# 1. report/test_report.py::_findings & scenario / case / structure helpers
# ---------------------------------------------------------------------------


def test_findings_scenario_gaps_hand_covered_and_overflow() -> None:
    """Covers origin['line'] hand-covered arms, arm_key regex fallback, and >8 truncation."""
    details: list[dict[str, Any]] = []
    # 9 missed arms covered by hand (via origin["line"] not in uncoveredLines)
    for i in range(1, 10):
        details.append(
            {
                "status": "missed",
                "parent_proc": "MAIN-PARA",
                "arm_key": f"MAIN-PARA@{i * 10}:1/THEN",
                "origin": {"line": i * 10},
                "reason": "unsolved",
            }
        )
    # 9 missed arms still uncovered (falling back to arm_key regex for line)
    for i in range(1, 10):
        details.append(
            {
                "status": "missed",
                "parent_proc": "CALC-PARA",
                "arm_key": f"CALC-PARA@{100 + i}:4/ELSE",
                "reason": "EVALUATE@405/WHEN#1: no value",
            }
        )
    details.append({"status": "covered", "arm_key": "MAIN-PARA@5:1/THEN"})

    coverage = {"uncoveredLines": [101, 102, 103, 104, 105, 106, 107, 108, 109]}
    scenario_coverage = {"total_arms": 20, "details": details}

    findings = _findings(
        cases=[],
        assertions=[],
        paragraphs=[],
        rules=[],
        rules_available=False,
        lint_problems=[],
        risks=[],
        coverage=coverage,
        mutation=None,
        scenario_coverage=scenario_coverage,
        program_lines=[],
    )
    by_cat = {f["category"]: f for f in findings}
    assert "scenario-gap" in by_cat
    assert "scenario-gap-covered-by-hand" in by_cat
    assert "; and 1 more" in by_cat["scenario-gap"]["detail"]
    assert "never ran" in by_cat["scenario-gap"]["title"]
    assert "; and 1 more" in by_cat["scenario-gap-covered-by-hand"]["detail"]
    assert len(by_cat["scenario-gap-covered-by-hand"]["items"]) == 9

    # Without coverage, all missed arms stay in scenario-gap with the no-coverage wording
    findings_no_cov = _findings(
        cases=[],
        assertions=[],
        paragraphs=[],
        rules=[],
        rules_available=False,
        lint_problems=[],
        risks=[],
        coverage=None,
        mutation=None,
        scenario_coverage=scenario_coverage,
        program_lines=[],
    )
    cats_no_cov = [f["category"] for f in findings_no_cov]
    assert cats_no_cov == ["scenario-gap"]
    assert "run with coverage" in findings_no_cov[0]["title"]


def test_findings_crashed_no_assertion_structure_and_dialect_sort_order() -> None:
    """Covers crashed case, 0-assertion pass, dead/untested paragraphs, and dialect risks."""
    cases = [
        {
            "name": "boom",
            "line": 20,
            "status": "crashed",
            "failures": [],
            "assertions": {"total": 1},
        },
        {
            "name": "empty-pass",
            "line": 30,
            "status": "passed",
            "failures": [],
            "assertions": {"total": 0},
        },
    ]
    paragraphs = [
        {
            "name": "DEAD-PARA",
            "line": 50,
            "unreachable": True,
            "reachedBy": [],
            "isLeadingSentences": False,
        },
        {
            "name": "UNTESTED-PARA",
            "line": 40,
            "unreachable": False,
            "reachedBy": [],
            "isLeadingSentences": False,
        },
        {
            "name": "LEADING",
            "line": 10,
            "unreachable": False,
            "reachedBy": [],
            "isLeadingSentences": True,
        },
    ]
    risks = [
        {
            "severity": "medium",
            "code": "COMP_OVERFLOW",
            "line": 15,
            "message": "binary truncation",
            "detail": "IBM TRUNC(BIN)",
        },
        {
            "severity": "low",
            "code": "IGNORED_LOW",
            "line": 5,
            "message": "low",
            "detail": "ignored",
        },
    ]
    findings = _findings(
        cases=cases,
        assertions=[],
        paragraphs=paragraphs,
        rules=[],
        rules_available=False,
        lint_problems=[],
        risks=risks,
        coverage=None,
        mutation=None,
        scenario_coverage=None,
        program_lines=[],
    )
    summary = [(f["severity"], f["category"], f.get("line")) for f in findings]
    assert summary == [
        ("high", "test-failure", 20),
        ("medium", "dialect", 15),
        ("medium", "no-assertion", 30),
        ("medium", "untested-paragraph", 40),
        ("low", "dead-code", 50),
    ]


# ---------------------------------------------------------------------------
# 2. report/html_report.py::_call_graph_svg & helpers
# ---------------------------------------------------------------------------


def test_call_graph_svg_empty_and_complex_graph() -> None:
    """Covers empty graph, BFS depth, backward GO TO curve, deduped external CALLs, truncation, and XSS escaping."""
    assert _call_graph_svg({"nodes": [], "edges": [], "externalCalls": []}) == ""

    long_name = "VERY-LONG-PARAGRAPH-NAME-OVER-24-CHARS"
    graph = {
        "nodes": [
            {
                "name": "ENTRY-PARA",
                "entry": True,
                "unreachable": False,
                "testedBy": ["case-1"],
                "line": 10,
            },
            {
                "name": long_name,
                "entry": False,
                "unreachable": False,
                "testedBy": [],
                "line": 20,
            },
            {
                "name": "DEAD-PARA",
                "entry": False,
                "unreachable": True,
                "testedBy": [],
                "line": 30,
            },
        ],
        "edges": [
            {"source": "ENTRY-PARA", "target": long_name, "type": "PERFORM"},
            # Backward edge (x2 <= x1) triggers the right-side loop curve
            {"source": long_name, "target": "ENTRY-PARA", "type": "GO_TO"},
        ],
        "externalCalls": [
            {"from": "ENTRY-PARA", "program": "<XSS>&SUB"},
            {"from": "ENTRY-PARA", "program": "<XSS>&SUB"},  # duplicate deduped
        ],
    }
    svg = _call_graph_svg(graph)
    assert '<g class="n ok entry"' in svg
    assert '<g class="n untested"' in svg
    assert '<g class="n dead"' in svg
    assert '<g class="n ext"' in svg
    assert f">{long_name[:23]}…</text>" in svg
    assert '<path class="perform"' in svg
    assert '<path class="goto"' in svg
    assert svg.count('<path class="call"') == 1
    assert "&lt;XSS&gt;&amp;SUB" in svg
    assert "<XSS>" not in svg


# ---------------------------------------------------------------------------
# 3. splicer/injector.py::_call_using_literals & operand helpers
# ---------------------------------------------------------------------------


def test_call_using_literals_address_of_separators_end_words_and_fallbacks() -> None:
    """Covers ADDRESS/LENGTH OF, commas/semicolons, end-words, stray parens, and mismatches."""
    stmt = (
        'CALL "X" USING ADDRESS OF WS-A, LENGTH OF WS-B; "LIT" RETURNING WS-RC END-CALL'
    )
    assert _call_using_literals(stmt, ["ADDRESS OF WS-A", "LENGTH OF WS-B", "LIT"]) == [
        None,
        None,
        '"LIT"',
    ]

    # ON EXCEPTION stops USING scanning before trailing tokens
    stmt_exc = 'CALL "X" USING WS-A "OK" ON EXCEPTION DISPLAY "ERR" END-CALL'
    assert _call_using_literals(stmt_exc, ["WS-A", "OK"]) == [None, '"OK"']

    # Stray closing paren before an operand returns all-None
    assert _call_using_literals('CALL "X" USING ) "LIT"', ["LIT"]) == [None]

    # Unbalanced subscript paren returns all-None
    assert _call_using_literals(
        'CALL "X" USING WS-TAB(1 "LIT"', ["WS-TAB(1", "LIT"]
    ) == [
        None,
        None,
    ]

    # Count mismatch, literal mismatch, and operand-key mismatch all return all-None
    assert _call_using_literals('CALL "X" USING "LIT"', ["LIT", "EXTRA"]) == [
        None,
        None,
    ]
    assert _call_using_literals('CALL "X" USING "LIT"', ["OTHER"]) == [None]
    assert _call_using_literals('CALL "X" USING WS-A "LIT"', ["WS-B", "LIT"]) == [
        None,
        None,
    ]


# ---------------------------------------------------------------------------
# 4. splicer/captures.py::plan_captures & helper error paths
# ---------------------------------------------------------------------------


def test_plan_captures_conflict_and_single_argument_error_paths() -> None:
    """Covers differing-layout conflict, unmirrorable literal, non-unique item, and non-DISPLAY group/table."""
    cobol = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. CAPTEST.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       01  WS-A PIC X(4).",
            "       01  WS-B PIC 9(8).",
            "       01  WS-TAB OCCURS 3 TIMES PIC X(2).",
            "       01  WS-GRP-BIN.",
            "           05 WS-PACKED PIC S9(5) COMP-3.",
            "       01  DUP-A.",
            "           05 WS-DUP PIC X(4).",
            "       01  DUP-B.",
            "           05 WS-DUP PIC X(4).",
            "       PROCEDURE DIVISION.",
            "       MAIN-PARA.",
            '           CALL "SUB1" USING WS-A.',
            '           CALL "SUB2" USING WS-B.',
            '           CALL "SUB3" USING X"FF".',
            '           CALL "SUB4" USING WS-DUP.',
            '           CALL "SUB5" USING WS-GRP-BIN.',
            "           STOP RUN.",
        ]
    )
    parsed = parse_cobol(cobol)
    assert parsed.ast is not None
    surface = analyze(parsed.ast)
    lines = cobol.split("\n")

    suite = MockTestSuite(
        name="cap-suite",
        test_cases=[
            MockTestCase(
                name="t1",
                perform_target="MAIN-PARA",
                mocks=[
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB1",
                        captures=[(1, "UT-CAP-SHARED")],
                    ),
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB2",
                        captures=[(1, "UT-CAP-SHARED")],
                    ),
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB3",
                        captures=[(1, "UT-CAP-HEX")],
                    ),
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB4",
                        captures=[(1, "UT-CAP-DUP")],
                    ),
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB5",
                        captures=[(1, "UT-CAP-GRP")],
                    ),
                ],
            )
        ],
    )
    plans, unresolved = plan_captures(parsed.ast, suite, surface, lines=lines)
    assert [p.target for p in plans] == ["UT-CAP-SHARED"]
    joined = "\n".join(unresolved)
    assert "whose layouts differ" in joined
    assert "cannot mirror" in joined
    assert "not a uniquely-named data item" in joined
    assert "non-DISPLAY data" in joined


# ---------------------------------------------------------------------------
# 5. engine/checks.py::expand_real_files & helpers
# ---------------------------------------------------------------------------


def test_expand_real_files_refusals_and_two_pass_deferral() -> None:
    """Covers FILE_CHECK_NOT_REAL, REAL_FILE_UNKNOWN, REAL_FILE_ALSO_MOCKED, REAL_FILE_MIXED_STATEMENT, and defer/only."""
    main_src = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. MAINPGM.",
            "       ENVIRONMENT DIVISION.",
            "       INPUT-OUTPUT SECTION.",
            "       FILE-CONTROL.",
            '           SELECT F1 ASSIGN TO "F1".',
            '           SELECT F2 ASSIGN TO "F2".',
            "       DATA DIVISION.",
            "       FILE SECTION.",
            "       FD  F1.",
            "       01  F1-REC PIC X(10).",
            "       FD  F2.",
            "       01  F2-REC PIC X(10).",
            "       PROCEDURE DIVISION.",
            "       MAIN-PARA.",
            "           OPEN INPUT F1 OUTPUT F2.",
            "           CLOSE F1 F2.",
            "           STOP RUN.",
        ]
    )
    sub_src = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. SUBPGM.",
            "       ENVIRONMENT DIVISION.",
            "       INPUT-OUTPUT SECTION.",
            "       FILE-CONTROL.",
            '           SELECT SUB-FILE ASSIGN TO "SUBF".',
            "       DATA DIVISION.",
            "       FILE SECTION.",
            "       FD  SUB-FILE.",
            "       01  SUB-REC PIC X(8).",
            "       PROCEDURE DIVISION.",
            "       SUB-PARA.",
            "           OPEN INPUT SUB-FILE.",
            "           CLOSE SUB-FILE.",
            "           GOBACK.",
        ]
    )
    main_ast = parse_cobol(main_src).ast
    sub_ast = parse_cobol(sub_src).ast
    assert main_ast is not None and sub_ast is not None
    main_surface = analyze(main_ast)
    sub_surface = analyze(sub_ast)

    # (a) FILE_CHECK_NOT_REAL + REAL_FILE_UNKNOWN
    suite_bad = MockTestSuite(
        name="s1",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN-PARA",
                real_files=[RealFile(file="NO-SUCH")],
                file_checks=[
                    FileCheck(file="F1", kind="EXPECT", path="f1.txt", line=7)
                ],
            )
        ],
    )
    probs = expand_real_files(
        suite_bad, [(None, main_ast, main_surface)], StaticCheckResult()
    )
    assert any("FILE_CHECK_NOT_REAL" in p for p in probs)
    assert any("REAL_FILE_UNKNOWN" in p for p in probs)

    # (b) REAL_FILE_ALSO_MOCKED
    suite_also = MockTestSuite(
        name="s2",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN-PARA",
                real_files=[RealFile(file="F1")],
                mocks=[MockDirective(category=MockCategory.OPEN, key="F1")],
            )
        ],
    )
    probs_also = expand_real_files(
        suite_also, [(None, main_ast, main_surface)], StaticCheckResult()
    )
    assert any("REAL_FILE_ALSO_MOCKED" in p for p in probs_also)

    # (c) REAL_FILE_MIXED_STATEMENT (OPEN INPUT F1 OUTPUT F2 with F1 real & F2 mocked)
    suite_mixed = MockTestSuite(
        name="s3",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN-PARA",
                real_files=[RealFile(file="F1")],
                mocks=[MockDirective(category=MockCategory.OPEN, key="F2")],
            )
        ],
    )
    probs_mixed = expand_real_files(
        suite_mixed, [(None, main_ast, main_surface)], StaticCheckResult()
    )
    assert any("REAL_FILE_MIXED_STATEMENT" in p for p in probs_mixed)

    # (d) Two-pass deferral: defer=True defers SUB-FILE, second pass resolves owner="SUBPGM"
    suite_defer = MockTestSuite(
        name="s4",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN-PARA",
                real_files=[RealFile(file="SUB-FILE")],
            )
        ],
    )
    out = StaticCheckResult()
    probs_pass1 = expand_real_files(
        suite_defer, [(None, main_ast, main_surface)], out, defer=True
    )
    assert probs_pass1 == []
    assert out.real_file_deferred == {"SUB-FILE"}

    probs_pass2 = expand_real_files(
        suite_defer,
        [("SUBPGM", sub_ast, sub_surface)],
        out,
        only=out.real_file_deferred,
    )
    assert probs_pass2 == []
    assert out.real_file_owners == {"SUB-FILE": "SUBPGM"}


# ---------------------------------------------------------------------------
# 6. engine/mainframe_export.py::_wrap_single_display_line
# ---------------------------------------------------------------------------


def test_wrap_long_display_lines_refusal_branches() -> None:
    """Covers parsed is None, final_budget <= 0, and mid_budget <= 0 in _wrap_single_display_line."""
    # Unrecognized DISPLAY args (no opening quote after DISPLAY)
    unrec = "           DISPLAY WS-FIELD-ONE WS-FIELD-TWO WS-FIELD-THREE WS-FIELD-FOUR WS-FIVE."
    out_u, probs_u = wrap_long_display_lines([unrec], max_col=72)
    assert out_u == [unrec]
    assert len(probs_u) == 1 and "recognized literal[+expr]" in probs_u[0]

    # final_budget <= 0 (long trailing expression leaves no room on final fragment)
    long_expr = '           DISPLAY "A" ' + "WS-VERY-LONG-IDENTIFIER-" * 3 + "."
    out_f, probs_f = wrap_long_display_lines([long_expr], max_col=72)
    assert out_f == [long_expr]
    assert len(probs_f) == 1 and "leaves no room on the final fragment" in probs_f[0]

    # mid_budget <= 0 (deep indentation leaves no room to wrap mid chunks)
    deep_indent = " " * 46 + 'DISPLAY "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"'
    out_m, probs_m = wrap_long_display_lines([deep_indent], max_col=72)
    assert out_m == [deep_indent]
    assert len(probs_m) == 1 and "indentation alone leaves no room" in probs_m[0]


# ---------------------------------------------------------------------------
# 7. report/journal.py::parse_batch & helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected_fragment"),
    [
        ("   \n\t  ", "no entries to append"),
        ("[{bad json", "not a JSON array"),
        ('{"step":"a","summary":"b"}\n\n{bad', "line 3: not JSON"),
        ("[1]", "entry 1: not a JSON object"),
        ('[{"step":"a","summary":"b","extra":"x"}]', "unknown field(s) extra"),
        ('[{"step":123,"summary":"b"}]', "every field must be a string"),
        ('[{"step":" ","summary":"b"}]', "step and summary must not be empty"),
        (
            '[{"step":"a","summary":"b","time":"not-a-date"}]',
            "is not YYYY-MM-DDTHH:MM:SSZ",
        ),
        ('[{"step":"a","summary":"b","status":"bogus"}]', "unknown status"),
    ],
)
def test_parse_batch_rejects_malformed_inputs(
    payload: str, expected_fragment: str
) -> None:
    with pytest.raises(
        JournalError, match=expected_fragment.replace("(", r"\(").replace(")", r"\)")
    ):
        parse_batch(payload)


def test_parse_batch_skips_jsonl_blank_lines() -> None:
    text = '\n{"step":"s1","summary":"one"}\n   \n{"step":"s2","summary":"two","status":"warn"}\n'
    entries = parse_batch(text)
    assert [e["step"] for e in entries] == ["s1", "s2"]


# ---------------------------------------------------------------------------
# 8. jobstream: idcams._repro, conditions._IfParser, runner.JobRun
# ---------------------------------------------------------------------------


class _FakeCatalog:
    def __init__(
        self,
        *,
        datasets: dict[str, list[bytes]] | None = None,
        vsam: dict[str, VsamCluster] | None = None,
        dds: dict[str, tuple[str, list[bytes]]] | None = None,
    ) -> None:
        self.datasets = dict(datasets or {})
        self.vsam = dict(vsam or {})
        self.dds = dict(dds or {})
        self.input_lrecl: int | None = None

    def exists(self, dataset: str) -> bool:
        return dataset in self.datasets

    def names(self) -> list[str]:
        return sorted(self.datasets)

    def delete(self, dataset: str) -> None:
        self.datasets.pop(dataset, None)

    def read_records(self, dataset: str) -> list[bytes]:
        return list(self.datasets[dataset])

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        self.datasets[dataset] = list(records)
        self.vsam[dataset] = cluster

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return self.dds[ddname]

    def dd_dataset(self, ddname: str) -> str:
        return self.dds[ddname][0]

    def dd_exists(self, ddname: str) -> bool:
        return ddname in self.dds

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> None:
        dsn = self.dds[ddname][0]
        self.datasets[dsn] = (
            list(records) if replace else self.datasets.get(dsn, []) + list(records)
        )


def test_idcams_repro_edge_cases() -> None:
    """Covers missing INDATASET (RC 12), missing IN/OUT operands, non-VSAM OUTDATASET, unallocated VSAM, and bad option."""
    cat = _FakeCatalog(
        datasets={"IN.DS": [b"0001DATA"]},
        vsam={
            "UNALLOC.VSAM": VsamCluster(
                kind="KSDS", lrecl=8, key_offset=0, key_length=4
            )
        },
    )
    idc = Idcams(cat)

    # Missing INDATASET -> RC 12
    assert (
        idc._repro([("INDATASET", ["NO.SUCH"]), ("OUTDATASET", ["UNALLOC.VSAM"])]) == 12
    )
    # Unallocated VSAM OUTDATASET -> RC 12
    assert (
        idc._repro([("INDATASET", ["IN.DS"]), ("OUTDATASET", ["UNALLOC.VSAM"])]) == 12
    )

    with pytest.raises(UtilityGap, match="no INFILE or INDATASET"):
        idc._repro([("OUTDATASET", ["UNALLOC.VSAM"])])
    with pytest.raises(UtilityGap, match="no OUTFILE or OUTDATASET"):
        idc._repro([("INDATASET", ["IN.DS"])])
    with pytest.raises(UtilityGap, match="only a VSAM cluster is emulated"):
        idc._repro([("INDATASET", ["IN.DS"]), ("OUTDATASET", ["SEQ.OUT"])])
    with pytest.raises(UtilityGap, match="FROMKEY is not emulated"):
        idc._repro(
            [
                ("INDATASET", ["IN.DS"]),
                ("OUTDATASET", ["UNALLOC.VSAM"]),
                ("FROMKEY", ["A"]),
            ]
        )


def test_conditions_if_parser_error_paths() -> None:
    """Covers abended step .RC, bad operator, non-numeric RHS, and unbalanced parentheses."""
    with pytest.raises(ConditionError, match="abended step"):
        if_true("STEP1.RC = 0", {"STEP1": None}, abended=True)
    with pytest.raises(ConditionError, match="expected an operator"):
        if_true("STEP1.RC BOGUS 0", {"STEP1": 0}, abended=False)
    with pytest.raises(ConditionError, match="expected a number"):
        if_true("STEP1.RC = ABC", {"STEP1": 0}, abended=False)
    with pytest.raises(ConditionError, match="unbalanced parentheses"):
        if_true("(RC = 0 EXTRA", {"STEP1": 0}, abended=False)
    with pytest.raises(ConditionError, match="ends early"):
        if_true("(RC = 0", {"STEP1": 0}, abended=False)


def test_job_runner_condition_error_stops_later_steps_and_stub_output_actions(
    tmp_path: Path,
) -> None:
    """Covers ConditionError stopping subsequent steps (bypassed) and _resolve_stub_output_data verbs."""
    jcl_path = tmp_path / "CONDERR.jcl"
    jcl_path.write_text(
        "\n".join(
            [
                "//CONDERR  JOB (ACCT),'TEST'",
                "//STEP1    EXEC PGM=IEFBR14",
                "//STEP2    EXEC PGM=IEFBR14,COND=(BOGUS)",
                "//STEP3    EXEC PGM=IEFBR14",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    run = JobRun(JobOptions(jcl=jcl_path, sources=[], data=tmp_path))
    report = run.run()
    statuses = [(s["name"], s["status"]) for s in report["steps"]]
    assert statuses == [("STEP1", "ran"), ("STEP2", "gap"), ("STEP3", "bypassed")]
    assert "stopped earlier" in report["steps"][2]["detail"]

    # Direct checks on _resolve_stub_output_data
    data_empty, err_empty = run._resolve_stub_output_data(
        "MYSTUB", "OUTDD", "empty", "empty", "", {}, {}
    )
    assert data_empty == b"" and err_empty is None

    data_missing_file, err_missing_file = run._resolve_stub_output_data(
        "MYSTUB",
        "OUTDD",
        "file /no/such/file",
        "file",
        str(tmp_path / "missing.dat"),
        {},
        {},
    )
    assert data_missing_file is None and err_missing_file is not None
    assert "no such file" in err_missing_file

    data_bad_verb, err_bad_verb = run._resolve_stub_output_data(
        "MYSTUB", "OUTDD", "bogus arg", "bogus", "arg", {}, {}
    )
    assert data_bad_verb is None and err_bad_verb is not None
    assert "use copy DD, empty or file PATH" in err_bad_verb

    data_missing_dd, err_missing_dd = run._resolve_stub_output_data(
        "MYSTUB", "OUTDD", "copy IN1", "copy", "IN1", {}, {}
    )
    assert data_missing_dd is None and err_missing_dd is not None
    assert "no input DD IN1" in err_missing_dd


# ---------------------------------------------------------------------------
# 9. cli/commands/debug.py & cli/commands/mutate.py helpers
# ---------------------------------------------------------------------------


def test_debug_helpers_print_checks_and_launch_compile_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers _print_debug_checks diagnostics/indented problems and _launch_debug_session failure."""
    checked_ok = SimpleNamespace(
        notes=["note-one"],
        linkage=None,
        linkage_address_of=[],
        cics_eib=None,
        problems=[],
    )
    assert _print_debug_checks(checked_ok) is False
    assert "lu mock debug: note-one" in capsys.readouterr().out

    checked_err = SimpleNamespace(
        notes=[],
        linkage=None,
        linkage_address_of=[],
        cics_eib=None,
        problems=["top problem", "  indented detail"],
    )
    assert _print_debug_checks(checked_err) is True
    out = capsys.readouterr().out
    assert "lu mock debug: top problem\n" in out
    assert "\n  indented detail\n" in out

    fake_toolchain = SimpleNamespace(
        compile_source=lambda _p, debug=True: SimpleNamespace(
            success=False, stderr="cobc: syntax error", binary_path=None
        )
    )
    with pytest.raises(RuntimeError, match="compile failed:\ncobc: syntax error"):
        _launch_debug_session(
            fake_toolchain,
            tmp_path / "inst.cbl",
            [],
            [],
            [],
            SimpleNamespace(ast=None),
            tmp_path / "orig.cbl",
        )


def test_mutate_cli_helpers_list_progress_and_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers _cmd_mutate_list flag refusal/listing, _print_mutant_progress uncovered, and _mutation_exit_code."""
    prog = tmp_path / "SIMPLE.cbl"
    prog.write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. SIMPLE.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-X PIC 9(4) VALUE 0.",
                "       PROCEDURE DIVISION.",
                "       MAIN-PARA.",
                "           ADD 1 TO WS-X.",
                "           STOP RUN.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    bad_args = argparse.Namespace(
        json_report="out.json", fail_under=80.0, jobs=2, coverage_gate=False
    )
    assert _cmd_mutate_list(bad_args, prog) == FINDINGS
    refusal = capsys.readouterr().out
    assert "--json-report" in refusal and "--fail-under" in refusal
    assert "--jobs" in refusal and "--no-coverage-gate" in refusal

    good_args = argparse.Namespace(
        json_report=None, fail_under=None, jobs=1, coverage_gate=True
    )
    assert _cmd_mutate_list(good_args, prog) == OK
    assert "mutant(s)" in capsys.readouterr().out

    uncovered_result = SimpleNamespace(
        status="survived",
        ran=False,
        mutant=SimpleNamespace(
            line=8, operator="arith-verb-swap", description="ADD -> SUBTRACT"
        ),
    )
    _print_mutant_progress(uncovered_result)
    assert "  uncovered line 8 [arith-verb-swap]" in capsys.readouterr().out

    incomplete_outcome = SimpleNamespace(
        complete=False, errors=2, score=0.5, score_below=lambda _t: False
    )
    assert _mutation_exit_code(good_args, incomplete_outcome) == FINDINGS
    assert "2 mutant(s) could not be evaluated" in capsys.readouterr().out

    below_outcome = SimpleNamespace(
        complete=True, errors=0, score=0.5, score_below=lambda _t: True
    )
    gate_args = argparse.Namespace(fail_under=80.0)
    assert _mutation_exit_code(gate_args, below_outcome) == FINDINGS
    assert "50.0% is below --fail-under 80.0" in capsys.readouterr().out

    ok_outcome = SimpleNamespace(
        complete=True, errors=0, score=0.9, score_below=lambda _t: False
    )
    assert _mutation_exit_code(gate_args, ok_outcome) == OK


# ---------------------------------------------------------------------------
# 10. project/ai_mode.py::_rewrite_config & debug/variable_map.py::_item_layout
# ---------------------------------------------------------------------------


def test_ai_mode_rewrite_config_table_boundary_and_append(tmp_path: Path) -> None:
    """Covers [mock] followed by another [table] and appending [mock] when absent."""
    # Case A: [mock] without ai_mode followed by [other] table holding ai_mode
    cfg_a = tmp_path / "lucille_a.toml"
    cfg_a.write_text(
        '[mock]\nseed = 1\n\n[other]\nai_mode = "keep-me"\n',
        encoding="utf-8",
    )
    _rewrite_config(cfg_a, "hands-on")
    text_a = cfg_a.read_text(encoding="utf-8")
    assert (
        '[mock]\nseed = 1\nai_mode = "hands-on"\n\n[other]\nai_mode = "keep-me"\n'
        == text_a
    )

    # Case B: lucille.toml without [mock] appends a new [mock] section
    cfg_b = tmp_path / "lucille_b.toml"
    cfg_b.write_text("[cobol.project]\nseed = 7", encoding="utf-8")
    _rewrite_config(cfg_b, "guided")
    text_b = cfg_b.read_text(encoding="utf-8")
    assert text_b == '[cobol.project]\nseed = 7\n\n[mock]\nai_mode = "guided"\n'


def test_variable_map_item_layout_comp6_sign_clauses_and_unknown_usage() -> None:
    """Covers COMP-6 (_COB_FLAG_NO_SIGN_NIBBLE), DISPLAY LEADING SEPARATE, and unknown usage -> _UNDECODABLE."""
    pic = SimpleNamespace(
        total_digits=6,
        decimal_digits=2,
        is_edited=False,
        has_scaling_factor=False,
        is_signed=True,
    )
    comp6 = SimpleNamespace(usage="COMP-6", picture_clause=pic, sign_clause=None)
    layout_comp6 = _item_layout(comp6)
    assert layout_comp6 is not None
    assert layout_comp6.type_code == _COB_TYPE_NUMERIC_PACKED
    assert layout_comp6.flags == _COB_FLAG_NO_SIGN_NIBBLE

    disp = SimpleNamespace(
        usage="DISPLAY", picture_clause=pic, sign_clause="LEADING SEPARATE"
    )
    layout_disp = _item_layout(disp)
    assert layout_disp is not None
    assert layout_disp.type_code == _COB_TYPE_NUMERIC_DISPLAY
    assert layout_disp.flags & _COB_FLAG_SIGN_LEADING
    assert layout_disp.flags & _COB_FLAG_SIGN_SEPARATE

    unknown = SimpleNamespace(usage="POINTER", picture_clause=pic, sign_clause=None)
    assert _item_layout(unknown) == _UNDECODABLE
