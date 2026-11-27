"""JCLLIB ORDER= as the JCL parser reads it (#547).

The JCL tools took a job's procedure libraries from their own pattern, which
split everything between ``ORDER=(`` and the closing ``)`` on blanks and
commas. So the comment after a continued list's comma (``TEST COPY FIRST``)
and the sequence numbers in columns 73-80 of a numbered deck became library
names; a folder under the root named like one of those words was searched
first, and its procedure was reported instead of the real one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.workspace.agent import CobolTools, Workspace
from lucille.workspace.agent.tools.jcl_index import (
    _jcllib_names,
    jcl_index,
    jcllib_directories,
    procedure_libraries,
)
from tests.workspace.agent.mcp_jcl_tools._helpers import _proc


def _numbered(*cards: str) -> str:
    """*cards* as an 80-column deck, numbered in columns 73-80."""
    return "".join(
        f"{card.ljust(72)}{100 * (n + 1):08d}\n" for n, card in enumerate(cards)
    )


#: The comment after a continued list's comma names the folder TEST.
COMMENTED = (
    "//JOBA     JOB (ACCT),'A',CLASS=A\n"
    "//PROCS    JCLLIB ORDER=(PROD.PROCLIB,    TEST COPY FIRST\n"
    "//             MY.PROCLIB)\n"
    "//STEP1    EXEC RUNIT\n"
)

#: The sequence number of the JCLLIB card names the folder 00000200.
NUMBERED = _numbered(
    "//JOBA     JOB (ACCT),'A',CLASS=A",
    "//PROCS    JCLLIB ORDER=(PROD.PROCLIB,",
    "//             MY.PROCLIB)",
    "//STEP1    EXEC RUNIT",
)


@pytest.fixture(params=[COMMENTED, NUMBERED], ids=["comment", "sequence-numbers"])
def root(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    for library, program, dataset in [
        ("MY.PROCLIB", "PRODPGM", "PROD.IN"),
        ("TEST", "TESTPGM", "TEST.IN"),
        ("00000200", "TESTPGM", "TEST.IN"),
    ]:
        (tmp_path / library).mkdir()
        (tmp_path / library / "RUNIT").write_text(_proc(program, dataset))
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "JOBA.jcl").write_text(request.param)
    return tmp_path


def test_jcl_job_expands_the_procedure_of_the_named_library(root: Path) -> None:
    result = CobolTools(Workspace(str(root))).jcl_job("jcl/JOBA.jcl")
    answer = result["answer"]
    assert answer["procedures"] == [{"name": "RUNIT", "source": "MY.PROCLIB/RUNIT"}]
    steps = {s["name"]: s for s in answer["jobs"][0]["steps"]}
    assert steps["STEP1.S1"]["program"] == "PRODPGM"
    assert "jcl/JOBA.jcl (PROD.PROCLIB)" in str(result["caveats"])


def test_only_the_coded_libraries_are_missing(root: Path) -> None:
    (jfile,) = jcl_index(Workspace(str(root))).files
    assert jfile.missing_libraries == ["PROD.PROCLIB"]
    assert jfile.libraries[0] == (root / "MY.PROCLIB").resolve()


def test_jobs_running_and_dataset_users_follow_the_named_library(root: Path) -> None:
    tools = CobolTools(Workspace(str(root)))
    prod = tools.jobs_running("PRODPGM")["answer"]["steps"]
    assert [(s["job"], s["location"]["file"]) for s in prod] == [
        ("JOBA", "MY.PROCLIB/RUNIT")
    ]
    assert tools.jobs_running("TESTPGM")["answer"]["steps"] == []
    assert tools.dataset_users("PROD.IN")["answer"]["jobs"] == ["JOBA"]
    assert tools.dataset_users("TEST.IN")["answer"]["use_count"] == 0


def test_the_codebase_index_reads_only_the_named_library(root: Path) -> None:
    workspace = Workspace(str(root))
    found = jcllib_directories(
        procedure_libraries(workspace), [root / "jcl" / "JOBA.jcl"]
    )
    assert found == [(root / "MY.PROCLIB").resolve()]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(COMMENTED, ["PROD.PROCLIB", "MY.PROCLIB"], id="comment"),
        pytest.param(NUMBERED, ["PROD.PROCLIB", "MY.PROCLIB"], id="sequence-numbers"),
        pytest.param(
            "//J JOB\n//P JCLLIB ORDER=(A.B,C.D)   COMMENT WORDS\n",
            ["A.B", "C.D"],
            id="one-card-list",
        ),
        pytest.param(
            _numbered("//J JOB", "//P JCLLIB ORDER=A.B   A COMMENT"),
            ["A.B"],
            id="one-name-numbered",
        ),
        pytest.param(
            "//J JOB\n//P JCLLIB ORDER=(A.B,\n//*  NOTE\n//       C.D,\n//       E.F)\n",
            ["A.B", "C.D", "E.F"],
            id="comment-card-inside-the-list",
        ),
        pytest.param(
            "//J JOB\n//P JCLLIB ORDER=(my.lib,'A.B')\n//Q JCLLIB ORDER=MY.LIB\n",
            ["MY.LIB", "A.B"],
            id="upper-cased-once",
        ),
        pytest.param(
            "//J JOB\n// SET HLQ=PROD\n//P JCLLIB ORDER=(&HLQ..PROCS,&NONE..X)\n",
            ["PROD.PROCS", "&NONE..X"],
            id="set-symbol",
        ),
    ],
)
def test_jcllib_names(text: str, expected: list[str]) -> None:
    assert _jcllib_names(text) == expected
