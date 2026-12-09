"""``lu ask --hook`` under its time budget, and the JCL lineage answer
without the dependencies of jobs the question's datasets never pass."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from lucille.core.hook_budget import HookBudget
from lucille.workspace.cli import ask

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. STAGE1.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-AMT-DUE PIC 9(5).\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)
JOB = (
    "//NIGHT1 JOB (1),'X'\n"
    "//S1 EXEC PGM=STAGE1\n"
    "//IN DD DSN=PROD.CUST.MASTER,DISP=SHR\n"
)


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "STAGE1.cbl").write_text(PROGRAM)
    (tmp_path / "jcl" / "NIGHT1.jcl").write_text(JOB)
    return tmp_path


def test_a_command_the_budget_leaves_no_time_for_is_named_not_run(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: object, **_kwargs: object) -> tuple[int, str]:
        raise AssertionError("ran a command with no time left")

    monkeypatch.setattr(ask, "run_command", never)
    found = ask.answer("What does WS-AMT-DUE feed?", str(shop), budget=HookBudget(0.0))
    assert found.startswith("$ lu cobol analyze change-scope WS-AMT-DUE")
    assert "(not finished: lu ask had 0 s to answer" in found
    assert "Run it yourself and wait for it" in found


def test_a_command_gets_the_time_left_and_says_when_it_ran_out(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[float] = []

    def slow(
        _argv: object, _root: object, _flags: object, timeout: float
    ) -> tuple[int, str]:
        given.append(timeout)
        return ask.TIMED_OUT, ""

    monkeypatch.setattr(ask, "run_command", slow)
    found = ask.answer("What does WS-AMT-DUE feed?", str(shop), budget=HookBudget(45))
    assert 0 < given[0] <= 45
    assert "(not finished: lu ask had 45 s" in found
    # By hand there is no budget: the command's own limit, said plainly.
    given.clear()
    found = ask.answer("What does WS-AMT-DUE feed?", str(shop))
    assert given == [ask.COMMAND_TIMEOUT]
    assert "(stopped after 300 s; run it yourself)" in found


def test_run_command_reports_a_timeout(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def expire(*_args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("lu", float(str(kwargs["timeout"])))

    monkeypatch.setattr(subprocess, "run", expire)
    assert ask.run_command(["reach"], str(shop), timeout=3) == (ask.TIMED_OUT, "")


def test_the_hook_prints_the_unfinished_command(
    shop: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.cli import main as lucille_main

    monkeypatch.setenv("LUCILLE_HOOK_BUDGET", "9")
    monkeypatch.setattr(ask, "run_command", lambda *_a, **_k: (ask.TIMED_OUT, ""))
    event = {"prompt": "What does WS-AMT-DUE feed?", "cwd": str(shop)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    lucille_main(["ask", "--hook"])
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"][
        "additionalContext"
    ]
    assert "(not finished: lu ask had 9 s" in text


def test_jcl_lineage_has_no_time_left(shop: Path) -> None:
    checkout = ask.Checkout.scan(ask.discover_layout(str(shop)))
    text = ask._jcl_lineage(
        "Who reads PROD.CUST.MASTER?", checkout, str(shop), 80, HookBudget(0.0)
    )
    assert text.startswith("$ lu jcl analyze lineage jcl")
    assert "(not finished" in text


def _lineage() -> dict[str, object]:
    def use(job: str) -> dict[str, str]:
        return {"job": f"jcl/{job}.jcl", "step": "S1", "dd": "D", "disp": "SHR"}

    return {
        "datasets": [
            {"dataset": "PROD.A", "writers": [use("LOAD")], "readers": [use("POST")]},
            {"dataset": "PROD.Z", "writers": [use("OTHER1")], "readers": []},
        ],
        "dependencies": [
            {
                "producer": "jcl/LOAD.jcl",
                "consumer": "jcl/POST.jcl",
                "datasets": ["PROD.A"],
            },
            {
                "producer": "jcl/POST.jcl",
                "consumer": "jcl/RPT.jcl",
                "datasets": ["PROD.B"],
            },
            {
                "producer": "jcl/RPT.jcl",
                "consumer": "jcl/ARCH.jcl",
                "datasets": ["PROD.C"],
            },
            {
                "producer": "jcl/OTHER1.jcl",
                "consumer": "jcl/OTHER2.jcl",
                "datasets": ["PROD.Z"],
            },
            {
                "producer": "jcl/OTHER2.jcl",
                "consumer": "jcl/OTHER3.jcl",
                "datasets": ["PROD.Y"],
            },
        ],
    }


def test_lineage_lists_only_the_dependencies_the_datasets_jobs_lead_to() -> None:
    text = ask._lineage_text(_lineage(), ["PROD.A"])
    assert "  writer job LOAD step S1 DD D DISP=SHR" in text
    # Through any number of jobs: LOAD -> POST -> RPT -> ARCH.
    for line in (
        "  LOAD -> POST: PROD.A",
        "  POST -> RPT: PROD.B",
        "  RPT -> ARCH: PROD.C",
    ):
        assert line in text
    assert "OTHER1" not in text
    assert (
        "(2 more, further downstream or between other jobs; --json lists them)" in text
    )


def test_lineage_of_every_job_counts_nothing_as_left_out() -> None:
    text = ask._lineage_text(_lineage(), ["PROD.A", "PROD.Z"])
    assert "  OTHER2 -> OTHER3: PROD.Y" in text and "more, further" not in text
    assert ask._lineage_text(_lineage(), ["PROD.NONE"]) == ""


def test_init_warns_when_the_stored_facts_near_their_limit(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ask, "run_command", lambda *_a, **_k: (1, "found: no"))
    checkout = ask.Checkout.scan(ask.discover_layout(str(shop)))
    monkeypatch.setattr(ask.state, "nearly_full", lambda: None)
    assert "warning" not in ask._warm(str(shop), checkout)
    monkeypatch.setattr(ask.state, "nearly_full", lambda: "nearly full")
    assert ask._warm(str(shop), checkout).endswith("\nwarning: nearly full")


def test_lineage_text_says_what_an_idcams_command_does() -> None:
    def use(**more: object) -> dict[str, object]:
        return {"job": "jcl/LOAD.jcl", "step": "S1", "dd": "SYSIN", "disp": "", **more}

    data = {
        "datasets": [
            {
                "dataset": "PROD.A",
                "writers": [
                    use(command="IDCAMS DEFINE CLUSTER"),
                    use(dd="OUT", disp="SHR", command="IDCAMS REPRO OUTFILE"),
                ],
                "readers": [
                    use(command="IDCAMS DELETE", deletes=True),
                    use(dd="D", disp="OLD", deletes=True),
                ],
            }
        ],
        "dependencies": [],
    }
    text = ask._lineage_text(data, ["PROD.A"])
    assert "  writer job LOAD step S1 IDCAMS DEFINE CLUSTER (named in SYSIN)" in text
    assert "  writer job LOAD step S1 DD OUT DISP=SHR, by IDCAMS REPRO OUTFILE" in text
    assert "  delete job LOAD step S1 IDCAMS DELETE (named in SYSIN)" in text
    assert "  delete job LOAD step S1 DD D DISP=OLD" in text
    assert "DISP=IDCAMS" not in text
    assert "DISP= " not in text
