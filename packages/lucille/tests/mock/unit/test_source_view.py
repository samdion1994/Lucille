"""`--trace DIR`'s source pages: the lines that ran, marked on the source
(jobstream.source_view)."""

from __future__ import annotations

import json
from pathlib import Path

from lucille.mock.jobstream.source_view import (
    program_run,
    source_page,
    write_source_views,
)

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       PROCEDURE DIVISION.
       MAIN.
           IF A < B & C
               DISPLAY 'yes'
           ELSE
               DISPLAY 'no'
           END-IF.
           GOBACK.
"""


def _files(folder: Path, source: Path) -> dict:
    job = folder / "J"
    job.mkdir(parents=True)
    trace = {
        "programFile": str(source),
        "truncated": False,
        "path": [
            {"line": 4, "paragraph": "MAIN"},
            {"line": 5, "statement": "IF"},
            {"line": 6, "statement": "DISPLAY"},
            {"line": 5, "statement": "IF"},
            {"line": 6, "statement": "DISPLAY"},
            {"line": 10, "statement": "GOBACK"},
            # A program called for real: not this source's lines.
            {"file": "SUB.cpy", "line": 8, "statement": "MOVE"},
        ],
    }
    coverage = {
        "programs": [
            {
                "programId": "P",
                "statements": {"total": 4, "covered": 3, "uncovered": [{"line": 8}]},
                "branches": {
                    "total": 2,
                    "covered": 1,
                    "items": [
                        {"kind": "IF", "line": 5, "outcomes": [
                            {"label": "true", "hits": 2, "covered": True},
                            {"label": "false", "hits": 0, "covered": False},
                        ]}
                    ],
                },
                "paragraphs": {"items": [
                    {"name": "UT-ORIGINAL-ENTRY", "line": 4, "hits": 0},
                    {"name": "MAIN", "line": 4, "hits": 1},
                ]},
            },
            {"programId": "SUB", "statements": {"total": 10, "covered": 9}},
        ]
    }  # fmt: skip
    (job / "S.P.trace.json").write_text(json.dumps(trace))
    (job / "S.P.coverage.json").write_text(json.dumps(coverage))
    return {
        "steps": [
            {"job": "J", "step": "CLEAN", "program": "IEFBR14", "kind": "utility",
             "status": "ran", "rc": 0},
            {"job": "J", "step": "S", "program": "P", "kind": "cobol",
             "status": "ran", "rc": 0, "trace": "J/S.P.trace.json",
             "coverage": "J/S.P.coverage.json"},
        ]
    }  # fmt: skip


def test_program_run_counts_lines_and_reads_the_coverage(tmp_path: Path):
    path = _files(tmp_path, tmp_path / "P.cbl")
    del path
    run = program_run(
        json.loads((tmp_path / "J" / "S.P.trace.json").read_text()),
        json.loads((tmp_path / "J" / "S.P.coverage.json").read_text()),
    )
    assert run.hits == {4: 1, 5: 2, 6: 2, 10: 1}
    assert run.missed == {8}
    assert run.state(6) == "ran"
    assert run.state(5) == "part"  # the false outcome was never taken
    assert run.state(8) == "miss"
    assert run.state(7) == ""  # ELSE is not a statement
    assert run.outcomes[5] == "IF: true 2, false 0"
    assert run.paragraphs == [("MAIN", 4, 1)]  # not the harness's entry
    (called,) = run.called
    assert (called.program, called.statements) == ("SUB", (9, 10))
    assert run.statements == (3, 4)


def test_program_run_with_nothing_to_read():
    run = program_run(None, None)
    assert run.source is None and not run.hits and run.statements == (0, 0)


def test_source_views_mark_the_source_and_link_from_the_index(tmp_path: Path):
    source = tmp_path / "P.cbl"
    source.write_text(SOURCE)
    path = _files(tmp_path / "trace", source)
    index = write_source_views(tmp_path / "trace", path)
    assert index == tmp_path / "trace" / "index.html"
    assert path["steps"][1]["source"] == "J/S.P.html"
    assert "source" not in path["steps"][0]
    page = (tmp_path / "trace" / "J" / "S.P.html").read_text(encoding="utf-8")
    assert '<tr id="L6" class="ran">' in page and ">2x<" in page
    assert '<tr id="L5" class="part">' in page
    assert "[IF: true 2, false 0]" in page
    assert '<tr id="L8" class="miss">' in page
    assert '<tr id="L7">' in page
    # The source is escaped, not trusted.
    assert "A &lt; B &amp; C" in page
    assert "Statements that ran: 3 of 4 (75%)" in page
    assert "Calls SUB for real: 9 of 10 (90%)" in page
    listing = index.read_text(encoding="utf-8")
    assert '<a href="J/S.P.html">P</a>' in listing
    assert "<td>IEFBR14</td><td>emulated</td>" in listing
    assert "3 of 4 (75%)" in listing


def test_a_step_whose_source_is_gone_gets_no_page(tmp_path: Path):
    path = _files(tmp_path / "trace", tmp_path / "missing.cbl")
    write_source_views(tmp_path / "trace", path)
    assert "source" not in path["steps"][1]
    assert not (tmp_path / "trace" / "J" / "S.P.html").exists()
    assert "<td>P (calls SUB)</td>" in (tmp_path / "trace" / "index.html").read_text()


def test_a_cut_trace_is_said_on_the_page(tmp_path: Path):
    run = program_run({"truncated": True, "path": []}, None)
    page = source_page({"job": "J", "step": "S", "program": "P"}, run, ["x"])
    assert "The trace was cut short" in page
