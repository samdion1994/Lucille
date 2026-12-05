"""The `.screens` file parser (`lucille.mock.dsl.screen_script`)."""

import pytest

from lucille.mock.dsl.screen_script import ScreenScriptError, parse_screens

HEAD = 'SCREENS "s"\nTRANSACTION SGON RUNS BANKSGN\nSTART sgon\n'
TURN = 'TURN "t"\n'


def test_a_whole_file():
    script = parse_screens(
        'SCREENS "Sign on"   *> a comment\n'
        'PROGRAMS "src" "more"\n'
        'COPYBOOKS "cpy"\n'
        'MAPS "bms"\n'
        'RESOURCES "csd/APP.CSD"\n'
        "TRANSACTION sgon RUNS banksgn\n"
        'FILE users FROM "data/users.txt" RECORD 36 KEY 1 8 lines\n'
        "START SGON\n"
        "\n"
        'TURN "first"\n'
        "    EXPECT MAP signmap\n"
        'TURN "second"\n'
        '    TYPE "ALICE *> not a comment" INTO userid\n'
        "    PRESS pf3\n"
        '    EXPECT FIELD MSG NOT TO CONTAIN "Wrong"\n'
        '    EXPECT SCREEN TO BE "x"\n'
        "    EXPECT PROGRAM BANKSGN BANKMENU\n"
        "    EXPECT NEXT TRANSACTION MENU\n"
        "    EXPECT NO NEXT TRANSACTION\n"
        "    EXPECT ABEND asra\n"
        "    EXPECT NO ABEND\n"
    )
    assert script.name == "Sign on"
    assert script.programs == ["src", "more"]
    assert (script.copybooks, script.maps) == (["cpy"], ["bms"])
    assert script.resources == ["csd/APP.CSD"]
    assert script.transactions == {"SGON": "BANKSGN"}
    assert script.transaction == "SGON"
    users = script.files[0]
    assert (users.name, users.path, users.record_length) == (
        "USERS",
        "data/users.txt",
        36,
    )
    assert (users.key_position, users.key_length) == (1, 8)
    assert users.layout == "LINES"
    first, second = script.turns
    assert first.aid == "DFHENTER" and first.inputs == {}
    assert first.expects[0].kind == "MAP" and first.expects[0].values == ("SIGNMAP",)
    assert second.aid == "DFHPF3"
    assert second.inputs == {"USERID": "ALICE *> not a comment"}
    field, screen, programs, nxt, none, abend, no_abend = second.expects
    assert (field.kind, field.name, field.operator, field.negated) == (
        "FIELD",
        "MSG",
        "CONTAINS",
        True,
    )
    assert field.values == ("Wrong",) and field.line == 15
    assert (screen.kind, screen.operator, screen.negated) == ("SCREEN", "IS", False)
    assert programs.values == ("BANKSGN", "BANKMENU")
    assert (nxt.kind, nxt.values) == ("TRANSACTION", ("MENU",))
    assert (none.kind, none.values) == ("TRANSACTION", ())
    assert (abend.kind, abend.values) == ("ABEND", ("ASRA",))
    assert (no_abend.kind, no_abend.values) == ("ABEND", ())


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "must start with SCREENS"),
        ("START X\n", "line 1: the file must start with SCREENS"),
        ('SCREENS "a"\nSCREENS "b"\n', "line 2: one SCREENS"),
        ("SCREENS a b\n", "line 1: one SCREENS"),
        ('SCREENS "s"\n' + TURN, "no START"),
        (HEAD, "no TURN"),
        (HEAD + "TURN a b\n", 'line 4: TURN "<name>"'),
        ('SCREENS "s"\nPROGRAMS\n', "line 2: PROGRAMS needs a path"),
        ('SCREENS "s"\nSTART\n', "line 2: START <transaction>"),
        ('SCREENS "s"\nSTART "a b"\n', "is not a transaction"),
        ('SCREENS "s"\nTRANSACTION A B C\n', "line 2: TRANSACTION <transaction> RUNS"),
        ('SCREENS "s"\nPRESS ENTER\n', "PRESS is not a setup line"),
        ('SCREENS "s"\nFILE F FROM "x" RECORD 10\n', "line 2: FILE <name> FROM"),
        (
            'SCREENS "s"\nFILE F FROM "x" RECORD 10 KEY 1 2 BLOCKS\n',
            "[FIXED|LINES]",
        ),
        ('SCREENS "s"\nFILE F FROM "x" RECORD 0 KEY 1 2\n', "the record length"),
        ('SCREENS "s"\nFILE F FROM "x" RECORD 10 KEY 8 4\n', "does not fit"),
        ('SCREENS "s"\nMAPS "open\n', "line 2:"),
        (HEAD + TURN + "TYPE ALICE INTO USERID\n", 'TYPE "<text>" INTO <field>'),
        (HEAD + TURN + 'TYPE "A" IN USERID\n', 'TYPE "<text>" INTO <field>'),
        (HEAD + TURN + "PRESS PF25\n", "PRESS takes ENTER"),
        (HEAD + TURN + "PRESS\n", "PRESS takes ENTER"),
        (HEAD + TURN + "SEND MAP\n", "SEND is not a step of a TURN"),
        (HEAD + TURN + "EXPECT\n", "EXPECT takes MAP"),
        (HEAD + TURN + "EXPECT SOMETHING ELSE\n", "EXPECT takes MAP"),
        (HEAD + TURN + "EXPECT FIELD MSG TO BE Wrong\n", "write [NOT] TO BE"),
        (HEAD + TURN + 'EXPECT FIELD MSG IS "x"\n', "write [NOT] TO BE"),
        (HEAD + TURN + 'EXPECT SCREEN TO HOLD "x"\n', "write [NOT] TO BE"),
        (HEAD + TURN + 'EXPECT FIELD "a b" TO BE "x"\n', "is not a field"),
    ],
)
def test_what_cannot_be_read_names_its_line(text: str, message: str):
    with pytest.raises(ScreenScriptError) as raised:
        parse_screens(text)
    assert message in str(raised.value)


@pytest.mark.parametrize(
    ("press", "aid"),
    [("clear", "DFHCLEAR"), ("pa3", "DFHPA3"), ("pf24", "DFHPF24")],
)
def test_terminal_key_boundaries_are_normalized(press: str, aid: str):
    script = parse_screens(HEAD + TURN + f"PRESS {press}\n")
    assert script.turns[0].aid == aid
