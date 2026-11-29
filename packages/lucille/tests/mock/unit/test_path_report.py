"""`--trace DIR`'s readable page, `DIR/path.md` (jobstream.path_report)."""

from __future__ import annotations

import json
from pathlib import Path

from lucille.mock.jobstream.path_report import (
    paragraphs,
    readable_path,
    routes,
    squash,
    write_readable_path,
)


def _trace(*names: str) -> dict:
    path: list[dict] = [{"line": 1, "statement": "OPEN"}]
    for name in names:
        if name.startswith("SUB:"):
            path.append({"paragraph": name[4:], "file": "SUB.cbl"})
        else:
            path.append({"paragraph": name})
    return {"path": path}


def test_squash_folds_a_run_of_one_paragraph():
    assert squash(["A", "B", "B", "B", "C", "B"]) == ("A", "B (repeated)", "C", "B")


def test_paragraphs_mark_the_ones_of_a_called_program():
    assert paragraphs(_trace("MAIN", "SUB:READ-IT")) == [
        "MAIN",
        "called program:READ-IT",
    ]
    assert paragraphs({}) == []


def test_routes_split_start_loop_and_end_and_count_each_route():
    names = ["OPEN", "READ", "POST", "READ", "REJECT", "READ", "POST", "READ", "CLOSE"]
    start, loop, end = routes(names)
    assert start == ["OPEN"]
    # In the order each route first ran; the last READ hit end of file.
    assert loop == [(("READ", "POST"), 2), (("READ", "REJECT"), 1), (("READ",), 1)]
    assert end == ["CLOSE"]


def test_a_program_with_no_loop_is_one_route():
    assert routes(["A", "B", "C"]) == (["A", "B", "C"], [], [])


def test_readable_path_lists_every_step_then_each_traced_program(tmp_path: Path):
    (tmp_path / "NIGHT").mkdir()
    (tmp_path / "NIGHT" / "POST.POSTPGM.trace.json").write_text(
        json.dumps(_trace("OPEN", "READ", "POST", "READ", "POST", "READ", "CLOSE"))
    )
    path = {
        "steps": [
            {"job": "NIGHT", "step": "CLEAN", "program": "IEFBR14",
             "kind": "utility", "status": "ran", "rc": 0},
            {"job": "NIGHT", "step": "POST", "program": "POSTPGM", "kind": "cobol",
             "status": "ran", "rc": 4, "trace": "NIGHT/POST.POSTPGM.trace.json"},
            {"job": "DAY", "step": "RPT", "program": "SORT", "kind": "stub",
             "status": "gap", "rc": None},
        ]
    }  # fmt: skip
    page = write_readable_path(tmp_path, path).read_text(encoding="utf-8")
    assert (tmp_path / "path.md").is_file()
    lines = page.splitlines()
    assert "| NIGHT | CLEAN | IEFBR14 | emulated | ran | 0 |" in lines
    assert "| NIGHT | POST | POSTPGM | COBOL, compiled and run | ran | 4 |" in lines
    assert "| DAY | RPT | SORT | stubbed | gap |  |" in lines
    assert "## NIGHT, step POST: POSTPGM" in lines
    assert "Start: OPEN" in lines
    assert "| 2 | READ > POST |" in lines
    assert "End: CLOSE" in lines
    assert "8 trace entries, 7 paragraph entries." in page
    # Only the traced step gets a section.
    assert page.count("\n## ") == 2


def test_a_trace_file_that_is_missing_is_said_not_raised(tmp_path: Path):
    path = {
        "steps": [
            {"job": "J", "step": "S", "program": "P", "kind": "cobol",
             "status": "abended", "rc": None, "trace": "J/S.P.trace.json"}
        ]
    }  # fmt: skip
    page = readable_path(path, tmp_path)
    assert "No trace was written (`J/S.P.trace.json`)." in page
