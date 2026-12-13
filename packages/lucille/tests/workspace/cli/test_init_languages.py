"""``lu init`` in checkouts with no suffixed COBOL programs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.workspace.cli import ask, init_hooks
from lucille.workspace.cli.init_languages import Found, languages_block

JCL_JOB = (
    "//JOBA     JOB (ACCT),'NIGHTLY'\n"
    "//STEP010  EXEC EXTP\n"
    "//INDD     DD DSN=P.MASTER,DISP=SHR\n"
)
JCL_PROC = (
    "//EXTP     PROC\n"
    "//STEP1    EXEC PGM=IEFBR14\n"
    "//OUTDD    DD DSN=P.OUT,DISP=(NEW,CATLG,DELETE)\n"
    "//         PEND\n"
)
PLI_PROGRAM = (
    "HELLO: PROC OPTIONS(MAIN);\n  DCL X FIXED BIN(31);\n  X = 1;\nEND HELLO;\n"
)
CSD_DEFS = (
    "DEFINE TRANSACTION(ORD1) GROUP(APP) PROGRAM(ORDPGM)\n"
    "DEFINE FILE(ORDFILE) GROUP(APP) DSNAME(APP.PROD.ORDERS.KSDS)\n"
)
ASM_PROGRAM = (
    "PGM      CSECT\n"
    "         USING *,15\n"
    "         MYMAC\n"
    "         BR    14\n"
    "         END   PGM\n"
)
ASM_MACRO = "         MACRO\n         MYMAC\n         SR    15,15\n         MEND\n"
EXTENSIONLESS_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PAYROLL.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)


def _init(root: Path, *argv: str) -> int:
    return int(lucille_main(["init", "--root", str(root), *argv]) or 0)


def _hook_runs(settings: Path) -> list[str]:
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    commands = [
        handler["command"]
        for event in ("UserPromptSubmit", "PostToolUse")
        for group in hooks[event]
        for handler in group["hooks"]
    ]
    return [cmd.rsplit("|| ", 1)[1] for cmd in commands]


def _make_jcl_only(root: Path) -> Path:
    (root / "jcl").mkdir()
    (root / "jcl" / "JOBA.jcl").write_text(JCL_JOB, encoding="utf-8")
    proclib = root / "proclib" / "SYS1.PROCLIB"
    proclib.mkdir(parents=True)
    (proclib / "EXTP.proc").write_text(JCL_PROC, encoding="utf-8")
    return root


def test_init_jcl_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_jcl_only(tmp_path)

    assert _init(tmp_path, "--no-warm") == 0
    out = capsys.readouterr().out

    assert "no lucille.toml" in out
    assert not (tmp_path / "lucille.toml").exists()

    for name in ("AGENTS.md", "CLAUDE.md"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert text.count(ask.MARK_START) == 1
        assert text.count(ask.MARK_END) == 1
        assert "## Mainframe analysis: run lu first" in text
        assert "JCL (2 members)" in text
        assert "lu jcl analyze lineage jcl --proc-path proclib" in text
        assert "lu jcl lint jcl/" in text
        assert "--proc-path proclib" in text
        assert '`lu ask "QUESTION"` runs the command' in text
        assert "lu cobol check edits" in text

    settings = tmp_path / ".claude" / "settings.json"
    assert settings.exists()
    assert _hook_runs(settings) == [h.run for h in init_hooks.HOOKS]


def test_init_pl1_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "HELLO.pli").write_text(PLI_PROGRAM, encoding="utf-8")

    assert _init(tmp_path, "--no-warm") == 0
    assert not (tmp_path / "lucille.toml").exists()
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    assert "PL/I (1 program)" in text
    assert "lu pl1 deps src/PROGRAM.pli --json" in text
    assert "lu jcl" not in text
    assert '`lu ask "QUESTION"`' not in text
    assert "lu cobol check edits" not in text


def test_init_defs_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "defs").mkdir()
    (tmp_path / "defs" / "APP.csd").write_text(CSD_DEFS, encoding="utf-8")

    assert _init(tmp_path, "--no-warm") == 0
    assert not (tmp_path / "lucille.toml").exists()
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    assert "definitions (1 member)" in text
    assert "lu defs defs/MEMBER.csd --json" in text
    assert '`lu ask "QUESTION"` runs the command' in text
    assert "lu jcl" not in text


def test_init_hlasm_with_maclib(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "asm").mkdir()
    (tmp_path / "asm" / "PGM.asm").write_text(ASM_PROGRAM, encoding="utf-8")
    (tmp_path / "maclib").mkdir()
    (tmp_path / "maclib" / "MYMAC.mac").write_text(ASM_MACRO, encoding="utf-8")

    assert _init(tmp_path, "--no-warm") == 0
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    assert "HLASM (1 program)" in text
    assert "lu asm deps asm/PROGRAM.asm --macro-path maclib --json" in text
    assert '`lu ask "QUESTION"`' not in text


def test_init_extensionless_cobol_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "PAYROLL").write_text(EXTENSIONLESS_COBOL, encoding="utf-8")

    assert _init(tmp_path, "--no-warm") == 0
    # a suffix-less PDS member with a PROGRAM-ID is a COBOL program to
    # `lu cobol` as well (bug hunt 2026-12-13): the COBOL block and config
    assert (tmp_path / "lucille.toml").exists()
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    assert "## COBOL analysis: run lu cobol first" in text
    assert "COBOL without a suffix" not in text


def test_init_empty_and_non_mainframe_exit_2_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _init(empty, "--no-warm") == 2
    err = capsys.readouterr().err
    assert str(empty.resolve()) in err
    assert "looked for COBOL, JCL, PL/I, HLASM and definition members" in err
    assert list(empty.iterdir()) == []

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "README.md").write_text("# Hello\n", encoding="utf-8")
    (plain / "x.py").write_text("print('hi')\n", encoding="utf-8")
    assert _init(plain, "--no-warm") == 2
    err = capsys.readouterr().err
    assert str(plain.resolve()) in err
    assert "looked for COBOL, JCL, PL/I, HLASM and definition members" in err
    assert not (plain / "AGENTS.md").exists()
    assert not (plain / "CLAUDE.md").exists()
    assert not (plain / "lucille.toml").exists()
    assert not (plain / ".claude").exists()


def test_init_ignores_rexx_copybooks_and_maclib_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "rexx").mkdir()
    (tmp_path / "rexx" / "TOOL.rexx").write_text("/* REXX */\nsay 'hi'\n")
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "REC.cpy").write_text("       01 REC-A PIC X(4).\n")
    (tmp_path / "maclib").mkdir()
    (tmp_path / "maclib" / "MYMAC.mac").write_text(ASM_MACRO)

    assert _init(tmp_path, "--no-warm") == 2
    assert "no mainframe source" in capsys.readouterr().err
    assert not (tmp_path / "AGENTS.md").exists()


def test_init_jcl_only_rerun_is_up_to_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_jcl_only(tmp_path)
    assert _init(tmp_path, "--no-warm") == 0
    capsys.readouterr()

    assert _init(tmp_path, "--no-warm") == 0
    out = capsys.readouterr().out
    assert "everything is up to date" in out


def test_init_jcl_only_skips_warm_up_without_running_child(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_jcl_only(tmp_path)

    def never(*_args: object, **_kwargs: object) -> tuple[int, str]:
        raise AssertionError("init ran a child command during warm-up")

    monkeypatch.setattr(ask, "run_command", never)

    assert _init(tmp_path) == 0
    out = capsys.readouterr().out
    assert (
        "lu init: nothing to read ahead (no COBOL programs); "
        "`lu scan .` maps the checkout" in out
    )


def test_init_non_cobol_respects_no_config_file_and_existing_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_jcl_only(tmp_path)
    assert _init(tmp_path, "--no-warm", "--no-config-file") == 0
    assert "no lucille.toml" not in capsys.readouterr().out

    (tmp_path / "lucille.toml").write_text("# existing\n", encoding="utf-8")
    assert _init(tmp_path, "--no-warm") == 0
    assert "no lucille.toml" not in capsys.readouterr().out
    assert (tmp_path / "lucille.toml").read_text(encoding="utf-8") == "# existing\n"


def test_init_proc_only_checkout_writes_jcl_lint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "procs").mkdir()
    (tmp_path / "procs" / "EXTP.proc").write_text(JCL_PROC, encoding="utf-8")

    assert _init(tmp_path, "--no-warm") == 0
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "JCL (1 member)" in text
    assert "lu jcl lint procs/ --proc-path procs" in text
    assert "lu jcl analyze lineage" not in text


def test_languages_block_inventory_and_formatting() -> None:
    # Single item, singular, root folder "./", extensionless member
    one = Found(members={"pl1": ["MAIN"]}, maclibs=[])
    assert bool(one)
    block_one = languages_block(one, "")
    assert "This checkout has PL/I (1 program), and no COBOL programs." in block_one
    assert "PL/I (`./`):" in block_one
    assert "lu pl1 deps ./PROGRAM --json" in block_one

    # Two items: "A and B"
    two = Found(
        members={"jcl": ["j/A.jcl", "j/B.jcl"], "asm": ["a/P.asm"]},
        maclibs=[],
    )
    block_two = languages_block(two, "")
    assert (
        "This checkout has JCL (2 members) and HLASM (1 program), "
        "and no COBOL programs." in block_two
    )
    assert "--macro-path" not in block_two

    # Three+ items: "A, B and C" with singular and plural counts
    three = Found(
        members={
            "jcl": ["j/A.jcl"],
            "pl1": ["p/A.pli", "p/B.pli"],
            "defs": ["d/A.bms"],
        },
        maclibs=[],
    )
    block_three = languages_block(three, "")
    assert (
        "This checkout has JCL (1 member), PL/I (2 programs) and "
        "definitions (1 member), and no COBOL programs." in block_three
    )

    # Empty Found is falsy
    assert not Found(members={}, maclibs=[])
    assert not Found(members={"jcl": []}, maclibs=["mac"])
