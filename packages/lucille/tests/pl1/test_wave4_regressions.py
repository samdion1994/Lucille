"""Wave-4 regression tests for lucille.pl1 keyword-named ENTRYs and preprocessor."""

from __future__ import annotations

from lucille.pl1 import parse_pl1


def test_keyword_named_entry_declaration_alias_and_function_call() -> None:
    """PL/I has no reserved words: keyword-named ENTRYs resolve aliases and calls."""
    src = """\
 KWENT: PROC OPTIONS(MAIN);
   DCL SELECT ENTRY EXTERNAL('REAL_SEL') RETURNS(FIXED BIN(31));
   DCL X FIXED BIN(31);
   CALL SELECT(1);
   X = SELECT(2);
   SELECT (X);
     WHEN (1) CALL REAL_ARM;
   END;
 END KWENT;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    written = [c for c in res.ast.calls if c.local_name is None]
    sel_calls = [c for c in written if c.target == "SELECT"]
    assert len(sel_calls) == 2
    assert {c.statement_type for c in sel_calls} == {"CALL", "FUNCTION"}
    assert all(c.external_name == "REAL_SEL" for c in sel_calls)
    twins = [c for c in res.ast.calls if c.local_name == "SELECT"]
    assert [c.target for c in twins] == ["REAL_SEL", "REAL_SEL"]
    assert any(c.target == "REAL_ARM" for c in written)


def test_preprocess_if_and_when_compare_numeric_literals_numerically() -> None:
    """Preprocessor %IF and %WHEN compare numeric values numerically (+1 == 1, 00 == 0)."""
    src = """\
 NUMIF: PROC OPTIONS(MAIN);
   %DCL N FIXED;
   %N = +1;
   %IF N = 1 %THEN CALL LIVE_PLUS;
   %ELSE CALL DEAD_PLUS;
   %N = 00;
   %IF N = 0 %THEN CALL LIVE_ZERO;
   %ELSE CALL DEAD_ZERO;
   %N = +05;
   %SELECT (N);
     %WHEN (5) CALL LIVE_WHEN;
     %OTHERWISE CALL DEAD_WHEN;
   %END;
   %DCL M FIXED;
   %M = 005;
   %SELECT (N);
     %WHEN (M) CALL LIVE_WHEN_VAR;
     %OTHERWISE CALL DEAD_WHEN_VAR;
   %END;
 END NUMIF;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == [
        "LIVE_PLUS",
        "LIVE_ZERO",
        "LIVE_WHEN",
        "LIVE_WHEN_VAR",
    ]


def test_preprocess_dcl_noscan_stays_inactive_until_activate() -> None:
    """%DCL ... NOSCAN (simple and factored) stays inactive until %ACTIVATE."""
    src = """\
 NOSC: PROC OPTIONS(MAIN);
   %DCL TGT CHAR NOSCAN;
   %TGT = 'REAL_SUB';
   CALL TGT;
   %ACTIVATE TGT;
   CALL TGT;
   %DCL (A SCAN, B) CHAR NOSCAN;
   %A = 'REAL_A';
   %B = 'REAL_B';
   CALL A;
   CALL B;
   %ACTIVATE B;
   CALL B;
 END NOSC;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == [
        "TGT",
        "REAL_SUB",
        "REAL_A",
        "B",
        "REAL_B",
    ]


def test_preprocess_replace_preserves_quotes_and_evaluates_in_if() -> None:
    """%REPLACE string constants preserve quotes in substitution and work in %IF."""
    src = """\
 REPSTR: PROC OPTIONS(MAIN);
   %REPLACE MSG BY 'A; CALL FAKE;';
   %REPLACE MODE BY 'PROD';
   DCL S CHAR(20) INIT(MSG);
   %IF MODE = 'PROD' %THEN CALL REAL_AFTER;
   %ELSE CALL DEAD_BRANCH;
 END REPSTR;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == ["REAL_AFTER"]
