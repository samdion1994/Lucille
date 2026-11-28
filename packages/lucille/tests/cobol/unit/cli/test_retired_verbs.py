"""``lu cobol`` hides the verbs ``lucille.cli.RETIRED`` retires, and a mode
flag (``unused --inside``) runs the command that verb ran."""

from __future__ import annotations

from lucille.cli import RETIRED
from lucille.cobol.cli import verbs


def test_cobol_hides_the_verbs_the_controller_retires() -> None:
    cobol = {path.removeprefix("cobol ") for path in RETIRED if path[:6] == "cobol "}
    assert cobol == set(verbs.RETIRED)
    hidden = {" ".join(v.words) for v in verbs.VERBS if v.hidden}
    assert cobol <= hidden


def test_mode_flags_reach_cobol_s_own_command_line() -> None:
    assert verbs.mode_argv(["unused", "A.cbl", "--inside"]) == ["redundancy", "A.cbl"]
    assert verbs.mode_argv(["reach", "--all-paths", "F", "src"]) == [
        "field-impact",
        "F",
        "src",
    ]
    assert verbs.mode_argv(["language-env", "--lookup"]) == ["le-info"]
    assert verbs.mode_argv(["unused", "src"]) == ["unused", "src"]
