"""Regression tests for the 2026-12-07 bug hunt: ``lu ask``, ``lu init`` and
the routing block on a checkout with several program and JCL folders."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.api import discover_layout
from lucille.workspace.cli import ask as agent

from .test_agent_cli import COPYBOOK, JCL, PROGRAM

OTHER = PROGRAM.replace("STAGE1", "STAGE2")


@pytest.fixture
def split(tmp_path: Path) -> Path:
    """Programs in two folders and jobs in two, copybooks in a third."""
    for folder, name, text in (
        ("a", "STAGE1.cbl", PROGRAM),
        ("b", "STAGE2.cbl", OTHER),
        ("copy", "INREC.cpy", COPYBOOK),
        ("jobs1", "NIGHT.jcl", JCL),
        ("jobs2", "DAY.jcl", JCL.replace("NIGHT ", "DAY   ")),
    ):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / name).write_text(text)
    (tmp_path / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = "copy"\n'
    )
    return tmp_path


def _checkout(root: Path) -> agent.Checkout:
    return agent.Checkout.scan(discover_layout(str(root)))


def test_reach_gets_one_jcl_flag_per_folder(split: Path) -> None:
    question = (
        "If only the value of IN-A in the records of P.MASTER changed, which "
        "fields of P.REPORT would change?"
    )
    (planned,) = agent.plan(question, _checkout(split))
    at = planned.index("--jcl")
    assert planned[at : at + 4] == ["--jcl", "jobs1", "--jcl", "jobs2"]


def test_planned_commands_run_on_a_multi_folder_checkout(
    split: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _checkout(split)
    question = (
        "If only the value of IN-A in the records of P.MASTER changed, which "
        "fields of P.REPORT would change?"
    )
    planned = [
        *agent.plan(question, checkout),
        *agent.plan("Which programs copy INREC?", checkout),
    ]
    assert any(p[0] == "copybook-impact" for p in planned)
    for argv in planned:
        status, out = agent.run_command(argv, str(split))
        assert status == 0, (argv, out)
    status, out = agent.run_command(
        [p for p in planned if p[0] == "copybook-impact"][0], str(split)
    )
    assert "STAGE1" in out and "STAGE2" in out


def test_the_routing_block_has_no_placeholder_folders(split: Path) -> None:
    block = agent.routing_block(_checkout(split))
    assert "--jcl jobs1/ --jcl jobs2/" in block
    assert "src/" not in block and "copy/ " not in block
    assert "codebase-graph a/ b/ --copybook-path copy/" in block


def test_the_routing_block_without_folders_points_at_the_top(tmp_path: Path) -> None:
    (tmp_path / "STAGE1.cbl").write_text(PROGRAM.replace("COPY INREC.", ""))
    block = agent.routing_block(_checkout(tmp_path))
    assert "src/" not in block and "jcl/" not in block and "copy/" not in block


def _scan_db(root: Path, scanned: str | None = None) -> None:
    (root / ".lucille").mkdir(exist_ok=True)
    con = sqlite3.connect(root / ".lucille" / "lucille-connections.db")
    if scanned is not None:
        con.execute("CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT)")
        con.execute("INSERT INTO scans (repo_root) VALUES (?)", (scanned,))
    con.execute("CREATE TABLE entry_points (name TEXT, kind TEXT)")
    con.execute("CREATE TABLE files (name TEXT, path TEXT, kind TEXT, language TEXT)")
    con.execute("INSERT INTO entry_points VALUES ('CT00', 'cics_transaction')")
    con.executemany(
        "INSERT INTO files VALUES (?, ?, 'program', ?)",
        [("ASMPGM", "asm/ASMPGM.asm", "hlasm"), (None, "pli/PLIPGM.pli", "pl1")],
    )
    con.commit()
    con.close()


def test_ask_routes_transactions_and_non_cobol_programs(split: Path) -> None:
    _scan_db(split)
    checkout = _checkout(split)
    assert agent.plan("What does transaction CT00 run?", checkout) == [
        [agent.LU, "call-tree", "CT00"]
    ]
    assert agent.plan("What does ASMPGM touch?", checkout) == [
        [agent.LU, "metrics", "ASMPGM"]
    ]
    assert agent.plan("what is PLIPGM", checkout) == [[agent.LU, "metrics", "PLIPGM"]]
    assert agent.shown([agent.LU, "metrics", "X"]) == "lu metrics X"


def test_ask_without_a_scan_database_routes_nothing_new(split: Path) -> None:
    assert agent.plan("What does transaction CT00 run?", _checkout(split)) == []


def test_init_takes_the_checkout_as_an_operand(
    split: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lucille_main(["init", str(split), "--dry-run"]) == 0
    assert "CLAUDE.md" in capsys.readouterr().out
    assert lucille_main(["init", str(split), "--root", str(split / "a")]) == 2
    assert "give the checkout once" in capsys.readouterr().err


# -- CodeRabbit review on PR 133 ---------------------------------------------


def test_a_database_scanned_elsewhere_is_named_so_it_is_not_refreshed(
    split: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    elsewhere = tmp_path_factory.mktemp("private")
    _scan_db(split, scanned=str(elsewhere))
    assert agent.plan("What does transaction CT00 run?", _checkout(split)) == [
        [agent.LU, "call-tree", "CT00", "--db", ".lucille/lucille-connections.db"]
    ]


def test_a_database_scanned_here_is_not_pinned(split: Path) -> None:
    _scan_db(split, scanned=str(split))
    assert agent.plan("What does transaction CT00 run?", _checkout(split)) == [
        [agent.LU, "call-tree", "CT00"]
    ]


def test_a_database_link_out_of_the_checkout_is_not_read(
    split: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    _scan_db(outside)
    try:
        (split / ".lucille").mkdir(exist_ok=True)
        (split / ".lucille" / "lucille-connections.db").symlink_to(
            outside / ".lucille" / "lucille-connections.db"
        )
    except OSError:
        pytest.skip("no symbolic links here")
    assert agent.plan("What does transaction CT00 run?", _checkout(split)) == []


@pytest.mark.parametrize("name", ["team#1", "team#1?x"])
def test_a_checkout_path_with_a_hash_still_reads_its_database(
    tmp_path: Path, name: str
) -> None:
    if "?" in name and sys.platform == "win32":
        pytest.skip("Windows reserves ? in file names")
    root = tmp_path / name
    root.mkdir()
    (root / "a").mkdir()
    (root / "a" / "STAGE1.cbl").write_text(PROGRAM.replace("COPY INREC.", ""))
    _scan_db(root)
    assert agent.plan("What does transaction CT00 run?", _checkout(root)) == [
        [agent.LU, "call-tree", "CT00"]
    ]
