"""lucille cobol: batch, tokenize, preprocess, expand and analyze."""

import json
import os
import tempfile
from io import StringIO
from unittest.mock import patch

import pytest

from lucille.cobol.cli import main
from tests.cobol.unit.cli._cli_helpers import (
    CONTROL_FLOW_FILE,
    COPYBOOK_DIR,
    COPYBOOK_PROGRAM_FILE,
    SAMPLE_FILE,
    _run_cli,
    _run_cli_expect_fail,
    _run_cli_json,
)


class TestCLIBatch:
    """Test the batch subcommand."""

    def test_batch_two_files(self):
        output = _run_cli_json("batch", SAMPLE_FILE, CONTROL_FLOW_FILE)
        assert isinstance(output, list)
        assert len(output) == 2
        assert output[0]["path"].endswith("simple_calculation.cbl")
        assert output[1]["path"].endswith("control_flow.cbl")
        assert output[0]["success"] is True
        assert output[1]["success"] is True

    def test_batch_with_ast(self):
        output = _run_cli_json("batch", SAMPLE_FILE)
        assert len(output) == 1
        assert "ast" in output[0]
        assert output[0]["ast"]["node_type"] == "Program"

    def test_batch_compact(self):
        raw = _run_cli("batch", SAMPLE_FILE, "--compact").strip()
        assert "\n" not in raw
        output = json.loads(raw)
        assert isinstance(output, list)

    def test_batch_with_errors_flag(self):
        output = _run_cli_json("batch", SAMPLE_FILE, "--errors")
        assert "errors" in output[0]
        assert "warnings" in output[0]

    def test_batch_with_stats_flag(self):
        output = _run_cli_json("batch", SAMPLE_FILE, "--stats")
        assert "statistics" in output[0]
        assert "lines_processed" in output[0]["statistics"]

    def test_batch_with_workers(self):
        output = _run_cli_json(
            "batch", SAMPLE_FILE, CONTROL_FLOW_FILE, "--workers", "1"
        )
        assert len(output) == 2

    def test_batch_nonexistent_file(self):
        # A failed file is reported in the JSON AND in the exit code
        # (2026-07-07 audit C7: batch no longer exits 0 when files fail).
        with patch("sys.argv", ["lucille cobol", "batch", "/nonexistent/file.cbl"]):
            buf = StringIO()
            with patch("sys.stdout", buf):
                with pytest.raises(SystemExit) as exc_info:
                    main()
        assert exc_info.value.code == 2
        output = json.loads(buf.getvalue())
        assert len(output) == 1
        assert "read_error" in output[0]

    def test_batch_error_recovery_flag(self):
        output = _run_cli_json("batch", SAMPLE_FILE, "--error-recovery", "fail-fast")
        assert isinstance(output, list)


class TestCLITokenize:
    """Test the tokenize subcommand."""

    def test_tokenize_outputs_identified_tokens(self):
        output = _run_cli_json("tokenize", SAMPLE_FILE)
        assert output["source_file"] == SAMPLE_FILE
        assert isinstance(output["tokens"], list)
        assert len(output["tokens"]) > 0

    def test_tokenize_token_structure(self):
        output = _run_cli_json("tokenize", SAMPLE_FILE)
        token = output["tokens"][0]
        assert "type" in token
        assert "value" in token
        assert "line" in token
        assert "column" in token

    def test_tokenize_compact(self):
        raw = _run_cli("tokenize", SAMPLE_FILE, "--compact").strip()
        assert "\n" not in raw
        output = json.loads(raw)
        assert isinstance(output["tokens"], list)

    def test_tokenize_free_form(self):
        output = _run_cli_json("tokenize", SAMPLE_FILE, "--free-form")
        assert isinstance(output["tokens"], list)

    def test_tokenize_file_not_found(self):
        assert _run_cli_expect_fail("tokenize", "/nonexistent/file.cbl") == 2

    def test_tokenize_has_expected_types(self):
        output = _run_cli_json("tokenize", SAMPLE_FILE)
        types = {t["type"] for t in output["tokens"]}
        # Should have at least identifiers and periods
        assert "IDENTIFIER" in types or "PERIOD" in types


class TestCLIPreprocess:
    """Test the preprocess subcommand."""

    def test_preprocess_fixed_format(self):
        raw = _run_cli("preprocess", SAMPLE_FILE)
        assert "IDENTIFICATION DIVISION" in raw
        assert "PROGRAM-ID" in raw

    def test_preprocess_free_form_passthrough(self):
        raw = _run_cli("preprocess", SAMPLE_FILE, "--free-form")
        # With --free-form, no normalization is applied
        assert len(raw) > 0

    def test_preprocess_strip_directives(self):
        with tempfile.NamedTemporaryFile(suffix=".cbl", mode="w", delete=False) as f:
            f.write(
                "       PROCESS APOST\n"
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. TESTPROG.\n"
            )
            fname = f.name
        try:
            raw = _run_cli("preprocess", fname, "--strip-directives")
            assert "PROCESS" not in raw
            assert "IDENTIFICATION" in raw
        finally:
            os.unlink(fname)

    def test_preprocess_with_define(self):
        with tempfile.NamedTemporaryFile(suffix=".cbl", mode="w", delete=False) as f:
            f.write(
                ">>DEFINE TESTVAR\n"
                ">>IF TESTVAR IS DEFINED\n"
                "       IDENTIFICATION DIVISION.\n"
                ">>END-IF\n"
                "       PROGRAM-ID. CONDPROG.\n"
            )
            fname = f.name
        try:
            raw = _run_cli("preprocess", fname, "--free-form")
            assert "IDENTIFICATION" in raw
        finally:
            os.unlink(fname)

    def test_preprocess_with_external_define(self):
        with tempfile.NamedTemporaryFile(suffix=".cbl", mode="w", delete=False) as f:
            f.write(
                ">>IF MYVAR IS DEFINED\n"
                "       IDENTIFICATION DIVISION.\n"
                ">>END-IF\n"
                "       PROGRAM-ID. CONDPROG.\n"
            )
            fname = f.name
        try:
            raw = _run_cli("preprocess", fname, "--define", "MYVAR", "--free-form")
            assert "IDENTIFICATION" in raw
        finally:
            os.unlink(fname)

    def test_preprocess_file_not_found(self):
        assert _run_cli_expect_fail("preprocess", "/nonexistent/file.cbl") == 2


class TestCLIExpand:
    """Test the expand subcommand."""

    def test_expand_basic(self):
        output = _run_cli_json(
            "expand",
            COPYBOOK_PROGRAM_FILE,
            "--copybook-path",
            COPYBOOK_DIR,
        )
        assert "expanded_source" in output
        assert "included_copybooks" in output
        assert "statistics" in output

    def test_expand_includes_copybooks(self):
        output = _run_cli_json(
            "expand",
            COPYBOOK_PROGRAM_FILE,
            "--copybook-path",
            COPYBOOK_DIR,
        )
        assert len(output["included_copybooks"]) > 0

    def test_expand_compact(self):
        raw = _run_cli(
            "expand",
            COPYBOOK_PROGRAM_FILE,
            "--copybook-path",
            COPYBOOK_DIR,
            "--compact",
        ).strip()
        assert "\n" not in raw
        output = json.loads(raw)
        assert "expanded_source" in output

    def test_expand_max_depth(self):
        output = _run_cli_json(
            "expand",
            COPYBOOK_PROGRAM_FILE,
            "--copybook-path",
            COPYBOOK_DIR,
            "--max-depth",
            "50",
        )
        assert "expanded_source" in output

    def test_expand_no_copybook_path_on_file_without_copy(self):
        # Without --copybook-path, expand works on files without COPY statements
        output = _run_cli_json("expand", SAMPLE_FILE)
        assert "expanded_source" in output

    def test_expand_file_not_found(self):
        assert _run_cli_expect_fail("expand", "/nonexistent/file.cbl") == 2


class TestCLIAnalyze:
    """Test the analyze subcommand."""

    def test_analyze_basic(self):
        output = _run_cli_json("analyze", SAMPLE_FILE)
        assert "calls" in output
        assert isinstance(output["calls"], list)

    def test_analyze_compact(self):
        raw = _run_cli("analyze", SAMPLE_FILE, "--compact").strip()
        assert "\n" not in raw
        output = json.loads(raw)
        assert "calls" in output

    def test_analyze_with_call_statements(self):
        # Use control_flow.cbl which may have CALL statements
        output = _run_cli_json("analyze", CONTROL_FLOW_FILE)
        assert "calls" in output

    def test_analyze_file_not_found(self):
        assert _run_cli_expect_fail("analyze", "/nonexistent/file.cbl") == 2
