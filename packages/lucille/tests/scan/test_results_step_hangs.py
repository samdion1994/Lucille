"""``lu scan`` without ``--no-results`` seemed to hang where ``--no-results``
finished: the commands that store each program's results had no per-file
deadline, so one program they could not finish held the whole step for its
hour; and one program that did not parse made ``copybook-impact`` exit 2,
which marked the scan incomplete, so every later ``lu`` command scanned the
checkout again."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from lucille.core import isolated
from lucille.core.isolated import ITEM_TIMEOUT_ENV, inherited_timeout, map_isolated
from lucille.scan import results
from lucille.scan.cli import main
from lucille.scan.runner import DEFAULT_WORKER_TIMEOUT


def _sleep_on(n: int, slow: int) -> int:
    if n == slow:
        time.sleep(600)
    return n


def _fail(i: int, reason: str) -> int:
    return -1


def test_an_inherited_deadline_stops_an_item_that_never_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ITEM_TIMEOUT_ENV, "2")
    started = time.monotonic()
    got = map_isolated(_sleep_on, [(1, 2), (2, 2), (3, 2)], workers=2, failure=_fail)
    assert got == [1, -1, 3]
    assert time.monotonic() - started < 60


def test_an_own_deadline_wins_over_the_inherited_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ITEM_TIMEOUT_ENV, "nonsense")
    assert inherited_timeout() is None
    monkeypatch.setenv(ITEM_TIMEOUT_ENV, "0")
    assert inherited_timeout() is None
    monkeypatch.setenv(ITEM_TIMEOUT_ENV, "inf")
    assert inherited_timeout() is None
    monkeypatch.setenv(ITEM_TIMEOUT_ENV, "7.5")
    assert inherited_timeout() == 7.5
    monkeypatch.delenv(ITEM_TIMEOUT_ENV)
    assert inherited_timeout() is None
    assert "inherited_timeout" in isolated.__all__


_FAILED = (
    "warning: 46 file(s) failed (see the JSON output's errors); "
    "the graph is incomplete\n"
)


def _command(sub: str) -> list[str]:
    return [*results.module_command("lucille"), "cobol", "analyze", sub, "X"]


def test_copybook_impact_with_programs_that_did_not_parse_is_a_fill() -> None:
    command = _command("copybook-impact")
    assert results._is_expected_fill_exit(command, 2, _FAILED)
    assert results._is_expected_fill_exit(command, 2, "warning: x\n" + _FAILED)
    # anything else is still a failure
    assert not results._is_expected_fill_exit(
        command, 2, "error: no such file or directory: a.cbl\n" + _FAILED
    )
    assert not results._is_expected_fill_exit(command, 2, "Traceback ...\n")
    assert not results._is_expected_fill_exit(command, 2, "")
    assert not results._is_expected_fill_exit(command, 1, _FAILED)
    assert not results._is_expected_fill_exit(_command("reach"), 2, _FAILED)


_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. {name}.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  W-A PIC X(10).\n"
    "       01  W-B PIC X(10).\n"
    "       PROCEDURE DIVISION.\n"
    "           MOVE W-A TO W-B\n"
    "           GOBACK.\n"
)

#: Stands in for a program the results commands never finish: its parse
#: sleeps in their parser workers (and only there: the scan's own
#: extraction and the commands' main processes read it at once).
_NEVER_ENDS = (
    "import multiprocessing, os, time\n"
    "def preprocess(text, path):\n"
    "    if (os.environ.get('LUCILLE_SCAN_FILL') == '1'\n"
    "            and path.endswith('P3.cbl')\n"
    "            and multiprocessing.parent_process() is not None):\n"
    "        time.sleep(600)\n"
    "    return None\n"
)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def test_one_program_that_never_ends_fails_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    files = {
        "lucille.toml": (
            '[preprocess]\nmodules = ["tools/pp.py"]\n'
            "[cobol.limits]\ntimeout_seconds = 5\n"
        ),
        "tools/pp.py": _NEVER_ENDS,
    }
    for n in range(1, 5):
        files[f"src/P{n}.cbl"] = _PROGRAM.format(name=f"P{n}")
    _write(root, files)
    db = tmp_path / "scan.db"
    started = time.monotonic()
    rc = main([str(root), "--db", str(db), "--no-progress", "--jobs", "2"])
    took = time.monotonic() - started
    out = capsys.readouterr()
    assert rc == 0, out.err
    # The program that never ends in a fill worker is timed out there, but
    # reach stores its lineage from the facts the extraction already
    # derived (it did not sleep: LUCILLE_SCAN_FILL is fill-only), so all
    # four programs' items are stored and the scan still finishes fast.
    assert "results: 8 data items" in out.out
    assert "incomplete" not in out.out
    assert took < 240


def test_the_fill_gives_its_commands_the_scan_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, str] | None] = []

    class _Recorder(results._Fill):
        def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
            seen.append(env)
            super().__init__(root, env)

        def start(self, commands: list[list[str]]) -> list:  # type: ignore[type-arg]
            return []

    monkeypatch.setattr(results, "_Fill", _Recorder)
    monkeypatch.setattr(results, "_has_cobol_programs", lambda db: True)
    monkeypatch.setattr(results, "_copybook_args", lambda db, root: [])
    monkeypatch.setattr(results, "write_tables", lambda *a, **k: {})
    results.fill(tmp_path, tmp_path / "x.db", file_timeout=DEFAULT_WORKER_TIMEOUT)
    results.fill(tmp_path, tmp_path / "x.db")
    assert seen[0] is not None and seen[0][ITEM_TIMEOUT_ENV] == "600"
    assert seen[1] is not None and ITEM_TIMEOUT_ENV not in seen[1]
    assert ITEM_TIMEOUT_ENV not in os.environ


def test_facts_summary_takes_the_last_computation() -> None:
    logged = [
        "INFO lucille.workspace.agent.facts: facts computed: 50/958 files (3.9s)",
        "INFO lucille.workspace.agent.facts: computed facts of 958 file(s) in 29.3s",
        "INFO lucille.workspace.agent.facts: computed facts of 12 file(s) in 1.1s",
    ]
    assert results._facts_summary(logged) == (12, 1.1)


def test_facts_summary_is_none_when_all_facts_came_from_cache() -> None:
    assert results._facts_summary(["INFO something else"]) is None
    assert results._facts_summary([]) is None
