"""Regression tests for Wave 2 verified COBOL analyzer and preprocessor fixes.

Covers:
1. ``DECIMAL-POINT IS COMMA`` in ``capacity_of()``, ``lint`` truncation, and
   ``FieldWideningAnalyzer`` (``change-scope``).
2. ``undefined-name`` filtering enclosing-program visibility on ``GLOBAL``
   (and OO ``FACTORY``/``OBJECT`` data), including ``FD ... IS GLOBAL``.
3. ``unused-variables`` level-66 ``RENAMES``: referenced-only propagation and
   full spanned range (including intermediate fields, without over-marking
   siblings outside the span).
4. ``field_lineage`` ``INITIALIZE ... REPLACING <category> DATA BY`` category
   matching, ``WITH FILLER``, and subordinate ``REDEFINES`` skipping.
5. ``CORRESPONDING`` matching by relative qualification path (preserving
   subgroup hierarchy and elementary rules) in ``unused_variables`` and
   ``compiler_checks``.
6. ``>>DEFINE`` redefinition without ``OVERRIDE`` warning and preserving the
   prior value (while ``OVERRIDE`` and ``OFF`` continue to work).
7. ``value-clause`` measuring null-terminated ``Z"..."`` / ``Z'...'`` literals
   as ``len + 1`` bytes.
"""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.compiler_checks import CompilerCheckAnalyzer
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer, capacity_of
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.analysis.lint import LintAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.preprocess import preprocess_conditional_compilation

# ---------------------------------------------------------------------------
# 1. DECIMAL-POINT IS COMMA in capacity_of, truncation lint, and widening
# ---------------------------------------------------------------------------


def test_capacity_of_respects_decimal_point_is_comma() -> None:
    int6 = capacity_of("999.999", None, None, False, decimal_point_is_comma=True)
    assert int6 is not None
    assert (int6.numeric, int6.integer_digits, int6.decimal_digits) == (True, 6, 0)

    dec32 = capacity_of("9(3),99", None, None, False, decimal_point_is_comma=True)
    assert dec32 is not None
    assert (dec32.numeric, dec32.integer_digits, dec32.decimal_digits) == (True, 3, 2)


def test_decimal_point_is_comma_truncation_and_widening() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCMTEST.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-INT6   PIC 999.999.
       01  WS-DEC32  PIC 9(3),99.
       01  WS-SRC4   PIC 9(4) VALUE 1234.
       01  WS-SRC52  PIC 9(5)V99 VALUE 12345,67.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-SRC4 TO WS-INT6
           MOVE WS-SRC52 TO WS-DEC32
           DISPLAY WS-INT6 WS-DEC32
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None

    lint_report = LintAnalyzer(["truncation"]).analyze(res.ast)
    trunc_symbols = {f.symbol for f in lint_report.findings if f.rule == "truncation"}
    assert "WS-INT6" not in trunc_symbols
    assert "WS-DEC32" in trunc_symbols

    flow = FieldFlowAnalyzer().analyze(res.ast)
    assert flow.decimal_point_is_comma is True
    assert flow.to_dict()["decimal_point_is_comma"] is True

    graph = LineageGraph([flow])
    # Widening WS-SRC4 to 5 digits still fits WS-INT6 (6 integer digits).
    ok_widen = FieldWideningAnalyzer(graph).analyze("WS-SRC4", "9(5)")
    assert [f for f in ok_widen.findings if f.kind == "truncation"] == []

    # Widening WS-SRC4 to 7 digits truncates WS-INT6 (6 integer digits).
    bad_widen = FieldWideningAnalyzer(graph).analyze("WS-SRC4", "9(7)")
    trunc_hits = [f for f in bad_widen.findings if f.kind == "truncation"]
    assert any(f.field == "WS-INT6" and not f.pre_existing for f in trunc_hits)

    # Widening WS-SRC4 to 9(4),99 (comma decimal) flags decimal loss on WS-INT6.
    dec_widen = FieldWideningAnalyzer(graph).analyze("WS-SRC4", "9(4),99")
    dec_hits = [f for f in dec_widen.findings if f.kind == "truncation"]
    assert any(f.field == "WS-INT6" and "decimal places" in f.message for f in dec_hits)


# ---------------------------------------------------------------------------
# 2. undefined-name filters enclosing items/files on GLOBAL
# ---------------------------------------------------------------------------


def test_undefined_name_enforces_global_for_nested_programs() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT LOC-FILE ASSIGN TO DD1.
           SELECT GLB-FILE ASSIGN TO DD2.
       DATA DIVISION.
       FILE SECTION.
       FD  LOC-FILE.
       01  LOC-REC PIC X(8).
       FD  GLB-FILE IS GLOBAL.
       01  GLB-REC PIC X(8).
       WORKING-STORAGE SECTION.
       01  WS-LOCAL PIC X(4) VALUE 'LOCL'.
       01  WS-GLOB  GLOBAL.
           05  WS-GLOB-CHILD PIC X(4) VALUE 'CHLD'.
               88  GLOB-OK VALUE 'CHLD'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-LOCAL
           CALL 'INNER1'
           GOBACK.

       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER1.
       PROCEDURE DIVISION.
       IN-MAIN.
           OPEN INPUT GLB-FILE LOC-FILE
           READ GLB-FILE
           DISPLAY GLB-REC WS-GLOB WS-GLOB-CHILD WS-LOCAL LOC-REC
           IF GLOB-OK
               CONTINUE
           END-IF
           CLOSE GLB-FILE LOC-FILE
           GOBACK.
       END PROGRAM INNER1.
       END PROGRAM OUTER1.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = LintAnalyzer(["undefined-name"]).analyze(res.ast)
    undef = {(f.symbol, f.kind) for f in report.findings}
    assert ("WS-LOCAL", "DATA_NAME_UNDEFINED") in undef
    assert ("LOC-REC", "DATA_NAME_UNDEFINED") in undef
    assert ("LOC-FILE", "FILE_NAME_UNDEFINED") in undef
    for allowed in ("WS-GLOB", "WS-GLOB-CHILD", "GLOB-OK", "GLB-REC", "GLB-FILE"):
        assert all(sym != allowed for sym, _ in undef)


# ---------------------------------------------------------------------------
# 3. unused-variables level-66 RENAMES: referenced-only + full spanned range
# ---------------------------------------------------------------------------


def test_unused_variables_renames_spanned_range_and_dead_renames() -> None:
    # Referenced RENAMES spanning intermediate and cross-group fields.
    src_live = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RENLIVE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  G1.
               10  A PIC X(2).
               10  B PIC X(2).
           05  MID PIC X(2).
           05  G2.
               10  C PIC X(2).
               10  D PIC X(2).
       66  WS-BC RENAMES B THRU C.
       PROCEDURE DIVISION.
           DISPLAY WS-BC OF WS-REC
           GOBACK.
"""
    res_live = parse_cobol(src_live)
    assert res_live.success and res_live.ast is not None
    uv_live = UnusedVariableAnalyzer().analyze(res_live.ast)
    assert {u.name for u in uv_live.unused_items} == {"A", "D"}

    # Dead RENAMES must not mark endpoints or record used.
    src_dead = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RENDEAD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  G-A PIC X(4).
           05  G-B PIC X(4).
           05  G-C PIC X(4).
       66  WS-DEAD RENAMES G-A THRU G-C.
       PROCEDURE DIVISION.
           GOBACK.
"""
    res_dead = parse_cobol(src_dead)
    assert res_dead.success and res_dead.ast is not None
    uv_dead = UnusedVariableAnalyzer().analyze(res_dead.ast)
    assert {u.name for u in uv_dead.unused_items} == {"WS-REC", "G-A", "G-B", "G-C"}


# ---------------------------------------------------------------------------
# 4. field_lineage INITIALIZE ... REPLACING category matching
# ---------------------------------------------------------------------------


def test_field_lineage_initialize_replacing_respects_categories() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITCAT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N    PIC 9(4) VALUE 42.
       01  WS-A    PIC X(4) VALUE 'ABCD'.
       01  WS-AL   PIC A(4) VALUE 'WXYZ'.
       01  WS-AE   PIC X(2)/X(2) VALUE 'AB/CD'.
       01  WS-NE   PIC ZZZ9 VALUE 7.
       01  WS-REC.
           05  R-NUM   PIC 9(4).
           05  R-TXT   PIC X(4).
           05  R-ALPHA PIC A(4).
           05  R-AED   PIC X(2)/X(2).
           05  R-NED   PIC ZZZ9.
           05  R-REDEF REDEFINES R-NED PIC X(4).
           05  FILLER  PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           INITIALIZE WS-REC
               REPLACING NUMERIC DATA BY WS-N
                         ALPHANUMERIC DATA BY WS-A
                         ALPHABETIC DATA BY WS-AL
                         ALPHANUMERIC-EDITED DATA BY WS-AE
                         NUMERIC-EDITED DATA BY WS-NE
           DISPLAY R-NUM R-TXT R-ALPHA R-AED R-NED R-REDEF
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = FieldFlowAnalyzer().analyze(res.ast)
    init_edges = {
        (e.source.name, e.target.name)
        for e in report.edges
        if e.statement == "INITIALIZE"
    }
    assert init_edges == {
        ("WS-N", "WS-REC.R-NUM"),
        ("WS-A", "WS-REC.R-TXT"),
        ("WS-AL", "WS-REC.R-ALPHA"),
        ("WS-AE", "WS-REC.R-AED"),
        ("WS-NE", "WS-REC.R-NED"),
    }


def test_field_lineage_initialize_partial_replacing_and_with_filler() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITPRT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N PIC 9(4) VALUE 1.
       01  WS-A PIC X(2) VALUE 'ZZ'.
       01  WS-REC.
           05  R-NUM PIC 9(4).
           05  R-TXT PIC X(4).
           05  FILLER PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           INITIALIZE WS-REC WITH FILLER
               REPLACING ALPHANUMERIC DATA BY WS-A
           DISPLAY R-NUM R-TXT
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = FieldFlowAnalyzer().analyze(res.ast)
    init_edges = {
        (e.source.name, e.target.name)
        for e in report.edges
        if e.statement == "INITIALIZE"
    }
    assert init_edges == {
        ("WS-A", "WS-REC.R-TXT"),
        ("WS-A", "WS-REC.FILLER"),
    }
    in_place_targets = {e.target.name for e in report.in_place}
    assert "WS-REC.R-NUM" not in in_place_targets


def test_field_lineage_initialize_to_default_to_value_and_non_init_usages() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITDEF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(2) VALUE 'ZZ'.
       01  WS-REC.
           05  R-NUM PIC 9(4).
           05  R-TXT PIC X(4).
           05  R-PTR USAGE POINTER.
           05  R-IDX USAGE INDEX.
       01  WS-VAL-REC.
           05  V-NUM PIC 9(4) VALUE 7.
           05  V-TXT PIC X(4) VALUE 'ABCD'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           INITIALIZE WS-REC
               REPLACING ALPHANUMERIC DATA BY WS-A
               THEN TO DEFAULT
           INITIALIZE WS-VAL-REC ALPHANUMERIC TO VALUE
           DISPLAY R-NUM R-TXT V-NUM V-TXT
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = FieldFlowAnalyzer().analyze(res.ast)
    init_edges = {
        (e.source.name, e.target.name)
        for e in report.edges
        if e.statement == "INITIALIZE"
    }
    assert ("WS-A", "WS-REC.R-TXT") in init_edges
    in_place_targets = {e.target.name for e in report.in_place}
    assert "WS-REC.R-NUM" in in_place_targets
    assert "WS-REC.R-PTR" not in in_place_targets
    assert "WS-REC.R-IDX" not in in_place_targets
    assert "WS-VAL-REC.V-TXT" in in_place_targets
    assert "WS-VAL-REC.V-NUM" not in in_place_targets


def test_field_lineage_initialize_plain_skips_pointer_and_index() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITPLN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  R-NUM PIC 9(4).
           05  R-PTR USAGE POINTER.
           05  R-IDX USAGE INDEX.
           05  R-NAT-NUM PIC 9(4) USAGE NATIONAL.
           05  R-NAT-ED  PIC ZZZ9 USAGE NATIONAL.
           05  R-UTF8    PIC U(4).
       01  WS-N PIC 9(4) VALUE 12.
       01  WS-U PIC U(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           INITIALIZE WS-REC
           INITIALIZE WS-REC
               REPLACING NUMERIC DATA BY WS-N
                         UTF-8 DATA BY WS-U
           DISPLAY R-NUM R-NAT-NUM R-NAT-ED R-UTF8
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = FieldFlowAnalyzer().analyze(res.ast)
    in_place_targets = {e.target.name for e in report.in_place}
    assert "WS-REC.R-NUM" in in_place_targets
    assert "WS-REC.R-NAT-NUM" in in_place_targets
    assert "WS-REC.R-NAT-ED" in in_place_targets
    assert "WS-REC.R-UTF8" in in_place_targets
    assert "WS-REC.R-PTR" not in in_place_targets
    assert "WS-REC.R-IDX" not in in_place_targets
    init_edges = {
        (e.source.name, e.target.name)
        for e in report.edges
        if e.statement == "INITIALIZE"
    }
    assert ("WS-N", "WS-REC.R-NAT-NUM") in init_edges
    assert ("WS-U", "WS-REC.R-UTF8") in init_edges
    assert ("WS-N", "WS-REC.R-NAT-ED") not in init_edges


# ---------------------------------------------------------------------------
# 5. CORRESPONDING preserves subgroup qualification hierarchy
# ---------------------------------------------------------------------------


def test_corresponding_preserves_subgroup_hierarchy() -> None:
    # Different subgroups G1 vs G2 -> no match.
    src_diff = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CDIF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC.
           05  G1.
               10  X PIC 9(4) VALUE 10.
       01  WS-DST.
           05  G2.
               10  X PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE CORRESPONDING WS-SRC TO WS-DST
           DISPLAY X OF G2 OF WS-DST
           GOBACK.
"""
    res_diff = parse_cobol(src_diff)
    assert res_diff.success and res_diff.ast is not None
    cc_diff = CompilerCheckAnalyzer(["corresponding"]).analyze(res_diff.ast)
    assert [f.kind for f in cc_diff.findings] == ["NO_CORRESPONDING_ITEMS"]
    uv_diff = UnusedVariableAnalyzer().analyze(res_diff.ast)
    assert {"G1", "X"} <= {u.name for u in uv_diff.unused_items}

    # Same subgroup SUB with matched A and unmatched siblings B, C.
    src_same = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CSAM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC.
           05  SUB.
               10  A PIC 9(4) VALUE 10.
               10  B PIC 9(4) VALUE 20.
       01  WS-DST.
           05  SUB.
               10  A PIC 9(4).
               10  C PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE CORRESPONDING WS-SRC TO WS-DST
           DISPLAY A OF SUB OF WS-DST
           GOBACK.
"""
    res_same = parse_cobol(src_same)
    assert res_same.success and res_same.ast is not None
    cc_same = CompilerCheckAnalyzer(["corresponding"]).analyze(res_same.ast)
    assert cc_same.findings == []
    uv_same = UnusedVariableAnalyzer().analyze(res_same.ast)
    assert {u.name for u in uv_same.unused_items} == {"B", "C"}

    # Same subgroup name with zero matching children -> NO_CORRESPONDING_ITEMS.
    src_empty_sub = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CEMP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC.
           05  SUB.
               10  B PIC 9(4) VALUE 20.
       01  WS-DST.
           05  SUB.
               10  C PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE CORRESPONDING WS-SRC TO WS-DST
           GOBACK.
"""
    res_empty = parse_cobol(src_empty_sub)
    assert res_empty.success and res_empty.ast is not None
    cc_empty = CompilerCheckAnalyzer(["corresponding"]).analyze(res_empty.ast)
    assert [f.kind for f in cc_empty.findings] == ["NO_CORRESPONDING_ITEMS"]


# ---------------------------------------------------------------------------
# 6. >>DEFINE redefinition without OVERRIDE warns and keeps prior value
# ---------------------------------------------------------------------------


def test_define_redefinition_requires_override() -> None:
    src_no_override = (
        "       >>DEFINE FOO AS 1\n"
        "       >>DEFINE FOO AS 2\n"
        "       >>IF FOO = 1\n"
        "       01  WS-KEPT-1 PIC X(1).\n"
        "       >>ELSE\n"
        "       01  WS-OVERWROTE-2 PIC X(1).\n"
        "       >>END-IF\n"
    )
    warnings: list[str] = []
    out = preprocess_conditional_compilation(src_no_override, warnings=warnings)
    assert len(warnings) == 1
    assert "OVERRIDE" in warnings[0]
    assert "WS-KEPT-1" in out
    assert "WS-OVERWROTE-2" not in out

    src_override = (
        "       >>DEFINE FOO AS 1\n"
        "       >>DEFINE FOO AS 2 OVERRIDE\n"
        "       >>IF FOO = 2\n"
        "       01  WS-UPDATED-2 PIC X(1).\n"
        "       >>END-IF\n"
    )
    warnings_ov: list[str] = []
    out_ov = preprocess_conditional_compilation(src_override, warnings=warnings_ov)
    assert warnings_ov == []
    assert "WS-UPDATED-2" in out_ov

    src_off = (
        "       >>DEFINE FOO AS 1\n"
        "       >>DEFINE FOO AS OFF\n"
        "       >>DEFINE FOO AS 2\n"
        "       >>IF FOO = 2\n"
        "       01  WS-REDEFINED-AFTER-OFF PIC X(1).\n"
        "       >>END-IF\n"
    )
    warnings_off: list[str] = []
    out_off = preprocess_conditional_compilation(src_off, warnings=warnings_off)
    assert warnings_off == []
    assert "WS-REDEFINED-AFTER-OFF" in out_off


# ---------------------------------------------------------------------------
# 7. value-clause checks null-terminated Z literals as len + 1 bytes
# ---------------------------------------------------------------------------


def test_value_clause_checks_null_terminated_z_literals() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZVAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-Z3  PIC X(3) VALUE Z"ABC".
       01  WS-Z4  PIC X(4) VALUE Z"ABC".
       01  WS-Z4S PIC X(4) VALUE Z'ABC'.
       01  WS-ZQ3 PIC X(3) VALUE Z"A""B".
       01  WS-ZQ4 PIC X(4) VALUE Z"A""B".
       01  WS-Z0  PIC X(1) VALUE Z"".
       PROCEDURE DIVISION.
           DISPLAY WS-Z3 WS-Z4 WS-Z4S WS-ZQ3 WS-ZQ4 WS-Z0
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = CompilerCheckAnalyzer(["value-clause"]).analyze(res.ast)
    assert [(f.symbol, f.kind) for f in report.findings] == [
        ("WS-Z3", "VALUE_TOO_LONG"),
        ("WS-ZQ3", "VALUE_TOO_LONG"),
    ]


def test_value_clause_level88_null_terminated_z_literals() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Z88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-B PIC X(6).
           88  IS-HELLO VALUE Z"HELLO".
           88  IS-SHORT VALUE Z'HI'.
           88  TOO-LONG VALUE Z"TOOLONG".
       PROCEDURE DIVISION.
           IF IS-HELLO OR IS-SHORT OR TOO-LONG
               DISPLAY WS-B
           END-IF
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    report = CompilerCheckAnalyzer(["value-clause"]).analyze(res.ast)
    assert [(f.symbol, f.kind) for f in report.findings] == [
        ("TOO-LONG", "CONDITION_NEVER_TRUE"),
    ]


def test_nested_three_level_global_and_stacked_deck_isolation() -> None:
    nested_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUTER PIC X(4) IS GLOBAL.
       PROCEDURE DIVISION.
           CALL "MID"
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MID.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MID PIC X(4) IS GLOBAL.
       PROCEDURE DIVISION.
           CALL "INNER"
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       PROCEDURE DIVISION.
           DISPLAY WS-OUTER WS-MID
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM MID.
       END PROGRAM OUTER.
"""
    res = parse_cobol(nested_src)
    assert res.success and res.ast is not None
    inner = next(
        u for u in res.ast.program_units() if u.program_name.upper() == "INNER"
    )
    cc_inner = CompilerCheckAnalyzer(["undefined-name"]).analyze(inner)
    assert cc_inner.findings == []

    stacked_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-LEAK PIC X(4) IS GLOBAL.
       PROCEDURE DIVISION.
           DISPLAY WS-LEAK
           GOBACK.
       END PROGRAM PROG1.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG2.
       PROCEDURE DIVISION.
           DISPLAY WS-LEAK
           GOBACK.
       END PROGRAM PROG2.
"""
    res2 = parse_cobol(stacked_src)
    assert res2.success and res2.ast is not None
    prog2 = next(
        u for u in res2.ast.program_units() if u.program_name.upper() == "PROG2"
    )
    cc_prog2 = CompilerCheckAnalyzer(["undefined-name"]).analyze(prog2)
    assert [(f.symbol, f.kind) for f in cc_prog2.findings] == [
        ("WS-LEAK", "DATA_NAME_UNDEFINED"),
    ]


def test_unused_variables_fd_is_global_used_by_nested_program() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FDGLOB.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO MYDD.
       DATA DIVISION.
       FILE SECTION.
       FD  MY-FILE IS GLOBAL.
       01  MY-REC.
           05  MY-FLD PIC X(8).
       PROCEDURE DIVISION.
           CALL "CHILD"
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHILD.
       PROCEDURE DIVISION.
           DISPLAY MY-FLD
           GOBACK.
       END PROGRAM CHILD.
       END PROGRAM FDGLOB.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    uv = UnusedVariableAnalyzer().analyze(res.ast)
    unused_names = {u.name for u in uv.unused_items}
    assert "MY-REC" not in unused_names
    assert "MY-FLD" not in unused_names


def test_unused_variables_add_corresponding_requires_both_elementary() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ADDCOR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC.
           05  A.
               10  A-SUB PIC 9(4) VALUE 1.
           05  B PIC 9(4) VALUE 2.
       01  WS-DST.
           05  A PIC 9(4) VALUE 0.
           05  B PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD CORRESPONDING WS-SRC TO WS-DST
           DISPLAY B OF WS-DST
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    uv = UnusedVariableAnalyzer().analyze(res.ast)
    unused_names = {u.name for u in uv.unused_items}
    # B is elementary on both sides -> used; A is group on source side -> NOT matched by ADD CORR.
    assert "B" not in unused_names
    assert "A" in unused_names
    assert "A-SUB" in unused_names


def test_unused_variables_renames_qualified_by_fd_file_name() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RENFD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT FILE-A ASSIGN TO DDA.
           SELECT FILE-B ASSIGN TO DDB.
       DATA DIVISION.
       FILE SECTION.
       FD  FILE-A.
       01  REC-A.
           05  A1 PIC X(4).
           05  A2 PIC X(4).
       66  VIEW-X RENAMES A1 THRU A2.
       FD  FILE-B.
       01  REC-B.
           05  B1 PIC X(4).
           05  B2 PIC X(4).
       66  VIEW-X RENAMES B1 THRU B2.
       PROCEDURE DIVISION.
           DISPLAY VIEW-X OF FILE-A
           GOBACK.
"""
    res = parse_cobol(src)
    assert res.success and res.ast is not None
    uv = UnusedVariableAnalyzer().analyze(res.ast)
    unused_names = {u.name for u in uv.unused_items}
    assert "A1" not in unused_names
    assert "A2" not in unused_names
    assert "B1" in unused_names
    assert "B2" in unused_names
