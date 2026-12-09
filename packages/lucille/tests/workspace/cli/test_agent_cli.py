"""``lu ask`` (and its UserPromptSubmit hook) and ``lu init``."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.api import ProjectConfig, discover_layout
from lucille.workspace.cli import ask as agent

ROOT = Path(__file__).resolve().parents[3]

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. STAGE1.\n"
    "       ENVIRONMENT DIVISION.\n"
    "       INPUT-OUTPUT SECTION.\n"
    "       FILE-CONTROL.\n"
    "           SELECT IN-FILE ASSIGN TO INDD.\n"
    "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
    "       DATA DIVISION.\n"
    "       FILE SECTION.\n"
    "       FD IN-FILE.\n"
    "           COPY INREC.\n"
    "       FD OUT-FILE.\n"
    "       01 OUT-REC.\n"
    "          05 OUT-A PIC X(4).\n"
    "          05 OUT-B PIC 9(4).\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
    "           READ IN-FILE\n"
    "           MOVE IN-A TO OUT-B\n"
    "           WRITE OUT-REC\n"
    "           GOBACK.\n"
    "       NEVER-PARA.\n"
    "           MOVE IN-B TO OUT-A.\n"
)
COPYBOOK = (
    "       01 IN-REC.\n          05 IN-A PIC X(4).\n          05 IN-B PIC 9(4).\n"
)
JCL = (
    "//NIGHT    JOB (ACCT),'NIGHTLY'\n"
    "//STEP1    EXEC PGM=STAGE1\n"
    "//INDD     DD DSN=P.MASTER,DISP=SHR\n"
    "//OUTDD    DD DSN=P.REPORT,DISP=(NEW,CATLG,DELETE)\n"
)
QUESTION = (
    "If only the value of IN-A in the records of P.MASTER changed, which "
    "fields of P.REPORT would change?"
)


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "copy").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "STAGE1.cbl").write_text(PROGRAM)
    (tmp_path / "copy" / "INREC.cpy").write_text(COPYBOOK)
    (tmp_path / "jcl" / "NIGHT.jcl").write_text(JCL)
    (tmp_path / "lucille.toml").write_text("""\
[cobol]
version = 1

[cobol.project]
copybook_path = "copy"
""")
    return tmp_path


def _run(argv: list[str], capsys: pytest.CaptureFixture[str], cwd: Path) -> str:
    old = os.getcwd()
    os.chdir(cwd)
    try:
        code = lucille_main(argv)
        assert code == 0, capsys.readouterr()
    finally:
        os.chdir(old)
    return capsys.readouterr().out


def test_checkout_scan_finds_fields_and_datasets(shop: Path) -> None:
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    assert {"IN-A", "IN-B", "OUT-A", "OUT-B"} <= checkout.fields
    # a group is a data item too (2026-12-08 bug hunt), with no PICTURE
    assert "IN-REC" in checkout.fields and "IN-REC" not in checkout.pictures
    assert checkout.datasets == {"P.MASTER", "P.REPORT"}
    assert checkout.read_datasets == {"P.MASTER"}
    assert checkout.program_dirs() == ["src"] and checkout.jcl_dirs() == ["jcl"]


def test_plan_routes_each_kind_of_question(shop: Path) -> None:
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    reach = ["reach", "IN-A", "src", "--jcl", "jcl", "--dataset", "P.MASTER"]
    assert agent.plan(QUESTION, checkout) == [[*reach, "--format", "text"]]
    assert agent.plan("What does widening OUT-B touch?", checkout) == [
        ["change-scope", "OUT-B", "--root", ".", "--format", "text"]
    ]
    assert agent.plan("Byte offsets of the records in STAGE1", checkout) == [
        ["data-items", "src/STAGE1.cbl", "--format", "text"]
    ]
    assert agent.plan("Which paragraphs of STAGE1 can never run?", checkout) == [
        ["unused", "src/STAGE1.cbl", "--inside", "--format", "text"]
    ]
    # Names the checkout does not declare are never guessed at.
    assert agent.plan("What does CUST-BAL feed in X.Y?", checkout) == []


def test_ask_runs_reach(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _run(["ask", QUESTION], capsys, shop)
    assert out.startswith(
        "$ lu cobol analyze reach IN-A src --jcl jcl --dataset P.MASTER"
    )
    assert "P.REPORT" in out and "OUT-B" in out


def test_ask_with_nothing_to_match(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run(["ask", "what", "is", "COBOL?"], capsys, shop)
    assert "no command was run" in out


def test_ask_needs_a_question(capsys: pytest.CaptureFixture[str], shop: Path) -> None:
    assert lucille_main(["ask"]) == 2


def test_ask_hook_prints_additional_context(
    shop: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    event = {"prompt": QUESTION, "cwd": str(shop)}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    out = json.loads(_run(["ask", "--hook"], capsys, ROOT))
    context = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert context.startswith(agent.HOOK_PREAMBLE)
    assert "P.REPORT" in context
    # A prompt naming nothing, or no event at all, prints nothing.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "hi"})))
    assert _run(["ask", "--hook", "--root", str(shop)], capsys, ROOT) == ""
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert _run(["ask", "--hook"], capsys, shop) == ""


def test_ask_hook_never_raises(
    shop: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kw: object) -> str:
        raise RuntimeError("broken")

    monkeypatch.setattr(agent, "answer", boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": QUESTION})))
    assert lucille_main(["ask", "--hook", "--root", str(shop)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and "broken" in captured.err


def test_hook_preamble_forbids_rerunning_checks() -> None:
    assert "already completed the full-checkout check" in agent.HOOK_PREAMBLE
    for cmd in ("change-scope", "copybook-impact", "reach", "mock app diff"):
        assert cmd in agent.HOOK_PREAMBLE


def test_plan_passes_copybook_filter_when_question_names_one_copybook(
    tmp_path: Path,
) -> None:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    src.mkdir()
    copy.mkdir()
    (copy / "CVCUS01Y.cpy").write_text(
        "       01  CUSTOMER-RECORD.\n           05  CUST-SCORE PIC 9(3).\n",
        encoding="utf-8",
    )
    (copy / "CUSTREC.cpy").write_text(
        "       01  CUSTOMER-RECORD.\n           05  CUST-SCORE PIC 9(3).\n",
        encoding="utf-8",
    )
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    planned = agent.plan(
        "If CUST-SCORE in copy/CVCUS01Y.cpy changes, which programs are affected?",
        checkout,
    )
    assert planned == [
        [
            "change-scope",
            "CUST-SCORE",
            "--root",
            ".",
            "--copybook-path",
            "copy",
            "--copybook",
            "CVCUS01Y",
            "--format",
            "text",
        ]
    ]


def test_clip_keeps_the_head() -> None:
    assert agent._clip("a\nb\nc", 2) == "a\nb\n... (1 more lines; run it yourself)"
    assert agent._clip("a\nb", 0) == "a\nb"


def test_init_writes_and_refreshes(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop / "lucille.toml").unlink()
    (shop / "CLAUDE.md").write_text("# House rules\n\nBe nice.\n")
    out = _run(["init"], capsys, shop)
    assert "wrote AGENTS.md" in out and "wrote CLAUDE.md" in out
    claude = (shop / "CLAUDE.md").read_text()
    assert claude.startswith("# House rules\n\nBe nice.\n\n" + agent.MARK_START)
    assert "lu cobol analyze reach X src/ --jcl jcl/ --dataset INPUT.DSN" in claude
    assert "Copybooks: `copy/`" in claude
    assert "lu jcl analyze lineage jcl   (--json" in claude
    assert 'copybook_path = ["copy"]' in (shop / "lucille.toml").read_text()
    # Rerun: nothing changes; an edited block is replaced, the rest kept.
    assert "up to date" in _run(["init"], capsys, shop)
    (shop / "AGENTS.md").write_text(
        f"intro\n{agent.MARK_START}\nold\n{agent.MARK_END}\noutro\n"
    )
    _run(["init", "--file", "AGENTS.md"], capsys, shop)
    agents = (shop / "AGENTS.md").read_text()
    assert agents.startswith("intro\n" + agent.MARK_START)
    assert agents.endswith(agent.MARK_END + "\n\noutro\n")
    assert "\nold\n" not in agents


@pytest.mark.parametrize("tool", ["cobol-parser", "zlens"])
def test_init_replaces_an_earlier_tools_block(
    tool: str, shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A checkout set up with cobol-parser's (or zlens's) ``init`` keeps one
    block: the old one is replaced in place, not left beside a new one."""
    (shop / "AGENTS.md").write_text(
        f"intro\n<!-- {tool} init: start -->\nstale\n<!-- {tool} init: end -->\noutro\n"
    )
    _run(["init", "--file", "AGENTS.md"], capsys, shop)
    agents = (shop / "AGENTS.md").read_text()
    assert agents.startswith("intro\n" + agent.MARK_START)
    assert agents.endswith(agent.MARK_END + "\n\noutro\n")
    assert "stale" not in agents and f"{tool} init" not in agents
    assert agents.count(agent.MARK_START) == 1


def test_init_writes_copilot_instructions_into_a_new_folder(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run(["init", "--file", ".github/copilot-instructions.md"], capsys, shop)
    assert "wrote .github/copilot-instructions.md" in out.replace("\\", "/")
    text = (shop / ".github" / "copilot-instructions.md").read_text()
    assert text.startswith(agent.MARK_START)
    assert not (shop / "AGENTS.md").exists()


def _init_fails(argv: list[str], cwd: Path) -> object:
    """The exit code of a ``lucille`` run in *cwd* that must exit non-zero."""
    old = os.getcwd()
    os.chdir(cwd)
    try:
        code = lucille_main(argv)
    finally:
        os.chdir(old)
    return code


def test_init_creates_no_folder_outside_the_root(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = shop.parent / "elsewhere"
    assert _init_fails(["init", "--file", "../elsewhere/AGENTS.md"], shop) == 2
    assert "is outside the checkout" in capsys.readouterr().err
    assert not outside.exists()


def test_init_reports_a_file_where_a_folder_should_be(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop / ".github").write_text("not a folder\n")
    argv = ["init", "--file", ".github/copilot-instructions.md"]
    assert _init_fails(argv, shop) == 1
    assert "lu init: cannot write" in capsys.readouterr().err


def test_init_dry_run_and_no_config(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop / "lucille.toml").unlink()
    out = _run(["init", "--dry-run", "--no-config-file"], capsys, shop)
    assert "--- would write AGENTS.md" in out
    assert not (shop / "AGENTS.md").exists() and not (shop / "lucille.toml").exists()


def test_init_without_programs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lucille_main(["init", "--root", str(tmp_path)]) == 2


def test_free_format_members_are_scanned(tmp_path: Path) -> None:
    (tmp_path / "P.cbl").write_text(
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. P.\nDATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n*> 01 GONE-X PIC X.\n01 WS-NAME PIC X(5).\n"
    )
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    assert checkout.fields == {"WS-NAME"}


def test_plugin_prompt_hook_end_to_end(shop: Path, tmp_path_factory) -> None:
    if shutil.which("sh") is None:  # pragma: no cover - Windows without sh
        pytest.skip("no POSIX shell")
    bin_dir = tmp_path_factory.mktemp("bin")
    shim = bin_dir / "lu"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m lucille "$@"\n')
    shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    script = str(ROOT.parents[1] / "ai/plugins/cobol/hooks" / "ask-prompt.sh")

    def run(prompt: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", script],
            input=json.dumps({"prompt": prompt, "cwd": str(shop)}),
            capture_output=True,
            text=True,
            env={**env, **extra},
            check=False,
        )

    done = run(QUESTION)
    assert done.returncode == 0
    assert (
        "P.REPORT" in json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    )
    assert run("hello").stdout == ""
    assert run(QUESTION, COBOL_ASK_HOOK="off").stdout == ""


PROC = (
    "//EXTP     PROC HLQ=PROD,SYS=CUST\n"
    "//EXTRACT  EXEC PGM=EXTPGM\n"
    "//IN       DD DSN=&HLQ..&SYS..MASTER,DISP=SHR\n"
    "//OUT      DD DSN=&HLQ..&SYS..EXTRACT,DISP=(NEW,CATLG,DELETE)\n"
    "//         PEND\n"
)


def _stream(root: Path) -> None:
    (root / "jcl").mkdir()
    lib = root / "proclib" / "SYS1.PROCLIB"
    lib.mkdir(parents=True)
    (lib / "EXTP.jcl").write_text(PROC)
    # the SET does not reach the PROC: its default HLQ=PROD wins
    (root / "jcl" / "JOBA.jcl").write_text(
        "//JOBA     JOB (ACCT),'A'\n//         JCLLIB ORDER=(SYS1.PROCLIB)\n"
        "//         SET HLQ=QA\n//STEP010  EXEC EXTP,SYS=ACCT\n"
    )
    (root / "jcl" / "JOBB.jcl").write_text(
        "//JOBB     JOB (ACCT),'B'\n//STEP010  EXEC PGM=USEPGM\n"
        "//IN       DD DSN=PROD.ACCT.EXTRACT,DISP=SHR\n"
    )


def test_ask_answers_a_dataset_question_from_the_jobs_and_programs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dataset question runs `dataset-users`, which reads the programs as
    well as the JCL: lineage alone calls a step that writes a DISP=SHR file
    a reader."""
    _stream(tmp_path)
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    assert checkout.job_dirs() == ["jcl"] and checkout.proc_base() == "proclib"
    out = _run(
        ["ask", "Who writes PROD.ACCT.EXTRACT and which jobs run before JOBB?"],
        capsys,
        tmp_path,
    )
    assert out.startswith(
        "$ lu cobol analyze dataset-users PROD.ACCT.EXTRACT --root . --format text"
    )
    assert "create: EXTPGM" in out and "read: USEPGM" in out
    assert "jobs: JOBA, JOBB" in out
    # a dataset the stream does not use: nothing is run
    assert "no command was run" in _run(
        ["ask", "Who writes QA.ACCT.EXTRACT?"], capsys, tmp_path
    )


def test_lineage_says_what_it_cannot_see(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stream(tmp_path)
    argv = ["jcl", "analyze", "lineage", "jcl", "--proc-path", "proclib"]
    out = _run(argv, capsys, tmp_path)
    assert "Note: A step counts as writing a dataset from its DISP" in out
    assert "lu cobol analyze dataset-users DSN" in out
    data = json.loads(_run([*argv, "--json"], capsys, tmp_path))
    assert data["note"].startswith("A step counts as writing")


def test_plan_routes_a_program_a_copybook_and_a_dataset(shop: Path) -> None:
    """A question naming a program, a copybook or a dataset and no field
    used to get "names no ... program this checkout declares"."""
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    text = ["--format", "text"]
    assert agent.plan("What calls STAGE1?", checkout) == [
        ["callers-of", "STAGE1", "--root", ".", *text]
    ]
    assert agent.plan("where is STAGE1 called from", checkout) == [
        ["callers-of", "STAGE1", "--root", ".", *text]
    ]
    assert agent.plan("STAGE1: who calls it?", checkout) == [
        ["callers-of", "STAGE1", "--root", ".", *text]
    ]
    assert agent.plan("Which jobs run STAGE1?", checkout) == [
        ["jobs-running", "STAGE1", "--root", ".", *text]
    ]
    # the program is the one calling: a brief of it lists what it calls
    for question in ("What does STAGE1 call?", "What does STAGE1 do?"):
        assert agent.plan(question, checkout) == [["brief", "src/STAGE1.cbl", *text]]
    # "called by STAGE1" is what STAGE1 calls, not who calls STAGE1
    assert agent.plan("What is called by STAGE1?", checkout) == [
        ["brief", "src/STAGE1.cbl", *text]
    ]
    assert agent.plan("Which programs copy INREC?", checkout) == [
        ["copybook-impact", "INREC", "src", *text]
    ]
    assert agent.plan("Who reads P.MASTER(0)?", checkout) == [
        ["dataset-users", "P.MASTER", "--root", ".", *text]
    ]
    # a field still decides: the program named beside it adds nothing
    assert agent.plan("What does widening OUT-B touch in STAGE1?", checkout) == [
        ["change-scope", "OUT-B", "--root", ".", *text]
    ]
    assert agent.shown(["jobs-running", "STAGE1", "--root", "."]).startswith(
        "lu cobol analyze jobs-running STAGE1"
    )


def test_plan_routes_a_db2_table_and_a_csd_dataset(tmp_path: Path) -> None:
    """A qualified table a program names and a dataset only a CSD names are
    answered by dataset-users, which knows both."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ORDPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ORDPGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL DELETE FROM APP.HOLDS WHERE ID = 1 END-EXEC\n"
        "           GOBACK.\n"
    )
    (tmp_path / "csd").mkdir()
    (tmp_path / "csd" / "APP.csd").write_text(
        "DEFINE FILE(ORDFILE) GROUP(APP) DSNAME(APP.PROD.ORDERS.KSDS)\n"
    )
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    tail = ["--root", ".", "--format", "text"]
    assert agent.plan("which programs update APP.HOLDS?", checkout) == [
        ["dataset-users", "APP.HOLDS", *tail]
    ]
    assert agent.plan("who writes APP.PROD.ORDERS.KSDS", checkout) == [
        ["dataset-users", "APP.PROD.ORDERS.KSDS", *tail]
    ]
    assert agent.plan("what about SOME.OTHER.NAME", checkout) == []


def test_plan_routes_sql_names_no_dataset_could_have(tmp_path: Path) -> None:
    """A table or view name may hold underscores and parts over eight
    characters; a link named like a CSD member is not followed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ORDPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ORDPGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL SELECT COUNT(*) INTO :N FROM APP.ORDER_V END-EXEC\n"
        "           EXEC SQL DELETE FROM APP.CUSTOMERS WHERE ID = 1 END-EXEC\n"
        "           GOBACK.\n"
    )
    outside = tmp_path.parent / f"{tmp_path.name}-outside.csd"
    outside.write_text("DEFINE FILE(F) GROUP(G) DSNAME(OUT.SIDE.KSDS)\n")
    (tmp_path / "csd").mkdir()
    try:
        (tmp_path / "csd" / "LINK.csd").symlink_to(outside)
    except OSError:
        pass  # no links here (Windows without the right): nothing to follow
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    tail = ["--root", ".", "--format", "text"]
    assert agent.plan("who reads APP.ORDER_V?", checkout) == [
        ["dataset-users", "APP.ORDER_V", *tail]
    ]
    assert agent.plan("who writes APP.CUSTOMERS", checkout) == [
        ["dataset-users", "APP.CUSTOMERS", *tail]
    ]
    # a name inside a longer one is not asked about on its own
    assert agent._dotted_names("LOC_DB.APP.CUSTOMERS, APP.ORDER_V") == [
        "LOC_DB.APP.CUSTOMERS",
        "APP.ORDER_V",
    ]
    assert agent.plan("who uses OUT.SIDE.KSDS", checkout) == []
    assert checkout.csd_datasets() == set()


def test_lineage_text_skips_unknown_datasets() -> None:
    data = {"datasets": [{"dataset": "A.B", "writers": [], "readers": []}]}
    assert agent._lineage_text(data, ["X.Y"]) == ""
    assert agent._lineage_text(data, ["A.B"]).startswith("Dataset A.B:")


def test_plan_passes_copybook_dirs_without_a_config(shop: Path) -> None:
    """#955: with no lucille.toml the planned command must find the copybook."""
    (shop / "lucille.toml").unlink()
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    assert agent.plan("What does widening OUT-B touch?", checkout) == [
        ["change-scope", "OUT-B", "--root", ".", "--copybook-path", "copy"]
        + ["--format", "text"]
    ]


def test_plan_leaves_the_config_copybook_path_alone(shop: Path) -> None:
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    assert (
        "--copybook-path"
        not in agent.plan("What does widening OUT-B touch?", checkout)[0]
    )


def test_answer_reports_a_failed_command(shop: Path) -> None:
    """#955: a failing command is reported, not dropped as 'no match'."""
    with patch.object(agent, "run_command", return_value=(1, "boom\n")):
        out = agent.answer("What does widening OUT-B touch?", str(shop))
    assert "failed with exit status 1" in out and "boom" in out


def test_ask_forwards_its_config_to_the_commands_it_runs(tmp_path: Path) -> None:
    # issue #102
    from lucille.workspace.cli.ask import config_flags

    assert config_flags(None) == []
    assert config_flags(ProjectConfig()) == ["--no-config"]
    source = tmp_path / "lucille.toml"
    assert config_flags(ProjectConfig(source=source)) == [
        "--config",
        str(source.resolve()),
    ]


def test_ask_shows_the_config_its_commands_ran_with() -> None:
    from lucille.workspace.cli.ask import shown

    assert shown(["--config", "c.toml", "change-scope", "X"]) == (
        "lu cobol --config c.toml analyze change-scope X"
    )
    assert shown(["dead-code", "P.cbl"]) == "lu cobol analyze dead-code P.cbl"


@pytest.mark.parametrize(
    ("question", "pictures", "expected"),
    [
        ("Widen OUT-B to 12 digits", {"9(4)"}, "9(12)"),
        ("widen it to 9 digits", {"S9(7)V99"}, "S9(7)V9(2)"),
        ("make it 20 characters, I mean to 20 characters", {"X(10)"}, "X(20)"),
        ("change it to PIC 999V99", {"9(4)"}, "999V99"),
        ("change it to s9(9)v99.", {"9(4)"}, "S9(9)V99"),
        # Not a size: a count the decimals leave nothing of, an edited
        # PICTURE, declarations that disagree, a word after "to".
        ("widen it to 2 digits", {"S9(7)V99"}, None),
        ("widen it to 5 digits", {"ZZ9"}, None),
        ("widen it to 12 digits", {"9(3)", "X(3)"}, None),
        ("move it to AAA", {"9(4)"}, None),
        ("What does widening it touch?", {"9(4)"}, None),
    ],
)
def test_new_picture_reads_the_size_a_question_gives(
    question: str, pictures: set[str], expected: str | None
) -> None:
    assert agent.new_picture(question, pictures) == expected


def test_plan_passes_the_new_size_to_change_scope(shop: Path) -> None:
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    assert checkout.pictures["OUT-B"] == {"9(4)"}
    assert agent.plan("What breaks if I widen OUT-B to 6 digits?", checkout) == [
        ["change-scope", "OUT-B", "--root", ".", "--to", "9(6)", "--format", "text"]
    ]


def test_ask_answers_what_breaks_at_the_new_size(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop / "tests").mkdir()
    (shop / "tests" / "STAGE1.cut").write_text("TESTCASE one\n")
    (shop / "tests" / "OTHER.cut").write_text("TESTCASE one\n")
    out = _run(["ask", "What breaks if I widen OUT-B to 6 digits?"], capsys, shop)
    assert out.startswith("$ lu cobol analyze change-scope OUT-B --root . --to '9(6)'")
    assert "OUT-B -> PIC 9(6)" in out
    assert "  programs to recompile (1): STAGE1" in out
    assert "  record OUT-REC: 8 -> 10 bytes in 1 program(s)" in out
    # The job folder and the suites were found without a flag.
    assert "  file STAGE1 DD OUTDD: record length changes (P.REPORT)" in out
    assert "  jobs to rerun (1): NIGHT" in out
    assert "  tests to rerun (1): tests/STAGE1.cut" in out


def test_change_scope_to_finds_the_copybook_folder(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = os.getcwd()
    os.chdir(shop)
    try:
        argv = ["cobol", "analyze", "change-scope", "IN-B", "--to", "9(6)", "--json"]
        # exit 1: the record grows, a warning finding (bug hunt 2026-12-09)
        assert lucille_main(argv) == 1
    finally:
        os.chdir(old)
    data = json.loads(capsys.readouterr().out)
    assert data["start_found"] is True
    assert data["impact"]["recompile"] == ["STAGE1"]
    assert data["impact"]["jobs"] == ["NIGHT"]
    assert data["impact"]["tests"] == []


def test_ask_subprocesses_use_utf8_encoding_with_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, object]] = []

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(dict(kwargs))
        return subprocess.CompletedProcess(args[0], 0, stdout="{}", stderr="")

    monkeypatch.setattr(agent.subprocess, "run", fake_run)
    agent.run_command(["unused", "."], str(tmp_path))
    _stream(tmp_path)
    checkout = agent.Checkout.scan(discover_layout(str(tmp_path)))
    agent._jcl_lineage("Who writes PROD.ACCT.EXTRACT?", checkout, str(tmp_path), 80)
    assert len(calls) == 2
    for kwargs in calls:
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert isinstance(kwargs["env"], dict)
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


def test_plan_omits_copybook_when_to_is_present(shop: Path) -> None:
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    assert agent.plan("Widen OUT-B in copy/INREC.cpy to PIC 9(6)", checkout) == [
        ["change-scope", "OUT-B", "--root", ".", "--to", "9(6)", "--format", "text"]
    ]


def test_ask_hook_omits_completion_preamble_on_failure(
    shop: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    monkeypatch.setattr(
        agent, "run_command", lambda *_a, **_kw: (2, "") if False else (1, "boom")
    )
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps({"prompt": "What does OUT-B touch?"}))
    )
    out = _run(["ask", "--hook"], capsys, shop)
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "already completed" not in ctx
    assert "the command failed with exit status 1" in ctx


def test_plan_omits_copybook_when_two_copybooks_share_stem(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "lucille.toml").write_text('copybook_path = ["a", "b"]\n')
    (tmp_path / "a" / "REC.cpy").write_text("       01  REC-A PIC X(4).\n")
    (tmp_path / "b" / "REC.cpy").write_text("       01  REC-A PIC X(4).\n")
    (tmp_path / "src" / "P1.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY REC.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    from lucille.cobol.api import load_project_config

    cfg = load_project_config(path=tmp_path / "lucille.toml")
    checkout = agent.Checkout.scan(
        discover_layout(str(tmp_path), copybook_paths=list(cfg.copybook_path))
    )
    cmds = agent.plan("What does REC-A in a/REC.cpy affect?", checkout, cfg)
    assert cmds
    assert all("--copybook" not in cmd for cmd in cmds)


def test_ask_hook_records_empty_output_failure(
    shop: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    monkeypatch.setattr(agent, "run_command", lambda *_a, **_kw: (-9, ""))
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps({"prompt": "What does OUT-B touch?"}))
    )
    out = _run(["ask", "--hook"], capsys, shop)
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "already completed" not in ctx
    assert "the command failed with exit status -9" in ctx
