"""Source margins: sequence fields, automatic margin detection and free-form lines."""

import json

import pytest

from lucille.pl1 import api, parse_pl1
from lucille.pl1._margins import detect_margins


def targets(src: str) -> list[str]:
    return [c.target for c in parse_pl1(src).ast.calls]


class TestMargins:
    """#9: sequence numbers in columns 73-80 are not code."""

    @staticmethod
    def numbered(*records: str) -> str:
        return "".join(
            r.ljust(72) + f"PRG{n:05d}\n" for n, r in enumerate(records, start=1)
        )

    def test_continued_call_target(self):
        src = self.numbered(" M: PROC;", " CALL", "      SUBA(X);", " END M;")
        assert targets(src) == ["SUBA"]

    def test_continued_arguments_fetch_and_include(self):
        src = self.numbered(
            " M: PROC;",
            " CALL SUBA(X,",
            "   Y);",
            " FETCH",
            "   DYN;",
            " %INCLUDE",
            "   CUSTREC;",
            " END M;",
        )
        ast = parse_pl1(src).ast
        assert ast.calls[0].arguments == ["X", "Y"]
        assert [f.target for f in ast.fetches] == ["DYN"]
        assert [i.member_name for i in ast.includes] == ["CUSTREC"]

    def test_detected_margins_keep_code_in_column_one(self):
        src = self.numbered("/* header */", "MAIN: PROC;", " CALL SUBA;", "END MAIN;")
        ast = parse_pl1(src).ast
        assert ast.program_name == "MAIN"
        assert [c.target for c in ast.calls] == ["SUBA"]

    def test_carriage_control_in_column_one_is_blanked(self):
        src = self.numbered("1M: PROC;", "0CALL SUBA;", " END M;")
        assert targets(src) == ["SUBA"]

    def test_free_form_with_a_few_long_lines_is_untouched(self):
        src = "M: PROC;\n CALL A; /*" + "x" * 80 + "*/\n CALL BBBBBBBB;\nEND;\n"
        assert targets(src) == ["A", "BBBBBBBB"]

    def test_explicit_override(self):
        src = self.numbered(" M: PROC;", " CALL", "      SUBA;", " END M;")
        ast = parse_pl1(src, margins=None).ast
        assert "SUBA" not in [c.target for c in ast.calls]
        ast = parse_pl1("M: PROC; CALL A;      CALL B; END;", margins=(1, 16)).ast
        assert [c.target for c in ast.calls] == ["A"]


def _calls(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


# -- #33: auto margins accept any printable sequence field ----------------


@pytest.mark.parametrize("tag", ["CR-{:05d}", "V1.{:04d}", "PRJ_{:04d}", "{:08d}"])
def test_auto_margins_any_sequence_field_issue_33(tag):
    lines = [
        " M: PROC OPTIONS(MAIN);",
        "   X = 1;",
        "   CALL DATEUTIL(P);",
        " END M;",
    ]
    src = "\n".join(line.ljust(72) + tag.format(n) for n, line in enumerate(lines))
    assert detect_margins(src) == (2, 72)
    assert _calls(src).dependencies == ["DATEUTIL"]


def test_free_form_long_lines_not_numbered_issue_33():
    src = " M: PROC;\n" + " X = 1;" + " " * 70 + "Y = 2; Z = 3; W = 4;\n END M;\n"
    assert detect_margins(src) is None


# -- #501: change tags on only some lines ---------------------------------


def _tagged(*records: tuple[str, str]) -> str:
    """Records of a fixed-80 member with trailing blanks stripped: code, and
    a tag in columns 73-80 when the second item is not empty."""
    return "".join(
        (code.ljust(72) + tag if tag else code).rstrip() + "\n" for code, tag in records
    )


_ISSUE_501 = _tagged(
    (" M: PROC OPTIONS(MAIN);", ""),
    ("   CALL SUBA;", "CHG0001"),
    ("   CALL SUBB;", ""),
    ("   X = 1;", "CHG0001"),
    ("   CALL SUBC;", ""),
    (" END M;", ""),
)


def test_tags_on_some_lines_are_not_code_issue_501():
    result = parse_pl1(_ISSUE_501)
    assert detect_margins(_ISSUE_501) == (2, 72)
    assert result.ast.dependencies == ["SUBA", "SUBB", "SUBC"]
    assert result.warnings == []


def test_mixed_tags_and_sequence_numbers_issue_501():
    # Different tags, a sequence number, a tag after a statement ending in a
    # comment, and the tag named in a comment (comments are not code).
    src = _tagged(
        (" /* CR-00229: ADD SUBB. CHG0001: SPLIT THE CALL */", ""),
        (" M: PROC OPTIONS(MAIN);", "00010000"),
        ("   CALL SUBA(X,", ""),
        ("             Y); /* SPLIT */", "CHG0001"),
        ("   CALL SUBB;", "CR-00229"),
        ("   CALL SUBC;", ""),
        (" END M;", "V1.0042"),
    )
    result = parse_pl1(src)
    assert detect_margins(src) == (2, 72)
    assert result.ast.dependencies == ["SUBA", "SUBB", "SUBC"]
    assert result.ast.calls[0].arguments == ["X", "Y"]
    assert result.warnings == []


def _note(src: str) -> str:
    result = parse_pl1(src)
    (note,) = result.notes
    assert result.warnings == [note]
    return note


def test_unclear_tags_are_a_note_naming_the_lines_issue_501():
    # Line 4 has code past column 72, so this may be free-form source: the
    # columns are read as code as before, and a note says why.
    src = _tagged(
        (" M: PROC OPTIONS(MAIN);", ""),
        ("   CALL SUBA;", "CHG0001"),
        ("   CALL SUBB;", ""),
        ("   X = 1;" + " " * 62 + "Y = 2;", ""),
        ("   CALL SUBC;", ""),
        (" END M;", ""),
    )
    assert detect_margins(src) is None
    # As before: the tag starts the statement after CALL SUBA.
    assert parse_pl1(src).ast.dependencies == ["SUBA", "SUBC"]
    note = _note(src)
    assert "columns 73-80 of line(s) 2 may hold change tags" in note
    assert "'CHG0001'" in note
    assert "line 4 has text past column 72 that is not one word" in note
    assert "--margins 2,72" in note


@pytest.mark.parametrize(
    ("last", "reason"),
    [
        # A word the code uses may be code itself.
        ("   X1 = 1;", "'X1' on line 2 is also a word of the code"),
        # A record past column 80 is no fixed-80 record.
        ("   X = 1;" + " " * 80 + "Y = 2;", "line 3 runs past column 80"),
    ],
)
def test_tags_that_may_be_code_are_not_blanked_issue_501(last, reason):
    src = _tagged((" M: PROC;", ""), ("   CALL SUBA;", "X1"), (last, ""), (" END;", ""))
    assert detect_margins(src) is None
    assert reason in _note(src)


@pytest.mark.parametrize("rest", ["     (RC);", "     ;"])
def test_a_word_after_call_is_kept_as_the_target_issue_501(rest):
    # Free-form source whose one long line ends in a word at column 73:
    # it is the CALL target, not a change tag.
    src = _tagged(
        (" M: PROC OPTIONS(MAIN);", ""),
        ("   IF RC > 0 THEN CALL", "ERR1"),
        (rest, ""),
        ("   CALL SUBA;", ""),
        ("   CALL SUBB;", ""),
        (" END M;", ""),
    )
    assert detect_margins(src) is None
    assert parse_pl1(src).ast.dependencies == ["ERR1", "SUBA", "SUBB"]
    assert "the code before 'ERR1' on line 2 does not end with ';' but with" in (
        _note(src)
    )


@pytest.mark.parametrize(
    ("records", "reason"),
    [
        # An operand of an expression continued on the next line.
        (
            [("   RC =", "RC1"), ("     + 1;", "")],
            "the code before 'RC1' on line 2 does not end with ';' but with '='",
        ),
        # An argument in a list continued on the next line.
        (
            [("   CALL SUBA(X,", "CHG0001"), ("             Y);", "")],
            "the code before 'CHG0001' on line 2 does not end with ';' but with ','",
        ),
        # After a statement, but the next line continues the word: an
        # assignment, a subscript, a label, a qualified name.
        (
            [("   CALL SUBA;", "RC1"), ("     = 2;", "")],
            "the code after 'RC1' on line 2 starts with '='",
        ),
        (
            [("   CALL SUBA;", "TAB1"), ("     (2) = 0;", "")],
            "the code after 'TAB1' on line 2 starts with '('",
        ),
        (
            [("   CALL SUBA;", "L1"), ("     : CALL SUBB;", "")],
            "the code after 'L1' on line 2 starts with ':'",
        ),
        (
            [("   CALL SUBA;", "REC1"), ("     .FLD = 0;", "")],
            "the code after 'REC1' on line 2 starts with '.'",
        ),
    ],
)
def test_a_word_between_parts_of_a_statement_is_kept_issue_501(records, reason):
    src = _tagged((" M: PROC;", ""), *records, (" END M;", ""))
    assert detect_margins(src) is None
    assert reason in _note(src)


def test_a_long_string_before_the_tag_is_cut_in_the_note_issue_501():
    src = _tagged(
        (" M: PROC;", ""),
        ("   X = 'A LONG STRING THAT RUNS", ""),
        ("        OVER TWO LINES'", "CHG0001"),
        ("     || 'B';", ""),
        (" END M;", ""),
    )
    assert "but with 'A LONG STRING THAT R'...)" in _note(src)


def test_margins_are_worked_out_once_per_parse_issue_501(monkeypatch):
    # The tag check lexes the whole source; the parse asks for the margins
    # of the same source several times.
    import lucille.pl1._margins as margins

    lexed = []

    class CountingLexer(margins.Lexer):
        def tokenize(self):
            lexed.append(1)
            return super().tokenize()

    monkeypatch.setattr(margins, "Lexer", CountingLexer)
    margins._analyse.cache_clear()
    assert parse_pl1(_ISSUE_501).ast.dependencies == ["SUBA", "SUBB", "SUBC"]
    assert len(lexed) == 1


def test_a_comment_closing_in_column_73_is_kept_issue_501():
    # Blanking a "*/" there would leave the comment open and swallow the
    # calls after it, so the file is not taken as tagged.
    src = _tagged(
        (" M: PROC;", ""),
        ("   CALL SUBA; /* LONG COMMENT", "*/"),
        ("   CALL SUBB;", ""),
        (" END M;", ""),
    )
    assert detect_margins(src) is None
    assert parse_pl1(src).ast.dependencies == ["SUBA", "SUBB"]


def test_free_form_source_gets_no_note_issue_501():
    long_lines = "M: PROC;\n CALL A; /*" + "x" * 80 + "*/\n CALL BBBBBBBB;\nEND;\n"
    short_lines = "M: PROC;\n  CALL A;\n  CALL B;\nEND M;\n"
    for src in (long_lines, short_lines):
        result = parse_pl1(src)
        assert detect_margins(src) is None
        assert result.notes == [] and result.warnings == []


def test_explicit_margins_win_over_detected_tags_issue_501():
    assert parse_pl1(_ISSUE_501, margins=None).ast.dependencies == ["SUBA"]
    assert parse_pl1(_ISSUE_501, margins=None).notes == []
    assert parse_pl1(_ISSUE_501, margins=(2, 72)).ast.dependencies == [
        "SUBA",
        "SUBB",
        "SUBC",
    ]


@pytest.mark.parametrize(
    ("argv", "config", "expected"),
    [
        ([], None, ["SUBA", "SUBB", "SUBC"]),
        (["--margins", "none"], None, ["SUBA"]),
        ([], '[pl1]\nmargins = "none"\n', ["SUBA"]),
        (["--margins", "2,72"], '[pl1]\nmargins = "none"\n', ["SUBA", "SUBB", "SUBC"]),
    ],
)
def test_cli_margins_win_over_detected_tags_issue_501(
    tmp_path, monkeypatch, capsys, argv, config, expected
):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    if config is not None:
        (work / "lucille.toml").write_text(config, encoding="utf-8")
    path = work / "tagged.pli"
    path.write_text(_ISSUE_501, encoding="utf-8")
    assert api.main(["deps", str(path), *argv]) == 0
    assert json.loads(capsys.readouterr().out)["dependencies"] == expected


# -- #561: MARGINS on the *PROCESS statements the source starts with ------


def _process(*options: str, tag: str = "CHG 01") -> str:
    """The #561 repro: leading lines *options*, then a member with the
    two-word tag *tag* in columns 73-80 of two lines (not clearly a tag, so
    auto-detection reads it as code and loses SUBB and SUBC)."""
    lines = [*options, *_ISSUE_561_BODY]
    return "".join(
        (code.ljust(72) + t if t else code).rstrip() + "\n"
        for code, t in [(line, "") if isinstance(line, str) else line for line in lines]
    ).replace("CHG 01", tag)


_ISSUE_561_BODY = [
    " M: PROC OPTIONS(MAIN);",
    ("   CALL SUBA;", "CHG 01"),
    "   CALL SUBB;",
    ("   X = 1;", "CHG 01"),
    "   CALL SUBC;",
    " END M;",
]
_ALL = ["SUBA", "SUBB", "SUBC"]
_AUTO = ["SUBA"]


def test_auto_detection_alone_loses_the_calls_issue_561():
    assert parse_pl1(_process()).ast.dependencies == _AUTO


@pytest.mark.parametrize(
    "options",
    [
        ["*PROCESS MARGINS(2,72);"],
        ["*PROCESS MAR(2,72);"],
        ["%PROCESS MARGINS(2,72);"],
        ["*process margins( 2 , 72 );"],
        ["* PROCESS LANGLVL(SAA2), MARGINS(2,72,1) NOT('^');"],
        ["*PROCESS MARGINS(2,72,0);"],
        ["*PROCESS MARGINS(2,72,73);"],
        ["*PROCESS /* fixed 80 */ MAR(2,72) PP(MACRO('X(1)'));"],
        # Continued onto the next record, and a second statement.
        ["*PROCESS LIMITS(EXTNAME(31)),", " MARGINS(2,72);"],
        ["*PROCESS MARGINS(10,100);", "", "%PROCESS MAR(2,72);"],
        # An invalid option does not undo an earlier valid one.
        ["*PROCESS MARGINS(2,72) MARGINS(0,72);"],
    ],
)
def test_process_margins_are_read_issue_561(options):
    src = _process(*options)
    result = parse_pl1(src)
    assert detect_margins(src) == (2, 72)
    assert result.ast.dependencies == _ALL
    assert all("CHG" not in note for note in result.notes)


@pytest.mark.parametrize(
    "options",
    [
        # The compiler ignores NOMARGINS on a *PROCESS statement.
        ["*PROCESS NOMARGINS;"],
        # Not the MARGINS option: in a string, in a comment, MARGINI.
        ["*PROCESS PP(MACRO('MARGINS(2,72)'));"],
        ["*PROCESS /* MARGINS(2,72) */ LANGLVL(SAA2);"],
        ["*PROCESS MARGINI('|');"],
        # Not a leading *PROCESS statement.
        [" /* MAIN PROGRAM */", "*PROCESS MARGINS(2,72);"],
    ],
)
def test_other_text_sets_no_margins_issue_561(options):
    src = _process(*options)
    assert detect_margins(src) is None
    assert parse_pl1(src).ast.dependencies == _AUTO


@pytest.mark.parametrize(
    "option",
    [
        "MARGINS(0,72)",
        "MARGINS(72,2)",
        "MAR(2)",
        "MARGINS(2,300)",
        "MAR(A,B)",
        # The carriage-control column must lie outside the margins.
        "MARGINS(2,72,10)",
        "MARGINS(2,72,201)",
        "MAR(2,72,X)",
    ],
)
def test_an_invalid_process_margins_option_is_a_note_issue_561(option):
    src = _process(f"*PROCESS {option};")
    result = parse_pl1(src)
    assert detect_margins(src) is None
    assert result.ast.dependencies == _AUTO
    assert (
        f"the {option} option on the *PROCESS statement at line 1 is not "
        "MARGINS(m,n) with 1 <= m <= 100 and m < n <= 200 (and c, if given, 0 "
        "or outside m..n, at most 200), so it was ignored"
    ) in result.notes
    assert result.warnings == result.notes


def test_process_margins_win_over_detected_margins_issue_561():
    # Every record holds 8 characters past column 72, so auto-detection
    # takes them for sequence fields; the source says they are code.
    calls = [f"   A = {n};".ljust(72) + f"CALL S{n};" for n in (1, 2)]
    first, last = " M: PROC;".ljust(72) + "00000100", " END M;".ljust(72) + "00000400"
    src = "\n".join([first, *calls, last, ""])
    assert parse_pl1(src).ast.dependencies == []
    src = "*PROCESS MARGINS(2,80);\n" + src
    assert detect_margins(src) == (2, 80)
    assert parse_pl1(src).ast.dependencies == ["S1", "S2"]


def test_process_margins_are_applied_as_given_issue_561():
    # Detected margins keep code in column 1; margins the source sets do
    # not, as the compiler reads only columns m to n.
    src = "MAIN: PROC;\n CALL SUBA;\nEND MAIN;\n"
    assert parse_pl1("*PROCESS MARGINS(1,72);\n" + src).ast.program_name == "MAIN"
    assert parse_pl1("*PROCESS MARGINS(2,72);\n" + src).ast.program_name == "AIN"


def test_process_margins_apply_to_source_manager_includes_issue_561():
    include = "-INC CUSTREC".ljust(72) + "CHG 01"
    src = f"*PROCESS MARGINS(2,72);\n M: PROC;\n{include}\n END M;\n"
    assert [i.member_name for i in parse_pl1(src).ast.includes] == ["CUSTREC"]


def test_explicit_margins_win_over_process_margins_issue_561():
    src = _process("*PROCESS MARGINS(2,72);")
    assert parse_pl1(src, margins=None).ast.dependencies == _AUTO
    assert parse_pl1(src, margins=(2, 72)).ast.dependencies == _ALL
    assert parse_pl1(_process("*PROCESS MAR(0,1);"), margins=None).notes == []


@pytest.mark.parametrize(
    ("argv", "config", "expected"),
    [
        ([], None, _ALL),
        (["--margins", "auto"], '[pl1]\nmargins = "none"\n', _ALL),
        (["--margins", "none"], None, _AUTO),
        ([], '[pl1]\nmargins = "none"\n', _AUTO),
        ([], '[pl1]\nmargins = "1,80"\n', _AUTO),
    ],
)
def test_cli_margins_win_over_process_margins_issue_561(
    tmp_path, monkeypatch, capsys, argv, config, expected
):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    if config is not None:
        (work / "lucille.toml").write_text(config, encoding="utf-8")
    path = work / "process.pli"
    path.write_text(_process("*PROCESS MARGINS(2,72);"), encoding="utf-8")
    assert api.main(["deps", str(path), *argv]) == 0
    assert json.loads(capsys.readouterr().out)["dependencies"] == expected
