"""Tests for the PL/1 parser."""

import itertools
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.pl1 import parse_pl1
from lucille.pl1.parser import PL1Parser
from lucille.pl1.plugins.options import ParseStatistics

SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples/pl1"


@pytest.fixture
def parser():
    return PL1Parser()


# -- CALL extraction --


class TestCallExtraction:
    def test_simple_call(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL SUBPROG;\nEND MAIN;"
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "SUBPROG"
        assert prog.calls[0].is_dynamic is False

    def test_call_with_args(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL MYPROG(A, B, C);\nEND MAIN;"
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "MYPROG"
        assert prog.calls[0].arguments == ["A", "B", "C"]

    def test_multiple_calls(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL PROG_A;
          CALL PROG_B(X);
          CALL PROG_C(X, Y, Z);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 3
        targets = [c.target for c in prog.calls]
        assert targets == ["PROG_A", "PROG_B", "PROG_C"]

    def test_dynamic_call_string_literal(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL 'DYNPROG'(A);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "DYNPROG"
        assert prog.calls[0].is_dynamic is True

    def test_call_case_insensitive(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  call subprog;\nEND MAIN;"
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "SUBPROG"

    def test_call_inside_comment_ignored(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          /* CALL COMMENTED_OUT; */
          CALL REAL_CALL;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "REAL_CALL"

    def test_internal_proc_call_filtered(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL EXTERNAL_PROG;
          CALL INTERNAL_SUB;
        INTERNAL_SUB: PROC;
        END INTERNAL_SUB;
        END MAIN;
        """
        prog = parser.parse(src).ast
        targets = [c.target for c in prog.calls]
        assert "EXTERNAL_PROG" in targets
        assert "INTERNAL_SUB" not in targets


# -- %INCLUDE / %COPY extraction --


class TestIncludeExtraction:
    def test_simple_include(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE MYCOPY;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.includes) == 1
        assert prog.includes[0].member_name == "MYCOPY"
        assert prog.includes[0].library is None

    def test_include_with_library(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE SYSLIB(DBCOPY);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.includes) == 1
        assert prog.includes[0].member_name == "DBCOPY"
        assert prog.includes[0].library == "SYSLIB"

    def test_include_list_yields_every_member(self, parser):
        # ``%INCLUDE a, b;`` names two members; only the first used to survive.
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE CPYA, SYSLIB(CPYB), CPYC;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert [(i.member_name, i.library) for i in prog.includes] == [
            ("CPYA", None),
            ("CPYB", "SYSLIB"),
            ("CPYC", None),
        ]
        assert sorted(prog.dependencies) == ["CPYA", "CPYB", "CPYC"]

    def test_include_quoted_member(self, parser):
        # IBM Enterprise PL/I also accepts a quoted name: ``%INCLUDE 'x';``
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE 'qcopy';
          %INCLUDE SYSLIB('QMEM');
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert [(i.member_name, i.library) for i in prog.includes] == [
            ("QCOPY", None),
            ("QMEM", "SYSLIB"),
        ]

    def test_copy_directive(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %COPY ERRHDLR;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.includes) == 1
        assert prog.includes[0].member_name == "ERRHDLR"

    def test_multiple_includes(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE SYSLIB(COPY1);
          %INCLUDE COPY2;
          %COPY COPY3;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.includes) == 3


# -- FETCH extraction --


class TestFetchExtraction:
    def test_fetch_statement(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          FETCH DYNPROG;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.fetches) == 1
        assert prog.fetches[0].target == "DYNPROG"

    def test_multiple_fetches(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          FETCH PROG_A;
          FETCH PROG_B;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.fetches) == 2


# -- PROCEDURE / ENTRY extraction --


class TestProcedureExtraction:
    def test_main_procedure(self, parser):
        src = "MAIN: PROCEDURE OPTIONS(MAIN);\nEND MAIN;"
        prog = parser.parse(src).ast
        assert prog.program_name == "MAIN"
        assert len(prog.procedures) == 1
        assert "OPTIONS" in prog.procedures[0].options

    def test_proc_abbreviation(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\nEND MAIN;"
        prog = parser.parse(src).ast
        assert prog.program_name == "MAIN"

    def test_procedure_with_params(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
        SUB1: PROC(A, B);
          DCL A FIXED BIN(31);
          DCL B CHAR(10);
        END SUB1;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.procedures) == 2
        sub = [p for p in prog.procedures if p.name == "SUB1"][0]
        assert sub.parameters == ["A", "B"]

    def test_entry_point(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          ENTRY ALT_ENTRY(X);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.entry_points) == 1
        assert prog.entry_points[0].name == "ALT_ENTRY"


class TestEntryStatementVsEntryAttribute:
    """``ENTRY`` is both a statement keyword and a DECLARE attribute.

    The real PL/I secondary entry point names itself with a label prefix
    (``NAME: ENTRY(...)``), exactly like ``NAME: PROCEDURE``. The keyword-first
    form the parser used to expect is not the language's; reading it anywhere
    the keyword turned up meant a DECLARE's ``ENTRY`` attribute invented an
    entry point out of the attribute that followed it.
    """

    def test_labelled_entry_statement(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SUBENT: ENTRY(P1, P2);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert [e.name for e in prog.entry_points] == ["SUBENT"]
        assert prog.entry_points[0].parameters == ["P1", "P2"]

    def test_labelled_entry_without_parameters(self, parser):
        src = "MAIN: PROC;\n  SUBENT: ENTRY;\nEND MAIN;"
        prog = parser.parse(src).ast
        assert [e.name for e in prog.entry_points] == ["SUBENT"]
        assert prog.entry_points[0].parameters == []

    def test_entry_attribute_in_declare_is_not_an_entry_point(self, parser):
        src = """
        MAIN: PROC;
          DCL FOO ENTRY VARIABLE;
          DCL BAR ENTRY LIMITED EXTERNAL;
          DCL (F1, F2) ENTRY OPTIONS(ASSEMBLER);
          DCL BAZ ENTRY(FIXED BIN(31)) RETURNS(FIXED BIN(31));
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert prog.entry_points == []

    def test_entry_attribute_does_not_swallow_a_real_call(self, parser):
        """A phantom entry point suppressed calls of the same name.

        ``_walk_tokens`` drops calls that resolve to a local entry point, so
        the invented ``VARIABLE`` entry silently removed the dependency on a
        program actually called ``VARIABLE``.
        """
        src = """
        MAIN: PROC;
          DCL FOO ENTRY VARIABLE;
          CALL VARIABLE;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert prog.entry_points == []
        assert [c.target for c in prog.calls] == ["VARIABLE"]
        assert "VARIABLE" in prog.dependencies


# -- Dependencies / JSON output --


class TestDependenciesAndJSON:
    def test_dependencies_deduped(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL PROG_A;
          CALL PROG_A(X);
          CALL PROG_B;
          %INCLUDE COPY1;
          FETCH PROG_C;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert sorted(prog.dependencies) == ["COPY1", "PROG_A", "PROG_B", "PROG_C"]

    def test_call_targets_deduped(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL PROG_A;
          CALL PROG_A(X);
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert prog.call_targets == ["PROG_A"]

    def test_to_json_valid(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %INCLUDE MYCOPY;
          CALL SUBPROG(A, B);
          FETCH DYNMOD;
        END MAIN;
        """
        prog = parser.parse(src, filename="test.pl1").ast
        j = prog.to_json()
        data = json.loads(j)

        assert data["file_name"] == "test.pl1"
        assert data["program_name"] == "MAIN"
        assert data["node_type"] == "Program"
        assert len(data["calls"]) == 1
        assert data["calls"][0]["target"] == "SUBPROG"
        assert len(data["includes"]) == 1
        assert len(data["fetches"]) == 1
        assert "SUBPROG" in data["dependencies"]
        assert "MYCOPY" in data["dependencies"]
        assert "DYNMOD" in data["dependencies"]
        assert data["statistics"]["total_calls"] == 1
        assert data["statistics"]["total_dependencies"] == 3

    def test_to_dict_structure(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;"
        prog = parser.parse(src).ast
        d = prog.to_dict()
        expected_keys = {
            "schema_version",
            "node_type",
            "file_name",
            "program_name",
            "location",
            "calls",
            "includes",
            "fetches",
            "procedures",
            "entry_points",
            "dependencies",
            "call_targets",
            "statistics",
        }
        assert set(d.keys()) == expected_keys


# -- Sample file integration tests --


class TestSampleFiles:
    def test_sample1(self, parser):
        result = parser.parse_file(SAMPLES_DIR / "sample1.pl1")
        prog = result.ast
        assert prog.program_name == "ORDER_PROC"
        assert len(prog.calls) >= 7
        assert "VALIDATE_ORDER" in prog.call_targets
        assert "CALC_PRICE" in prog.call_targets
        assert "ERROR_HANDLER" in prog.call_targets
        assert len(prog.includes) == 2
        assert len(prog.fetches) == 1
        assert prog.fetches[0].target == "RPTGEN"
        data = json.loads(prog.to_json())
        assert data["statistics"]["total_calls"] >= 7

    def test_sample2(self, parser):
        result = parser.parse_file(SAMPLES_DIR / "sample2.pl1")
        prog = result.ast
        assert prog.program_name == "BATCH_TXN"
        targets = prog.call_targets
        assert "FORMAT_OUTPUT" not in targets
        assert "TXNINIT" in targets
        assert "BATCH_CLOSE" in targets
        assert len(prog.includes) == 4
        assert len(prog.fetches) == 2

    def test_sample3_dynamic_call(self, parser):
        result = parser.parse_file(SAMPLES_DIR / "sample3.pl1")
        prog = result.ast
        assert prog.program_name == "CICSHAND"
        dynamic = [c for c in prog.calls if c.is_dynamic]
        assert len(dynamic) == 1
        assert dynamic[0].target == "DYNPROG1"
        assert len(prog.entry_points) == 1
        assert prog.entry_points[0].name == "ALT_ENTRY"


# -- ParseResult API --


class TestParseResult:
    def test_parse_returns_result(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;"
        result = parser.parse(src, filename="quick.pl1")
        assert result.success
        assert result.ast is not None
        data = json.loads(result.ast.to_json())
        assert data["file_name"] == "quick.pl1"
        assert data["call_targets"] == ["FOO"]

    def test_parse_file_returns_result(self, parser):
        result = parser.parse_file(SAMPLES_DIR / "sample1.pl1")
        assert result.success
        assert result.ast is not None
        assert result.ast.program_name == "ORDER_PROC"

    def test_parse_result_has_statistics(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;"
        result = parser.parse(src)
        assert result.statistics.tokens_processed > 0
        assert result.statistics.lines_parsed > 0

    def test_parse_reports_lines_processed(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;"
        result = parser.parse(src)
        assert result.statistics.lines_processed == 3
        assert result.statistics.to_dict()["lines_processed"] == 3

    def test_lines_processed_resets_between_parses(self, parser):
        parser.parse("MAIN: PROC;\n  CALL A;\n  CALL B;\nEND MAIN;")
        result = parser.parse("CALL FOO;")
        assert result.statistics.lines_processed == 1

    def test_lines_processed_counts_newlines_only(self, parser):
        # A form feed inside a line is not a line break, as in the lexer;
        # a trailing newline does not add an empty line.
        result = parser.parse("MAIN: PROC;\f\n  CALL A;\x0cCALL B;\nEND MAIN;\n")
        assert result.statistics.lines_processed == 3

    def test_each_result_keeps_its_own_statistics(self, parser):
        # Reusing one parser must not rewrite an earlier result's statistics.
        first = parser.parse("MAIN: PROC;\n  CALL A;\nEND MAIN;")
        second = parser.parse("CALL FOO;")
        assert first.statistics is not second.statistics
        assert first.statistics.lines_processed == 3
        assert second.statistics.lines_processed == 1

    def test_parse_file_reports_a_source_decode_warning(self, parser, tmp_path):
        # #445: four 79-column cp037 records with no separators (316 bytes).
        records = (" MAIN: PROC;", "   CALL SUBA;", "   CALL SUBB;", " END MAIN;")
        path = tmp_path / "ebc.pli"
        path.write_bytes("".join(r.ljust(79) for r in records).encode("cp037"))
        result = parser.parse_file(path)
        assert result.ast is not None
        (message,) = result.warnings
        assert message.startswith(f"'{path}' has no record separators")
        assert result.statistics.warning_count == 1
        assert parser.source_warnings == [message]
        parser.parse("CALL A;")
        assert parser.source_warnings == []

    def test_parse_file_error_does_not_carry_earlier_errors(self, parser, tmp_path):
        parser.parse_file(tmp_path / "missing1.pli")
        result = parser.parse_file(tmp_path / "missing2.pli")
        assert len(result.errors) == 1
        assert "missing2.pli" in str(result.errors[0])
        assert result.statistics.error_count == 1

    def test_parse_file_error_after_a_good_parse_has_fresh_statistics(
        self, parser, tmp_path
    ):
        parser.parse("MAIN: PROC;\n  CALL A;\nEND MAIN;")
        result = parser.parse_file(tmp_path / "missing.pli")
        assert result.statistics.lines_processed == 0
        assert result.statistics.tokens_processed == 0

    def test_parse_time_uses_perf_counter(self, parser):
        # time.time() ticks every ~16 ms on Windows, so a fast parse read 0.0.
        # A repeating tail: an extra perf_counter call must not raise
        # StopIteration, which parse()'s broad except would swallow.
        clock = itertools.chain([1000.0, 1000.25], itertools.repeat(1000.25))
        with patch("time.perf_counter", side_effect=clock):
            result = parser.parse("CALL FOO;")
        assert result.success
        assert result.statistics.parse_time_seconds == pytest.approx(0.25)
        assert result.statistics.total_time_ms == pytest.approx(250.0)

    def test_a_failed_parse_records_its_time(self, parser):
        clock = itertools.chain([5.0, 5.75], itertools.repeat(5.75))
        with (
            patch("time.perf_counter", side_effect=clock),
            patch.object(parser, "_walk_tokens", side_effect=RuntimeError("boom")),
        ):
            result = parser.parse("CALL FOO;")
        assert result.ast is None
        assert result.statistics.parse_time_seconds == pytest.approx(0.75)


class TestParseStatistics:
    def test_copy_is_an_independent_snapshot(self):
        stats = ParseStatistics()
        with patch("time.perf_counter", side_effect=[10.0, 10.5]):
            stats.start_timing()
            stats.end_timing()
        stats.lines_processed = 3
        stats.lines_parsed = 2
        stats.tokens_processed = 7
        stats.memory_peak_mb = 1.5
        stats.error_count = 1
        stats.warning_count = 2

        snapshot = stats.copy()
        assert isinstance(snapshot, ParseStatistics)
        assert snapshot is not stats
        assert snapshot.to_dict() == stats.to_dict()
        assert snapshot._start_time is None

        stats.reset()
        assert snapshot.lines_processed == 3
        assert snapshot.total_time_ms == pytest.approx(500.0)
        assert stats.to_dict()["lines_processed"] == 0

    def test_statistics_compare_by_value(self):
        stats = ParseStatistics()
        stats.lines_processed = 3
        assert ParseStatistics() != stats
        assert stats.copy() == stats

    def test_end_timing_on_a_snapshot_keeps_its_time(self):
        stats = ParseStatistics()
        with patch("time.perf_counter", side_effect=[1.0, 1.5]):
            stats.start_timing()
            stats.end_timing()
        snapshot = stats.copy()
        snapshot.end_timing()
        assert snapshot.parse_time_seconds == pytest.approx(0.5)

    def test_end_timing_without_start_leaves_zero(self):
        stats = ParseStatistics()
        stats.end_timing()
        assert stats.parse_time_seconds == 0.0
        assert stats.total_time_ms == 0.0


# -- Edge cases --


class TestEdgeCases:
    def test_empty_source(self, parser):
        result = parser.parse("")
        prog = result.ast
        assert prog.program_name is None
        assert prog.calls == []
        assert prog.includes == []
        assert prog.dependencies == []

    def test_no_calls(self, parser):
        src = "MAIN: PROC OPTIONS(MAIN);\n  DCL X FIXED BIN(31);\nEND MAIN;"
        prog = parser.parse(src).ast
        assert prog.calls == []
        assert prog.call_targets == []

    def test_multiline_comment_spanning_call(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          /* This is a
             CALL SHOULD_NOT_MATCH;
             multi-line comment */
          CALL REAL_CALL;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].target == "REAL_CALL"

    def test_no_raw_statements(self):
        parser = PL1Parser(keep_raw=False)
        src = "MAIN: PROC OPTIONS(MAIN);\n  CALL FOO;\nEND MAIN;"
        prog = parser.parse(src).ast
        assert prog.calls[0].raw_statement == ""


def test_every_entry_label_is_an_entry_point_issue_55() -> None:
    ast = parse_pl1(
        " M: PROC OPTIONS(MAIN); CALL E1; CALL E2;"
        " S: PROC; E1: E2: ENTRY(X); END S; END M;\n"
    ).ast
    assert ast.dependencies == []
    assert [(e.name, e.parameters) for e in ast.entry_points] == [
        ("E1", ["X"]),
        ("E2", ["X"]),
    ]
    assert ast.entry_points[0].location.column < ast.entry_points[1].location.column


def calls(src: str) -> list[tuple[str, list[str]]]:
    ast = parse_pl1(src).ast
    return [(c.target, [n.type for n in c.nesting]) for c in ast.calls]


def targets(src: str) -> list[str]:
    return [c.target for c in parse_pl1(src).ast.calls]


GENERIC_SRC = """ M: PROC OPTIONS(MAIN);
 DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);
 DCL (G1, G2) ENTRY EXTERNAL;
 CALL A;
 IF X = 1 THEN CALL B;
 SELECT (Y);
   WHEN (1) CALL C;
   OTHERWISE CALL D;
 END;
 CALL E;
 CALL G(1);
 END M;
"""


class TestXinclude:
    """#7: %XINCLUDE is %INCLUDE (once)."""

    def test_xinclude_members(self):
        ast = parse_pl1(
            "%XINCLUDE CUSTREC;\nM: PROC; %XINCLUDE SYSLIB(DEFS); END;\n"
        ).ast
        assert [(i.member_name, i.library) for i in ast.includes] == [
            ("CUSTREC", None),
            ("DEFS", "SYSLIB"),
        ]


class TestFetchSeveralEntries:
    """#8: FETCH A, B ... records every entry."""

    @pytest.mark.parametrize(
        ("stmt", "expected"),
        [
            ("FETCH PGMA, PGMB;", ["PGMA", "PGMB"]),
            ("FETCH PGMA, PGMB SET(P);", ["PGMA", "PGMB"]),
            ("FETCH PGMA SET(P), PGMB TITLE('X'), PGMC;", ["PGMA", "PGMB", "PGMC"]),
        ],
    )
    def test_entries(self, stmt, expected):
        ast = parse_pl1(f"M: PROC; {stmt} END;\n").ast
        written = [f.target for f in ast.fetches if f.local_name is None]
        assert written == expected

    def test_title_stays_with_its_entry(self):
        ast = parse_pl1("M: PROC; FETCH PGMA, PGMB TITLE('LOADB'); END;\n").ast
        assert [(f.target, f.title) for f in ast.fetches] == [
            ("PGMA", None),
            ("PGMB", "LOADB"),
            ("LOADB", "LOADB"),
        ]


class TestEndClosesTheRightGroup:
    """#10: BEGIN blocks, labelled END, fields named END/DO/SELECT/WHEN."""

    def test_begin_block_is_pushed(self):
        src = "M: PROC; IF X THEN DO; ON ERROR BEGIN; CALL ERRH; END; CALL INSIDE; END; END M;\n"
        assert calls(src) == [("ERRH", ["IF", "DO"]), ("INSIDE", ["IF", "DO"])]

    def test_labelled_end_closes_inner_groups(self):
        src = "M: PROC; OUTER: DO I=1 TO 3; DO J=1 TO 3; CALL INNER; END OUTER; CALL AFTER; END M;\n"
        assert calls(src) == [("INNER", ["DO", "DO"]), ("AFTER", [])]

    def test_field_named_end_does_not_pop(self):
        src = (
            "M: PROC; IF X THEN DO; DCL 1 R, 2 START CHAR(8), 2 END CHAR(8),"
            " 2 DO FIXED, 2 SELECT FIXED, 2 WHEN FIXED; CALL C1; END; END M;\n"
        )
        assert calls(src) == [("C1", ["IF", "DO"])]

    def test_nested_procedure_does_not_inherit_outer_groups(self):
        src = "M: PROC; CALL A; Q: PROC; CALL B; END Q; CALL C; END M;\n"
        assert calls(src) == [("A", []), ("B", []), ("C", [])]


class TestDoubleMinus:
    """#11: -- is not a line comment."""

    def test_code_after_double_minus_is_kept(self):
        src = "M: PROC OPTIONS(MAIN);\n X = Y--1; CALL SUBA;\n CALL SUBB;\nEND M;\n"
        assert targets(src) == ["SUBA", "SUBB"]


class TestMultipleLabels:
    """#12: every label prefix of a PROCEDURE is an entry name."""

    def test_call_of_first_label_is_internal(self):
        ast = parse_pl1("M: PROC; CALL A; CALL ALT; A: ALT: PROC; END; END M;\n").ast
        assert ast.calls == []
        assert [p.name for p in ast.procedures] == ["M", "ALT"]
        assert ast.procedures[1].entry_names == ["A"]
        assert ast.procedures[1].to_dict()["entry_names"] == ["A"]

    def test_package_names_the_program(self):
        src = "PKG: PACKAGE EXPORTS(*);\n P1: PROC; CALL X; END P1;\nEND PKG;\n"
        ast = parse_pl1(src).ast
        assert ast.program_name == "PKG"
        assert [c.target for c in ast.calls] == ["X"]


class TestProcessLine:
    """A *PROCESS record without ';' does not hide the PROCEDURE after it."""

    def test_procedure_after_process_line(self):
        ast = parse_pl1(
            "*PROCESS GONUMBER\n M: PROC OPTIONS(MAIN);\n CALL X;\n END M;\n"
        ).ast
        assert ast.program_name == "M"
        assert [c.target for c in ast.calls] == ["X"]


class TestKeywordNamedFields:
    """#14: FETCH and CALL are keywords only where a statement begins."""

    def test_structure_fields(self):
        ast = parse_pl1(
            "M: PROC; DCL 1 REC, 2 FETCH CHAR(8), 2 CALL FIXED; CALL REAL; END M;"
        ).ast
        assert ast.dependencies == ["REAL"]
        assert ast.fetches == []

    def test_factored_declaration(self):
        ast = parse_pl1(
            "M: PROC; DCL (FETCH, CALL) CHAR(8); DCL FETCH CHAR(8); END M;"
        ).ast
        assert ast.calls == [] and ast.fetches == []

    def test_entry_named_call(self):
        ast = parse_pl1("M: PROC; DCL CALL ENTRY EXTERNAL; CALL CALL(1); END M;").ast
        assert [c.target for c in ast.calls] == ["CALL"]

    def test_embedded_statements_still_count(self):
        src = (
            "M: PROC; ON ERROR CALL ERRH; ON ENDFILE(F) SNAP CALL EOFH;"
            " SELECT; WHEN(X=1) CALL A1; WHEN(X=2, X=3) FETCH F2; END; END M;"
        )
        ast = parse_pl1(src).ast
        assert [c.target for c in ast.calls] == ["ERRH", "EOFH", "A1"]
        assert [f.target for f in ast.fetches] == ["F2"]


class TestOtherAbbreviation:
    """#15: OTHER is OTHERWISE in a select-group."""

    def test_other_arm(self):
        src = (
            "M: PROC; SELECT; WHEN(X=1) CALL A1; OTHER CALL A3; END; CALL AFTER; END M;"
        )
        assert calls(src) == [
            ("A1", ["SELECT", "WHEN"]),
            ("A3", ["SELECT", "OTHERWISE"]),
            ("AFTER", []),
        ]

    def test_variable_named_other(self):
        assert calls("M: PROC; OTHER = 1; CALL A; END M;") == [("A", [])]


class TestProcedureOptions:
    """#18: option arguments are kept in options_detail."""

    def test_options_detail(self):
        src = (
            "P: PROC OPTIONS(MAIN, FETCHABLE) RETURNS(FIXED BIN(31)) RECURSIVE; END P;"
        )
        proc = parse_pl1(src).ast.procedures[0]
        assert proc.options == ["OPTIONS", "RETURNS", "RECURSIVE"]
        assert proc.options_detail == {
            "OPTIONS": "MAIN, FETCHABLE",
            "RETURNS": "FIXED BIN(31)",
            "RECURSIVE": None,
        }

    def test_linkage(self):
        proc = parse_pl1("P: PROC OPTIONS(LINKAGE(SYSTEM)); END P;").ast.procedures[0]
        assert proc.to_dict()["options_detail"] == {"OPTIONS": "LINKAGE(SYSTEM)"}


class TestGeneric:
    """#29 and #30: GENERIC ... OTHERWISE, and CALL of a generic name."""

    def test_generic_otherwise_opens_no_context(self):
        got = [
            (c.target, [(n.type, n.keyword_line) for n in c.nesting])
            for c in parse_pl1(GENERIC_SRC).ast.calls
        ]
        assert got[:5] == [
            ("A", []),
            ("B", [("IF", 5)]),
            ("C", [("SELECT", 6), ("WHEN", 7)]),
            ("D", [("SELECT", 6), ("OTHERWISE", 8)]),
            ("E", []),
        ]

    def test_call_of_generic_reports_members(self):
        ast = parse_pl1(GENERIC_SRC).ast
        members = [(c.target, c.generic_name) for c in ast.calls if c.generic_name]
        assert members == [("G1", "G"), ("G2", "G")]
        assert "G" not in ast.dependencies
        assert {"G1", "G2"} <= set(ast.dependencies)


def _ast(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


# -- #41: ATTACH ------------------------------------------------------------


def test_attach_is_a_call_issue_41():
    src = (
        " M: PROC OPTIONS(MAIN);\n"
        "   ATTACH TASKPGM;\n"
        "   ATTACH WORKER THREAD(T1);\n"
        "   ATTACH = 1;\n"
        "   CALL REAL1;\n"
        " END M;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["REAL1", "TASKPGM", "WORKER"]
    assert [c.statement_type for c in ast.calls] == ["ATTACH", "ATTACH", "CALL"]


# -- #42: built-in subroutines ----------------------------------------------


def test_builtin_subroutines_are_not_dependencies_issue_42():
    src = (
        " A: PROC OPTIONS(MAIN);\n"
        "  DCL (PLIRETC, PLIDUMP) BUILTIN;\n"
        "  DCL MYSUB BUILTIN;\n"
        "  CALL PLIRETC(4);\n"
        "  CALL PLIDUMP('TB','x');\n"
        "  CALL PLITEST;\n"
        "  CALL MYSUB;\n"
        "  CALL REALPGM;\n"
        " END A;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["REALPGM"]
    assert ast.call_targets == ["REALPGM"]
    assert sum(c.is_builtin for c in ast.calls) == 4


def test_declared_entry_named_like_a_builtin_is_a_dependency_issue_42():
    src = " A: PROC; DCL PLIDUMP ENTRY EXTERNAL; CALL PLIDUMP; END A;\n"
    assert _ast(src).dependencies == ["PLIDUMP"]
