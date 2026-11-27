"""lucille mock job: the emulated utilities (SORT, IDCAMS, IEBGENER) and their control statements."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import lucille.cobol.api as cj
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.jobstream.utilities import (
    SortTerminated,
    UtilityGap,
    apply_symnames,
    control_statements,
    sort_data,
)

# Fixes for the findings of the 2026-11-13 and 2026-11-14 hourly bug hunts
# that have no closer home among the existing tests.

SORT_IN = b"CCC\nAAA\nBBB\n"


@pytest.mark.parametrize(
    "statements",
    [
        ["  SORT FIELDS=(1,3,CH,A),FILSZ=5"],
        ["  SORT FIELDS=(1,3,CH,A)", "  OPTION SIZE=5"],
        ["  SORT FIELDS=(1,3,CH,A),SKIPREC=1,FILSZ=3"],
    ],
)
def test_an_exact_record_count_that_does_not_match_ends_the_sort(statements):
    with pytest.raises(SortTerminated, match="ICE047A"):
        sort_data(SORT_IN, control_statements(statements), 3)


@pytest.mark.parametrize(
    "statements",
    [
        ["  SORT FIELDS=(1,3,CH,A),FILSZ=3"],
        ["  SORT FIELDS=(1,3,CH,A),FILSZ=E5"],
        ["  SORT FIELDS=(1,3,CH,A),FILSZ=U5"],
        ["  SORT FIELDS=(1,3,CH,A)", "  OPTION SIZE=3"],
    ],
)
def test_a_matching_or_estimated_record_count_sorts(statements):
    out = sort_data(SORT_IN, control_statements(statements), 3)
    assert out == b"AAA\nBBB\nCCC\n"


@pytest.mark.parametrize(
    ("operands", "expected"),
    [
        # SIZE= counts the records read (SKIPREC'd ones too); FILSZ= the
        # records sorted.
        ("SKIPREC=1,FILSZ=2,SIZE=3", b"AAA\nBBB\n"),
        # STOPAFT= stops the read after SKIPREC+STOPAFT records.
        ("STOPAFT=2,SIZE=2,FILSZ=2", b"AAA\nCCC\n"),
        ("SKIPREC=1,STOPAFT=1,SIZE=2,FILSZ=1", b"AAA\n"),
    ],
)
def test_size_counts_records_read_and_filsz_records_sorted(operands, expected):
    statements = [f"  SORT FIELDS=(1,3,CH,A),{operands}"]
    assert sort_data(SORT_IN, control_statements(statements), 3) == expected


# SORT emulation: OUTREC C'...' constants are copied as coded (issue #211).
#
# DFSORT keeps a constant's case, reads a doubled apostrophe as one, and a
# blank or a comma inside the quotes is part of the constant.

DATA = b"AAAA\nBBBB\n"


def _outrec(build: str) -> bytes:
    statements = control_statements(["  SORT FIELDS=COPY", "  OUTREC " + build])
    return sort_data(DATA, statements, 4)


@pytest.mark.parametrize(
    ("build", "suffix"),
    [
        ("BUILD=(1,4,C'total')", b"total"),
        ("BUILD=(1,4,C'IT''S')", b"IT'S"),
        ("BUILD=(1,4,C'A,B')", b"A,B"),
        ("BUILD=(1,4,C'(x)')", b"(x)"),
        ("FIELDS=(1,4,2C'ab')", b"abab"),
        ("BUILD=(1,4,c'Mixed Case, ok')", b"Mixed Case, ok"),
    ],
)
def test_a_constant_is_kept_as_coded_issue_211(build: str, suffix: bytes) -> None:
    assert _outrec(build) == b"AAAA" + suffix + b"\nBBBB" + suffix + b"\n"


def test_a_blank_inside_a_constant_does_not_end_the_operands_issue_211() -> None:
    # Line-sequential output drops trailing blanks, so the constant sits inside.
    assert _outrec("BUILD=(1,2,C' - ',3,2)") == b"AA - AA\nBB - BB\n"


def test_text_after_the_operand_field_is_still_a_comment_issue_211() -> None:
    assert _outrec("BUILD=(1,2,C' - ',3,2) a remark") == b"AA - AA\nBB - BB\n"


def test_keywords_outside_quotes_are_still_case_insensitive_issue_211() -> None:
    statements = control_statements(["  sort fields=copy", "  outrec build=(1,2)"])
    assert sort_data(DATA, statements, 4) == b"AA\nBB\n"


def test_a_constant_continued_on_the_next_line_keeps_its_case_issue_211() -> None:
    statements = control_statements(
        ["  SORT FIELDS=COPY", "  OUTREC BUILD=(1,4,", "               C'end')"]
    )
    assert sort_data(DATA, statements, 4) == b"AAAAend\nBBBBend\n"


def test_a_symbol_name_inside_a_constant_is_not_replaced_issue_211() -> None:
    lines = apply_symnames(
        ["  SORT FIELDS=COPY", "  OUTREC BUILD=(CODE,C'CODE')"], ["CODE,1,4"]
    )
    assert lines[1] == "  OUTREC BUILD=(1,4,C'CODE')"
    assert sort_data(DATA, control_statements(lines), 4) == (b"AAAACODE\nBBBBCODE\n")


# -- #441: SORT framing comes from the data -----------------------------------


def _lines(keys):
    return b"".join(f"CUST000{k} NAME{k:03d}".encode() + b"\n" for k in keys)


def test_line_sequential_sort_ignores_the_dcb_lrecl_issue_441():
    from lucille.mock.jobstream.utilities import sort_data

    data = _lines([8, 3, 6, 1, 7, 2, 5, 4])  # 160 bytes: a multiple of 80
    out = sort_data(data, [("SORT", "FIELDS=(1,8,CH,A)")], 80)
    assert out == _lines(range(1, 9))


def test_key_past_a_short_line_reads_blanks_issue_441():
    from lucille.mock.jobstream.utilities import sort_data

    data = b"B\nA  X\nA\n"
    out = sort_data(data, [("SORT", "FIELDS=(1,1,CH,A,4,1,CH,A)")], 80)
    assert out == b"A\nA  X\nB\n"


def test_fixed_records_without_newlines_still_split_by_lrecl_issue_441():
    from lucille.mock.jobstream.utilities import sort_data

    assert sort_data(b"BBAA", [("SORT", "FIELDS=(1,2,CH,A)")], 2) == b"AABB"


def test_unframed_data_with_a_stray_newline_is_a_gap_issue_441():
    from lucille.mock.jobstream.utilities import UtilityGap, sort_data

    with pytest.raises(UtilityGap):
        sort_data(b"AB\nCD", [("SORT", "FIELDS=(1,2,CH,A)")], None)


DATA_2 = b"C\nA\nD\nB\n"


@pytest.mark.parametrize(
    ("statements", "expected"),
    [
        (["  SORT FIELDS=(1,1,CH,A),SKIPREC=2"], b"B\nD\n"),
        (["  SORT FIELDS=(1,1,CH,A),STOPAFT=2"], b"A\nC\n"),
        (["  SORT FIELDS=(1,1,CH,A),SKIPREC=1,STOPAFT=2"], b"A\nD\n"),
        (["  SORT FIELDS=(1,1,CH,A)", "  OPTION SKIPREC=2"], b"B\nD\n"),
        (["  SORT FIELDS=COPY,STOPAFT=1"], b"C\n"),
        (["  OPTION COPY,SKIPREC=3"], b"B\n"),
        (["  SORT FIELDS=(1,1,CH,A),EQUALS"], b"A\nB\nC\nD\n"),
    ],
)
def test_sort_skiprec_and_stopaft(statements: list[str], expected: bytes) -> None:
    # #463: applied to the input records, before the sort.
    assert sort_data(DATA_2, control_statements(statements), 1) == expected


@pytest.mark.parametrize(
    "statement",
    [
        "  SORT FIELDS=(1,1,CH,A),SKIPREC=X",
        "  SORT FIELDS=(1,1,CH,A),FOO=1",
        "  MERGE FIELDS=(1,1,CH,A),SKIPREC=1",
    ],
)
def test_other_sort_operands_are_gaps(statement: str) -> None:
    with pytest.raises(UtilityGap):
        sort_data(DATA_2, control_statements([statement]), 1)


def _dd(
    name, dataset=None, disposition=None, *, instream=None, lrecl=None, dummy=False
):
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        is_dummy=dummy,
        is_instream=instream is not None,
        instream_lines=instream,
        sysout=None,
        record_length=lrecl,
    )
    dd.flatten = lambda: [dd]
    return dd


def _step(name, program, dds, condition=None):
    return SimpleNamespace(
        name=name, program=program, dd_statements=dds, condition=condition
    )


def _run(monkeypatch, tmp_path: Path, steps, inputs=None, expected=None, **options):
    data = tmp_path / "data"
    data.mkdir()
    for name, content in (inputs or {}).items():
        (data / name).write_bytes(content)
    (tmp_path / "j.jcl").write_text("x")
    monkeypatch.setattr(
        cj,
        "parse_jcl",
        lambda *a, **k: SimpleNamespace(
            errors=[], jobs=[SimpleNamespace(name="J", steps=steps)], unresolved=[]
        ),
    )
    return run_job_stream(
        JobOptions(
            jcl=tmp_path / "j.jcl",
            sources=options.pop("sources", []),
            data=data,
            expected=expected,
            work_dir=tmp_path,
            **options,
        )
    )


def test_instream_sortin_without_lrecl_sorts_80_byte_cards(monkeypatch, tmp_path):
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "OUT.SORTED").write_bytes(b"AAA".ljust(80) + b"BBB".ljust(80))
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["BBB", "AAA"]),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)"),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,3,CH,A)"]),
                ],
            )
        ],
        expected=expected,
    )
    assert report["steps"][0]["status"] == "ran", report
    assert report["datasets"] == [{"name": "OUT.SORTED", "status": "same"}]


@pytest.mark.parametrize(
    ("out_lrecl", "width"), [(40, 40), (160, 160)], ids=["shorter", "longer"]
)
def test_instream_sortin_is_split_as_cards_then_fitted_to_sortout(
    monkeypatch, tmp_path, out_lrecl, width
):
    """#460: SORTOUT's LRECL does not re-split 80-byte in-stream cards."""
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "OUT.DS").write_bytes(
        b"AAAAA RECORD TWO".ljust(width) + b"BBBBB RECORD ONE".ljust(width)
    )
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["BBBBB RECORD ONE", "AAAAA RECORD TWO"]),
                    _dd("SORTOUT", "OUT.DS", "(NEW,CATLG)", lrecl=out_lrecl),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,5,CH,A)"]),
                ],
            )
        ],
        expected=expected,
    )
    assert report["steps"][0]["status"] == "ran", report
    assert report["datasets"] == [{"name": "OUT.DS", "status": "same"}]


def test_exact_filsz_mismatch_ends_the_sort_with_rc16(monkeypatch, tmp_path):
    # Bug hunt 2026-11-13: an exact FILSZ= that doesn't match is ICE047A.
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["CCC", "AAA", "BBB"]),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)"),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,3,CH,A),FILSZ=5"]),
                ],
            )
        ],
    )
    step = report["steps"][0]
    assert step["rc"] == 16 and "ICE047A" in step["detail"], report
    assert step["writes"] == []


# -- #410: a remark on a continued statement keeps the next line's operands ---


@pytest.mark.parametrize(
    ("statements", "expected"),
    [
        (["  SORT FIELDS=(1,1,CH,A),     ACCOUNT KEY", "  STOPAFT=2"], b"A\nC\n"),
        (
            ["  SORT FIELDS=(1,1,CH,A)", "  OPTION SKIPREC=1,  HEADER", "  STOPAFT=2"],
            b"A\nD\n",
        ),
        (["  OPTION COPY,  copy only", "  SKIPREC=3   the trailer"], b"B\n"),
    ],
    ids=["sort-stopaft", "option-skiprec", "option-copy"],
)
def test_a_remark_before_a_continuation_keeps_its_operands(statements, expected):
    assert sort_data(DATA_2, control_statements(statements), 1) == expected


def test_a_remark_before_a_continued_filsz_still_checks_it():
    statements = ["  SORT FIELDS=(1,3,CH,A),   the key", "  FILSZ=5"]
    with pytest.raises(SortTerminated, match="ICE047A"):
        sort_data(SORT_IN, control_statements(statements), 3)


def test_a_remark_inside_a_split_outrec_build_is_dropped():
    statements = control_statements(
        ["  SORT FIELDS=COPY", "  OUTREC BUILD=(1,2,   first two", "  3,2)  last two"]
    )
    assert statements[1] == ("OUTREC", "BUILD=(1,2,3,2)")
    assert sort_data(DATA, statements, 4) == b"AAAA\nBBBB\n"


def test_a_constant_split_across_lines_keeps_its_blanks():
    """Broken at column 71 with a column-72 mark (#546), the constant keeps
    its blanks up to column 71 and goes on in column 16."""
    first = "  OUTREC BUILD=(1,4,C'A B".ljust(71) + "*"
    statements = control_statements(["  SORT FIELDS=COPY", first, " " * 15 + "C D')"])
    assert statements[1] == ("OUTREC", "BUILD=(1,4,C'A B" + " " * 46 + "C D')")


# -- #536: a statement with no operands (END) is a statement of its own -------


@pytest.mark.parametrize(
    ("statements", "parsed", "expected"),
    [
        (
            [" SORT FIELDS=(1,1,CH,A)", " END"],
            [("SORT", "FIELDS=(1,1,CH,A)"), ("END", "")],
            b"A\nB\nC\nD\n",
        ),
        ([" OPTION COPY", " END"], [("OPTION", "COPY"), ("END", "")], DATA_2),
        (
            [" SORT FIELDS=COPY", " END"],
            [("SORT", "FIELDS=COPY"), ("END", "")],
            DATA_2,
        ),
    ],
    ids=["sort-fields", "option-copy", "sort-fields-copy"],
)
def test_a_bare_end_is_not_glued_onto_the_statement_before_it(
    statements, parsed, expected
):
    assert control_statements(statements) == parsed
    assert sort_data(DATA_2, control_statements(statements), 1) == expected


@pytest.mark.parametrize(
    "after",
    [
        " OUTREC BUILD=(1,2)",
        " INCLUDE COND=(1,1,CH,EQ,C'A')",
        " SORT FIELDS=(1,4,CH,D)",
    ],
    ids=["outrec", "include", "sort"],
)
def test_statements_after_end_are_not_read(after):
    """DFSORT stops reading its control statements at END: coded after it,
    an OUTREC that would rebuild the records is not applied."""
    statements = control_statements([" SORT FIELDS=COPY", " END", after])
    assert statements == [("SORT", "FIELDS=COPY"), ("END", "")]
    assert sort_data(DATA, statements, 4) == DATA


def test_exit_statements_after_end_are_still_a_gap():
    """MODS belongs before END and DFSORT reads nothing after it, but a deck
    that codes one may expect exits: a gap, not a run without them."""
    statements = control_statements([" SORT FIELDS=COPY", " END", " MODS E15=(X,100)"])
    assert statements[-1] == ("MODS", "E15=(X,100)")
    with pytest.raises(UtilityGap, match="MODS"):
        sort_data(DATA, statements, 4)


@pytest.mark.parametrize(
    ("second", "joined"),
    [(" END", "FIELDS=(1,1,CH,A),END"), (" OPTION COPY", "FIELDS=(1,1,CH,A),OPTION")],
    ids=["end", "option"],
)
def test_a_verb_after_a_trailing_comma_continues_the_statement(second, joined):
    """DFSORT reads the line after a trailing comma as a continuation, so a
    verb there is an operand it rejects: a gap, not a second statement."""
    statements = control_statements([" SORT FIELDS=(1,1,CH,A),", second])
    assert statements == [("SORT", joined)]
    with pytest.raises(UtilityGap, match="is not emulated"):
        sort_data(DATA_2, statements, 1)


def test_a_one_word_continuation_still_joins_the_statement_before_it():
    statements = control_statements([" SORT FIELDS=(1,1,CH,A),", "   EQUALS"])
    assert statements == [("SORT", "FIELDS=(1,1,CH,A),EQUALS")]
    assert sort_data(DATA_2, statements, 1) == b"A\nB\nC\nD\n"


@pytest.mark.parametrize(
    ("first", "joined"),
    [
        (" SORT FIELDS=(1,1,CH,A);", ("SORT", "FIELDS=(1,1,CH,A);END")),
        (" OUTREC FIELDS=(1,1,3:", ("OUTREC", "FIELDS=(1,1,3:END")),
    ],
    ids=["semicolon", "colon"],
)
def test_a_verb_after_a_trailing_semicolon_or_colon_continues_the_statement(
    first, joined
):
    """DFSORT continues a statement whose operand field ends in a comma,
    semicolon or colon followed by a blank, so END there is an operand."""
    statements = control_statements([" SORT FIELDS=COPY", first, " END"])
    assert statements == [("SORT", "FIELDS=COPY"), joined]
    with pytest.raises(UtilityGap, match="is not emulated"):
        sort_data(DATA_2, statements, 1)


@pytest.mark.parametrize(
    "statements",
    [
        [" SORT FIELDS=(1,1,CH,A);", "   EQUALS"],
        [" SORT FIELDS=(1,1,CH,A);EQUALS"],
        [" SORT FIELDS=(1,1,CH,A)", " OPTION EQUALS;SKIPREC=0"],
    ],
    ids=["continued", "one-line", "option"],
)
def test_a_semicolon_separates_operands_as_a_comma_does(statements):
    assert sort_data(DATA_2, control_statements(statements), 1) == b"A\nB\nC\nD\n"


def test_a_colon_continuation_keeps_the_colon_of_an_outrec_column():
    statements = control_statements(
        [" SORT FIELDS=COPY", " OUTREC FIELDS=(1,1,3:", "   1,1)"]
    )
    assert statements[1] == ("OUTREC", "FIELDS=(1,1,3:1,1)")
    assert sort_data(DATA_2, statements, 1) == b"C C\nA A\nD D\nB B\n"


@pytest.mark.parametrize(
    "statements",
    [
        [" SORT FIELDS=(1,1;CH,A)"],
        [" SORT FIELDS=(1,1,", "   CH;A)"],
        [" SORT FIELDS=COPY", " OUTREC FIELDS=(1,1;3:1,1)"],
    ],
    ids=["sort", "sort-continued", "outrec"],
)
def test_a_semicolon_inside_parentheses_is_a_gap(statements):
    """DFSORT documents `;` as a separator between operands, not inside a
    parenthesised list: not guessed."""
    with pytest.raises(UtilityGap, match="';' within an operand is not emulated"):
        sort_data(DATA_2, control_statements(statements), 1)


def test_an_outrec_operand_followed_by_a_semicolon_is_a_gap_as_coded():
    statements = control_statements([" SORT FIELDS=COPY", " OUTREC FIELDS=(1,1);"])
    with pytest.raises(UtilityGap, match=r"^OUTREC FIELDS=\(1,1\); is not emulated$"):
        sort_data(DATA_2, statements, 1)


def test_a_semicolon_inside_a_constant_is_data():
    statements = control_statements([" SORT FIELDS=COPY", " OUTREC FIELDS=(1,1,C';')"])
    assert sort_data(DATA_2, statements, 1) == b"C;\nA;\nD;\nB;\n"


@pytest.mark.parametrize(
    ("lines", "parsed", "expected"),
    [
        (
            ["MYSORT SORT FIELDS=(1,1,CH,A)", " END"],
            [("SORT", "FIELDS=(1,1,CH,A)"), ("END", "")],
            b"A\nB\nC\nD\n",
        ),
        (
            [" OPTION EQUALS", "S1 SORT FIELDS=(1,1,CH,A)"],
            [("OPTION", "EQUALS"), ("SORT", "FIELDS=(1,1,CH,A)")],
            b"A\nB\nC\nD\n",
        ),
        (
            [" SORT FIELDS=COPY", "OUT1 OUTREC FIELDS=(1,1,C'-')"],
            [("SORT", "FIELDS=COPY"), ("OUTREC", "FIELDS=(1,1,C'-')")],
            b"C-\nA-\nD-\nB-\n",
        ),
        (
            ["A'B SORT FIELDS=(1,1,CH,A)"],
            [("SORT", "FIELDS=(1,1,CH,A)")],
            b"A\nB\nC\nD\n",
        ),
        (
            [" SORT FIELDS=(1,1,CH,A)", "MARKER"],
            [("SORT", "FIELDS=(1,1,CH,A)")],
            b"A\nB\nC\nD\n",
        ),
    ],
    ids=["first", "after-option", "outrec", "quote-in-label", "label-alone"],
)
def test_a_label_in_column_1_starts_its_own_statement(lines, parsed, expected):
    """DFSORT: a label begins in column 1 and ends at the first blank; a
    label alone on its line is printed but otherwise not processed."""
    statements = control_statements(lines)
    assert statements == parsed
    assert sort_data(DATA_2, statements, 1) == expected


def test_a_numeric_label_is_not_glued_onto_the_operand_before_it():
    """`0` in column 1 labels the OUTREC; read as a continuation it made
    SKIPREC=1 into SKIPREC=10 and dropped the OUTREC."""
    statements = control_statements(
        [" SORT FIELDS=(1,1,CH,A),SKIPREC=1", "0 OUTREC FIELDS=(1,1,C'-')"]
    )
    assert statements == [
        ("SORT", "FIELDS=(1,1,CH,A),SKIPREC=1"),
        ("OUTREC", "FIELDS=(1,1,C'-')"),
    ]
    data = b"".join(f"{c}\n".encode() for c in "CADBFEHG")
    assert sort_data(data, statements, 1) == b"A-\nB-\nD-\nE-\nF-\nG-\nH-\n"


@pytest.mark.parametrize(
    "lines",
    [
        [" SORT FIELDS=(1,1,CH,A),", "X  EQUALS"],
        [" SORT FIELDS=COPY", " OUTREC FIELDS=(1,1,C'AB".ljust(71) + "*", "CD')"],
    ],
    ids=["after-comma", "inside-constant"],
)
def test_a_continuation_line_starting_in_column_1_is_a_gap(lines):
    """Column 1 of a DFSORT continuation line must be blank, and a label
    cannot be coded on one."""
    with pytest.raises(UtilityGap, match="starts in column 1"):
        control_statements(lines)


@pytest.mark.parametrize(
    ("lines", "verb"),
    [
        (["SORT FIELDS=(1,1,CH,A)"], "SORT"),
        ([" SORT FIELDS=(1,1,CH,A)", "OPTION COPY"], "OPTION"),
    ],
    ids=["sort", "option"],
)
def test_a_verb_in_column_1_is_a_gap_naming_it_as_a_label(lines, verb):
    """DFSORT reads a verb coded from column 1 as a label, and the operands
    after it as the statement."""
    with pytest.raises(
        UtilityGap, match=f"^'{verb}' starts in column 1, so DFSORT reads it as a label"
    ):
        control_statements(lines)


def test_a_label_spelled_like_a_verb_still_labels_its_statement():
    statements = control_statements(["SORT SORT FIELDS=(1,1,CH,A)", "END"])
    assert statements == [("SORT", "FIELDS=(1,1,CH,A)")]
    assert sort_data(DATA_2, statements, 1) == b"A\nB\nC\nD\n"


def test_a_labelled_operation_the_emulation_does_not_know_is_a_gap_as_coded():
    statements = control_statements([" SORT FIELDS=(1,1,CH,A)", "L1 EQUALS"])
    assert statements == [("SORT", "FIELDS=(1,1,CH,A)"), ("EQUALS", "")]
    with pytest.raises(UtilityGap, match="^EQUALS is not emulated$"):
        sort_data(DATA_2, statements, 1)


def test_a_labelled_exit_statement_after_end_is_still_a_gap():
    statements = control_statements(
        [" SORT FIELDS=COPY", " END", "X1 MODS E15=(X,100)"]
    )
    assert statements[-1] == ("MODS", "E15=(X,100)")
    with pytest.raises(UtilityGap, match="MODS"):
        sort_data(DATA, statements, 4)


# -- #546: column 72 continues a statement (IBM "Continuation lines") ---------


def _marked(text: str) -> str:
    """*text* ending in column 71, a nonblank continuation mark in column 72."""
    return text.rjust(71) + "*"


@pytest.mark.parametrize(
    ("lines", "parsed"),
    [
        (
            [_marked("INCLUDE COND=(5,4,CH,E"), " " * 15 + "Q,C'ABCD')"],
            ("INCLUDE", "COND=(5,4,CH,EQ,C'ABCD')"),
        ),
        (
            [_marked("SORT FIELDS=(9,3,"), " " * 15 + "ZD,A)"],
            ("SORT", "FIELDS=(9,3,ZD,A)"),
        ),
        (
            [_marked("OUTREC FIELDS=(1,80,C'BLANK WITHIN A"), " " * 15 + " LITERAL')"],
            ("OUTREC", "FIELDS=(1,80,C'BLANK WITHIN A LITERAL')"),
        ),
        (
            [_marked("INCLUDE COND=(5,4,CH,EQ,C'AB"), "     CD')"],
            ("INCLUDE", "COND=(5,4,CH,EQ,C'ABCD')"),
        ),
        ([_marked("SORT FIELDS=(9,3,"), "      ZD,A)"], ("SORT", "FIELDS=(9,3,ZD,A)")),
        (
            [_marked("OUTREC FIELDS=(5,4,2X"), "        ,9,3,ZD,M26,80:X)"],
            ("OUTREC", "FIELDS=(5,4,2X,9,3,ZD,M26,80:X)"),
        ),
    ],
    ids=[
        "16-include",
        "16-sort",
        "16-blank",
        "2-15-include",
        "2-15-sort",
        "2-15-outrec",
    ],
)
def test_ibm_s_explicit_continuation_examples_read_as_ibm_shows(lines, parsed):
    """The guide's examples: after a nonblank column 72, the next line goes on
    in column 16 (blank or not) when columns 2-15 are blank, else at the first
    nonblank in columns 2-15."""
    assert control_statements(lines) == [parsed]


def test_a_blank_in_column_16_stays_in_the_constant():
    statements = control_statements(
        [
            " SORT FIELDS=COPY",
            _marked("OUTREC FIELDS=(1,1,C'BLANK WITHIN A"),
            " " * 15 + " LITERAL')",
        ]
    )
    assert sort_data(b"C\nA\n", statements, 1) == (
        b"CBLANK WITHIN A LITERAL\nABLANK WITHIN A LITERAL\n"
    )


def test_an_explicitly_continued_constant_keeps_its_case():
    statements = control_statements(
        [" SORT FIELDS=COPY", _marked("OUTREC FIELDS=(1,1,C'ab"), " " * 15 + "cd')"]
    )
    assert sort_data(b"C\nA\n", statements, 1) == b"Cabcd\nAabcd\n"


def test_an_explicitly_continued_sort_runs():
    statements = control_statements([_marked("SORT FIELDS=(1,"), "  1,CH,A)"])
    assert sort_data(DATA_2, statements, 1) == b"A\nB\nC\nD\n"


@pytest.mark.parametrize(
    "remark",
    [
        ["   0 CONTINUED REMARK"],
        ["   0 MORE".ljust(71) + "*", "   0 AND MORE"],
    ],
    ids=["one-line", "remark-continued-again"],
)
def test_a_remark_continued_in_column_72_is_not_read_as_operands(remark):
    """A statement ending before column 72 with a nonblank column 72 goes on
    as a remark: the next line is all remark (read as a continuation, its `0`
    made SKIPREC=1 into SKIPREC=10)."""
    first = " SORT FIELDS=(1,1,CH,A),SKIPREC=1     THIS IS A".ljust(71) + "*"
    statements = control_statements([first, *remark, " OPTION EQUALS"])
    assert statements == [
        ("SORT", "FIELDS=(1,1,CH,A),SKIPREC=1"),
        ("OPTION", "EQUALS"),
    ]
    data = b"".join(f"{c}\n".encode() for c in "CADB")
    assert sort_data(data, statements, 1) == b"A\nB\nD\n"


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (
            [" SORT FIELDS=COPY", "  OUTREC BUILD=(1,4,C'A B", "   C D')"],
            "left open at the end of a line",
        ),
        ([_marked("SORT FIELDS=(1,")], "no line follows"),
        (
            [" SORT FIELDS=(1,1,CH,A),".ljust(71) + "*", "   EQUALS"],
            "column 72 after an operand ending in ','",
        ),
        (
            [_marked("SORT FIELDS=(1,"), "* A COMMENT", "  1,CH,A)"],
            "starts in column 1",
        ),
    ],
    ids=[
        "open-constant-no-mark",
        "mark-on-last-line",
        "comma-and-mark",
        "comment-after-mark",
    ],
)
def test_a_continuation_dfsort_does_not_read_that_way_is_a_gap(lines, message):
    with pytest.raises(UtilityGap, match=message):
        control_statements(lines)


@pytest.mark.parametrize(
    "lines",
    [
        [
            _marked("SORT FIELDS=(1,1,CH,A)"),
            " " * 15 + " THIS IS A REMARK",
            " OPTION EQUALS",
        ],
        [_marked("SORT FIELDS=(1,1,CH,A)"), "", " OPTION EQUALS"],
    ],
    ids=["blank-column-16", "blank-line"],
)
def test_a_blank_after_an_operand_complete_at_column_71_ends_it(lines):
    """Column 16 is read blank or not: after an operand complete at column
    71, a blank there ends it and the rest of the line is a remark."""
    statements = control_statements(lines)
    assert statements == [("SORT", "FIELDS=(1,1,CH,A)"), ("OPTION", "EQUALS")]
    assert sort_data(DATA_2, statements, 1) == b"A\nB\nC\nD\n"


def test_a_blank_in_column_16_inside_a_broken_operand_is_a_gap():
    """IBM's `Z` + ` D`: the blank ends the operand inside a key, which
    DFSORT rejects."""
    statements = control_statements([_marked("SORT FIELDS=(1,1,C"), " " * 15 + " H,A)"])
    assert statements == [("SORT", "FIELDS=(1,1,C")]
    with pytest.raises(UtilityGap, match="is not emulated"):
        sort_data(DATA_2, statements, 1)


def test_a_symbol_that_pushes_only_the_remark_past_column_71_is_read():
    line = "  SORT FIELDS=(KEY,A)" + " " * 3 + "R" * 46
    lines = apply_symnames([line], ["KEY,1,1,CH"])
    assert lines == ["  SORT FIELDS=(1,1,CH,A)"]
    assert sort_data(DATA_2, control_statements(lines), 1) == b"A\nB\nC\nD\n"


def test_a_symbol_keeps_the_sequence_numbers_out_of_column_72():
    lines = apply_symnames(
        ["  SORT FIELDS=(CUSTOMER_KEY,A)".ljust(72) + "00000010"],
        ["CUSTOMER_KEY,1,1,CH"],
    )
    assert sort_data(DATA_2, control_statements(lines), 1) == b"A\nB\nC\nD\n"


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (
            [_marked("SORT FIELDS=(KEY,"), " " * 15 + "A)"],
            "symbol in a statement continued in column 72",
        ),
        (
            [_marked("SORT FIELDS=(1,"), " " * 15 + "1,CH,A,KEY,A)"],
            "symbol in a statement continued in column 72",
        ),
        (["  SORT FIELDS=(" + ",".join(["KEY,A"] * 7) + ")"], "past column 71"),
    ],
    ids=["marked-line", "continuation-line", "too-long"],
)
def test_a_symbol_that_moves_the_columns_is_a_gap(lines, message):
    """Replaced in the card images, a symbol shifts the columns DFSORT's
    continuation rules read, or pushes text past column 71."""
    with pytest.raises(UtilityGap, match=message):
        control_statements(apply_symnames(lines, ["KEY,1,1,CH"]))


def test_a_bare_statement_the_emulation_does_not_do_is_named_as_coded():
    with pytest.raises(UtilityGap, match="^INCLUDE is not emulated$"):
        sort_data(DATA_2, control_statements([" SORT FIELDS=COPY", " INCLUDE"]), 1)


def test_a_sort_step_whose_deck_ends_with_end_runs(monkeypatch, tmp_path):
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "OUT.SORTED").write_bytes(b"AAA".ljust(80) + b"BBB".ljust(80))
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["BBB", "AAA"]),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)"),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,3,CH,A)", "  END"]),
                ],
            )
        ],
        expected=expected,
    )
    assert report["steps"][0]["status"] == "ran", report
    assert report["datasets"] == [{"name": "OUT.SORTED", "status": "same"}]


def test_a_sort_step_keeps_the_blank_of_a_constant_continued_in_column_16(
    monkeypatch, tmp_path
):
    expected = tmp_path / "expected"
    expected.mkdir()
    # No LRECL on SORTOUT: the built records keep their 25 bytes.
    (expected / "OUT.SORTED").write_bytes(
        b"AAABLANK WITHIN A LITERAL" + b"BBBBLANK WITHIN A LITERAL"
    )
    sysin = [
        "  SORT FIELDS=(1,3,CH,A)",
        _marked("OUTREC FIELDS=(1,3,C'BLANK WITHIN A") + "00000020",
        " " * 15 + " LITERAL')",
    ]
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["BBB", "AAA"]),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)"),
                    _dd("SYSIN", instream=sysin),
                ],
            )
        ],
        expected=expected,
    )
    assert report["steps"][0]["status"] == "ran", report
    assert report["datasets"] == [{"name": "OUT.SORTED", "status": "same"}]


# --- #535: CH keys compare in EBCDIC order, as DFSORT on z/OS does -----------


def test_the_issue_s_mixed_case_and_digit_keys_sort_in_ebcdic_order():
    statements = control_statements([" SORT FIELDS=(1,3,CH,A)"])
    # ASCII order gave b"101\nA01\nB01\nb01\n".
    assert sort_data(b"A01\n101\nb01\nB01\n", statements, 3) == (
        b"b01\nA01\nB01\n101\n"
    )


#: Blank, a special, lower case, upper case, digits: EBCDIC's order (X'40',
#: X'5C', X'81'-X'A9', X'C1'-X'E9', X'F0'-X'F9').
_EBCDIC_SORTED = [b" 1", b"*1", b"a1", b"z1", b"A1", b"Z1", b"01", b"91"]


@pytest.mark.parametrize("verb", ["SORT", "MERGE"])
@pytest.mark.parametrize("order", ["A", "D"])
def test_ch_keys_sort_and_merge_in_ebcdic_order(verb, order):
    shuffled = b"".join(_EBCDIC_SORTED[i] for i in (7, 5, 0, 2, 4, 6, 1, 3))
    statements = control_statements([f" {verb} FIELDS=(1,2,CH,{order})"])
    expected = _EBCDIC_SORTED if order == "A" else _EBCDIC_SORTED[::-1]
    assert sort_data(shuffled, statements, 2) == b"".join(expected)


def test_equal_ch_keys_keep_their_input_order():
    statements = control_statements([" SORT FIELDS=(1,1,CH,A),EQUALS"])
    assert sort_data(b"a2A1a1A2", statements, 2) == b"a2a1A1A2"


def test_only_ch_keys_change_order_zd_keys_still_compare_as_numbers():
    statements = control_statements([" SORT FIELDS=(1,1,CH,A,2,2,ZD,A)"])
    assert sort_data(b"A10a02A02a10", statements, 3) == b"a02a10A02A10"


# LOW-VALUES and HIGH-VALUES are X'00' and X'FF' in EBCDIC too: a header of
# LOW-VALUES still sorts first and a trailer of HIGH-VALUES last.
_HEADER, _TRAILER = b"\x00\x00\x00", b"\xff\xff\xff"


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        ("A", [_HEADER, b"abc", b"ABC", b"123", _TRAILER]),
        ("D", [_TRAILER, b"123", b"ABC", b"abc", _HEADER]),
    ],
)
def test_low_and_high_values_keys_sort_first_and_last(order, expected):
    statements = control_statements([f" SORT FIELDS=(1,3,CH,{order})"])
    records = b"ABC" + _TRAILER + b"123" + _HEADER + b"abc"
    assert sort_data(records, statements, 3) == b"".join(expected)


def test_high_values_inside_a_key_compare_above_every_character():
    statements = control_statements([" SORT FIELDS=(1,2,CH,A)"])
    assert sort_data(b"A\xff9 A1", statements, 2) == b"A1A\xff9 "


@pytest.mark.parametrize(
    "records", [b"\x00\x41\x00\x81", b"A\tB ", b"A1\xe91", b"\x7f1A1"]
)
def test_a_ch_key_over_non_character_bytes_is_a_gap(records):
    # A binary (COMP) field or a non-ASCII byte has no EBCDIC value to trust;
    # comparing some keys raw and the rest translated would be neither order.
    statements = control_statements([" SORT FIELDS=(1,2,CH,A)"])
    with pytest.raises(UtilityGap, match=r"CH key 1,2 holds non-character bytes"):
        sort_data(records, statements, 2)


def test_non_character_bytes_outside_the_ch_key_still_sort():
    statements = control_statements([" SORT FIELDS=(1,1,CH,A,2,1,BI,A)"])
    assert sort_data(b"B\x81A\x01A\x00", statements, 2) == b"A\x00A\x01B\x81"


def test_a_job_sort_step_over_a_binary_ch_key_is_a_gap_naming_the_key(
    monkeypatch, tmp_path
):
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", "IN.COMP", "SHR", lrecl=2),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)", lrecl=2),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,2,CH,A)"]),
                ],
            )
        ],
        inputs={"IN.COMP": b"\x00\x81\x00\x41"},
    )
    step = report["steps"][0]
    assert step["name"] == "S1"
    assert step["status"] == "gap", report
    assert "CH key 1,2 holds non-character bytes (X'0081')" in step["detail"]
    assert "not emulated" in step["detail"]
    assert "declare the key as BI if it holds binary data" in step["detail"]


def test_a_long_ch_key_gap_shows_only_its_first_bytes():
    statements = control_statements([" SORT FIELDS=(1,40,CH,A)"])
    with pytest.raises(UtilityGap) as caught:
        sort_data(b"\x81" * 80, statements, 40)
    assert f"(X'{'81' * 16}'...)" in str(caught.value)


def test_a_job_sort_step_writes_sortout_in_ebcdic_order(monkeypatch, tmp_path):
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "OUT.SORTED").write_bytes(
        b"".join(key.ljust(80) for key in (b"b01", b"A01", b"B01", b"101"))
    )
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "SORT",
                [
                    _dd("SORTIN", instream=["A01", "101", "b01", "B01"]),
                    _dd("SORTOUT", "OUT.SORTED", "(NEW,CATLG)"),
                    _dd("SYSIN", instream=["  SORT FIELDS=(1,3,CH,A)"]),
                ],
            )
        ],
        expected=expected,
    )
    assert report["steps"][0]["status"] == "ran", report
    assert report["datasets"] == [{"name": "OUT.SORTED", "status": "same"}]
