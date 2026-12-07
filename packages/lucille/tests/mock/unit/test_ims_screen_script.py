"""The IMS lines of a `.screens` file (`lucille.mock.dsl.screen_script`)."""

import pytest

from lucille.mock.dsl.screen_script import ScreenScriptError, parse_screens


def test_an_ims_scenario():
    script = parse_screens(
        'SCREENS "accounts"\n'
        'PROGRAMS "src"\n'
        'MFS "mfs"\n'
        'PSB "psb"\n'
        'DBD "dbd"\n'
        'RESOURCES "ims/GEN.gen"\n'
        'DATABASE acctdb FROM "data/acctdb.txt"\n'
        "TRANSACTION acctupd RUNS acctupd SPA 80\n"
        "START FORMAT acctout\n"
        'TURN "inquiry"\n'
        '    TYPE "100001" INTO acctno\n'
        "    EXPECT FORMAT acctout\n"
        'TURN "a free-form message"\n'
        '    TYPE "ACCTUPD 100001"\n'
    )
    assert script.is_ims
    assert (script.mfs, script.psbs, script.dbds) == (["mfs"], ["psb"], ["dbd"])
    assert script.databases == [("ACCTDB", "data/acctdb.txt", 7)]
    assert script.transactions == {"ACCTUPD": "ACCTUPD"}
    assert script.spa == {"ACCTUPD": 80}
    assert script.start_format == "ACCTOUT"
    assert not script.transaction
    assert script.turns[0].inputs == {"ACCTNO": "100001"}
    assert script.turns[1].text == "ACCTUPD 100001"


def test_a_cics_scenario_is_not_ims():
    script = parse_screens('SCREENS "s"\nSTART SGON\nTURN "t"\n')
    assert not script.is_ims


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('SCREENS "s"\nSTART SGON\nSTART FORMAT X\nTURN "t"\n', "give one"),
        ('SCREENS "s"\nSTART A B C\nTURN "t"\n', "START FORMAT <mod>"),
        ('SCREENS "s"\nMFS\nSTART X\nTURN "t"\n', "MFS needs a path"),
        (
            'SCREENS "s"\nTRANSACTION A RUNS B SIZE 80\nSTART A\nTURN "t"\n',
            "[SPA <size>]",
        ),
        ('SCREENS "s"\nDATABASE D "x"\nSTART A\nTURN "t"\n', "DATABASE <dbd>"),
        (
            'SCREENS "s"\nMFS "m"\nMAPS "b"\nSTART FORMAT X\nTURN "t"\n',
            "MAPS is for a CICS scenario",
        ),
        (
            'SCREENS "s"\nSTART SGON\nTURN "t"\n    TYPE "x"\n',
            'TYPE "<text>" with no INTO is for an IMS screen',
        ),
    ],
)
def test_what_an_ims_scenario_cannot_say(text: str, message: str):
    with pytest.raises(ScreenScriptError) as caught:
        parse_screens(text)
    assert message in str(caught.value)


def test_a_later_transaction_line_replaces_the_spa_too():
    script = parse_screens(
        'SCREENS "s"\nMFS "m"\nTRANSACTION T RUNS OLD SPA 80\n'
        'TRANSACTION T RUNS NEW\nSTART FORMAT X\nTURN "t"\n'
    )
    assert script.transactions == {"T": "NEW"}
    assert script.spa == {}
