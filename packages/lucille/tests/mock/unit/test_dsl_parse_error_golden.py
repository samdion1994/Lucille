"""Golden of `parse_cut` outcomes on mutated fixture `.cut` files.

Every `.cut` file under `tests/mock/fixtures` is mutated one line at a time
(the line deleted, duplicated, swapped with the next one, or given a trailing
period) and parsed. The outcome -- `ok`, or the `CutParseError` message with
its line number -- is pinned in `dsl_parse_errors.golden`, so a refactor of the
parser cannot change an error message or the line it names without this test
failing. It pins nothing about the suite a successful parse returns; the
behavioural tests in `test_dsl_parser*.py` cover that. Regenerate after an intended change with
`LUCILLE_UPDATE_GOLDEN=1 pytest tests/mock/unit/test_dsl_parse_error_golden.py`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from lucille.core.lines import split_source_lines
from lucille.mock.dsl.parser import CutParseError, parse_cut

FIXTURES = Path(__file__).parent.parent / "fixtures"
GOLDEN = Path(__file__).parent / "dsl_parse_errors.golden"


def _mutations(lines: list[str]) -> Iterator[tuple[str, list[str]]]:
    for i, line in enumerate(lines):
        n = i + 1
        yield f"{n}:delete", lines[:i] + lines[i + 1 :]
        yield f"{n}:duplicate", lines[: i + 1] + lines[i:]
        if i + 1 < len(lines):
            yield f"{n}:swap", lines[:i] + [lines[i + 1], line] + lines[i + 2 :]
        if line.strip():
            yield f"{n}:period", lines[:i] + [line.rstrip() + "."] + lines[i + 1 :]


def _outcome(text: str) -> str:
    try:
        parse_cut(text)
    except CutParseError as exc:
        return f"error {exc}".replace("\n", "\\n")
    return "ok"


def _render() -> str:
    rows: list[str] = []
    for path in sorted(FIXTURES.rglob("*.cut")):
        name = path.relative_to(FIXTURES).as_posix()
        lines = split_source_lines(path.read_text(encoding="utf-8"))
        rows.append(f"{name}\toriginal\t{_outcome(chr(10).join(lines))}")
        for label, mutated in _mutations(lines):
            rows.append(f"{name}\t{label}\t{_outcome(chr(10).join(mutated))}")
    return "\n".join(rows) + "\n"


def test_parse_error_golden() -> None:
    actual = _render()
    if os.environ.get("LUCILLE_UPDATE_GOLDEN"):
        GOLDEN.write_text(actual, encoding="utf-8")
    expected = GOLDEN.read_text(encoding="utf-8")
    assert actual.splitlines() == expected.splitlines()
