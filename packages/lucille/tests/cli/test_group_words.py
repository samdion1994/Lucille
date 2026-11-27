"""#414: the first word of two-word verbs (``cobol check``, ``cobol
generate``, ``jcl check``), which the help names, lists its verbs instead of
being an unknown verb."""

import pytest

from lucille.cli import main


@pytest.mark.parametrize(
    ("group", "verb"),
    [
        ("cobol check", "cobol check recursion"),
        ("cobol generate", "cobol generate data"),
        ("jcl check", "jcl check syntax"),
    ],
)
def test_a_group_word_lists_its_verbs(
    group: str, verb: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*group.split(), "--help"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith(f"usage: lucille {group} <verb>")
    assert verb.split(" ", 1)[1] in out
    assert err == ""
    assert main(group.split()) == 2
    assert capsys.readouterr().out.startswith(f"usage: lucille {group} <verb>")


@pytest.mark.parametrize("group", ["cobol check", "jcl check"])
def test_a_group_word_with_an_unknown_verb_says_so(
    group: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*group.split(), "nope.cbl"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    word = group.split()[1]
    assert f"unknown verb '{word} nope.cbl'" in err
    assert f"run `lucille {group} --help`" in err
