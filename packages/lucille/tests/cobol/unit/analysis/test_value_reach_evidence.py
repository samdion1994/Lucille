"""Value reach evidence: the chain of statements that carries the start into
each reached WRITE, and why an empty answer is empty.

An agent that gets a list of fields with nothing to check tends to distrust
it, an empty list most of all (parser-eval phases 7 and 8). The evidence is
one chain of statements, start first, each storing a value the next one
reads; the explanation names where the value went and where it was
overwritten. Both cite lines a reader can check.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.lineage_graph import DatasetBinding
from lucille.cobol.analysis.value_reach import EvidenceStep, ValueReachAnalyzer
from lucille.cobol.analysis.value_reach_jobs import reach_across_jobs
from tests.cobol._builders import FAIL_FAST, parse, program

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "value_reach"


def _report(name: str, start: str, **kw):  # noqa: ANN003, ANN202
    ast = parse_cobol((SAMPLES / name).read_text()).ast
    return ValueReachAnalyzer().analyze(ast, start, **kw)


def _steps(write) -> list[tuple[int | None, str, list[str], list[str]]]:  # noqa: ANN001
    return [(e.line, e.statement, e.reads, e.writes) for e in write.evidence]


def test_chain_follows_the_moves_start_first() -> None:
    # READ ... INTO WS-REC; MOVE WS-KEY TO WS-SPLIT; MOVE WS-S2 TO WO-PART;
    # WRITE OUT-REC FROM WS-OUT.
    (write,) = _report("VRT1.cbl", "IN-KEY").writes
    steps = _steps(write)
    assert [s[:2] for s in steps] == [
        (54, "READ"),
        (69, "MOVE"),
        (70, "MOVE"),
        (65, "WRITE"),
    ]
    assert steps[0][2] == ["IN-KEY"]
    assert steps[1] == (69, "MOVE", ["WS-KEY"], ["WS-S1", "WS-S2"])
    assert steps[-1][3] == ["OUT-P1"]


def test_chain_takes_the_definition_that_reaches_the_write() -> None:
    # MOVE WS-AMT TO WO-AMT reaches the WRITE; the ADD to WS-TOTAL does not
    # (MOVE ZERO clears it first), so the chain never goes through it.
    (write,) = _report("VRT1.cbl", "IN-AMT").writes
    lines = [e.line for e in write.evidence]
    assert lines == [54, 73, 65]


def test_controlled_store_cites_the_decision() -> None:
    # IF WS-FLAG = 'Y' MOVE 'HIGH' TO WO-TAG ELSE MOVE 'LOW ' ...: the
    # literal is stored only because the decision read the flag.
    (write,) = _report("VRT1.cbl", "IN-FLAG").writes
    middle = write.evidence[1]
    assert middle.statement.startswith("MOVE (runs only on some values: IF at line 58")
    assert middle.reads == ["WS-FLAG"]
    assert middle.writes == ["WO-TAG"]


def test_unstring_divide_string_and_tables_have_chains() -> None:
    for start in ("IN-A", "IN-B", "IN-C"):
        for write in _report("VRT2.cbl", start).writes:
            assert write.evidence, start
            assert write.evidence[0].reads == [start]


def _program(procedure: str) -> str:
    return program(
        program_id="T",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
        ),
        file_section=(
            "       FD IN-FILE.\n"
            "       01 IN-REC.\n"
            "          05 IN-A PIC X(4).\n"
            "          05 IN-B PIC 9(4).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC.\n"
            "          05 OUT-A PIC X(4).\n"
            "          05 OUT-B PIC 9(4).\n"
        ),
        working_storage="       01 WS-A PIC X(4).\n",
        procedure="           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        f"{procedure}"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )


def test_empty_answer_says_where_the_value_went_and_was_overwritten() -> None:
    source = _program(
        "           MOVE IN-A TO WS-A\n"
        "           MOVE 'XXXX' TO WS-A\n"
        "           MOVE WS-A TO OUT-A\n"
    )
    report = ValueReachAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast, "IN-A")
    assert report.writes == []
    went, overwritten, no_write = report.explanation
    assert went == "IN-A's value goes to: line 23: MOVE IN-A -> WS-A"
    assert "line 24: MOVE overwrites WS-A" in overwritten
    assert no_write.startswith("no WRITE or REWRITE runs while its record")
    assert report.to_dict()["explanation"] == report.explanation


def test_empty_answer_when_nothing_reads_the_start() -> None:
    source = _program("           MOVE IN-B TO OUT-B\n")
    report = ValueReachAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast, "IN-A")
    assert report.writes == []
    assert report.explanation[0].startswith(
        "no statement on a path the program runs reads IN-A"
    )


def test_a_reached_answer_has_no_explanation() -> None:
    report = _report("VRT1.cbl", "IN-KEY")
    assert report.explanation == []
    assert "explanation" not in report.to_dict()


def test_origin_maps_lines_to_files_on_disk() -> None:
    report = _report(
        "VRT1.cbl", "IN-KEY", origin=lambda line: ("src/VRT1.cbl", line + 100)
    )
    (write,) = report.writes
    assert write.origin == ("src/VRT1.cbl", 165)
    assert write.evidence[0].file == "src/VRT1.cbl"
    assert write.evidence[0].line == 154
    data = json.loads(json.dumps(report.to_dict()))
    first = data["writes"][0]["evidence"][0]
    assert first == {
        "line": 154,
        "file": "src/VRT1.cbl",
        "statement": "READ",
        "reads": ["IN-KEY"],
        "writes": ["IN-KEY", "WS-KEY"],
    }
    assert data["writes"][0]["origin"] == {"file": "src/VRT1.cbl", "line": 165}


def test_unmapped_origin_keeps_the_parsed_line() -> None:
    (write,) = _report("VRT1.cbl", "IN-KEY", origin=lambda line: None).writes
    assert write.origin is None
    assert write.evidence[0].file is None
    assert write.evidence[0].to_text().startswith("line 54: READ")


def test_evidence_step_text() -> None:
    step = EvidenceStep(12, "MOVE", ["A"], ["B"], file="x.cbl")
    assert step.to_text() == "x.cbl:12: MOVE A -> B"
    assert EvidenceStep(3, "ADD", [], []).to_text() == "line 3: ADD ? -> ?"


def _stage(name: str, procedure: str) -> str:
    return _program(procedure).replace("PROGRAM-ID. T.", f"PROGRAM-ID. {name}.")


def test_job_report_shows_evidence_and_explanations() -> None:
    first = parse(
        _stage("FIRST", "           MOVE IN-A TO OUT-B\n"), recovery=FAIL_FAST
    ).ast
    second = parse(
        _stage(
            "SECOND", "           MOVE 'ZZZZ' TO OUT-A\n           MOVE 1 TO OUT-B\n"
        ),
        recovery=FAIL_FAST,
    ).ast
    bindings = [
        DatasetBinding("FIRST", "OUTDD", "P.MID", job="J", step="S1"),
        DatasetBinding("SECOND", "INDD", "P.MID", job="J", step="S2"),
        DatasetBinding("SECOND", "OUTDD", "P.OUT", job="J", step="S2"),
    ]
    origins = {
        "FIRST": lambda line: ("FIRST.cbl", line),
        "SECOND": lambda line: ("SECOND.cbl", line),
    }
    report = reach_across_jobs(
        [first, second], "IN-A", program="FIRST", bindings=bindings, origins=origins
    )
    text = report.to_text()
    assert "FIRST.cbl:24: WRITE OUT-REC -> OUTDD: OUT-B" in text
    assert "because:" in text
    assert "        FIRST.cbl:23: MOVE IN-A -> OUT-B" in text
    assert "reaches no WRITE, because:" in text
    second_run = report.to_dict()["runs"][1]
    assert second_run["program"] == "SECOND"
    assert second_run["explanation"][0].startswith("no statement on a path")


def test_cli_reach_cites_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from unittest.mock import patch

    from lucille.cobol.cli import main as cli_main

    (tmp_path / "VRT1.cbl").write_text((SAMPLES / "VRT1.cbl").read_text())
    with patch(
        "sys.argv", ["lucille cobol", "reach", "IN-KEY", str(tmp_path), "--compact"]
    ):
        cli_main()
    data = json.loads(capsys.readouterr().out)
    write = data["runs"][0]["writes"][0]
    assert write["origin"]["line"] == 65
    assert write["origin"]["file"].endswith("VRT1.cbl")
    assert [e["line"] for e in write["evidence"]] == [54, 69, 70, 65]


def test_dataset_start_follows_every_job_reading_it() -> None:
    # Two jobs read P.MASTER; only JOBA's program moves IN-A on. A third
    # program declares IN-A but reads another dataset: it is not a start.
    proga = parse(
        _stage("PROGA", "           MOVE IN-A TO OUT-A\n"), recovery=FAIL_FAST
    ).ast
    progb = parse(
        _stage("PROGB", "           MOVE IN-B TO OUT-B\n"), recovery=FAIL_FAST
    ).ast
    other = parse(
        _stage("OTHER", "           MOVE IN-A TO OUT-A\n"), recovery=FAIL_FAST
    ).ast
    bindings = [
        DatasetBinding("PROGA", "INDD", "P.MASTER", job="JOBA", step="S1"),
        DatasetBinding("PROGA", "OUTDD", "P.REPA", job="JOBA", step="S1"),
        DatasetBinding("PROGB", "INDD", "P.MASTER", job="JOBB", step="S1"),
        DatasetBinding("PROGB", "OUTDD", "P.REPB", job="JOBB", step="S1"),
        DatasetBinding("OTHER", "INDD", "P.ELSE", job="JOBC", step="S1"),
        DatasetBinding("OTHER", "OUTDD", "P.REPC", job="JOBC", step="S1"),
    ]
    report = reach_across_jobs(
        [proga, progb, other], "IN-A", bindings=bindings, dataset="P.MASTER"
    )
    assert report.dataset == "P.MASTER"
    assert [(r.program, r.job) for r in report.runs] == [
        ("PROGA", "JOBA"),
        ("PROGB", "JOBB"),
    ]
    assert report.final_datasets() == ["P.REPA"]
    assert not report.caveats  # no "declared in N programs" warning
    assert report.to_dict()["dataset"] == "P.MASTER"
    assert "Value reach of IN-A of P.MASTER" in report.to_text()


def test_dataset_start_skips_steps_that_write_it_and_says_when_none_read() -> None:
    writer = parse(
        _stage("WRITER", "           MOVE IN-A TO OUT-A\n"), recovery=FAIL_FAST
    ).ast
    bindings = [DatasetBinding("WRITER", "OUTDD", "P.MASTER", job="J", step="S1")]
    report = reach_across_jobs([writer], "IN-A", bindings=bindings, dataset="P.MASTER")
    assert report.runs == [] and not report.start_found
    assert report.caveats == ["no job step reads P.MASTER"]
