"""lucille cobol: findings from the CLI audit."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol import CobolParser, SerializationConfig
from lucille.cobol.cli import main
from tests.cobol._builders import FAIL_FAST, parse

NESTED = textwrap.dedent("""\
           IDENTIFICATION DIVISION.
           PROGRAM-ID. OUTERP.
           DATA DIVISION.
           WORKING-STORAGE SECTION.
           01  WS-OUTER   PIC X.
           PROCEDURE DIVISION.
           MAIN-PARA.
               MOVE 'A' TO WS-OUTER.
               CALL 'INNERP'.
               STOP RUN.
           IDENTIFICATION DIVISION.
           PROGRAM-ID. INNERP.
           DATA DIVISION.
           WORKING-STORAGE SECTION.
           01  WS-INNER   PIC X.
           01  WS-NEVER   PIC X.
           PROCEDURE DIVISION.
           INNER-PARA.
               MOVE 'B' TO WS-INNER.
               GOBACK.
           END PROGRAM INNERP.
           END PROGRAM OUTERP.
    """)


SIMPLE = textwrap.dedent("""\
           IDENTIFICATION DIVISION.
           PROGRAM-ID. SIMPLE.
           DATA DIVISION.
           WORKING-STORAGE SECTION.
           01  WS-A   PIC 9.
           PROCEDURE DIVISION.
           MAIN-PARA.
               MOVE 1 TO WS-A.
               STOP RUN.
    """)


def _cli_2(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "lucille.cobol", *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def nested_file(tmp_path: Path) -> Path:
    path = tmp_path / "NESTED.cbl"
    path.write_text(NESTED)
    return path


@pytest.fixture
def simple_file(tmp_path: Path) -> Path:
    path = tmp_path / "SIMPLE.cbl"
    path.write_text(SIMPLE)
    return path


class TestFinding1ProgramArgOnEveryAnalyzer:
    """``unused-variables`` and ``program-flow`` lacked ``--program``."""

    def test_unused_variables_selects_the_named_unit(self, nested_file: Path) -> None:
        proc = _cli_2("unused-variables", str(nested_file), "--program", "INNERP")
        assert proc.returncode == 0, proc.stderr
        report = json.loads(proc.stdout)
        assert report["program_id"] == "INNERP"
        names = {item["name"] for item in report["unused_variables"]}
        assert "WS-NEVER" in names
        assert "WS-OUTER" not in names

    def test_program_flow_selects_the_named_unit(self, nested_file: Path) -> None:
        proc = _cli_2("program-flow", str(nested_file), "--program", "INNERP")
        assert proc.returncode == 0, proc.stderr
        report = json.loads(proc.stdout)
        assert report["program_id"] == "INNERP"
        assert "INNER-PARA" in json.dumps(report)


class TestFinding2StatsLinesProcessed:
    """``--stats`` always reported ``lines_processed: 0``."""

    def test_parse_stats_count_lines(self, simple_file: Path) -> None:
        proc = _cli_2("parse", str(simple_file), "--stats", "--compact")
        assert proc.returncode == 0, proc.stderr
        stats = json.loads(proc.stdout)["statistics"]
        assert stats["lines_processed"] == SIMPLE.count("\n")

    def test_batch_stats_count_lines(self, simple_file: Path) -> None:
        proc = _cli_2("batch", str(simple_file), "--stats", "--compact")
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        text = json.dumps(payload)
        assert '"lines_processed": 0' not in text

    def test_parse_statistics_object_keeps_both_counters(self) -> None:
        result = parse(SIMPLE, recovery=FAIL_FAST)
        assert result.statistics.lines_processed == result.statistics.lines_parsed
        assert result.statistics.lines_processed > 0


class TestFinding3SerializationConfigHonoured:
    """``SerializationConfig`` was accepted by the parser and then ignored."""

    def test_constructor_config_applies_to_to_json(self) -> None:
        cfg = SerializationConfig(
            include_source_locations=False, include_metadata=False, compact_format=True
        )
        result = CobolParser(serialization_config=cfg).parse(SIMPLE)
        assert result.ast is not None
        text = result.ast.to_json()
        assert "\n" not in text
        assert '"location"' not in text
        # include_metadata governs the program-level metadata block (nested
        # nodes' metadata carries real clause data and is kept)
        assert "metadata" not in result.ast.to_dict()
        assert "metadata" in result.ast.to_dict(SerializationConfig())

    def test_explicit_config_strips_every_nested_location(self) -> None:
        result = parse(SIMPLE, recovery=FAIL_FAST)
        assert result.ast is not None
        cfg = SerializationConfig(include_source_locations=False)
        assert '"location"' not in result.ast.to_json(cfg)
        # and the default still carries them everywhere
        assert result.ast.to_json().count('"location"') > 1

    def test_compact_format_is_single_line(self) -> None:
        result = parse(SIMPLE, recovery=FAIL_FAST)
        assert result.ast is not None
        assert "\n" not in result.ast.to_json(SerializationConfig(compact_format=True))
        assert "\n" in result.ast.to_json(SerializationConfig())


class TestFinding4BatchWorkersGuard:
    """``batch --workers 0`` raised an uncaught ``ValueError``."""

    def test_zero_workers_is_a_clean_usage_error(self, simple_file: Path) -> None:
        proc = _cli_2("batch", str(simple_file), "--workers", "0")
        assert proc.returncode != 0
        assert "Traceback" not in proc.stderr
        assert "--workers" in proc.stderr


class TestFinding5CoverageRenderNonObject:
    """``coverage render`` tracebacked on a JSON array."""

    def test_array_artifact_is_reported_not_raised(self, tmp_path: Path) -> None:
        artifact = tmp_path / "arr.json"
        artifact.write_text("[1, 2]")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "lucille.cobol.cli.coverage",
                "render",
                "--input",
                str(artifact),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        assert "does not contain a coverage artifact object" in proc.stdout


class TestFinding6LintTextProfileWarns:
    """``lint --format text --profile`` silently dropped the profile."""

    def test_warning_on_stderr(self, simple_file: Path) -> None:
        proc = _cli_2("lint", str(simple_file), "--format", "text", "--profile")
        assert proc.returncode in (0, 3), proc.stderr
        assert "--profile metrics are only included in --format json" in proc.stderr


class TestFinding8ParseReportsProgramUnits:
    """``parse`` omitted ``program_units`` for a multi-program file."""

    def test_program_units_in_identification(self, nested_file: Path) -> None:
        proc = _cli_2("parse", str(nested_file), "--compact")
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["program_units"] == ["OUTERP", "INNERP"]

    def test_single_program_output_unchanged(self, simple_file: Path) -> None:
        proc = _cli_2("parse", str(simple_file), "--compact")
        assert proc.returncode == 0, proc.stderr
        assert "program_units" not in json.loads(proc.stdout)


class TestFinding10VersionMatchesPackage:
    """``--version`` said 1.8.0 while the package was 1.9.0."""

    def test_dunder_version_matches_pyproject(self) -> None:
        import re

        from lucille.cobol import __version__

        pyproject = (Path(__file__).parents[4] / "pyproject.toml").read_text()
        declared = re.search(r'^version = "([^"]+)"', pyproject, re.M)
        assert declared is not None
        assert __version__ == declared.group(1)


_TABLE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TPTTMA02.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ROW OCCURS 40 TIMES.
               10  IN-CODE  PIC X(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF  PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           CLOSE IN-FILE
           GOBACK.
"""


class TestA9BundleSize:
    def _run(self, tmp_path: Path, capsys, *extra: str) -> tuple[str, str]:  # type: ignore[no-untyped-def]
        path = tmp_path / "TPTTMA02.cbl"
        path.write_text(_TABLE_PROGRAM)
        with patch("sys.argv", ["lucille cobol", "gen-fixtures", str(path), *extra]):
            main()
        captured = capsys.readouterr()
        return captured.out, captured.err

    def _in_rec_columns(self, bundle: dict) -> int:  # type: ignore[type-arg]
        return sum(1 for f in bundle["layouts"]["IN-REC"] if f["name"] == "IN-CODE")

    def test_default_cap_and_compact_output(self, tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
        out, err = self._run(tmp_path, capsys, "--seed", "1")
        assert "\n" not in out.strip()
        assert self._in_rec_columns(json.loads(out)) == 10
        assert "capped at 10" in err and "IN-ROW" in err

    def test_all_lifts_the_cap(self, tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
        out, err = self._run(tmp_path, capsys, "--max-occurs", "all", "--pretty")
        assert out.startswith("{\n")
        assert self._in_rec_columns(json.loads(out)) == 40
        assert "capped" not in err

    def test_size_warning(self, tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
        with patch(
            "lucille.cobol.cli.commands.data.GEN_FIXTURES_SIZE_WARNING_BYTES", 100
        ):
            _, err = self._run(tmp_path, capsys)
        assert "warning: the bundle is" in err


class TestM10CoverageStatusMalformedJson:
    """M10: coverage status handles malformed artifact JSON gracefully."""

    def test_malformed_json_returns_error_not_traceback(self, tmp_path, capsys):
        import argparse

        from lucille.cobol.cli.coverage import cmd_status

        artifact = tmp_path / "io-coverage.json"
        artifact.write_text("{ not valid json !!!")
        args = argparse.Namespace(
            artifact=str(artifact), verb=None, qualifier=None, format="table"
        )
        rc = cmd_status(args)
        assert rc == 1
        out = capsys.readouterr().out
        assert "not valid JSON" in out

    def test_non_object_json_returns_error(self, tmp_path, capsys):
        import argparse

        from lucille.cobol.cli.coverage import cmd_status

        artifact = tmp_path / "io-coverage.json"
        artifact.write_text("[1, 2, 3]")
        args = argparse.Namespace(
            artifact=str(artifact), verb=None, qualifier=None, format="table"
        )
        rc = cmd_status(args)
        assert rc == 1
        assert "coverage artifact" in capsys.readouterr().out
