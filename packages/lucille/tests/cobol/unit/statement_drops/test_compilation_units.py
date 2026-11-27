"""Statement drops across EXEC blocks, compilation units, warnings and the CLI."""

import json
import textwrap

import pytest

from lucille.cobol import CobolParser, ErrorRecoveryMode
from tests.cobol._builders import FAIL_FAST, parse


def _proc_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
            STOP RUN.
        """)


# ===========================================================================
# Group 8 — EXEC SQL/CICS/IMS missing END-EXEC now reports an error
# ===========================================================================
#
# END-EXEC is the mandatory delimiter of an embedded EXEC block. Without it,
# collect_exec_sql_text() consumed the entire rest of the program as SQL text
# and returned errors=0 (silent, catastrophic data loss). Embedded SQL text
# legitimately contains COBOL statement keywords (SET / DELETE / UPDATE /
# CALL / OPEN / CLOSE), so the block cannot be bounded by a content heuristic
# the way INSPECT/STRING/UNSTRING are — the correct behavior for the
# malformed case is to surface a parse error. Well-formed blocks (with
# END-EXEC) are unaffected. Audit 2026-07-06 H2.


class TestExecMissingEndExecReportsError:
    def test_exec_sql_missing_end_exec_reports_error(self):
        src = "    EXEC SQL SELECT COL INTO :WS-X FROM T\n    DISPLAY 'AFTER'.\n"
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert not result.success, "missing END-EXEC must not report success"
        assert result.errors, "missing END-EXEC must produce a parse error"
        assert any("END-EXEC" in str(e) for e in result.errors), (
            f"error must name END-EXEC; got {[str(e) for e in result.errors]}"
        )

    def test_exec_cics_missing_end_exec_reports_error(self):
        src = "    EXEC CICS READ FILE('F') INTO(WS-X)\n    DISPLAY 'AFTER'.\n"
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert not result.success
        assert result.errors

    def test_exec_ims_missing_end_exec_reports_error(self):
        src = "    EXEC IMS GU EMPDB\n    DISPLAY 'AFTER'.\n"
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert not result.success
        assert result.errors

    def test_well_formed_exec_sql_still_succeeds(self):
        """The fix must not flag correctly-terminated EXEC blocks."""
        src = (
            "    EXEC SQL SELECT COL INTO :WS-X FROM T END-EXEC\n    DISPLAY 'AFTER'\n"
        )
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"well-formed EXEC must not error: {result.errors}"

    def test_well_formed_exec_sql_with_sql_keywords_survives(self):
        """A terminated block whose SQL contains COBOL-keyword-like words
        (SET/UPDATE) must be collected in full and report no error."""
        src = (
            "    EXEC SQL UPDATE BANK.ACCOUNT SET COL = 1 END-EXEC\n"
            "    DISPLAY 'AFTER'\n"
        )
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        exec_nodes = result.ast.find_all_by_type("ExecSQLStatement")
        assert exec_nodes, "EXEC SQL node must exist"


PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(10).
       01 WS-B PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


def _statement_types(result) -> list[str]:
    types: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if "statement_type" in node:
                types.append(node["statement_type"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(result.ast.to_dict())
    return types


class TestMultiProgramCompilationUnits:
    """C1 — stacked/nested programs must not be silently dropped."""

    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAIN1.
       PROCEDURE DIVISION.
           DISPLAY 'MAIN'.
           CALL 'SUB1'.
           GOBACK.
       END PROGRAM MAIN1.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUB1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9.
       PROCEDURE DIVISION.
           DISPLAY 'SUB ONE'.
           MOVE 1 TO WS-X.
           GOBACK.
       END PROGRAM SUB1.
"""

    def test_second_program_is_parsed_and_attached(self):
        result = parse(self.SOURCE, filename="probe.cbl")
        assert result.success
        assert result.ast.program_name == "MAIN1"
        assert [p.program_name for p in result.ast.contained_programs] == ["SUB1"]

    def test_second_program_content_is_in_ast_and_json(self):
        result = parse(self.SOURCE, filename="probe.cbl")
        dumped = json.dumps(result.ast.to_dict())
        assert "SUB ONE" in dumped
        assert "contained_programs" in dumped
        # get_all_statements must reach the contained program's statements
        types = [s.statement_type for s in result.ast.get_all_statements()]
        assert types.count("DISPLAY") == 2
        assert "MOVE" in types

    def test_additional_programs_produce_a_warning(self):
        result = parse(self.SOURCE, filename="probe.cbl")
        assert any("program units" in w for w in result.warnings)

    def test_single_program_unchanged(self):
        result = _parse_proc("           DISPLAY 'X'.")
        assert result.success
        assert result.ast.contained_programs == []
        assert result.warnings == []

    def test_single_program_with_end_program_marker(self):
        source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONE.
       PROCEDURE DIVISION.
           DISPLAY 'X'.
           GOBACK.
       END PROGRAM ONE.
"""
        result = parse(source, filename="probe.cbl")
        assert result.success
        assert result.warnings == []


class TestUnknownStatementWarning:
    """C2 — unknown verbs must be visible on ParseResult.warnings."""

    def test_execute_is_skipped_with_warning(self):
        # EXECUTE is a verb-shaped reserved word with no COBOL statement
        # behind it, so it is the one remaining example of this path.
        # TRANSFORM (and before it INVOKE) used to be the example here; both
        # now have registered parsers -- see test_extended_verb_parsers.py.
        result = _parse_proc(
            "           MOVE 'A' TO WS-A.\n"
            "           EXECUTE WS-B.\n"
            "           MOVE 'B' TO WS-A."
        )
        assert any("EXECUTE" in w and "skipped" in w for w in result.warnings)
        # surrounding statements survive
        types = _statement_types(result)
        assert types.count("MOVE") == 2

    def test_transform_and_exhibit_now_parse_without_warning(self):
        result = _parse_proc(
            "           TRANSFORM WS-B CHARACTERS FROM 'a' TO 'b'.\n"
            "           EXHIBIT NAMED WS-A."
        )
        assert result.warnings == []
        types = _statement_types(result)
        assert "TRANSFORM" in types and "EXHIBIT" in types

    def test_clean_program_has_no_warnings(self):
        result = _parse_proc("           MOVE 'A' TO WS-A.\n           DISPLAY WS-A.")
        assert result.warnings == []


class TestXmlJsonStatements:
    """C3 — XML/JSON GENERATE/PARSE must produce faithful nodes."""

    def test_xml_generate(self):
        result = _parse_proc(
            "           XML GENERATE WS-A FROM WS-B COUNT IN WS-B\n"
            "              ON EXCEPTION DISPLAY 'BAD'\n"
            "           END-XML."
        )
        assert result.success
        nodes = result.ast.find_all_by_type("XmlJsonStatement")
        assert len(nodes) == 1
        node = nodes[0]
        assert node.verb == "XML"
        assert node.action == "GENERATE"
        assert node.primary_operand == "WS-A"
        assert node.from_item == "WS-B"
        assert "COUNT IN WS-B" in (node.clause_text or "")
        # Since 2026-09-02 the handler body is a real statement list, not
        # clause text (see tests/unit/test_xml_json_structured_clauses.py).
        assert "EXCEPTION" not in (node.clause_text or "")
        assert [s.statement_type for s in node.on_exception] == ["DISPLAY"]

    def test_json_parse(self):
        result = _parse_proc(
            "           JSON PARSE WS-A INTO WS-B\n           END-JSON."
        )
        nodes = result.ast.find_all_by_type("XmlJsonStatement")
        assert len(nodes) == 1
        assert nodes[0].statement_type == "JSON PARSE"

    def test_xml_without_period_does_not_swallow_next_statement(self):
        result = _parse_proc(
            "           XML GENERATE WS-A FROM WS-B COUNT IN WS-B\n"
            "           MOVE 'B' TO WS-A."
        )
        types = _statement_types(result)
        assert "XML GENERATE" in types
        assert "MOVE" in types

    def test_no_bogus_report_writer_generate(self):
        result = _parse_proc("           JSON GENERATE WS-A FROM WS-B.")
        types = _statement_types(result)
        assert "JSON GENERATE" in types
        assert "GENERATE" not in types


class TestWriteAdvancingClause:
    """H3 — ADVANCING count and unit must be kept."""

    def test_advancing_lines(self):
        result = _parse_proc(
            "           WRITE OUT-REC FROM WS-A AFTER ADVANCING 2 LINES."
        )
        write = result.ast.find_all_by_type("IOWriteStatement")[0]
        assert write.advancing_mode == "AFTER"
        assert write.advancing_clause == {
            "type": "AFTER",
            "value": 2,
            "unit": "LINES",
        }

    def test_advancing_page(self):
        result = _parse_proc("           WRITE OUT-REC BEFORE ADVANCING PAGE.")
        write = result.ast.find_all_by_type("IOWriteStatement")[0]
        assert write.advancing_clause is not None
        assert write.advancing_clause["value"] == "PAGE"


class TestBatchWorkerContainment:
    """C8 — one poisoned file must not abort the batch."""

    def test_parse_exception_becomes_per_file_read_error(self, tmp_path, monkeypatch):
        good = tmp_path / "good.cbl"
        good.write_text(PROG_TEMPLATE.format(proc="           DISPLAY 'X'."))
        bad = tmp_path / "bad.cbl"
        bad.write_text(PROG_TEMPLATE.format(proc="           DISPLAY 'Y'."))

        from lucille.cobol import batch as batch_mod

        class ExplodingParser:
            def parse(self, source, *args, **kwargs):
                if "'Y'" in source:
                    raise RuntimeError("worker blew up")
                return CobolParser().parse(source, *args, **kwargs)

        monkeypatch.setattr(
            batch_mod, "_get_reusable_parser", lambda *a, **kw: ExplodingParser()
        )
        results = batch_mod.parse_files([str(good), str(bad)], workers=1)
        assert len(results) == 2
        by_name = {r.path.name: r for r in results}
        assert by_name["good.cbl"].result is not None
        assert by_name["good.cbl"].result.success
        assert by_name["bad.cbl"].result is None
        assert "worker blew up" in (by_name["bad.cbl"].read_error or "")

    def test_strict_decode_failure_is_per_file(self, tmp_path):
        good = tmp_path / "good.cbl"
        good.write_text(PROG_TEMPLATE.format(proc="           DISPLAY 'X'."))
        undecodable = tmp_path / "bad.cbl"
        undecodable.write_bytes(b"\xff\xfe\x00 not utf-8 \x9c")

        from lucille.cobol.batch import parse_files

        # Named: left to detection the bytes read as cp1252 (#522).
        results = parse_files(
            [str(good), str(undecodable)], workers=1, encoding="utf-8", errors="strict"
        )
        assert len(results) == 2
        by_name = {r.path.name: r for r in results}
        assert by_name["good.cbl"].result is not None
        assert by_name["bad.cbl"].read_error


class TestExpansionWarningsPropagate:
    """H6 — expansion warnings must reach the ParseResult."""

    def test_warnings_copied_onto_parse_result(self, monkeypatch):
        from lucille.cobol.parser import parse_cobol_with_expansion
        from lucille.cobol.preprocess import copybook_expander as ce

        class FakeStats:
            warnings = ["copybook FOO decoded with replacement characters"]

        class FakeExpansion:
            expanded_source = PROG_TEMPLATE.format(proc="           DISPLAY 'X'.")
            statistics = FakeStats()

        monkeypatch.setattr(ce, "expand_copybooks", lambda **kwargs: FakeExpansion())
        result = parse_cobol_with_expansion(
            source_code="ignored", filename="probe.cbl", copybook_paths=["/none"]
        )
        assert any("replacement characters" in w for w in result.warnings)

    def test_profiled_parse_returns_tuple_with_warnings(self, monkeypatch):
        # With enable_profiling=True parse_cobol returns
        # (ParseResult, ProfilingResult); warning propagation must not
        # AttributeError on the tuple and must land on the ParseResult.
        from lucille.cobol.parser import parse_cobol_with_expansion
        from lucille.cobol.preprocess import copybook_expander as ce

        class FakeStats:
            warnings = ["copybook FOO decoded with replacement characters"]

        class FakeExpansion:
            expanded_source = PROG_TEMPLATE.format(proc="           DISPLAY 'X'.")
            statistics = FakeStats()

        monkeypatch.setattr(ce, "expand_copybooks", lambda **kwargs: FakeExpansion())
        result = parse_cobol_with_expansion(
            source_code="ignored",
            filename="probe.cbl",
            copybook_paths=["/none"],
            enable_profiling=True,
        )
        assert isinstance(result, tuple)
        parse_result, profiling = result
        assert any("replacement characters" in w for w in parse_result.warnings)
        assert profiling is not None


class TestCliExitCodes:
    """C7 — the CLI must not exit 0 on an errored parse."""

    @staticmethod
    def _run_cli(monkeypatch, *argv: str) -> None:
        import sys as _sys

        from lucille.cobol.cli.parse import main

        monkeypatch.setattr(_sys, "argv", ["lucille cobol", *argv])
        main()

    def test_parse_exits_nonzero_on_errored_parse(self, tmp_path, monkeypatch, capsys):
        bad = tmp_path / "bad.cbl"
        bad.write_text(
            PROG_TEMPLATE.format(proc="           MOVE TO .\n           DISPLAY WS-A.")
        )
        with pytest.raises(SystemExit) as exc_info:
            self._run_cli(monkeypatch, "parse", str(bad))
        assert exc_info.value.code == 2
        assert "error(s)" in capsys.readouterr().err

    def test_parse_exits_zero_on_clean_parse(self, tmp_path, monkeypatch, capsys):
        good = tmp_path / "good.cbl"
        good.write_text(PROG_TEMPLATE.format(proc="           DISPLAY 'X'."))
        # No SystemExit means exit code 0
        self._run_cli(monkeypatch, "parse", str(good))
        capsys.readouterr()

    def test_batch_exits_nonzero_when_a_file_fails(self, tmp_path, monkeypatch, capsys):
        good = tmp_path / "good.cbl"
        good.write_text(PROG_TEMPLATE.format(proc="           DISPLAY 'X'."))
        missing = tmp_path / "missing.cbl"
        with pytest.raises(SystemExit) as exc_info:
            self._run_cli(monkeypatch, "batch", str(good), str(missing))
        assert exc_info.value.code == 2
        capsys.readouterr()
