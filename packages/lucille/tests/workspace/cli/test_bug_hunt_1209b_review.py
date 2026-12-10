"""CodeRabbit on PR 142: the workspace points (copybook order scoped to one
command, ask's layout plans pass the copybook folders, a link out of the
root is never sniffed, commented-out JCL needs operand syntax)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from lucille.cobol.api import discover_layout
from lucille.workspace.agent import ProjectConfig, Workspace
from lucille.workspace.cli import ask as agent
from lucille.workspace.cli import questions
from lucille.workspace.floorplan.purpose import _comment

from .test_agent_cli import PROGRAM, shop  # noqa: F401  (fixture)


def test_the_found_copybook_order_does_not_outlive_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LUCILLE_COPYBOOK_ORDER", raising=False)
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "REC.cpy").write_text("       01 REC PIC X.\n")
    args = argparse.Namespace(copybook_path=[])
    with questions._copybook_order(args):
        config = questions._config_for(args, tmp_path)
        assert config.copybook_path
        assert os.environ["LUCILLE_COPYBOOK_ORDER"] == "nearest"
    assert "LUCILLE_COPYBOOK_ORDER" not in os.environ


def test_a_copybook_order_set_before_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "path")
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "REC.cpy").write_text("       01 REC PIC X.\n")
    args = argparse.Namespace(copybook_path=[])
    with questions._copybook_order(args):
        questions._config_for(args, tmp_path)
    assert os.environ["LUCILLE_COPYBOOK_ORDER"] == "path"


def test_layout_plans_pass_the_copybook_folders(shop: Path) -> None:  # noqa: F811
    checkout = agent.Checkout.scan(discover_layout(str(shop)))
    copy = checkout.copybook_argv(ProjectConfig())
    assert copy
    [layout] = agent.plan(
        "what is the record layout of INREC", checkout, ProjectConfig()
    )
    assert layout[: 2 + len(copy)] == ["data-items", "copy/INREC.cpy", *copy]
    [offsets] = agent.plan(
        "byte offsets of OUT-REC in STAGE1", checkout, ProjectConfig()
    )
    assert offsets[4 : 4 + len(copy)] == copy


def test_a_link_out_of_the_root_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    (root / "copy").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRET.cbl").write_text(PROGRAM.replace("STAGE1", "SECRET"))
    try:
        os.symlink(outside / "SECRET.cbl", root / "copy" / "LINK.cbl")
    except OSError:
        pytest.skip("no symlinks here")
    opened: list[str] = []
    from lucille.workspace.agent import workspace as module

    real = module._has_program_id
    monkeypatch.setattr(
        module, "_has_program_id", lambda p: opened.append(str(p)) or real(p)
    )
    ws = Workspace(root, ProjectConfig(copybook_path=(str(root / "copy"),)))
    assert ws.program_files() == []
    assert opened == []


def test_commented_out_jcl_needs_operand_syntax() -> None:
    assert _comment("//*OUTPUT CUSTOMER INVOICES", "jcl") == (
        "OUTPUT CUSTOMER INVOICES"
    )
    assert _comment("//*JOB RUNS NIGHTLY", "jcl") == "JOB RUNS NIGHTLY"
    assert _comment("//*  EXEC MYPROC", "jcl") == ""
    assert _comment("//*SYSIN DD *", "jcl") == ""
    assert _comment("//*  IF (RC = 0) THEN", "jcl") == ""


def test_a_sniffed_member_is_stamped_without_reading_it(tmp_path: Path) -> None:
    # round 3: the sniff stamp hashed the whole file; now (mtime_ns, size)
    root = tmp_path / "root"
    (root / "copy").mkdir(parents=True)
    member = root / "copy" / "PROG.cbl"
    member.write_text(PROGRAM)
    for path in (member, root / "copy", root):
        os.utime(path, (1_000_000_000, 1_000_000_000))  # settled long ago
    ws = Workspace(root, ProjectConfig(copybook_path=(str(root / "copy"),)))
    assert ws.program_files() == [member.resolve()]
    [sniffed] = [held[2] for held in ws._listing.values() if held[2]]
    info = member.stat()
    assert sniffed[member.resolve()] == (info.st_mtime_ns, info.st_size)
    ws._use_config(ProjectConfig())
    assert not ws._listing
