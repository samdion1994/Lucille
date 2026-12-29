"""Wave-3 regression tests for lucille.pl1 preprocessor and parser."""

from __future__ import annotations

from lucille.pl1 import parse_pl1


def test_select_when_otherwise_single_statements_and_evaluation() -> None:
    src = """\
SEL1: PROC OPTIONS(MAIN);
  %DCL MODE CHAR;
  %MODE = 'A';
  %SELECT (MODE);
    %WHEN ('A') CALL FROM_WHEN_SINGLE;
    %WHEN ('B') %DO;
      CALL FROM_WHEN_DO;
    %END;
    %OTHERWISE CALL FROM_OTHER_SINGLE;
  %END;
  CALL AFTER_SELECT;
END SEL1;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == ["FROM_WHEN_SINGLE", "AFTER_SELECT"]


def test_select_unknown_expr_preserves_when_and_otherwise_statements() -> None:
    src = """\
SEL2: PROC OPTIONS(MAIN);
  %SELECT (UNKNOWN_VAR);
    %WHEN ('A') CALL ARM_A;
    %OTHERWISE CALL ARM_OTHER;
  %END;
END SEL2;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == ["ARM_A", "ARM_OTHER"]


def test_select_condition_form_and_include() -> None:
    src = """\
SEL3: PROC OPTIONS(MAIN);
  %DCL ENV CHAR;
  %ENV = 'PROD';
  %SELECT;
    %WHEN (ENV = 'DEV') %INCLUDE DEVINC;
    %WHEN (ENV = 'PROD') %INCLUDE PRODINC;
    %OTHERWISE %INCLUDE OTHINC;
  %END;
END SEL3;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [i.member_name for i in res.ast.includes] == ["PRODINC"]


def test_activate_with_rescan_and_norescan_options() -> None:
    src = """\
ACT1: PROC OPTIONS(MAIN);
  %DCL (A, B, C) CHAR;
  %A = 'SUB_A';
  %B = 'SUB_B';
  %C = 'SUB_C';
  %DEACT A, B, C;
  CALL A;
  CALL B;
  %ACTIVATE A NORESCAN, B RESCAN, C NOSCAN;
  CALL A;
  CALL B;
  CALL C;
END ACT1;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == [
        "A",
        "B",
        "SUB_A",
        "SUB_B",
        "SUB_C",
    ]


def test_parenthesized_if_condition_blanks_dead_else() -> None:
    src = """\
IFP: PROC OPTIONS(MAIN);
  %DCL A CHAR;
  %A = 'X';
  %IF (A = 'X') %THEN CALL YES_BRANCH;
  %ELSE CALL NO_BRANCH;
  %IF ((A ^= 'X')) %THEN CALL DEAD_DOUBLE;
  %ELSE CALL LIVE_ELSE;
END IFP;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == ["YES_BRANCH", "LIVE_ELSE"]


def test_replace_directive_string_and_numeric_and_dead_branch() -> None:
    src = """\
REP1: PROC OPTIONS(MAIN);
  %REPLACE TGT BY 'REAL_TGT';
  %REPLACE FLAG BY 1;
  %IF FLAG = 1 %THEN CALL TGT;
  %ELSE %DO;
    %REPLACE TGT BY 'DEAD_OVERWRITE';
    CALL DEAD_TGT;
  %END;
  CALL TGT;
END REP1;
"""
    res = parse_pl1(src)
    assert res.success and res.ast is not None
    assert [c.target for c in res.ast.calls] == ["REAL_TGT", "REAL_TGT"]
