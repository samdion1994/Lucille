from __future__ import annotations

import os
from pathlib import Path

import pytest

from lucille.core import fileaid

CARD = """\
* comment EA=(1,0,C'$NO$',C'x')
$$DD01 UPDATE LIST=0,ME=999,
           EA=(1,0,C'$OWNER$',C'OWNER(D0910)'),
           EA=(1,0,C'@JOB@',C'MYJOB'),
           EA=(1,0,C'@JOB@',C'OTHER'),
           E=(1,C'$ONCE$',C'it''s'),
           EA=(1,0,T'$low$',X'C1'),
           EA=(1,2,C'$SHORT$',C'S')
"""


def test_parse_edits_and_variables() -> None:
    card = fileaid.parse(CARD)
    assert [e.search for e in card.edits] == [
        "$OWNER$",
        "@JOB@",
        "@JOB@",
        "$ONCE$",
        "$low$",
        "$SHORT$",
    ]
    assert card.variables == {"JOB": "MYJOB"}
    assert card.edits[3].replacement == "it's"
    assert not card.edits[3].all_occurrences
    assert card.edits[4].ignore_case and card.edits[4].replacement == "A"
    assert [d.token for d in card.duplicates] == ["@JOB@"]
    assert card.unsupported[0].reason.startswith("scan length 2")
    assert not card.unsupported[0].skipped


def test_unsupported_statement_is_reported() -> None:
    card = fileaid.parse("EA=(1,0,Q'x',C'y')")
    assert not card.edits and card.unsupported[0].skipped


def test_apply_edits_respects_columns_and_occurrences() -> None:
    card = fileaid.parse(CARD)
    text = "//J JOB $OWNER$ @JOB@ $ONCE$ $ONCE$ $LOW$\r\n  X $OWNER$"
    assert fileaid.apply_edits(text, card.edits) == (
        "//J JOB OWNER(D0910) MYJOB it's $ONCE$ A\r\n  X OWNER(D0910)"
    )
    narrow = fileaid.parse("EA=(5,3,C'ab',C'X')")
    assert fileaid.apply_edits("abab ab", narrow.edits) == "abab X"


def test_patterns_are_compiled_once_per_edit_across_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edits = [
        fileaid.Edit(1, 0, "a.b", r"\1", True),
        fileaid.Edit(1, 0, "word", "X", False, ignore_case=True),
    ]
    compiled: list[str] = []
    compile_pattern = fileaid.re.compile

    def counting_compile(pattern: str, flags: int = 0) -> object:
        compiled.append(pattern)
        return compile_pattern(pattern, flags)

    with monkeypatch.context() as patch:
        patch.setattr(fileaid.re, "compile", counting_compile)
        for _ in range(3):
            assert fileaid.apply_edits("a.b WORD word\r\na.b word", edits) == (
                "\\1 X word\r\n\\1 X"
            )
    assert compiled == [r"a\.b", "word"]


def test_changed_card_rebuilds_cached_patterns(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    card = data / "$MEPPROD.data"
    card.write_text("EA=(1,0,C'OLD',C'NEW')", encoding="utf-8")
    member = str(tmp_path / "A.jcl")
    assert fileaid.preprocess("//A JOB OLD\n", member) == "//A JOB NEW\n"
    stamp = card.stat()
    card.write_text("EA=(1,0,C'OLD',C'TWO')", encoding="utf-8")
    os.utime(card, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert fileaid.preprocess("//A JOB OLD\n", member) == "//A JOB TWO\n"


def test_preprocess_finds_card_above_member(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "$MEPPROD.data").write_text(CARD)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    member = jobs / "A.jcl"
    assert fileaid.preprocess("//A JOB\n// DSN=$OWNER$\n", str(member)) == (
        "//A JOB\n// DSN=OWNER(D0910)\n"
    )
    assert fileaid.preprocess("      MOVE 1 TO $OWNER$\n", str(member)) is None
    assert fileaid.preprocess("//A JOB\n", str(member)) is None
    assert fileaid.preprocess("//A JOB\n", str(tmp_path.parent / "x.jcl")) is None


def test_make_preprocess_names_the_card(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "$MEPBIND.data").write_text(CARD)
    member = str(tmp_path / "A.jcl")
    assert fileaid.preprocess("//A JOB $OWNER$\n", member) is None
    hook = fileaid.make_preprocess("$MEPBIND.data")
    assert hook("//A JOB $OWNER$\n", member) == "//A JOB OWNER(D0910)\n"


def test_fixed_card_ignores_a_nearer_nested_card(tmp_path: Path) -> None:
    root_card = tmp_path / "data" / "$MEPPROD.data"
    nested_card = tmp_path / "nested" / "data" / "$MEPPROD.data"
    root_card.parent.mkdir()
    nested_card.parent.mkdir(parents=True)
    root_card.write_text("EA=(1,0,C'OLD',C'ROOT')\n")
    nested_card.write_text("EA=(1,0,C'OLD',C'NEST')\n")
    member = str(tmp_path / "nested" / "jobs" / "A.jcl")
    text = "//A JOB OLD\n"

    fixed = fileaid.make_preprocess(card_path=root_card)
    assert fixed(text, member) == "//A JOB ROOT\n"
    assert fileaid.preprocess(text, member) == "//A JOB NEST\n"
