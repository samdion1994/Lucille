"""Tests for ``lu floorplan describe --fill`` (and ``--architecture`` / ``--build``)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from lucille.core import ai
from lucille.workspace.floorplan.architecture import (
    load_architecture,
    load_descriptions,
)
from lucille.workspace.floorplan.cli import main

#: Fake Claude CLI that parses worksheet headings (### <key>) and returns
#: structured descriptions (plus one hallucinated key and verifiable facts),
#: or a valid/invalid architecture.json proposal when prompted for architecture.
FAKE_CLAUDE_DESCRIBE = """\
import json, re, sys
prompt = sys.stdin.read()
if "Directories and sample files:" in prompt:
    if "INVALID_ARCH" in prompt:
        out = {"project": {"name": "Bad", "summary": "Bad"}, "audience": "everyone", "nodes": [{"id": "bad id!", "label": "X", "kind": "service", "summary": "S", "paths": ["*"]}]}
    else:
        out = {
            "project": {"name": "Orders", "summary": "Order processing suite."},
            "audience": "everyone",
            "nodes": [
                {"id": "orders", "label": "Orders", "kind": "service", "summary": "Order programs and jobs.", "paths": ["cbl/**", "jcl/**", "cpy/**", "csd/**", "bms/**"]}
            ],
            "flows": [],
            "tour": [],
        }
    print(json.dumps({"type": "result", "is_error": False, "structured_output": out}))
    sys.exit(0)

keys = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
files = []
routes = []
for key in keys:
    if key.startswith("TRAN "):
        routes.append({"key": key.removeprefix("TRAN "), "name": "Order Entry", "d": f"Runs transaction {key}."})
    else:
        files.append({
            "path": f"f:{key}",
            "name": f"Name for {key.split('/')[-1]}",
            "d": f"Handles {key.split('/')[-1]} logic.",
            "facts": [
                {"subject": "ORDMAIN", "relation": "calls", "object": "ORDCALC"},
                {"subject": "ORDMAIN", "relation": "calls", "object": "GHOST99"},
            ],
        })
files.append({"path": "cbl/HALLUCINATED.cbl", "name": "Fake", "d": "Should be ignored."})
routes.append({"key": "TRAN FAKE", "name": "Fake", "d": "Should be ignored."})
print(json.dumps({
    "type": "result",
    "is_error": False,
    "structured_output": {"files": files, "routes": routes},
}))
"""

FAKE_COPILOT_DESCRIBE = """\
import json, re, sys
args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
prompt = args.get("prompt", "")
keys = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
files = [{"path": k, "name": f"Copilot {k.split('/')[-1]}", "d": f"Copilot described {k}."} for k in keys if not k.startswith("TRAN ")]
routes = [{"key": k, "name": f"Copilot {k}", "d": f"Copilot route {k}."} for k in keys if k.startswith("TRAN ")]
payload = json.dumps({"files": files, "routes": routes})
print(json.dumps({"type": "assistant.message", "data": {"content": payload}}))
print(json.dumps({"type": "result", "sessionId": "c1", "exitCode": 0}))
"""


@pytest.fixture
def clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LUCILLE_AI_ENGINE",
        "LUCILLE_AI_MODEL",
        "LUCILLE_AI_CLAUDE",
        "LUCILLE_AI_COPILOT",
        "FLOORPLAN_CLAUDE",
        "FLOORPLAN_COPILOT",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ai.Path, "home", lambda: tmp_path / "home")


def test_describe_fill_claude_validates_keys_facts_and_preserves_existing(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_DESCRIBE, encoding="utf-8")
    out = tmp_path / "map"

    # Pre-seed a human-written description that --fill must preserve.
    desc_dir = out / "descriptions"
    desc_dir.mkdir(parents=True)
    human_file = "cbl/ORDMAIN.cbl"
    (desc_dir / "human.json").write_text(
        json.dumps(
            {"files": {human_file: {"name": "Human Name", "d": "Hand written."}}}
        ),
        encoding="utf-8",
    )

    rc = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
            "--batch-size",
            "2",
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "via claude (sonnet)" in stdout
    assert "ignored " in stdout
    assert "cbl/HALLUCINATED.cbl" in stdout
    assert re.search(r"facts checked: [1-9]\d* confirmed, [1-9]\d* unverified", stdout)

    loaded = load_descriptions(out)
    assert loaded.files[human_file] == {"name": "Human Name", "d": "Hand written."}
    assert "cbl/HALLUCINATED.cbl" not in loaded.files
    assert "TRAN FAKE" not in loaded.routes
    assert len(loaded.files) >= 2

    # Second run sees everything already described and makes zero AI calls.
    fake.unlink()
    rc2 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 0
    assert "every file and transaction is described" in capsys.readouterr().out

    # --fill --build when already described rebuilds without calling AI.
    rc3 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--build",
            "--claude",
            str(fake),
        ]
    )
    assert rc3 == 0
    stdout3 = capsys.readouterr().out
    assert "every file and transaction is described" in stdout3
    assert "map:" in stdout3
    assert (out / "index.html").is_file()


def test_describe_fill_copilot_with_architecture_and_build(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_claude = tmp_path / "fake_claude.py"
    fake_claude.write_text(FAKE_CLAUDE_DESCRIBE, encoding="utf-8")
    fake_copilot = tmp_path / "fake_copilot.py"
    fake_copilot.write_text(FAKE_COPILOT_DESCRIBE, encoding="utf-8")
    out = tmp_path / "map"

    # Configure copilot engine via lucille.toml [ai] and binary via env var
    (repo / "lucille.toml").write_text(
        '[ai]\nengine = "copilot"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("LUCILLE_AI_COPILOT", str(fake_copilot))
    rc = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--build",
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "via copilot" in stdout
    assert "map:" in stdout
    assert (out / "index.html").is_file()
    assert (out / "graph.json").is_file()

    # Now ask --architecture using claude CLI override
    rc_arch = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--architecture",
            "--engine",
            "claude",
            "--claude",
            str(fake_claude),
        ]
    )
    assert rc_arch == 0
    assert (out / "architecture.json").is_file()
    arch = load_architecture(out)
    assert arch is not None and arch.project["name"] == "Orders"

    # Calling --architecture again when architecture.json already exists makes 0 AI calls
    fake_claude.unlink()
    rc_arch2 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--architecture",
            "--engine",
            "claude",
            "--claude",
            str(fake_claude),
        ]
    )
    assert rc_arch2 == 0
    assert "every file and transaction is described" in capsys.readouterr().out


def test_describe_fill_rejects_invalid_proposed_architecture(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_repo = tmp_path / "INVALID_ARCH"
    shutil.copytree(repo, bad_repo)
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_DESCRIBE, encoding="utf-8")
    out = tmp_path / "map_bad"

    rc = main(
        [
            "describe",
            str(bad_repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--architecture",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "failed validation and was not written" in stdout
    assert not (out / "architecture.json").exists()


def test_describe_fill_error_cases(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["describe", str(repo), "--build"]) == 2
    assert "--fill" in capsys.readouterr().err

    assert main(["describe", str(repo), "--architecture"]) == 2
    assert "--fill" in capsys.readouterr().err

    assert (
        main(
            [
                "describe",
                str(repo),
                "--out",
                str(tmp_path / "m1"),
                "--no-progress",
                "--fill",
                "--batch-size",
                "0",
            ]
        )
        == 2
    )
    assert "--batch-size" in capsys.readouterr().err

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert (
        main(
            [
                "describe",
                str(repo),
                "--out",
                str(tmp_path / "m2"),
                "--no-progress",
                "--fill",
            ]
        )
        == 2
    )
    assert "not found" in capsys.readouterr().err

    # Untrusted lucille.toml setting executable path is rejected with RC=2
    (repo / "lucille.toml").write_text('[ai]\nclaude = "pwn.py"\n', encoding="utf-8")
    assert (
        main(
            [
                "describe",
                str(repo),
                "--out",
                str(tmp_path / "m3"),
                "--no-progress",
                "--fill",
            ]
        )
        == 2
    )
    assert "unknown key" in capsys.readouterr().err


def test_describe_fill_refreshes_stale_in_owning_file(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_DESCRIBE, encoding="utf-8")
    out = tmp_path / "map_stale"

    # Pre-seed cbl/ORDMAIN.cbl in descriptions/human.json (sorts after cobol.json)
    desc_dir = out / "descriptions"
    desc_dir.mkdir(parents=True)
    human_path = desc_dir / "human.json"
    human_path.write_text(
        json.dumps(
            {
                "files": {
                    "cbl/ORDMAIN.cbl": {
                        "name": "Old Human",
                        "d": "Old description before edit.",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert (
        main(
            [
                "describe",
                str(repo),
                "--out",
                str(out),
                "--no-progress",
                "--fill",
                "--engine",
                "claude",
                "--claude",
                str(fake),
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Modify ORDMAIN.cbl so its description in human.json becomes stale
    target = repo / "cbl" / "ORDMAIN.cbl"
    target.write_text(
        target.read_text(encoding="utf-8") + "      * UPDATED COMMENT\n",
        encoding="utf-8",
    )
    rc = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--build",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert re.search(r"1 refreshed", stdout)

    # Owning file human.json was updated in place (not shadowed by cobol.json)
    human_data = json.loads(human_path.read_text(encoding="utf-8"))
    assert human_data["files"]["cbl/ORDMAIN.cbl"]["d"] == "Handles ORDMAIN.cbl logic."
    loaded = load_descriptions(out)
    assert loaded.files["cbl/ORDMAIN.cbl"]["d"] == "Handles ORDMAIN.cbl logic."


def test_describe_fill_mid_batch_failure_preserves_completed_batches(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_file = tmp_path / "batch_counter.txt"
    failing_claude = tmp_path / "fail_second.py"
    failing_claude.write_text(
        """\
import json, os, re, sys
from pathlib import Path
counter = Path(os.environ["TEST_BATCH_COUNTER"])
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
if n >= 1:
    sys.stderr.write("429 rate limit exceeded")
    sys.exit(1)
prompt = sys.stdin.read()
keys = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
files = [{"path": k, "name": f"B1 {k}", "d": f"Batch 1 desc for {k}."} for k in keys if not k.startswith("TRAN ")]
routes = [{"key": k, "name": f"B1 {k}", "d": f"Batch 1 route {k}."} for k in keys if k.startswith("TRAN ")]
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"files": files, "routes": routes}}))
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_BATCH_COUNTER", str(state_file))
    out = tmp_path / "map_midfail"

    rc = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--engine",
            "claude",
            "--claude",
            str(failing_claude),
            "--batch-size",
            "1",
        ]
    )
    assert rc == 2
    assert "429" in capsys.readouterr().err

    # Batch 1 was persisted and recorded in .cache/described.json
    loaded = load_descriptions(out)
    assert len(loaded.files) >= 1
    described_cache = json.loads((out / ".cache" / "described.json").read_text("utf-8"))
    for path in loaded.files:
        assert path in described_cache


def test_describe_fill_refuses_symlinks(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_DESCRIBE, encoding="utf-8")
    outside = tmp_path / "outside_target.txt"

    # 1. Dangling symlink for architecture.json
    out1 = tmp_path / "map_sym_arch"
    out1.mkdir()
    (out1 / "architecture.json").symlink_to(outside)
    rc1 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out1),
            "--no-progress",
            "--fill",
            "--architecture",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc1 == 2
    assert "symlink" in capsys.readouterr().err.lower()
    assert not outside.exists()

    # 2. Symlinked descriptions/batch.json (an active part written by describe.py)
    # pointing to an existing outside file -> refused BEFORE write_worksheets writes it
    outside_existing = tmp_path / "outside_existing.json"
    outside_existing.write_text('{"files": {}, "routes": {}}\n', encoding="utf-8")
    out2 = tmp_path / "map_sym_desc"
    (out2 / "descriptions").mkdir(parents=True)
    (out2 / "descriptions" / "batch.json").symlink_to(outside_existing)
    rc2 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out2),
            "--no-progress",
            "--fill",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 2
    assert "symlink" in capsys.readouterr().err.lower()
    assert outside_existing.read_text("utf-8") == '{"files": {}, "routes": {}}\n'

    # 3. Dangling symlink at descriptions/batch.json -> refused without creating target
    outside_dangling = tmp_path / "outside_dangling.json"
    out3 = tmp_path / "map_sym_desc_dangling"
    (out3 / "descriptions").mkdir(parents=True)
    (out3 / "descriptions" / "batch.json").symlink_to(outside_dangling)
    rc3 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out3),
            "--no-progress",
            "--fill",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc3 == 2
    assert not outside_dangling.exists()

    # 4. Dangling symlink at .cache/worksheets/batch.md -> refused before write_worksheets
    outside_ws = tmp_path / "outside_ws.md"
    out4 = tmp_path / "map_sym_ws"
    (out4 / ".cache" / "worksheets").mkdir(parents=True)
    (out4 / ".cache" / "worksheets" / "batch.md").symlink_to(outside_ws)
    rc4 = main(
        [
            "describe",
            str(repo),
            "--out",
            str(out4),
            "--no-progress",
            "--fill",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc4 == 2
    assert "symlink" in capsys.readouterr().err.lower()
    assert not outside_ws.exists()


def test_describe_fill_empty_repo_skips_architecture(
    tmp_path: Path,
    clean_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    monkeypatch.setattr(shutil, "which", lambda name: None)
    rc = main(
        [
            "describe",
            str(empty_repo),
            "--out",
            str(tmp_path / "empty_map"),
            "--no-progress",
            "--fill",
            "--architecture",
        ]
    )
    assert rc == 0
    assert "every file and transaction is described" in capsys.readouterr().out


def test_serve_reads_ai_config_and_rejects_bad_toml(
    repo: Path,
    tmp_path: Path,
    clean_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.workspace.floorplan import serve as serve_mod

    out = tmp_path / "map_serve"
    assert main(["build", str(repo), "--out", str(out), "--no-progress"]) == 0
    capsys.readouterr()

    fake_copilot = tmp_path / "fake_copilot.py"
    fake_copilot.write_text("import sys; sys.exit(0)", encoding="utf-8")
    fake_claude = tmp_path / "fake_claude.py"
    fake_claude.write_text("import sys; sys.exit(0)", encoding="utf-8")

    captured: list[serve_mod.MapServer] = []

    def _fake_serve(
        state: serve_mod.MapServer, port: int, open_browser: bool, ready: object
    ) -> None:
        captured.append(state)

    monkeypatch.setattr(serve_mod, "serve", _fake_serve)
    monkeypatch.setenv("LUCILLE_AI_COPILOT", str(fake_copilot))
    monkeypatch.setenv("LUCILLE_AI_CLAUDE", str(fake_claude))

    # 1. Reads [ai] engine + model from lucille.toml
    (repo / "lucille.toml").write_text(
        '[ai]\nengine = "copilot"\nmodel = "gpt-5"\n', encoding="utf-8"
    )
    assert main(["serve", str(repo), "--out", str(out), "--no-open"]) == 0
    assert captured[-1].engine == "copilot"
    assert captured[-1].model == "gpt-5"
    assert captured[-1].given["copilot"] == str(fake_copilot)
    assert captured[-1].agent is not None

    # 2. Env var overrides lucille.toml; CLI overrides env
    monkeypatch.setenv("LUCILLE_AI_ENGINE", "claude")
    monkeypatch.setenv("LUCILLE_AI_MODEL", "sonnet")
    assert main(["serve", str(repo), "--out", str(out), "--no-open"]) == 0
    assert captured[-1].engine == "claude"
    assert captured[-1].model == "sonnet"

    assert (
        main(
            [
                "serve",
                str(repo),
                "--out",
                str(out),
                "--no-open",
                "--engine",
                "copilot",
                "--model",
                "gpt-4.1",
            ]
        )
        == 0
    )
    assert captured[-1].engine == "copilot"
    assert captured[-1].model == "gpt-4.1"

    # 3. Untrusted executable path in lucille.toml -> exit 2
    (repo / "lucille.toml").write_text('[ai]\nclaude = "pwn.py"\n', encoding="utf-8")
    assert main(["serve", str(repo), "--out", str(out), "--no-open"]) == 2
    assert "unknown key" in capsys.readouterr().err


def test_describe_fill_edge_cases(tmp_path: Path) -> None:
    import argparse

    from lucille.workspace.floorplan import cli as fp_cli
    from lucille.workspace.floorplan import describe_fill as df
    from lucille.workspace.floorplan.answers import IdFixer
    from lucille.workspace.floorplan.query import GraphQuery

    assert df._clean_line(123, 50) == ""
    assert df._match_route_key(123, {"TRAN A"}) is None
    assert df._match_route_key("tran a", {"TRAN A"}) == "TRAN A"
    assert df._match_route_key("route:TRAN A", {"TRAN A"}) == "TRAN A"
    assert df._match_route_key("route:tran a", {"TRAN A"}) == "TRAN A"
    assert df._match_route_key("route:a", {"TRAN A"}) == "TRAN A"
    fixer = IdFixer(GraphQuery({"nodes": [], "files": [], "routes": [], "links": []}))
    assert df._match_file_key(123, {"a.cbl"}, fixer) is None
    assert df._match_file_key("f:a.cbl", {"a.cbl"}, fixer) == "a.cbl"

    # Dynamic budget chunking & truncation
    big_sections = {"a.cbl": "x" * 150, "b.cbl": "y" * 150, "c.cbl": "z" * 150}
    batches = df._chunk_by_budget(
        [("file", "a.cbl"), ("file", "b.cbl"), ("file", "c.cbl")],
        big_sections,
        size=10,
        budget=200,
    )
    assert len(batches) == 3
    assert "truncated" in df._truncate_block("a" * 300, 100)

    report = df.FillReport(engine="claude")
    f_out, r_out = df._collect_batch_entries(
        {
            "files": [
                "not-a-dict",
                {"path": "a.cbl", "name": "A", "d": "   "},
            ],
            "routes": [
                "not-a-dict",
                {"key": "TRAN R1", "name": "R", "d": "   "},
            ],
        },
        {"a.cbl"},
        {"TRAN R1"},
        fixer,
        None,
        report,
    )
    assert f_out == {} and r_out == {}

    # >5 rejected keys truncation in _format_fill_report
    rep_many = df.FillReport(
        engine="claude", rejected_keys=[f"bad{i}" for i in range(7)]
    )
    formatted = "\n".join(fp_cli._format_fill_report(rep_many, tmp_path, rebuilt=True))
    assert "ignored 7 unrecognized key(s)" in formatted
    assert ", ..." in formatted

    # _describe_db_target Postgres URL vs SQLite path
    pg_ns = argparse.Namespace(db="  postgresql://user@host/db  ")
    assert fp_cli._describe_db_target(pg_ns, tmp_path) == "postgresql://user@host/db"
    sq_ns = argparse.Namespace(db=str(tmp_path / "scan.db"))
    assert fp_cli._describe_db_target(sq_ns, tmp_path) == tmp_path / "scan.db"

    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    added_f, added_r, updated, paths = df._merge_description_file(
        corrupt,
        {"a.cbl": {"name": "A", "d": "Desc A"}},
        {"TRAN R1": {"name": "R1", "d": "Desc R1"}},
        set(),
    )
    assert (added_f, added_r, updated, paths) == (1, 1, 0, ["a.cbl"])

    # Already-described file and route are preserved
    added_f2, added_r2, updated2, paths2 = df._merge_description_file(
        corrupt,
        {"a.cbl": {"name": "New", "d": "New"}},
        {"TRAN R1": {"name": "New", "d": "New"}},
        set(),
    )
    assert (added_f2, added_r2, updated2, paths2) == (0, 0, 0, [])

    non_dict = tmp_path / "list.json"
    non_dict.write_text("[]", encoding="utf-8")
    assert df._merge_description_file(non_dict, {}, {}, set()) == (0, 0, 0, [])

    assert df._open_scan_facts(None) is None
    assert df._open_scan_facts(tmp_path / "missing.db") is None
