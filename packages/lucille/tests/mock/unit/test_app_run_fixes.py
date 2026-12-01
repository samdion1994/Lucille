"""What a whole-app run needed fixed after AWS CardDemo's daily cycle ran
(docs/mock/whole-app.md): folders given to `app init`, a control member with
two copies, a return code shown as a failure, the step's PARM, an
alternate-index path, DFSORT record selection and edited fields, generated
records in mainframe signs, and the source pages of whole statements and of
called programs."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.cli.commands.app import _given
from lucille.mock.jobstream.app import _command_uses, _member_file
from lucille.mock.jobstream.datasets import program_files
from lucille.mock.jobstream.idcams import Idcams, tokens
from lucille.mock.jobstream.path_report import readable_path
from lucille.mock.jobstream.runner import (
    JobOptions,
    JobRun,
    _carry_paths,
    _log_with_return_code,
    _StepCatalog,
    parm_moves,
    step_suite,
)
from lucille.mock.jobstream.source_view import (
    ProgramRun,
    _continued,
    program_run,
    write_source_views,
)
from lucille.mock.jobstream.utilities import (
    UtilityGap,
    apply_symnames,
    check_sort,
    control_statements,
    sort_data,
)
from lucille.mock.report.trace import TraceEntry, format_trace_json

# -- folders given to app init ---------------------------------------------


def test_a_folder_is_taken_from_the_current_folder_first(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "jcl").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    # `lu mock app init app --jcl app/jcl`: as typed, not app/app/jcl.
    assert _given("app/jcl", Path("app")) == (tmp_path / "app" / "jcl").resolve()
    # `--jcl jcl`: under ROOT when the current folder has no such folder.
    assert _given("jcl", Path("app")) == Path("app") / "jcl"
    assert _given(str(root / "jcl"), Path("app")) == root / "jcl"


# -- a control member with two copies --------------------------------------


def test_the_member_nearest_the_root_is_the_one(tmp_path):
    (tmp_path / "ctl").mkdir()
    (tmp_path / "ctl" / "REPROCT.ctl").write_text("near")
    (tmp_path / "sub" / "ctl").mkdir(parents=True)
    (tmp_path / "sub" / "ctl" / "REPROCT.ctl").write_text("deep")
    assert (
        _member_file(tmp_path, "PROD.CNTL(REPROCT)") == tmp_path / "ctl" / "REPROCT.ctl"
    )


def test_two_members_at_one_depth_are_not_guessed(tmp_path):
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "CARD.ctl").write_text(folder)
    assert _member_file(tmp_path, "PROD.CNTL(CARD)") is None
    assert _member_file(tmp_path, "PROD.CNTL(NONE)") is None


# -- a return code is not a failure ----------------------------------------


def test_the_log_says_the_return_code_and_not_fail():
    log = (
        "TESTSUITE: P\n  [FAIL] step S1\n"
        "         expected RETURN-CODE = 0, got +000000004\n1 run, 1 failed\n"
    )
    assert _log_with_return_code(log, "S1", 4) == (
        "TESTSUITE: P\n  [RC 4] step S1\n1 run, return code 4\n"
    )
    assert _log_with_return_code(log, "S1", 0) == log


# -- the step's PARM --------------------------------------------------------


def _field(name, size, *, usage="DISPLAY", category="alphanumeric", digits=None):
    return SimpleNamespace(
        name=name,
        path=("LK-PARM", name),
        size=size,
        usage=usage,
        category=category,
        total_digits=digits,
        subscripts=(),
        redefines=None,
    )


PARM = [
    _field("LK-LEN", 4, usage="COMP", category="numeric", digits=4),
    _field("LK-DATE", 8),
    _field("LK-RUN", 2, category="numeric", digits=2),
]


def test_the_parm_is_its_length_then_its_text_over_the_fields():
    assert parm_moves(PARM, "2022071807") == [
        "    MOVE 10 TO LK-LEN",
        '    MOVE "20220718" TO LK-DATE',
        "    MOVE 07 TO LK-RUN",
    ]


def test_a_step_with_no_parm_passes_length_zero():
    assert parm_moves(PARM, None) == [
        "    MOVE 0 TO LK-LEN",
        '    MOVE "        " TO LK-DATE',
        "    MOVE 0 TO LK-RUN",
    ]


def test_a_text_with_a_double_quote_is_quoted_the_other_way():
    assert parm_moves(PARM[:2], 'A"B')[1] == "    MOVE 'A\"B     ' TO LK-DATE"
    assert parm_moves(PARM[:2], "A\"'B") is None


def test_a_using_record_of_another_shape_keeps_its_generated_values():
    assert parm_moves(PARM[1:], "X") is None  # no binary length first
    two = [PARM[0], SimpleNamespace(**{**vars(PARM[1]), "path": ("OTHER", "X")})]
    assert parm_moves(two, "X") is None  # two USING records
    assert parm_moves(PARM[:1], "X") is None


def test_the_step_suite_sets_the_parm_in_place_of_the_generated_values():
    cut = (
        'TESTSUITE "P"\n\nTESTCASE "happy"\n'
        "    MOVE -6862 TO LK-LEN\n"
        '    MOVE "1990-01-18" TO LK-DATE\n'
        "    MOVE 1 TO WS-OTHER\n"
        "    PERFORM UT-ORIGINAL-ENTRY\n"
        "    EXPECT WS-X TO BE 1\n"
    )
    text = step_suite(cut, [], "S1", parm_moves(PARM[:2], "20220718"))
    assert text.splitlines()[3:] == [
        "    MOVE 1 TO WS-OTHER",
        "    MOVE 8 TO LK-LEN",
        '    MOVE "20220718" TO LK-DATE',
        "    PERFORM UT-ORIGINAL-ENTRY",
        "    EXPECT RETURN-CODE TO BE 0",
    ]
    assert "-6862" in step_suite(cut, [], "S1")


# -- an alternate-index path ------------------------------------------------


def _job_run(tmp_path: Path) -> JobRun:
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "PROD.KSDS").write_bytes(b"0001AA0002BB")
    (tmp_path / "job.jcl").write_text("//J JOB 1\n//S EXEC PGM=IEFBR14\n")
    run = JobRun(
        JobOptions(jcl=tmp_path / "job.jcl", sources=[], data=catalog, keep=True)
    )
    run._load_inputs()
    return run


def test_a_path_names_its_base_clusters_records(tmp_path):
    run = _job_run(tmp_path)
    catalog = _StepCatalog(run, "S", {})
    code = Idcams(catalog).run(
        [
            "  DEFINE AIX (NAME(PROD.KSDS.AIX) RELATE(PROD.KSDS) KEYS(2 4))",
            "  DEFINE PATH (NAME(PROD.KSDS.PATH) PATHENTRY(PROD.KSDS.AIX))",
            "  BLDINDEX INDATASET(PROD.KSDS) OUTDATASET(PROD.KSDS.AIX)",
            "  LISTCAT ENTRIES(PROD.KSDS.PATH)",
        ]
    )
    assert code == 0
    assert run.base_of("PROD.KSDS.PATH") == "PROD.KSDS"
    assert run.base_of("PROD.KSDS.AIX") == "PROD.KSDS"
    assert run.base_of("PROD.OTHER") == "PROD.OTHER"
    # Deleting the path forgets it; a file under its own name wins.
    assert Idcams(catalog).run(["  DELETE PROD.KSDS.PATH PATH"]) == 0
    assert run.base_of("PROD.KSDS.PATH") == "PROD.KSDS.PATH"
    run._dataset_path("PROD.KSDS.AIX").write_bytes(b"own")
    assert run.base_of("PROD.KSDS.AIX") == "PROD.KSDS.AIX"


def test_paths_are_carried_to_the_next_job_and_a_deleted_one_goes(tmp_path):
    run = _job_run(tmp_path)
    run.paths = {"PROD.KSDS.PATH": "PROD.KSDS"}
    run._carry(run.options.data)
    later = _job_run_again(tmp_path)
    assert later.paths == {"PROD.KSDS.PATH": "PROD.KSDS"}
    layouts = {"A.PATH": {"path_of": "A"}, "B": {"lrecl": 80, "path_of": "X"}}
    _carry_paths(layouts, {"C.PATH": "C"})
    assert layouts == {"B": {"lrecl": 80}, "C.PATH": {"path_of": "C"}}


def _job_run_again(tmp_path: Path) -> JobRun:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "job.jcl",
            sources=[],
            data=tmp_path / "catalog",
            keep=True,
        )
    )
    run._load_inputs()
    return run


def test_the_app_map_takes_a_path_as_made_by_the_job_that_defines_it():
    uses: list[tuple[str, str]] = []

    def use(dataset, role, *_args, **_more):
        uses.append((dataset, role))

    for command in (
        "DEFINE AIX (NAME(P.AIX) RELATE(P.KSDS))",
        "DEFINE PATH (NAME(P.PATH) PATHENTRY(P.AIX))",
        "BLDINDEX INDATASET(P.KSDS) OUTDATASET(P.AIX)",
    ):
        _command_uses(tokens(command), {}, use)
    assert uses == [("P.AIX", "write"), ("P.PATH", "write"), ("P.KSDS", "read")]
    # Deleting an alternate index or a path waits on no other job.
    uses.clear()
    _command_uses(tokens("DELETE P.AIX ALTERNATEINDEX"), {}, use)
    _command_uses(tokens("DELETE P.PATH PATH"), {}, use)
    assert uses == []
    _command_uses(tokens("DELETE P.KSDS CLUSTER"), {}, use)
    assert uses == [("P.KSDS", "read")]


# -- DFSORT: INCLUDE / OMIT, symbol constants, edited fields ---------------

#        id date       amount
ROWS = [
    b"C 2022-03-01 005",
    b"A 2022-07-06 010",
    b"D 2021-12-31 020",
    b"B 2022-07-07 00J",
]
DATA = b"".join(ROWS)


def _sorted(*lines: str, symnames: list[str] | None = None) -> list[bytes]:
    cards = apply_symnames(list(lines), symnames or [])
    out = sort_data(DATA, control_statements(cards), 16)
    return [out[i : i + 16] for i in range(0, len(out), 16)]


def test_include_keeps_the_records_between_two_constants_then_sorts():
    kept = _sorted(
        " SORT FIELDS=(1,1,CH,A)",
        " INCLUDE COND=(PROC-DT,GE,FROM-DT,AND,",
        "         PROC-DT,LE,TO-DT)",
        symnames=["PROC-DT,3,10,CH", "FROM-DT,C'2022-01-01'", "TO-DT,C'2022-07-06'"],
    )
    assert kept == [ROWS[1], ROWS[0]]


def test_omit_or_and_a_zoned_number():
    # The amount is zoned: 00J is -1.
    kept = _sorted(" OPTION COPY", " OMIT COND=(14,3,ZD,LT,0,OR,14,3,ZD,GE,20)")
    assert kept == [ROWS[0], ROWS[1]]
    kept = _sorted(" OPTION COPY", " INCLUDE COND=(1,1,CH,EQ,C'D',OR,14,3,ZD,EQ,+5)")
    assert kept == [ROWS[0], ROWS[2]]


def test_include_compares_two_fields_and_keeps_lines_as_lines():
    data = b"AB\nCC\nBA\n"
    statements = control_statements(
        [" OPTION COPY", " INCLUDE COND=(1,1,CH,GE,2,1,CH)"]
    )
    assert sort_data(data, statements, None) == b"CC\nBA\n"


@pytest.mark.parametrize(
    "card",
    [
        " INCLUDE COND=((1,1,CH,EQ,C'A'),OR,(1,1,CH,EQ,C'B'))",
        " INCLUDE COND=(1,1,PD,EQ,1)",
        " INCLUDE COND=(1,1,CH,EQ,C'TOO LONG')",
        " INCLUDE COND=(1,1,CH,EQ,5)",
        " INCLUDE COND=(1,1,CH,EQ,C'A',AND)",
        " INCLUDE COND=(1,1,CH,EQ,C'A',XOR,1,1,CH,EQ,C'B')",
        " INCLUDE COND=ALL",
        " INCLUDE",
    ],
)
def test_a_condition_the_emulation_does_not_do_is_a_gap(card):
    with pytest.raises(UtilityGap):
        check_sort(control_statements([" OPTION COPY", card]))


def test_include_with_a_record_limit_is_a_gap():
    statements = control_statements(
        [" SORT FIELDS=COPY,STOPAFT=1", " INCLUDE COND=(1,1,CH,EQ,C'A')"]
    )
    with pytest.raises(UtilityGap, match="SKIPREC= or STOPAFT="):
        sort_data(DATA, statements, 16)
    with pytest.raises(UtilityGap, match="more than one"):
        check_sort(
            control_statements(
                [
                    " OPTION COPY",
                    " INCLUDE COND=(1,1,CH,EQ,C'A')",
                    " OMIT COND=(1,1,CH,EQ,C'B')",
                ]
            )
        )


def test_outrec_takes_a_symbols_format_and_edits_a_zoned_field():
    cards = apply_symnames(
        [
            " SORT FIELDS=(ACCT,A)",
            " OUTREC FIELDS=(ACCT,X,TYPE,X,",
            "     BAL,EDIT=(TTT.TT),2X)",
        ],
        ["ACCT,1,3,ZD", "TYPE,4,2,CH", "BAL,6,5,ZD"],
    )
    out = sort_data(b"0020112345" + b"0010200010", control_statements(cards), 10, 16)
    assert out == b"001 02 000.10   " + b"002 01 123.45   "


def test_edit_blanks_leading_zeros_only_where_the_pattern_says():
    statements = control_statements(
        [" OPTION COPY", " OUTREC FIELDS=(1,5,ZD,EDIT=(II,IIT.TT),X,1,2,CH)"]
    )
    # 12, +12345 and -101 (no sign in the pattern: the digits only).
    out = sort_data(b"00012" + b"1234E" + b"0010J", statements, 5, 12)
    assert out == b"     0.12 00" + b"   123.45 12" + b"     1.01 00"


def test_an_edit_with_a_sign_is_a_gap():
    with pytest.raises(UtilityGap, match="EDIT"):
        check_sort(
            control_statements(
                [" OPTION COPY", " OUTREC FIELDS=(1,5,ZD,EDIT=(SIIT.TT))"]
            )
        )
    with pytest.raises(UtilityGap, match="EDIT"):
        check_sort(
            control_statements([" OPTION COPY", " OUTREC FIELDS=(1,5,CH,EDIT=(TTTTT))"])
        )


# -- generated records in mainframe signs ------------------------------------

SIGNED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIGNED.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ID   PIC X(2).
           05  IN-AMT  PIC S9(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           CLOSE IN-FILE
           GOBACK.
"""


def _generate(argv: list[str]) -> int:
    """`lu mock generate --real-files`, writing two records as GnuCOBOL
    keeps them: +12 and -5."""
    data = Path(argv[argv.index("-o") + 1]).parent / "data"
    data.mkdir()
    (data / "001-IN-FILE.dat").write_bytes(b"AA012BB00u")
    return 0


@pytest.mark.parametrize(
    ("signs", "records"), [("native", b"AA012BB00u"), ("mainframe", b"AA01BBB00N")]
)
def test_scenario_records_are_written_in_the_signs_asked(tmp_path, signs, records):
    source = tmp_path / "SIGNED.cbl"
    source.write_text(SIGNED)
    files = program_files(source, _generate, signs=signs)
    assert files.error is None
    assert files.for_dd("INDD") == records


# -- the source pages --------------------------------------------------------

LINES = """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           STRING WS-A DELIMITED BY SIZE
                  WS-B DELIMITED BY SIZE
      * a comment inside the statement
                  INTO WS-C
           END-STRING
           IF WS-A = 'X'
               MOVE 1
                 TO WS-N
           ELSE
               MOVE 2 TO WS-N
           END-IF.
           DISPLAY WS-N
               UPON CONSOLE.
       NEXT-PARA.
           EXIT.
""".splitlines()


def test_the_rest_of_a_statement_takes_its_first_lines_mark():
    run = ProgramRun()
    run.hits.update({2: 1, 3: 1, 8: 1, 9: 1, 16: 1, 17: 1})
    run.missed = {12, 14}
    # 4 and 6 continue the STRING (5 is a comment), 10 the MOVE that ran,
    # 15 the DISPLAY that did not; END-STRING, ELSE, END-IF and the
    # paragraph take none.
    assert _continued(LINES, run) == {4: "ran", 6: "ran", 10: "ran", 15: "miss"}


def test_a_period_ends_the_statement():
    lines = ["           MOVE 1 TO WS-N.", "               WS-STRAY", "           X"]
    run = ProgramRun()
    run.hits[1] = 1
    assert _continued(lines, run) == {}


COVERAGE = {
    "programs": [
        {
            "programId": "MAIN",
            "statements": {"covered": 2, "total": 3, "uncovered": [{"line": 4}]},
            "branches": {"covered": 0, "total": 0, "items": []},
            "paragraphs": {"items": [{"name": "MAIN-PARA", "line": 2, "hits": 1}]},
        },
        {
            "programId": "SUB",
            "programFile": "SUB.cbl",
            "statements": {
                "covered": 1,
                "total": 3,
                "uncovered": [{"line": 3}, {"line": 9, "file": "COPYBK.cpy"}],
            },
            "branches": {
                "covered": 1,
                "total": 2,
                "items": [
                    {
                        "line": 2,
                        "kind": "IF",
                        "outcomes": [
                            {"label": "true", "hits": 2, "covered": True},
                            {"label": "false", "hits": 0, "covered": False},
                        ],
                    }
                ],
            },
            "paragraphs": {"items": [{"name": "SUB-PARA", "line": 1, "hits": 2}]},
        },
    ]
}
TRACE = {
    "programFile": "MAIN.cbl",
    "path": [
        {"line": 2, "paragraph": "MAIN-PARA"},
        {"line": 3, "statement": "CALL"},
        {"file": "SUB.cbl", "line": 1, "program": "SUB", "paragraph": "SUB-PARA"},
        {"file": "SUB.cbl", "line": 2, "program": "SUB", "statement": "IF"},
        {"file": "SUB.cbl", "line": 2, "program": "SUB", "statement": "IF"},
        {"file": "COPYBK.cpy", "line": 7, "statement": "MOVE"},
        {"file": "OTHER.cbl", "line": 1, "program": "UNKNOWN", "statement": "MOVE"},
    ],
}


def test_a_called_programs_lines_are_its_own():
    run = program_run(TRACE, COVERAGE)
    assert dict(run.hits) == {2: 1, 3: 1}
    (sub,) = run.called
    assert sub.program == "SUB" and sub.source == Path("SUB.cbl")
    assert dict(sub.hits) == {1: 1, 2: 2}
    assert sub.missed == {3}  # line 9 is a copybook's
    assert sub.state(2) == "part" and sub.statements == (1, 3)
    assert sub.paragraphs == [("SUB-PARA", 1, 2)]
    # Coverage alone (no trace) still gives the called program its marks.
    assert program_run(None, COVERAGE).called[0].missed == {3}


def test_a_called_program_gets_a_page_linked_from_the_steps(tmp_path):
    folder = tmp_path / "trace"
    (folder / "JOB1").mkdir(parents=True)
    main = tmp_path / "MAIN.cbl"
    main.write_text(
        "       P.\n       MAIN-PARA.\n           CALL 'SUB'.\n           X.\n"
    )
    sub = tmp_path / "SUB.cbl"
    sub.write_text(
        "       SUB-PARA.\n           IF A = B\n              MOVE 1 TO C.\n"
    )
    trace = {**TRACE, "programFile": str(main)}
    coverage = json.loads(json.dumps(COVERAGE))
    coverage["programs"][1]["programFile"] = str(sub)
    (folder / "JOB1" / "S1.MAIN.trace.json").write_text(json.dumps(trace))
    (folder / "JOB1" / "S1.MAIN.coverage.json").write_text(json.dumps(coverage))
    step = {
        "job": "JOB1",
        "step": "S1",
        "program": "MAIN",
        "kind": "cobol",
        "status": "ran",
        "rc": 0,
        "trace": "JOB1/S1.MAIN.trace.json",
        "coverage": "JOB1/S1.MAIN.coverage.json",
    }
    path = {"steps": [step]}
    index = write_source_views(folder, path)
    assert step["source"] == "JOB1/S1.MAIN.html"
    assert step["called"] == [{"program": "SUB", "source": "JOB1/S1.MAIN.SUB.html"}]
    called = (folder / "JOB1" / "S1.MAIN.SUB.html").read_text()
    assert "<h1>SUB</h1>" in called and "called by MAIN" in called
    assert (
        '<tr id="L2" class="part">' in called and '<tr id="L3" class="miss">' in called
    )
    own = (folder / "JOB1" / "S1.MAIN.html").read_text()
    assert 'Calls <a href="S1.MAIN.SUB.html">SUB</a> for real: 1 of 3' in own
    assert '(calls <a href="JOB1/S1.MAIN.SUB.html">SUB</a>)' in index.read_text()
    page = readable_path(path, folder)
    assert (
        "It calls SUB for real: [JOB1/S1.MAIN.SUB.html](JOB1/S1.MAIN.SUB.html)." in page
    )


# -- the trace places a called program's statements --------------------------


def test_a_called_programs_trace_entries_carry_its_file_line_and_program():
    entries = [
        TraceEntry(line=10, statement="MOVE", paragraph=None, program="MAIN"),
        TraceEntry(line=10, statement=None, paragraph="SUB-PARA", program="SUB"),
        TraceEntry(line=11, statement="ADD", paragraph=None, program="sub"),
        TraceEntry(line=99, statement="DISPLAY", paragraph=None, program="SUB"),
    ]
    payload = json.loads(
        format_trace_json(
            entries,
            {10: 3},
            [],
            "case",
            1,
            "P.cut",
            "MAIN.cbl",
            called={"SUB": ("SUB.cbl", {10: 5, 11: 6})},
        )
    )
    assert payload["path"] == [
        {"line": 3, "statement": "MOVE"},
        {"file": "SUB.cbl", "line": 5, "program": "SUB", "paragraph": "SUB-PARA"},
        {"file": "SUB.cbl", "line": 6, "program": "SUB", "statement": "ADD"},
    ]
    # Without the called programs' maps the entries read as before.
    plain = json.loads(
        format_trace_json(entries, {10: 3}, [], "case", 1, "P.cut", "MAIN.cbl")
    )
    assert [e["line"] for e in plain["path"]] == [3, 3]


# -- an EBCDIC file with packed or binary fields ------------------------------


def test_an_ebcdic_file_with_binary_fields_is_not_used(tmp_path):
    from lucille.mock.jobstream.real_data import (
        CONVERTED,
        COPIED,
        REFUSED,
        copy_real_input,
        holds_binary,
    )

    text = ("00001ALICE     0005{" * 4).encode("cp037")
    padded = text + b"\x00" * 20  # LOW-VALUES padding is still text
    packed = text + b"\x01\x2c\x00\x12\x34\x5c" * 3
    assert not holds_binary(text) and not holds_binary(padded)
    assert holds_binary(packed)
    inputs = tmp_path / "inputs"
    for name, data in (("TEXT", text), ("PACKED", packed), ("ASCII", b"00001ALICE\n")):
        (tmp_path / name).write_bytes(data)
    assert copy_real_input(tmp_path / "TEXT", inputs, "A.TEXT") == CONVERTED
    assert copy_real_input(tmp_path / "ASCII", inputs, "A.ASCII") == COPIED
    assert copy_real_input(tmp_path / "PACKED", inputs, "A.PACKED") == REFUSED
    assert sorted(p.name for p in inputs.iterdir()) == ["A.ASCII", "A.TEXT"]
