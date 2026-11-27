"""CLI tests for ``lucille bench``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main


def _tiny_repo(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "HELLO.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. HELLO.\n"
        "       PROCEDURE DIVISION.\n"
        "           DISPLAY 'HI'.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    return root


def test_cli_help_and_formats_and_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lucille_main(["bench", "--help"]) == 0
    assert "usage: lucille bench" in capsys.readouterr().out

    repo = _tiny_repo(tmp_path / "repo")
    json_out = tmp_path / "nested" / "bench.json"
    code = lucille_main(
        [
            "bench",
            str(repo),
            "--format",
            "json",
            "--redact",
            "--quick",
            "--jobs",
            "1",
            "--no-progress",
            "-o",
            str(json_out),
        ]
    )
    assert code == 0
    assert capsys.readouterr().out == ""
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["redacted"] is True
    assert payload["repo"] == "[REDACTED]"
    assert payload["quick"] is True

    md_out = tmp_path / "bench.md"
    assert (
        lucille_main(
            [
                "bench",
                str(repo),
                "--format",
                "markdown",
                "--quick",
                "--jobs",
                "1",
                "--no-progress",
                "--out",
                str(md_out),
            ]
        )
        == 0
    )
    assert "# lucille bench:" in md_out.read_text(encoding="utf-8")


def test_cli_quick_with_floorplan_writes_map(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _tiny_repo(tmp_path / "repo")
    fp_dir = tmp_path / "map"
    code = lucille_main(
        [
            "bench",
            str(repo),
            "--quick",
            "--floorplan",
            str(fp_dir),
            "--jobs",
            "1",
            "--suffix-only",
            "--no-progress",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "floorplan_build" in out
    assert (fp_dir / "index.html").is_file()


def test_cli_empty_repo_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert lucille_main(["bench", str(empty), "--quick", "--no-progress"]) == 0
    out = capsys.readouterr().out
    assert "No mainframe source files were discovered" in out


def test_cli_error_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "does-not-exist"
    assert lucille_main(["bench", str(missing)]) == 2
    assert "is not a directory" in capsys.readouterr().err

    repo = _tiny_repo(tmp_path / "repo")
    assert lucille_main(["bench", str(repo), "--jobs", "0"]) == 2
    assert "positive integer" in capsys.readouterr().err
    assert lucille_main(["bench", str(repo), "--jobs", "abc"]) == 2
    assert "positive integer" in capsys.readouterr().err

    out_dir = tmp_path / "existing-dir"
    out_dir.mkdir()
    assert lucille_main(["bench", str(repo), "-o", str(out_dir)]) == 2
    assert "is a directory" in capsys.readouterr().err

    blocker = tmp_path / "file.txt"
    blocker.write_text("x", encoding="utf-8")
    assert (
        lucille_main(
            [
                "bench",
                str(repo),
                "--quick",
                "--no-progress",
                "-o",
                str(blocker / "out.txt"),
            ]
        )
        == 2
    )
    assert "error:" in capsys.readouterr().err
