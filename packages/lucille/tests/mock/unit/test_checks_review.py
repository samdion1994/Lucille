"""Mock contracts, profiles, the static-check order, carve, the binary
cache, the L4 oracle and the smaller findings of the review of phases 2
to 4 (PR 86, fourth round)."""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.cobol import api as cobol_api
from lucille.cobol.api import parse_cobol
from lucille.mock.analysis.assertion_labels import summarize_assertion_quality
from lucille.mock.analysis.mock_contracts import check_sql_contracts
from lucille.mock.analysis.mock_surface import analyze as analyze_surface
from lucille.mock.cli.commands import affected
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.profiles import apply_profiles
from lucille.mock.jobstream import real_data
from lucille.mock.jobstream.carve import _format_literal
from lucille.mock.project.config import MockProfile
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.runtime import binary_cache
from lucille.mock.runtime.dialect import DialectConfig

# -- mock contracts -----------------------------------------------------------

DDL = """\
CREATE TABLE APP.A (ID CHAR(4) NOT NULL);
CREATE TABLE APP.B (ID CHAR(4) NOT NULL, EXTRA CHAR(4));
"""


def _sql_issues(statement: str, ddl: str = DDL):
    body = "\n".join(f"               {line}" for line in statement.splitlines())
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 HV PIC X(4).\n"
        "       01 SQLCODE PIC S9(9) COMP VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"           EXEC SQL\n{body}\n           END-EXEC\n"
        "           STOP RUN.\n"
    )
    ast = parse_cobol(source, filename="SQLPGM.cbl").ast
    assert ast is not None
    suite = parse_cut(
        'TESTSUITE "SQLPGM"\n'
        'TESTCASE "c1"\n'
        '    MOCK SQL "SELECT"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n"
    )
    return check_sql_contracts(analyze_surface(ast), suite, ddl)


def test_a_table_name_inside_a_string_is_not_a_table():
    assert _sql_issues("SELECT ID INTO :HV FROM A\nWHERE ID = 'FROM GHOST'") == []
    real = _sql_issues("SELECT ID INTO :HV FROM GHOST")
    assert [i.code for i in real] == ["MOCK_CONTRACT_UNKNOWN_TABLE"]


def test_a_schema_qualified_table_matches_its_own_schema_only():
    assert _sql_issues("SELECT ID INTO :HV FROM APP.A") == []
    other = _sql_issues("SELECT ID INTO :HV FROM OTHER.A")
    assert [i.code for i in other] == ["MOCK_CONTRACT_UNKNOWN_TABLE"]
    assert "OTHER.A" in other[0].message
    # A table the DDL declares without a schema takes the current one.
    assert (
        _sql_issues("SELECT ID INTO :HV FROM PROD.T", "CREATE TABLE T (ID CHAR(4));")
        == []
    )


def test_a_qualified_column_is_checked_against_its_own_table():
    wrong = _sql_issues("SELECT A.EXTRA INTO :HV FROM A JOIN B ON A.ID = B.ID")
    assert [i.code for i in wrong] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]
    assert "A.EXTRA" in wrong[0].message and "APP" not in wrong[0].message
    assert _sql_issues("SELECT B.EXTRA INTO :HV FROM A JOIN B ON A.ID = B.ID") == []
    # Through correlation names too.
    aliased = _sql_issues("SELECT X.EXTRA INTO :HV FROM A X, B Y WHERE X.ID = Y.ID")
    assert [i.code for i in aliased] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]
    assert _sql_issues("SELECT Y.EXTRA INTO :HV FROM A X, B Y WHERE X.ID = Y.ID") == []


def test_for_update_of_names_no_table():
    assert _sql_issues("SELECT ID INTO :HV FROM A FOR UPDATE OF ID") == []


def _sql_issues_matching(body: str, ddl: str, key: str = "SELECT"):
    from lucille.core.lines import split_source_lines

    indented = "\n".join(f"               {line}" for line in split_source_lines(body))
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 HV PIC X(4).\n"
        "       01 SQLCODE PIC S9(9) COMP VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"           EXEC SQL\n{indented}\n           END-EXEC\n"
        "           STOP RUN.\n"
    )
    ast = parse_cobol(source, filename="SQLPGM.cbl").ast
    assert ast is not None
    suite = parse_cut(
        'TESTSUITE "SQLPGM"\n'
        'TESTCASE "c1"\n'
        f'    MOCK SQL "{key}"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n"
    )
    return check_sql_contracts(analyze_surface(ast), suite, ddl)


def test_with_cte_definitions_and_columns_are_accepted():
    ddl = "CREATE TABLE LEDGER (ID INTEGER, DEPT CHAR(4), AMT DECIMAL(9, 2));\n"
    assert (
        _sql_issues_matching(
            "WITH HIGH_ROWS AS (SELECT ID FROM LEDGER WHERE AMT > 10)\n"
            "SELECT COUNT(*) INTO :HV FROM HIGH_ROWS",
            ddl,
            key="WITH",
        )
        == []
    )
    # Multi-CTE comma list, explicit CTE column list, correlation alias, and RECURSIVE.
    assert (
        _sql_issues_matching(
            "WITH RECURSIVE\n"
            "  SEED (N) AS (\n"
            "    SELECT 1 FROM SYSIBM.SYSDUMMY1\n"
            "    UNION ALL SELECT N + 1 FROM SEED WHERE N < 5\n"
            "  ),\n"
            "  TOTALS (DEPT_ID, SUM_AMT) AS (\n"
            "    SELECT DEPT, SUM(AMT) FROM LEDGER GROUP BY DEPT\n"
            "  )\n"
            "SELECT T.SUM_AMT INTO :HV\n"
            "FROM TOTALS T JOIN SEED S ON T.DEPT_ID = S.N",
            ddl,
            key="WITH",
        )
        == []
    )
    # Unknown base tables and columns inside a CTE still fail.
    bad_tbl = _sql_issues_matching(
        "WITH C AS (SELECT ID FROM GHOST)\nSELECT ID INTO :HV FROM C",
        ddl,
        key="WITH",
    )
    assert [i.code for i in bad_tbl] == ["MOCK_CONTRACT_UNKNOWN_TABLE"]
    bad_col = _sql_issues_matching(
        "WITH C AS (SELECT NO_SUCH FROM LEDGER)\nSELECT NO_SUCH INTO :HV FROM C",
        ddl,
        key="WITH",
    )
    assert [i.code for i in bad_col] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]
    bad_cte_col = _sql_issues_matching(
        "WITH C (ONLY_A) AS (SELECT ID FROM LEDGER)\nSELECT C.NO_SUCH INTO :HV FROM C",
        ddl,
        key="WITH",
    )
    assert [i.code for i in bad_cte_col] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]


def test_derived_table_aliases_and_projected_columns_are_accepted():
    ddl = "CREATE TABLE LEDGER (ID INTEGER, DEPT CHAR(4), AMT DECIMAL(9, 2));\n"
    assert (
        _sql_issues_matching(
            "SELECT D.TOTAL INTO :HV\nFROM (SELECT SUM(AMT) AS TOTAL FROM LEDGER) D",
            ddl,
        )
        == []
    )
    # AS alias, explicit column list, JOIN derived table, nested derived tables, wildcard.
    assert (
        _sql_issues_matching(
            "SELECT L.ID, D.SUM_AMT INTO :HV\n"
            "FROM LEDGER L\n"
            "JOIN (SELECT ID, SUM(AMT) FROM LEDGER GROUP BY ID)\n"
            "  AS D (ID, SUM_AMT)\n"
            "  ON L.ID = D.ID",
            ddl,
        )
        == []
    )
    assert (
        _sql_issues_matching(
            "SELECT O.TOT INTO :HV\n"
            "FROM (\n"
            "  SELECT I.TOTAL AS TOT\n"
            "  FROM (SELECT SUM(AMT) AS TOTAL FROM LEDGER) I\n"
            ") O",
            ddl,
        )
        == []
    )
    assert (
        _sql_issues_matching(
            "SELECT D.AMT INTO :HV FROM (SELECT * FROM LEDGER) D",
            ddl,
        )
        == []
    )
    # Unknown column on derived table or base table still fails.
    bad_derived = _sql_issues_matching(
        "SELECT D.NO_SUCH INTO :HV\nFROM (SELECT SUM(AMT) AS TOTAL FROM LEDGER) D",
        ddl,
    )
    assert [i.code for i in bad_derived] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]
    bad_inner = _sql_issues_matching(
        "SELECT D.TOTAL INTO :HV\nFROM (SELECT SUM(NO_SUCH) AS TOTAL FROM LEDGER) D",
        ddl,
    )
    assert [i.code for i in bad_inner] == ["MOCK_CONTRACT_UNKNOWN_COLUMN"]


# -- the static-check order ---------------------------------------------------

TWO_SCHEMAS = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. TWO.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 HV PIC X(4).\n"
    "       01 SQLCODE PIC S9(9) COMP VALUE 0.\n"
    "       01 SQLSTATE PIC X(5).\n"
    "       PROCEDURE DIVISION.\n"
    "       READ-A.\n"
    "           EXEC SQL SELECT ID INTO :HV FROM TA END-EXEC.\n"
    "       READ-B.\n"
    "           EXEC SQL SELECT ID INTO :HV FROM TB END-EXEC.\n"
    "       DONE.\n"
    "           GOBACK.\n"
)


def test_each_schema_is_checked_against_its_own_cases(tmp_path: Path):
    (tmp_path / "a.sql").write_text("CREATE TABLE TA (ID CHAR(4));\n")
    (tmp_path / "b.sql").write_text("CREATE TABLE TB (ID CHAR(4));\n")
    prog = tmp_path / "TWO.cbl"
    prog.write_text(TWO_SCHEMAS)
    cut = tmp_path / "TWO.cut"
    cut.write_text(
        'TESTSUITE "TWO"\n'
        'TESTCASE "a"\n'
        '    USE REAL SQL FROM "a.sql"\n'
        "    PERFORM READ-A\n"
        "    EXPECT SQLCODE TO BE 100\n"
        'TESTCASE "b"\n'
        '    USE REAL SQL FROM "b.sql"\n'
        "    PERFORM READ-B\n"
        "    EXPECT SQLCODE TO BE 100\n"
    )
    checks = run_static_checks(prog, cut, [])
    assert not [p for p in checks.problems if "MOCK_CONTRACT" in p]


CLOCK = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. CLK.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-D PIC 9(8).\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           ACCEPT WS-D FROM DATE YYYYMMDD\n"
    "           GOBACK.\n"
)


def test_a_profile_clock_mock_is_seen_by_clock_promotion(tmp_path: Path):
    (tmp_path / "lucille.toml").write_text(
        "[mock.profiles.clock]\n"
        "mocks = [\n"
        '    """MOCK ACCEPT WS-D\n'
        "    MOVE 20260704 TO WS-D\n"
        'END-MOCK""",\n'
        "]\n"
    )
    prog = tmp_path / "CLK.cbl"
    prog.write_text(CLOCK)
    cut = tmp_path / "CLK.cut"
    cut.write_text(
        'TESTSUITE "CLK"\n'
        'USE PROFILE "clock"\n'
        'TESTCASE "pinned"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-D TO BE 20260704\n"
    )
    checks = run_static_checks(prog, cut, [])
    assert checks.problems == []
    assert checks.active_profiles == ["clock"]


CALLER = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. CALLER.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-A PIC X(4).\n"
    "       01 WS-B PIC X(4).\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           CALL 'CALLEE' USING WS-A WS-B\n"
    "           GOBACK.\n"
)
CALLEE = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. CALLEE.\n"
    "       DATA DIVISION.\n"
    "       LINKAGE SECTION.\n"
    "       01 LK-ONE PIC X(4).\n"
    "       PROCEDURE DIVISION USING LK-ONE.\n"
    "       MAIN-PARA.\n"
    "           GOBACK.\n"
)


def test_a_mocked_call_is_checked_against_the_callee_beside_the_program(
    tmp_path: Path,
):
    prog = tmp_path / "CALLER.cbl"
    prog.write_text(CALLER)
    cut = tmp_path / "CALLER.cut"
    cut.write_text(
        'TESTSUITE "CALLER"\n'
        'TESTCASE "c1"\n'
        '    MOCK CALL "CALLEE"\n'
        "        CONTINUE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-A TO BE SPACES\n"
    )
    # No callee source in reach: nothing to check the mock against.
    assert not [
        p for p in run_static_checks(prog, cut, []).problems if "MOCK_CONTRACT" in p
    ]
    (tmp_path / "CALLEE.cbl").write_text(CALLEE)
    problems = run_static_checks(prog, cut, []).problems
    assert any("MOCK_CONTRACT_ARG_COUNT" in p for p in problems)


# -- profiles -----------------------------------------------------------------


def _call_mock(name: str, value: int) -> str:
    return f'MOCK CALL "{name}"\n    MOVE {value} TO WS-OUT\nEND-MOCK'


def test_static_call_keys_keep_their_case_in_a_profile():
    suite = parse_cut(
        'TESTSUITE "S"\n'
        'USE PROFILE "p"\n'
        'TESTCASE "inherits both"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE 1\n"
        'TESTCASE "overrides the lower-case one"\n'
        '    MOCK CALL "worker"\n'
        "        MOVE 9 TO WS-OUT\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE 9\n"
    )
    profile = MockProfile(
        name="p", mocks=(_call_mock("worker", 1), _call_mock("WORKER", 2))
    )
    problems, _, active = apply_profiles(suite, {"p": profile})
    assert problems == [] and active == ["p"]
    assert [d.key for d in suite.test_cases[0].mocks] == ["worker", "WORKER"]
    second = suite.test_cases[1].mocks
    assert [d.key for d in second] == ["worker", "WORKER"]
    assert any("MOVE 9" in line for line in second[0].body_lines)
    assert any("MOVE 2" in line for line in second[1].body_lines)


def test_a_profile_file_that_is_not_utf8_is_a_profile_problem(tmp_path: Path):
    bad = tmp_path / "bad.cut"
    bad.write_bytes(b'TESTSUITE "\xff\xfe"\n')
    suite = parse_cut(
        'TESTSUITE "S"\nUSE PROFILE "p"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n'
    )
    problems, _, active = apply_profiles(
        suite, {"p": MockProfile(name="p", cut_path=bad)}
    )
    assert active == []
    assert len(problems) == 1 and "INVALID_MOCK_PROFILE" in problems[0]


# -- the .cut parser ----------------------------------------------------------


@pytest.mark.parametrize(
    "declaration", ['USE REAL SQL FROM "a.sql"', 'USE PROFILE "p"']
)
def test_a_declaration_after_an_earlier_call_is_refused(declaration: str):
    with pytest.raises(CutParseError, match="after a PERFORM"):
        parse_cut(
            'TESTSUITE "S"\n'
            'TESTCASE "two calls"\n'
            "    PERFORM A\n"
            "    MOVE 1 TO X\n"
            f"    {declaration}\n"
            "    PERFORM B\n"
        )
    # Before the first call it stays valid.
    parse_cut(f'TESTSUITE "S"\nTESTCASE "one"\n    {declaration}\n    PERFORM A\n')


# -- lu mock affected --watch -------------------------------------------------


def test_watch_reports_a_deleted_file(monkeypatch, tmp_path: Path):
    book = tmp_path / "BOOK.cpy"
    snapshots = iter([{book: 1.0}, {}])
    seen: list[list[str]] = []
    monkeypatch.setattr(affected, "_snapshot_watched", lambda root: next(snapshots))
    monkeypatch.setattr(
        affected, "_layout", lambda args: SimpleNamespace(root=tmp_path)
    )
    monkeypatch.setattr(
        affected,
        "_affected",
        lambda args: seen.append(list(getattr(args, "files", None) or [])) or 0,
    )
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    affected.watch_affected(argparse.Namespace(files=None), max_cycles=1)
    assert seen == [[], [str(book)]]


# -- assertion counts ---------------------------------------------------------


def test_assertion_counts_cover_the_selected_cases_only():
    cut_text = (
        'TESTSUITE "S"\n'
        'TESTCASE "has two"\n'
        "    PERFORM A\n"
        "    EXPECT X TO BE 1\n"
        "    EXPECT Y TO BE 2\n"
        'TESTCASE "has none"\n'
        "    PERFORM A\n"
    )
    whole = parse_cut(cut_text)
    assert summarize_assertion_quality(cut_text, whole)["total"] == 2
    selected = SimpleNamespace(test_cases=[whole.test_cases[1]])
    summary = summarize_assertion_quality(cut_text, selected)
    assert summary["total"] == 0
    assert summary["vacuousCaseNames"] == ["has none"]


# -- real data: linked records ------------------------------------------------


def _link(source: str, target: str, length: int):
    return SimpleNamespace(
        source=SimpleNamespace(dataset=source, offset=0, length=length),
        target=SimpleNamespace(dataset=target, offset=0, length=length),
    )


def test_a_short_line_matches_its_padded_parent(tmp_path: Path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "CHILD").write_bytes(b"B\n")
    (inputs / "PARENT").write_bytes(b"A \nB \n")
    changed = real_data.subset_linked_inputs(
        inputs,
        [_link("CHILD", "PARENT", 2)],
        {"CHILD": 2, "PARENT": 2},
        1,
        only={"PARENT"},
        framing={"CHILD": True, "PARENT": True},
    )
    # The record the kept child looks up stays, written as it was.
    assert (inputs / "PARENT").read_bytes() == b"A \nB \n"
    assert changed == {}


def test_fixed_records_are_compared_as_they_are():
    assert real_data._key_bytes(b"AB\n", 0, 3, lines=False) == b"AB\n"
    assert real_data._key_bytes(b"B\r\n", 0, 2, lines=True) == b"B "


# -- real data: masking an overlay --------------------------------------------


def _placed(offset: int, length: int, category):
    return SimpleNamespace(
        offset=offset,
        length=length,
        spec=SimpleNamespace(category=category, size=length),
    )


def test_an_overlay_keeps_only_its_key_characters():
    text = cobol_api.FieldCategory.ALPHANUMERIC
    placed = [_placed(0, 4, text), _placed(4, 10, text), _placed(14, 4, text)]
    spans = [(0, 4), (4, 3)]
    # Field 0 is all key: left whole. Field 1 holds 3 key bytes and 7 more.
    partial = real_data._partly_protected(placed, spans)
    assert partial == {1: [0, 1, 2]}
    assert real_data._protected_indices(placed, spans) - set(partial) == {0}
    rows = [["K001", "XXXXXXXXXX", "ZZZZ"]]
    before = [["K001", "ABCJOHNDOE", "ZZZZ"]]
    real_data._restore_key_characters(rows, before, [p.spec for p in placed], partial)
    assert rows == [["K001", "ABCXXXXXXX", "ZZZZ"]]


def test_a_packed_field_on_a_key_is_never_split():
    numeric = cobol_api.FieldCategory.NUMERIC
    assert real_data._partly_protected([_placed(0, 6, numeric)], [(0, 2)]) == {}


# -- carve --------------------------------------------------------------------


def test_a_padded_number_is_carved_as_text():
    assert _format_literal("123") == "123"
    assert _format_literal(" 123 ") == '" 123 "'


# -- the binary cache ---------------------------------------------------------


def _stored(tmp_path: Path) -> tuple[Path, Path]:
    cache = tmp_path / "cache"
    built = tmp_path / "built.bin"
    built.write_bytes(b"exe")
    binary_cache.store_binary("k1", built, cache_dir=cache)
    return cache, built


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX mode bits")
def test_a_cache_another_account_can_write_is_not_used(tmp_path: Path):
    cache, _ = _stored(tmp_path)
    dest = tmp_path / "out.bin"
    assert binary_cache.lookup_binary("k1", dest, cache_dir=cache) is True
    (cache / "k1").chmod(0o777)
    assert binary_cache.cache_is_private(cache, "k1") is False
    assert (
        binary_cache.lookup_binary("k1", tmp_path / "no.bin", cache_dir=cache) is False
    )


def test_a_binary_removed_during_lookup_is_a_miss(monkeypatch, tmp_path: Path):
    cache, _ = _stored(tmp_path)

    def gone(*args, **kwargs):
        raise FileNotFoundError("evicted")

    monkeypatch.setattr(binary_cache.shutil, "copy2", gone)
    assert (
        binary_cache.lookup_binary("k1", tmp_path / "o.bin", cache_dir=cache) is False
    )


def test_a_source_with_a_live_copy_is_not_cached(tmp_path: Path):
    plain = tmp_path / "A.cbl"
    plain.write_text("       PROGRAM-ID. A.\n      * COPY OLD.\n")
    copied = tmp_path / "B.cbl"
    copied.write_text("       PROGRAM-ID. B.\n       COPY BOOK.\n")
    assert binary_cache.reads_copybooks([plain]) is False
    assert binary_cache.reads_copybooks([plain, copied]) is True


def test_a_slot_that_cannot_be_removed_is_reported(monkeypatch, tmp_path: Path):
    cache, _ = _stored(tmp_path)
    monkeypatch.setattr(shutil, "rmtree", lambda path, ignore_errors=False: None)
    removed, failed = binary_cache.clear_binary_cache(cache)
    assert removed == 0 and failed == [cache / "k1"]


# -- the L4 oracle ------------------------------------------------------------


def _spool(directory: Path, *lines: str) -> None:
    directory.mkdir(exist_ok=True)
    (directory / "JES.txt").write_text(
        "__LUCILLE__ TESTSUITE: DEMO\n" + "".join(f"{line}\n" for line in lines)
    )


def test_one_failing_occurrence_leaves_a_repeated_name_unconfirmed(tmp_path: Path):
    _spool(
        tmp_path / "mf",
        "__LUCILLE__ CASE 1 START: same",
        "__LUCILLE__ CASE 1 FAIL: expected X = 1, got 2",
        "__LUCILLE__ CASE 1 END",
        "__LUCILLE__ CASE 2 START: same",
        "__LUCILLE__ CASE 2 END",
        "__LUCILLE__ SUMMARY: RUN=2 FAILURES=1",
    )
    cases = [{"name": "same", "status": "passed"}] * 2
    result = compare_mainframe_artifacts(tmp_path / "mf", cases)
    assert result.confirmed_cases == frozenset()
    assert [d["case"] for d in result.divergences] == ["same"]


def test_a_dataset_with_no_counterpart_blocks_confirmation(tmp_path: Path):
    _spool(
        tmp_path / "mf",
        "__LUCILLE__ CASE 1 START: ok",
        "__LUCILLE__ CASE 1 END",
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0",
    )
    cases = [{"name": "ok", "status": "passed"}]
    alone = compare_mainframe_artifacts(tmp_path / "mf", cases)
    assert alone.confirmed_cases == {"ok"}
    assert alone.to_dict()["datasetComparison"] == "not performed"
    missing = compare_mainframe_artifacts(
        tmp_path / "mf", cases, local_outputs={"OUTFILE": b"1"}
    )
    assert missing.confirmed_cases == frozenset()
    assert missing.missing_datasets == ("OUTFILE",)
    assert any("OUTFILE" in error for error in missing.errors)


# -- dialect ------------------------------------------------------------------


def test_ebcdic_collation_sets_the_default_sequence():
    flags = DialectConfig.from_mapping({"collating": "EBCDIC"}).cobc_flags()
    assert "-fdefault-colseq=EBCDIC" in flags and "-febcdic-table=default" in flags
